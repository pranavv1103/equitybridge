import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


SAMPLE_COMPANIES = (
    (
        "NSTAR",
        "Northstar Robotics",
        "Industrial automation",
        "Builds flexible robotic systems for advanced manufacturing teams.",
        "Boston, MA",
        3850,
        1_240_000_000,
        125_000,
        425,
        "Series C",
        2018,
    ),
    (
        "HARB",
        "Harbor Health",
        "Healthcare",
        "Connects regional care providers with modern clinical infrastructure.",
        "Chicago, IL",
        2475,
        860_000_000,
        82_000,
        280,
        "Series B",
        2019,
    ),
    (
        "TFLX",
        "TerraFlux",
        "Climate technology",
        "Develops grid-scale software for flexible renewable energy assets.",
        "Austin, TX",
        5120,
        2_100_000_000,
        96_500,
        610,
        "Series D",
        2016,
    ),
    (
        "LUMN",
        "Lumen Materials",
        "Advanced materials",
        "Creates lower-impact materials for next-generation electronics.",
        "San Jose, CA",
        1890,
        540_000_000,
        210_000,
        190,
        "Series B",
        2020,
    ),
    (
        "ATLS",
        "Atlas Biologics",
        "Biotechnology",
        "Advances precision biologics through a modular research platform.",
        "Cambridge, MA",
        6840,
        3_400_000_000,
        54_000,
        735,
        "Series D",
        2015,
    ),
    (
        "CIRC",
        "Circadia Energy",
        "Climate technology",
        "Makes long-duration energy storage more deployable for utilities.",
        "Denver, CO",
        3260,
        1_050_000_000,
        140_000,
        365,
        "Series C",
        2017,
    ),
    (
        "ORCH",
        "Orchard Intelligence",
        "Enterprise software",
        "Automates complex planning workflows for distributed supply chains.",
        "New York, NY",
        4295,
        1_680_000_000,
        73_000,
        515,
        "Series C",
        2018,
    ),
    (
        "MERA",
        "Meridian Aerospace",
        "Aerospace",
        "Builds high-reliability components for the commercial space economy.",
        "Seattle, WA",
        2760,
        920_000_000,
        108_000,
        320,
        "Series B",
        2021,
    ),
)


def connect(database_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(database_path)) as connection:
        with connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS companies (
                    symbol TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    sector TEXT NOT NULL,
                    description TEXT NOT NULL,
                    headquarters TEXT NOT NULL,
                    share_price_cents INTEGER NOT NULL CHECK (share_price_cents >= 0),
                    valuation_usd INTEGER NOT NULL CHECK (valuation_usd >= 0),
                    available_shares INTEGER NOT NULL CHECK (available_shares >= 0),
                    price_change_bps INTEGER NOT NULL,
                    last_funding_round TEXT NOT NULL,
                    founded_year INTEGER NOT NULL
                )
                """
            )
            connection.executemany(
                """
                INSERT OR IGNORE INTO companies (
                    symbol, name, sector, description, headquarters,
                    share_price_cents, valuation_usd, available_shares,
                    price_change_bps, last_funding_round, founded_year
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                SAMPLE_COMPANIES,
            )


def list_companies(
    database_path: Path,
    *,
    search: str | None,
    sector: str | None,
    sort: str,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    filters: list[str] = []
    parameters: list[Any] = []

    if search:
        filters.append("(name LIKE ? COLLATE NOCASE OR symbol LIKE ? COLLATE NOCASE)")
        term = f"%{search.strip()}%"
        parameters.extend((term, term))
    if sector:
        filters.append("sector = ? COLLATE NOCASE")
        parameters.append(sector)

    where_clause = f" WHERE {' AND '.join(filters)}" if filters else ""
    sort_columns = {
        "name": "name COLLATE NOCASE ASC, symbol ASC",
        "price_asc": "share_price_cents ASC, symbol ASC",
        "price_desc": "share_price_cents DESC, symbol ASC",
        "valuation_desc": "valuation_usd DESC, symbol ASC",
    }
    order_clause = sort_columns[sort]

    with closing(connect(database_path)) as connection:
        total = connection.execute(
            f"SELECT COUNT(*) FROM companies{where_clause}", parameters
        ).fetchone()[0]
        rows = connection.execute(
            f"SELECT * FROM companies{where_clause} ORDER BY {order_clause} LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
    return [dict(row) for row in rows], total


def get_company(database_path: Path, symbol: str) -> dict[str, Any] | None:
    with closing(connect(database_path)) as connection:
        row = connection.execute(
            "SELECT * FROM companies WHERE symbol = ? COLLATE NOCASE", (symbol,)
        ).fetchone()
    return dict(row) if row else None


def list_sectors(database_path: Path) -> list[str]:
    with closing(connect(database_path)) as connection:
        rows = connection.execute(
            "SELECT DISTINCT sector FROM companies ORDER BY sector COLLATE NOCASE"
        ).fetchall()
    return [row[0] for row in rows]