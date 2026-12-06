import logging
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, SecretStr
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.database import connect, get_company, initialize_database, list_companies, list_sectors
from app.identity import (
    AccountAlreadyExists,
    AuthenticationFailed,
    IdentityService,
    InvalidToken,
    Investor,
    InvestorNotFound,
    VerificationConflict,
)
from app.ledger import IdempotencyConflict, InsufficientFunds, JournalEntry, LedgerService
from app.settlement import SettlementService
from app.trading import InsufficientShares, InvestorNotVerified, OrderNotFound, OrderService


logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("equitybridge.api")
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[],
    storage_uri=os.getenv("RATE_LIMIT_STORAGE_URI", "memory://"),
    headers_enabled=True,
)
HTTP_REQUESTS = Counter(
    "equitybridge_http_requests_total",
    "HTTP requests served by the EquityBridge API",
    ("method", "path", "status"),
)
HTTP_REQUEST_DURATION = Histogram(
    "equitybridge_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ("method", "path"),
)
DATABASE_PATH = Path(
    os.getenv(
        "DATABASE_PATH",
        str(Path(__file__).resolve().parents[1] / "data" / "equitybridge.sqlite3"),
    )
)
identity_service = IdentityService(
    DATABASE_PATH,
    signing_secret=os.getenv("AUTH_SECRET", "").encode() or None,
    admin_emails=set(filter(None, os.getenv("ADMIN_EMAILS", "").split(","))),
)
ledger_service = LedgerService(DATABASE_PATH)
order_service = OrderService(DATABASE_PATH, ledger_service)
settlement_service = SettlementService(DATABASE_PATH, ledger_service)


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database(DATABASE_PATH)
    identity_service.initialize()
    ledger_service.initialize()
    order_service.initialize()
    logger.info("marketplace database initialized")
    yield


app = FastAPI(
    title="EquityBridge API",
    version="0.1.0",
    description="Synthetic private-company marketplace API. No real securities or funds.",
    lifespan=lifespan,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "FRONTEND_ORIGINS", "http://localhost:3000,http://localhost:3001"
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
)


@app.middleware("http")
async def observe_and_secure_responses(request: Request, call_next):
    start = perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    route_path = getattr(route, "path", request.url.path)
    HTTP_REQUESTS.labels(request.method, route_path, str(response.status_code)).inc()
    HTTP_REQUEST_DURATION.labels(request.method, route_path).observe(perf_counter() - start)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if os.getenv("APP_ENV", "development").lower() == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response

bearer_scheme = HTTPBearer(auto_error=False)


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: SecretStr


class VerificationReview(BaseModel):
    kyc_status: Literal["approved", "rejected"]
    accreditation_status: Literal["approved", "rejected"]


class FundsGrant(BaseModel):
    amount_cents: int = Field(gt=0, le=100_000_000_000)


class ShareGrant(BaseModel):
    symbol: str = Field(min_length=1, max_length=12)
    quantity: int = Field(gt=0, le=1_000_000)


class OrderRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=12)
    side: Literal["buy", "sell"]
    limit_price_cents: int = Field(gt=0, le=10_000_000_000)
    quantity: int = Field(gt=0, le=1_000_000)
    expires_in_hours: int = Field(default=24, ge=1, le=168)


def current_investor(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
) -> Investor:
    token = credentials.credentials if credentials else request.cookies.get("equitybridge_session")
    if token is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return identity_service.authenticate_token(token)
    except (InvalidToken, InvestorNotFound) as error:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from error


def administrator(
    investor: Annotated[Investor, Depends(current_investor)],
) -> Investor:
    if investor.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required")
    return investor


