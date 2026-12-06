# ADR-005: Durable Simulated Settlement Outbox

- Status: Accepted for the local simulation
- Date: 2026-12-06

## Context

Matching must not lose a fill when downstream settlement fails or a worker restarts. Re-delivery must not duplicate seller cash or share ownership, and operations staff need visibility into retries and discrepancies.

## Decision

- Insert a settlement job in the same SQLite transaction as each trade and the buyer-to-clearing journal entry.
- Keep seller proceeds in the clearing account and seller shares reserved until settlement completes.
- Process jobs through a separate one-shot worker service that can be run repeatedly or scheduled externally.
- Make settlement idempotent by trade ID and an underlying journal idempotency key; perform clearing transfer, ownership transfer, and state updates atomically.
- Retry failures with bounded exponential delay, then mark the job dead-letter after a configurable attempt limit. Allow administrators to inspect and manually requeue dead letters.
- Reconcile pending settlement cash against clearing balance and pending share transfers against reserved positions.

## Consequences

- A worker crash before commit leaves the job retryable without partial cash or position movement; replay after commit returns the settled state without duplicate effects.
- A persistent local outbox makes the demo reproducible and failure-testable without cloud credentials.
- This implementation does not provision or connect to SQS, a production database, monitoring alerts, or an automated scheduler. A cloud adapter and multi-node locking design remain follow-up work.
- This is simulated settlement only, not a payment, custody, or securities-settlement service.