# Adversarial Test Report — Nexus System (2026-12-17)

## Environment
- Repo: `C:\Users\hp\AppData\Local\Temp\opencode\nexus-system-push`, commit `c31efb9`.
- Isolated temporary SQLite DBs created per test harness run (not production data).
- No deployed URL, managed Postgres, or real credentials available.

## Commands executed
- `python -m compileall -q .`
- `python manage.py check` (SQLite) and with `NEXUS_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/nexus_local` (Postgres)
- `python -m unittest discover -s tests -p "test_*.py"`
- `node --check web/app.js`
- `node --test tests/ui-interaction-fa527e5-regression.test.cjs`
- `python scripts/smoke_nexus.py --start-local --timeout 20`
- Custom in-process adversarial API harness (temporary SQLite server) performing the hostile checks below.

## Test results (summary)
| Suite | Result | Counts |
|---|---|---|
| Python full suite (clean rerun) | PASS | 128 tests, 0 failures, 15 skipped |
| Python full suite (first attempt this date) | transient error | 1 JSONDecodeError during run; clean rerun passed — monitor for flake |
| Node UI regression | PASS | 10/10 |
| Local smoke | PASS | PASS=19 FAIL=0 SKIP=1 |
| DB integrity | PASS | SQLite OK; Postgres schema v6 OK |
| CI (GitHub Actions) | PASS | Latest two runs success (`e269da5`, `c31efb9`) |

## Adversarial API checks (executed)
All below were executed against a temporary server with two organizations and separate users.

| Check | Request / payload | Result | Evidence |
|---|---|---|---|
| Cross-tenant project read (IDOR/BOLA) | OrgB GET OrgA project id | PASS (blocked) | HTTP 404 |
| Missing CSRF | POST `/api/projects` without `X-CSRF-Token` | PASS (blocked) | HTTP 403 |
| Forged cross-origin | POST `/api/projects` with `Origin: https://evil.example` | PASS (blocked) | HTTP 403 |
| Forged Host header | GET `/api/me` with `Host: evil.example` | PASS (blocked) | HTTP 403 |
| SQLi-like search | GET `/api/projects?search=' OR 1=1 --` | PASS (no injection/errors) | HTTP 200, no data leak |
| Oversized JSON body | 5MB `name` field | PASS (rejected) | HTTP 400 |
| Malformed JSON | `{bad` with `application/json` | PASS (rejected) | HTTP 400 |
| Wrong content type | form body to JSON endpoint | PASS (rejected) | HTTP 415 |
| Static path traversal | GET `/../../../../Windows/System32/drivers/etc/hosts` | PASS (blocked) | HTTP 404 |
| Demo endpoint with `NEXUS_DISABLE_DEMO=1` | POST `/api/auth/demo` | PASS (blocked) | HTTP 403 |
| Unauthenticated `/api/me` | GET with no cookie | PASS (blocked) | HTTP 401 |
| Idempotency on auth endpoint | POST `/api/auth/login` with `Idempotency-Key` | PASS (rejected) | HTTP 400 |
| Assistant mode validation | POST `/api/assistant` with missing `conversation_id` | PASS (validated) | HTTP 400, no provider call |
| Assistant offline status | GET `/api/assistant/status` | PASS | HTTP 200, `default_mode=offline` |
| Admin metrics | GET `/api/ops/metrics` as admin | PASS | HTTP 200 |
| Cross-origin project creation | POST with `Origin: https://evil.com` | PASS (blocked) | HTTP 403 |
| Ops metrics as non-admin | Not executed in this harness | NOT TESTED | Existing suite covers viewer RBAC |
| Webhook signature/replay | No webhook endpoint exists in codebase | BLOCKED / N/A | — |
| JWT/refresh-token lifecycle | No JWT/refresh tokens in codebase | BLOCKED / N/A | — |
| Password reset reuse/expiry | No password-reset flow in codebase | BLOCKED / N/A | — |
| Rate-limit exhaustion/bypass | Only middleware existence observed; not exhausted | NOT TESTED | Defaults: GET 1200/min, mutate 600/min |

## Reliability checks (executed locally)
- Idempotency replay/mismatch + PO/invoice races (full suite + smoke): PASS.
- Migration drill: current-schema SQLite -> Postgres `--truncate`, `--verify-only`, `manage.py check`: PASS.
- Backup/restore drill: `pg_dump` -> `pg_restore` into isolated DB, `manage.py check`: PASS.
- Partial-failure injection in idempotency tests (`RuntimeError: injected failure before commit`) executed as expected; transaction rollback covered by tests.

## Findings requiring action
1. **Medium** — first Python full-suite run on 2026-12-17 produced one transient `JSONDecodeError`; clean rerun passed. Root cause not yet fully isolated. Action: rerun full suite in CI again and capture failing test name if reproducible; add harness stability fix if needed.
2. **Informational** — no PostgreSQL RLS. Tenant isolation is application-enforced and verified locally; managed-DB validation remains BLOCKED.
3. **Informational** — no webhooks/JWT/password reset in this product; corresponding adversarial categories are N/A, not PASS.

## Acceptance gate
Local adversarial security checks PASS for implemented features. Deployment-dependent checks remain BLOCKED. Do not mark the system production-ready until the blocked checks are executed in a real staging environment.