def auth_response(
    investor: Investor, token: str, response: Response
) -> dict[str, object]:
    response.set_cookie(
        "equitybridge_session",
        token,
        httponly=True,
        secure=os.getenv("APP_ENV", "development").lower() == "production",
        samesite="lax",
        max_age=3_600,
        path="/",
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": 3_600,
        "investor": investor.as_dict(),
    }


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/health/ready")
def readiness() -> dict[str, str]:
    try:
        with closing(connect(DATABASE_PATH)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
    except sqlite3.Error as error:
        raise HTTPException(status_code=503, detail="Database is not ready") from error
    required_tables = {"companies", "investors", "ledger_accounts", "orders", "settlement_jobs"}
    if not required_tables.issubset(tables):
        raise HTTPException(status_code=503, detail="Database schema is not ready")
    return {"status": "ready", "database": "ok"}


@app.get("/api/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/api/auth/register", status_code=201)
@limiter.limit(os.getenv("AUTH_REGISTER_RATE_LIMIT", "30/minute"))
def register(request: Request, payload: Credentials, response: Response) -> dict[str, object]:
    try:
        investor, token = identity_service.register(
            payload.email, payload.password.get_secret_value()
        )
    except AccountAlreadyExists as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return auth_response(investor, token, response)


@app.post("/api/auth/login")
@limiter.limit(os.getenv("AUTH_LOGIN_RATE_LIMIT", "20/minute"))
def login(request: Request, payload: Credentials, response: Response) -> dict[str, object]:
    try:
        investor, token = identity_service.authenticate(
            payload.email, payload.password.get_secret_value()
        )
    except AuthenticationFailed as error:
        raise HTTPException(status_code=401, detail=str(error)) from error
    return auth_response(investor, token, response)


@app.post("/api/auth/logout", status_code=204)
def logout(response: Response) -> None:
    response.delete_cookie("equitybridge_session", path="/")


@app.get("/api/auth/me")
def get_current_investor(
    investor: Annotated[Investor, Depends(current_investor)],
) -> dict[str, str]:
    return investor.as_dict()


@app.post("/api/auth/verification", status_code=202)
def submit_verification(
    investor: Annotated[Investor, Depends(current_investor)],
) -> dict[str, str]:
    try:
        return identity_service.request_verification(investor.id).as_dict()
    except InvestorNotFound as error:
        raise HTTPException(status_code=404, detail="Investor not found") from error
    except VerificationConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/admin/investors")
def list_investors(
    _: Annotated[Investor, Depends(administrator)],
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    investors = identity_service.list_investors(limit=limit, offset=offset)
    return {"items": [investor.as_dict() for investor in investors]}


@app.post("/api/admin/investors/{investor_id}/review")
def review_investor(
    investor_id: str,
    payload: VerificationReview,
    actor: Annotated[Investor, Depends(administrator)],
) -> dict[str, str]:
    try:
        return identity_service.review_verification(
            actor_id=actor.id,
            target_id=investor_id,
            kyc_status=payload.kyc_status,
            accreditation_status=payload.accreditation_status,
        ).as_dict()
    except InvestorNotFound as error:
        raise HTTPException(status_code=404, detail="Investor not found") from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except VerificationConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/admin/investors/{investor_id}/funds")
def grant_simulated_funds(
    investor_id: str,
    payload: FundsGrant,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=120)
    ],
    actor: Annotated[Investor, Depends(administrator)],
) -> dict[str, int | str]:
    try:
        target = identity_service.get_investor(investor_id)
        if (
            target.role != "investor"
            or target.kyc_status != "approved"
            or target.accreditation_status != "approved"
        ):
            raise HTTPException(status_code=409, detail="Investor must be verified before funding")
        wallet_id = f"investor:{investor_id}:USD"
        ledger_service.create_account(
            "platform-cash", "Platform cash", normal_balance="debit", allow_overdraft=True
        )
        ledger_service.create_account(
            wallet_id, "Investor simulated wallet", normal_balance="credit"
        )
        ledger_service.post_transaction(
            f"admin-funding:{investor_id}:{idempotency_key}",
            f"Simulated funds granted by administrator {actor.id}",
            [
                JournalEntry("platform-cash", "debit", payload.amount_cents),
                JournalEntry(wallet_id, "credit", payload.amount_cents),
            ],
        )
        return {
            "investor_id": investor_id,
            "balance_cents": ledger_service.balance_cents(wallet_id),
            "available_cents": ledger_service.available_cents(wallet_id),
        }
    except InvestorNotFound as error:
        raise HTTPException(status_code=404, detail="Investor not found") from error
    except IdempotencyConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/admin/investors/{investor_id}/positions")
