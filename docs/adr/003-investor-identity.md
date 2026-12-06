# ADR-003: Investor Identity and Simulated Verification

- Status: Accepted for the simulated application
- Date: 2026-12-06

## Context

The marketplace needs account access and an operator-controlled verification workflow without collecting real identity documents or allowing users to assign themselves privileged roles.

## Decision

- Hash passwords with PBKDF2-HMAC-SHA256 and a unique random salt; never store the submitted password.
- Issue short-lived HMAC-SHA256 signed tokens. Require a 32-byte signing secret when explicitly configured; otherwise generate a process-local random key for local development.
- Return the token for API clients and set an HttpOnly, SameSite=Lax cookie for the browser. Enable credentialed CORS only for the explicit configured frontend origins.
- Assign admin role only when the normalized email appears in the server-side `ADMIN_EMAILS` allowlist. Registration ignores user-supplied role fields.
- Allow users to request simulated KYC and accreditation review without uploading documents. Only administrators can approve or reject submitted state.
- Record verification submissions and decisions in an append-only audit table with actor, target, previous state, and new state.

## Consequences

- Authentication and review flows are persistent and testable locally without external identity providers.
- Tokens are invalidated on process restart when no stable secret is configured; production deployment must provide a secret manager-backed value and HTTPS.
- The public registration endpoint has no rate limiter yet and is not suitable for public production exposure.
- This workflow records demo states only; it is not KYC, accreditation evidence, or regulatory approval.