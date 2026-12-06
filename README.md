# EquityBridge

EquityBridge is a simulated private-markets marketplace built to explore the engineering behind private-company discovery, order management, accounting, and settlement. It uses synthetic companies and indicative prices only. It does not offer real securities, execute real trades, or handle money.

## Current delivery

The marketplace is backed by a persistent SQLite catalog served by FastAPI. Search, sector filtering, stable sorting, pagination, and company detail lookup are implemented. Investor registration and sign-in use PBKDF2 password hashes and short-lived HMAC-signed sessions; the browser receives an HttpOnly cookie. Admin access is controlled by a server-side email allowlist and supports simulated verification, funding, and share allocation. Verified investors can place buy/sell limit orders, cancel open orders, inspect positions and trades, and exercise deterministic price-time matching with partial fills. Cash reservations and double-entry journal movements are atomic with order fills. All companies, funds, prices, and share allocations are synthetic; asynchronous settlement and reconciliation remain open work.

## Architecture

```mermaid
flowchart LR
    Browser[Next.js investor interface] -->|HTTP /api with session cookie| API[FastAPI]
    API --> Store[SQLite catalog]
    API --> Seed[Synthetic seed dataset]
    Ledger[Internal ledger service] --> Journal[SQLite journal and holds]
    Browser -->|HttpOnly session cookie| Identity[Identity and verification API]
    Identity --> Investors[SQLite investor and audit tables]
    API --> Matching[Order and matching service]
    Matching --> Orders[SQLite order book and positions]
    Matching --> Ledger[Ledger journal and reservations]
```

SQLite keeps local setup reproducible without cloud credentials or an external database. The ledger derives balances from journal entries; `BEGIN IMMEDIATE` serializes cash and share reservation, matching, position transfer, and trade recording in one local transaction. SQLite is a single-node simulation store, not a production multi-node financial datastore. Fills are synchronous simulated settlement; durable asynchronous settlement, dead-letter recovery, and reconciliation are not yet implemented. See [ADR-001](docs/adr/001-initial-architecture.md), [ADR-002](docs/adr/002-ledger-and-reservations.md), [ADR-003](docs/adr/003-investor-identity.md), and [ADR-004](docs/adr/004-order-matching.md).

## Run locally

Requirements: Python 3.11+ and Node.js 22+.

Start the API in one terminal:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```

Start the web app in another terminal:

```bash
cd frontend
npm ci
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

Open `http://localhost:3000`. FastAPI's interactive API documentation is at `http://localhost:8000/docs`. The SQLite database is created under `backend/data/` on first API startup and is ignored by Git.

For simulated administrator access, set `ADMIN_EMAILS` to a comma-separated allowlist before starting the API. Set `AUTH_SECRET` to a random value of at least 32 characters for stable sessions across restarts; when omitted, a process-local random key is generated and existing sessions expire on restart. Set `APP_ENV=production` only behind HTTPS so session cookies receive the `Secure` flag. These controls do not make the application suitable for real investor onboarding or securities activity.

## Verify

```bash
cd backend && .venv/bin/python -m pytest -q
cd frontend && npm run lint && npm run build && npm audit
```

GitHub Actions runs backend tests and frontend lint/build plus dependency audit on pushes to `main` and pull requests.

## Project status and backlog

See [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) for delivered scope, current checks, open work, and next steps. The issue backlog is in [GitHub Issues](https://github.com/pranavv1103/equitybridge/issues).

## AI-assisted development disclosure

AI-assisted development tools were used to help scaffold and implement portions of this project. The repository owner reviewed the changes and runs the documented checks; the commit history and GitHub actions are authored under Pranav Tej Lalapeta's configured Git identity. No performance, security, or production-readiness claim is made without corresponding evidence.

## License

No license has been selected yet. Company names, symbols, and figures in the seed catalog are synthetic.