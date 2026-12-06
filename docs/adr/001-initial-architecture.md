# ADR-001: Initial Application Architecture

- Status: Accepted for the initial marketplace slice
- Date: 2026-12-06

## Context

EquityBridge needs a small, runnable first delivery that demonstrates a real frontend-to-backend contract while preserving a path toward transaction-safe financial workflows. No cloud credentials or paid services are assumed.

## Decision

- Use FastAPI and Python for the API, with Next.js, React, and TypeScript for the web experience.
- Use SQLite for the initial synthetic company catalog and persist its seed records locally.
- Represent share prices as integer cents in the API and database.
- Keep the initial API read-only. Add financial state changes only with an append-only double-entry ledger, transactional reservation semantics, idempotency, and concurrency tests.
- Defer Go, Redis, message queues, and cloud services until a defined workload or reliability requirement justifies their operational cost.

## Consequences

- Local setup is simple and deterministic; no external database is needed for the catalog.
- This first slice does not establish suitability for concurrent financial writes. SQLite and the current schema are not a production settlement system.
- The service boundary and HTTP API allow the catalog UI to evolve independently.
- Future financial state requires a deliberate storage and transaction design, not just adding write endpoints to the catalog.