# Project Status

Updated: 2026-12-06

## Delivered

- Created the standalone `pranavv1103/equitybridge` GitHub repository and connected this folder as its own Git repository.
- Verified the configured Git author as Pranav Tej Lalapeta (`pranavlalapeta@gmail.com`).
- Created the initial backlog: [#1 foundation](https://github.com/pranavv1103/equitybridge/issues/1), [#2 marketplace](https://github.com/pranavv1103/equitybridge/issues/2), [#3 investor access](https://github.com/pranavv1103/equitybridge/issues/3), [#4 ledger](https://github.com/pranavv1103/equitybridge/issues/4), [#5 order matching](https://github.com/pranavv1103/equitybridge/issues/5), [#6 settlement](https://github.com/pranavv1103/equitybridge/issues/6), [#7 quality and operations](https://github.com/pranavv1103/equitybridge/issues/7), and [#9 local CORS](https://github.com/pranavv1103/equitybridge/issues/9).
- Implemented the catalog API, synthetic seed data, responsive marketplace screen, and CI workflow.
- Implemented an internal double-entry ledger with idempotent journal posting, available balance calculation, transactional reservations, release, and capture.
- Implemented investor registration/login, PBKDF2 password storage, signed short-lived sessions, server-assigned admin roles, simulated verification submission/review, and audit records.
- Implemented simulated buy/sell limit orders, deterministic price-time matching, partial fills, cancellation, expiration, cash/share holds, and order/trade/portfolio APIs.
- Added a browser order ticket and portfolio view for balances, positions, order status, and cancellation.

## Validation

- Runtime availability and Git identity verified locally.
- Backend tests: 35 passed, including concurrent reservations and share orders, price-time matching, partial fills, cancellation, expiration, idempotency, held-fund protection, CORS preflight, token tampering, role enforcement, verification audit, and HTTP order-flow cases.
- Frontend ESLint and production build: passed with Next.js 16.5.0.
- `npm audit`: zero vulnerabilities after upgrading the Next.js line and removing unused CSS tooling.
- GitHub Actions: passed on the initial `main` baseline, ledger PR, and investor-access merge. Order-matching branch CI is pending.
- The backend suite reports one upstream Starlette/httpx deprecation warning from its test client.
- Production-browser checks completed synthetic admin funding, investor buy fill, sell-order reservation, portfolio balance/position updates, and valid order date rendering.
- No performance or application security benchmark has been run. Dependency audit is not a full security assessment.

## Decisions

- Keep the initial system as a small Python FastAPI service and Next.js frontend; defer Go until a measured concurrency or throughput need exists.
- Use SQLite for the first catalog slice to keep local setup self-contained. Do not use this as a shortcut for financial transaction safety.
- Store quoted prices as integer cents to avoid binary floating-point representation in the catalog API.
- Keep all initial listings synthetic and prominently disclose that displayed prices are indicative.
- Derive simulated balances from balanced journal entries and keep holds separate from posted entries; details are in ADR-002.
- Allow only the explicit local frontend origins on ports 3000 and 3001; the alternate-port regression is tracked in issue #9 and PR #8.
- Match by best price, then insertion sequence; execute at the resting order's limit price. A single SQLite write transaction covers fills, journal posting, position transfer, and remaining holds.

## Open work

- Durable settlement, retries, and reconciliation (#6).
- Extend CI with security checks, operational telemetry, and measured performance checks (#7).
- Add database migrations, deployable artifacts, stronger end-to-end coverage, and a stored recruiter-facing screenshot.

## Next

1. Push the order-matching branch, verify CI, and close issue #5 after merge.
2. Implement durable asynchronous settlement and reconciliation before presenting fills as operationally complete.