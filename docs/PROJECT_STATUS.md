# Project Status

Updated: 2026-12-06

## Delivered

- Created the standalone `pranavv1103/equitybridge` GitHub repository and connected this folder as its own Git repository.
- Verified the configured Git author as Pranav Tej Lalapeta (`pranavlalapeta@gmail.com`).
- Created the initial backlog: [#1 foundation](https://github.com/pranavv1103/equitybridge/issues/1), [#2 marketplace](https://github.com/pranavv1103/equitybridge/issues/2), [#3 investor access](https://github.com/pranavv1103/equitybridge/issues/3), [#4 ledger](https://github.com/pranavv1103/equitybridge/issues/4), [#5 order matching](https://github.com/pranavv1103/equitybridge/issues/5), [#6 settlement](https://github.com/pranavv1103/equitybridge/issues/6), [#7 quality and operations](https://github.com/pranavv1103/equitybridge/issues/7), and [#9 local CORS](https://github.com/pranavv1103/equitybridge/issues/9).
- Implemented the catalog API, synthetic seed data, responsive marketplace screen, and CI workflow.
- Implemented an internal double-entry ledger with idempotent journal posting, available balance calculation, transactional reservations, release, and capture.
- Implemented investor registration/login, PBKDF2 password storage, signed short-lived sessions, server-assigned admin roles, simulated verification submission/review, and audit records.

## Validation

- Runtime availability and Git identity verified locally.
- Backend tests: 24 passed, including concurrent reservation, held-fund protection, idempotency, capture retry, alternate-origin CORS, token tampering, role enforcement, and verification audit cases.
- Frontend ESLint and production build: passed with Next.js 16.5.0.
- `npm audit`: zero vulnerabilities after upgrading the Next.js line and removing unused CSS tooling.
- GitHub Actions: passed on the initial `main` baseline, ledger PR, and merged main commit. Investor-access branch CI is pending.
- The backend suite reports one upstream Starlette/httpx deprecation warning from its test client.
- No performance or application security benchmark has been run. Dependency audit is not a full security assessment.

## Decisions

- Keep the initial system as a small Python FastAPI service and Next.js frontend; defer Go until a measured concurrency or throughput need exists.
- Use SQLite for the first catalog slice to keep local setup self-contained. Do not use this as a shortcut for financial transaction safety.
- Store quoted prices as integer cents to avoid binary floating-point representation in the catalog API.
- Keep all initial listings synthetic and prominently disclose that displayed prices are indicative.
- Derive simulated balances from balanced journal entries and keep holds separate from posted entries; details are in ADR-002.
- Allow only the explicit local frontend origins on ports 3000 and 3001; the alternate-port regression is tracked in issue #9 and PR #8.

## Open work

- Authentication, investor roles, and simulated verification (#3).
- Deterministic order lifecycle and matching with concurrency protection (#5).
- Durable settlement, retries, and reconciliation (#6).
- Extend CI with security checks, operational telemetry, and measured performance checks (#7).
- Add company detail UI, database migrations, deployment artifacts, and end-to-end coverage.

## Next

1. Verify and merge PR #8, then close the resolved ledger and CORS issues.
2. Implement investor access and order matching without exposing unauthenticated financial writes.