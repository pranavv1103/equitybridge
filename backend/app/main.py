import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, SecretStr

from app.database import get_company, initialize_database, list_companies, list_sectors
from app.identity import (
    AccountAlreadyExists,
    AuthenticationFailed,
    IdentityService,
    InvalidToken,
    Investor,
    InvestorNotFound,
    VerificationConflict,
)


logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("equitybridge.api")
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


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database(DATABASE_PATH)
    identity_service.initialize()
    logger.info("marketplace database initialized")
    yield


app = FastAPI(
    title="EquityBridge API",
    version="0.1.0",
    description="Synthetic private-company marketplace API. No real securities or funds.",
    lifespan=lifespan,
)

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
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

bearer_scheme = HTTPBearer(auto_error=False)


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: SecretStr


class VerificationReview(BaseModel):
    kyc_status: Literal["approved", "rejected"]
    accreditation_status: Literal["approved", "rejected"]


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


@app.post("/api/auth/register", status_code=201)
def register(payload: Credentials, response: Response) -> dict[str, object]:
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
def login(payload: Credentials, response: Response) -> dict[str, object]:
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