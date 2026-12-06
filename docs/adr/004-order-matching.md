# ADR-004: Deterministic Order Matching

- Status: Accepted for the simulated order workflow
- Date: 2026-12-06

## Context

Buy and sell limit orders need deterministic execution without double spending cash, overselling shares, duplicating fills, or allowing unverified investors to trade. The first matching implementation must remain runnable locally and use the ledger invariants already established.

## Decision

- Match a new order against eligible opposite-side open orders for the same company.
- Apply price-time priority: best resting price first, then ascending database insertion sequence.
- Execute at the resting order's limit price. Support partial fills by retaining remaining quantity and reducing the buyer's cash reservation to the remaining limit exposure.
- Require both simulated KYC and accreditation states to be approved for buyers and sellers.
- Reserve buying power and seller shares before matching. Serialize order placement, matching, cancellation, expiration, journal entries, and ownership transfers under one SQLite `BEGIN IMMEDIATE` transaction.
- Require a caller idempotency key and reject reuse with different order details.
- Permit admin-only synthetic funding and share allocation; do not connect payment providers or external securities data.

## Consequences

- A failed fill rolls back order changes, cash movements, holds, trades, and positions together.
- Tests cover price-time priority, partial fills, retries, expired orders, insufficient buying power, unverified investors, and concurrent inventory reservation.
- The synchronous local matcher provides no queue durability or cross-process scalability guarantee. Settlement retries and reconciliation remain a separate future workflow.
- SQLite writer serialization is suitable for the local demo, not a production multi-node trading system.