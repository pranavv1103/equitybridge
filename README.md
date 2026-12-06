# EquityBridge

EquityBridge is a simulated private-markets marketplace built to explore the engineering behind private-company discovery, order management, accounting, and settlement. It uses synthetic companies and indicative prices only. It does not offer real securities, execute real trades, or handle money.

## Current delivery

The first vertical slice is a persistent SQLite company catalog served by FastAPI and consumed by a responsive Next.js marketplace. Search, sector filtering, stable sorting, pagination, company detail lookup, health checks, and automated API tests are implemented. Authentication, portfolio, trading, and settlement are not implemented yet; they are tracked in [GitHub Issues](https://github.com/pranavv1103/equitybridge/issues).

## Architecture

```mermaid
flowchart LR
    Browser[Next.js investor interface] -->|HTTP GET /api| API[FastAPI]
    API --> Store[SQLite catalog]
    API --> Seed[Synthetic seed dataset]
```

SQLite keeps the initial catalog reproducible without cloud credentials or an external database. It is not being treated as a financial transaction store. Orders will not be enabled until there is an append-only double-entry ledger, transactional reservations, idempotency, and concurrency coverage. See [ADR-001](docs/adr/001-initial-architecture.md) for the initial trade-offs.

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

## Verify

```bash
cd backend && .venv/bin/python -m pytest -q
cd frontend && npm run lint && npm run build && npm audit
```

GitHub Actions runs the backend suite and frontend lint/build on pushes to `main` and pull requests.

## Project status and backlog

See [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) for delivered scope, current checks, open work, and next steps. The issue backlog is in [GitHub Issues](https://github.com/pranavv1103/equitybridge/issues).

## AI-assisted development disclosure

AI-assisted development tools were used to help scaffold and implement portions of this project. The repository owner reviewed the changes and runs the documented checks; the commit history and GitHub actions are authored under Pranav Tej Lalapeta's configured Git identity. No performance, security, or production-readiness claim is made without corresponding evidence.

## License

No license has been selected yet. Company names, symbols, and figures in the seed catalog are synthetic.