def grant_synthetic_shares(
    investor_id: str,
    payload: ShareGrant,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=120)
    ],
    actor: Annotated[Investor, Depends(administrator)],
) -> dict[str, int | str]:
    try:
        return order_service.grant_shares(
            actor.id,
            investor_id,
            payload.symbol,
            payload.quantity,
            f"share-grant:{actor.id}:{investor_id}:{idempotency_key}",
        )
    except InvestorNotFound as error:
        raise HTTPException(status_code=404, detail="Investor not found") from error
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Company or share position not found") from error
    except (PermissionError, InvestorNotVerified) as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except (InsufficientShares, IdempotencyConflict) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.get("/api/portfolio/balance")
def portfolio_balance(
    investor: Annotated[Investor, Depends(current_investor)],
) -> dict[str, int]:
    wallet_id = f"investor:{investor.id}:USD"
    try:
        return {
            "balance_cents": ledger_service.balance_cents(wallet_id),
            "available_cents": ledger_service.available_cents(wallet_id),
        }
    except KeyError:
        return {"balance_cents": 0, "available_cents": 0}


@app.get("/api/portfolio/positions")
def portfolio_positions(
    investor: Annotated[Investor, Depends(current_investor)],
) -> dict[str, list[dict[str, object]]]:
    return {"items": order_service.list_positions(investor.id)}


@app.get("/api/orders")
def investor_orders(
    investor: Annotated[Investor, Depends(current_investor)],
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, list[dict[str, object]]]:
    return {"items": order_service.list_orders(investor.id, limit=limit, offset=offset)}


@app.post("/api/orders", status_code=201)
def place_order(
    payload: OrderRequest,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=120)
    ],
    investor: Annotated[Investor, Depends(current_investor)],
) -> dict[str, object]:
    try:
        return order_service.place_order(
            investor.id,
            payload.symbol,
            payload.side,
            payload.limit_price_cents,
            payload.quantity,
            idempotency_key,
            expires_in_hours=payload.expires_in_hours,
        )
    except InvestorNotVerified as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Company or wallet not found") from error
    except (InsufficientFunds, InsufficientShares, IdempotencyConflict) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.delete("/api/orders/{order_id}")
def cancel_order(
    order_id: str,
    investor: Annotated[Investor, Depends(current_investor)],
) -> dict[str, object]:
    try:
        return order_service.cancel_order(investor.id, order_id)
    except OrderNotFound as error:
        raise HTTPException(status_code=404, detail="Order not found") from error


@app.get("/api/orders/{order_id}/trades")
def order_trades(
    order_id: str,
    investor: Annotated[Investor, Depends(current_investor)],
) -> dict[str, list[dict[str, object]]]:
    try:
        return {"items": order_service.list_trades(investor.id, order_id)}
    except OrderNotFound as error:
        raise HTTPException(status_code=404, detail="Order not found") from error


@app.get("/api/admin/settlements")
def settlement_queue(
    _: Annotated[Investor, Depends(administrator)],
    state: Literal["pending", "retry", "settled", "dead_letter"] | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, list[dict[str, object]]]:
    return {"items": settlement_service.list_jobs(state=state, limit=limit, offset=offset)}


@app.post("/api/admin/settlements/process")
def process_settlements(
    _: Annotated[Investor, Depends(administrator)],
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, object]:
    return {"items": settlement_service.process_pending(limit=limit)}


@app.post("/api/admin/settlements/{trade_id}/retry")
def retry_settlement(
    trade_id: str,
    _: Annotated[Investor, Depends(administrator)],
) -> dict[str, object]:
    try:
        return settlement_service.retry_dead_letter(trade_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Settlement job not found") from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/admin/reconciliation")
def reconciliation_report(
    _: Annotated[Investor, Depends(administrator)],
) -> dict[str, object]:
    return settlement_service.reconcile()


@app.get("/api/companies")
def companies(
    search: str | None = Query(default=None, max_length=80),
    sector: str | None = Query(default=None, max_length=80),
    sort: Literal["name", "price_asc", "price_desc", "valuation_desc"] = "valuation_desc",
    limit: int = Query(default=24, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    items, total = list_companies(
        DATABASE_PATH,
        search=search,
        sector=sector,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get("/api/companies/sectors")
def sectors() -> dict[str, list[str]]:
    return {"items": list_sectors(DATABASE_PATH)}


@app.get("/api/companies/{symbol}")
def company_detail(symbol: str) -> dict[str, object]:
    company = get_company(DATABASE_PATH, symbol)
    if company is None:
        raise HTTPException(status_code=404, detail="Company not found")
    return company