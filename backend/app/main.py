import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from app.database import get_company, initialize_database, list_companies, list_sectors


logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("equitybridge.api")
DATABASE_PATH = Path(
    os.getenv(
        "DATABASE_PATH",
        str(Path(__file__).resolve().parents[1] / "data" / "equitybridge.sqlite3"),
    )
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database(DATABASE_PATH)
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
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["Content-Type"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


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