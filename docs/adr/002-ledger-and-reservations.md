# ADR-002: Ledger and Fund Reservations

- Status: Accepted for simulated financial workflows
- Date: 2026-12-06

## Context

Order execution must not rely on mutable balance fields or floating-point currency. The first implementation needs verifiable accounting invariants while remaining local and cost-free.

## Decision

- Store journal amounts as positive integer cents and require total debits to equal total credits before a transaction can be committed.
- Derive account balances from immutable journal entries and each account's normal balance side.
- Store active fund holds separately from posted accounting entries; available funds equal the derived account balance less active holds.
- Use SQLite `BEGIN IMMEDIATE` transactions for posting, reservation, release, and capture so competing local writers serialize their balance checks and mutations.
- Require idempotency keys for journal transactions and reservations; reject reuse with different financial details.
- Capture a reservation by atomically closing its hold and posting the corresponding balanced journal transaction.
- Keep the service internal until investor authentication and authorization exist.

## Consequences

- Ledger and reservation behavior is testable without exposing unauthenticated financial write endpoints.
- Concurrency tests exercise the database lock and prove the available balance cannot be reserved twice.
- SQLite serializes writers and is not selected as the production multi-node financial store. Moving to a server database requires equivalent locking/isolation tests and migration planning.
- These are simulated accounting primitives, not a regulated ledger or money movement system.