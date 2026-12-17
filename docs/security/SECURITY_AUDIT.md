# Security Audit — Nexus System (2026-12-17)

## Scope and method
This report covers the local/in-repository security posture of `nexus-system` at commit `c31efb9` (clean tree, pushed, GitHub Actions green).

Verification performed:
- Static review of `server.py`, `db.py`, `document_store.py`, `upload_scanner.py`, `ai_gateway.py`, `local_agent.py`, `render.yaml`, `.env.example`, CI workflow, migration tooling.
- Adversarial API execution against temporary SQLite instances (separate orgs/users) using hostile inputs.
- Existing regression suites: full Python tests, UI Node tests, local smoke.

No production infrastructure, managed Postgres instance, deployed URL, or real credentials were available; items depending on those are `BLOCKED`.

## Classification legend
- **PASS** — executed locally with evidence.
- **FAIL** — executed and failed (none confirmed in this pass).
- **BLOCKED** — requires external infrastructure or credentials.
- **NOT TESTED** — not executed.

## Findings

| Area | Status | Evidence | Remaining risk |
|---|---|---|---|
| Authentication ( sessions ) | PASS | Cookie session `HttpOnly`, `SameSite=Strict`, optional `Secure`, server-side hashed token, expiry enforced in `Handler.identity` (`sessions.expires_at > now`); unauth `/api/me` returned 401. | Token refresh/rotation (JWT-style) not applicable: no JWT/access-refresh design exists. Session fixation not separately tested. |
| Authentication ( login abuse ) | PASS | Per-email/IP `login_attempts` windows (10/15m email, 40/15m IP), constant dummy hash for unknown users; demo endpoint disabled (`403 Demo workspaces are disabled`) when `NEXUS_DISABLE_DEMO=1`. | Password reset/passwordless flows do not exist (NOT TESTED/N/A). Credential stuffing at scale requires real WAF/proxy controls (BLOCKED). |
| CSRF / origin / host | PASS | Non-GET requires CSRF header (`X-CSRF-Token`) bound to session; missing CSRF returned 403; `Origin` mismatch returned 403; forged `Host` returned 403; `Sec-Fetch-Site: cross-site` rejected. | Trust of `NEXUS_TRUST_PROXY_HEADERS` must be validated on real proxy (BLOCKED). |
| Authorization / RBAC | PASS | Role checks present across service actions; `/api/ops/metrics` admin-only; viewer write blocked by existing test suite; membership deactivation enforced in session lookup. | Full endpoint matrix for every role/action not exhaustively generated (NOT TESTED). |
| Multi-tenancy / IDOR / BOLA | PASS (local) | Cross-org project read returned 404 (`OrgB` could not read `OrgA` project ID); all reads/writes routed through org-scoped `Service` queries. Forged `X-Org-Id` header is not used for tenancy (session-derived org). | RLS is not implemented at DB layer; relies on application/DAL isolation. Real Postgres cross-tenant pooling/transaction tests on managed DB are BLOCKED. |
| SQL injection / input validation | PASS | Parameterized SQL throughout tested paths; SQLi-like search input `' OR 1=1 --` returned 200 with no error/leak; typed validators (`text`, `integer`, `money`, `enum`) reject malformed fields in suite. | No automated SQLi fuzzer run; fuzzing remains NOT TESTED. |
| XSS / content handling | PASS | `CSP default-src 'self'; script-src 'self'`, no inline scripts; output escaped in UI code (`escape()`); tests cover audit details rendering. | No browser-based stored-XSS payload execution test (NOT TESTED). |
| SSRF | PASS (architecture) | Only outbound HTTP is optional LLM mode in `ai_gateway.py` with explicit opt-in/local/external modes; no generic URL-fetch API exists in server. Assistant does not perform business actions. | External provider URL config is trusted operator input; validate in real deployment (BLOCKED). |
| API abuse / malformed bodies | PASS | Malformed JSON => 400; wrong content type => 415; oversized body => 400; path traversal on static file => 404; idempotency keys rejected on auth/assistant endpoints; rate limit middleware present (GET 1200/min, mutate 600/min defaults). | Rate-limit bypass behind real proxy (X-Forwarded-For trust) not validated (BLOCKED). |
| Upload/download security | PASS | `document_store.parse_file` rejects path separators/control chars and restricted extensions; `upload_scanner.py` uses arg-array config, no shell, bounded timeout; scan/auth ordering fixed; downloads go through org-authorized service. | Real antivirus scanner policy not configured/validated (BLOCKED). |
| Idempotency/replay | PASS | Full idempotency suite + local smoke (`idempotency.replay_same_key`, `mismatch_conflict`, PO/invoice races); token claim-before-mutation and replay authorization implemented. | See reliability report for transient local flake observation. |
| Webhook authentication/replay | BLOCKED | No webhook endpoints exist in this codebase. Messaging/whatsapp provider integration is not part of `nexus-system`. | N/A for this repository; do not claim WhatsApp tests. |
| Background job authorization | PARTIAL | Workflow scheduler exists and is covered by role/tenant/revoked-owner tests; no external worker service exists. | Dedicated worker crash/queue-depth tests remain NOT TESTED. |
| Secrets/log redaction | PASS (local) | No tracked `.env`, key, or secret files; `.env.example` contains placeholders only; errors include request IDs, not secrets. | Verify Render secret store/log redaction on real deployed environment (BLOCKED). |

## Confirmed working functionality
- Session auth, login throttling, CSRF/origin/host checks.
- Role-based authorization and session-derived tenancy.
- Idempotency (atomic claim/finalize/replay checks), CAS/race guards.
- Optional offline-first assistant; external/local LLM modes explicit opt-in.
- Safe upload parsing + optional scanner hook.
- Postgres abstraction and migration/verify tooling.

## Existing vulnerabilities
No confirmed critical/high vulnerability from executed local adversarial tests. The principal residual risk is architectural: tenant isolation is application-enforced (no PostgreSQL RLS), and deployment/proxy/secret validation is not yet independently verifiable locally.

## Test coverage gaps / not tested
- Refresh-token rotation/JWT algorithm validation — not applicable (no JWT/refresh tokens).
- Password reset lifecycle — feature absent.
- Webhook signature/replay — feature absent.
- Full stored-XSS browser execution — not tested.
- Managed Postgres RLS/pooling, real WAF/proxy, deployed HTTPS, real-device/browser E2E — BLOCKED.

## Go/no-go contribution
Security posture supports **conditional go** for a staging deployment once managed Postgres + HTTPS/proxy + scanner policy are configured and deployed smoke passes. **No-go for production sign-off** until deployed-environment evidence is produced (see `docs/operations/PRODUCTION_READINESS.md`).
