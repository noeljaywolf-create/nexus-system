# Nexus Staging / E2E Smoke Validation

Practical smoke checklist and executable smoke script for **Nexus only** (`nexus-system-push`). This is not an Altitude artifact, not a production deploy guide, and not a substitute for full integration/security/browser coverage.

## Scope

Covers the minimum high-risk flows before staging promotion:

- Auth/session/CSRF basics
- RBAC and tenant isolation boundaries
- Idempotent retries and payload-conflict behavior
- PO/invoice/payment race and duplicate-post protection
- Upload scanner configured/missing behavior
- Assistant mode selection: offline/local/external (stubs/mocks only; **no real model download**)

## Preconditions

- Use a **staging or isolated local** Nexus instance only. Never point smoke writes at production.
- Use disposable test credentials/workspace data. The smoke script creates records (projects, customers, suppliers, requisitions, invoices, docs/messages) when run.
- For staging, provide credentials via env vars/flags; do not hardcode secrets.
- SQLite local smoke is the default executable path. PostgreSQL staging should also be smoke-tested before promotion.
- For local isolated runs, Python 3.11+ is sufficient; SQLite mode uses stdlib.

## Automated smoke script

Script: `scripts/smoke_nexus.py`

### Run against isolated local instance (recommended for executable smoke)

Starts a temporary Nexus server with an isolated SQLite DB, local HTTP stub providers for assistant local/external mode selection, and a clean upload scanner command. Stops everything on exit.

```powershell
python scripts/smoke_nexus.py --start-local
```

Optional:

```powershell
python scripts/smoke_nexus.py --start-local --timeout 30
```

### Run against existing staging/local base URL

```powershell
$env:NEXUS_SMOKE_BASE_URL="https://staging.example.com"
$env:NEXUS_SMOKE_ADMIN_EMAIL="smoke-admin@example.com"
$env:NEXUS_SMOKE_ADMIN_PASSWORD="..."
# Optional: existing member credentials; otherwise script invites/joins a member when admin can create invitations
$env:NEXUS_SMOKE_MEMBER_EMAIL="smoke-member@example.com"
$env:NEXUS_SMOKE_MEMBER_PASSWORD="..."
python scripts/smoke_nexus.py
```

Or flags:

```powershell
python scripts/smoke_nexus.py --base-url https://staging.example.com --admin-email ... --admin-password ...
```

`--insecure` disables TLS verification; use only for controlled staging with private certs.

## Checklist

### 1) Auth / Session / CSRF

| Check | Expected | Automated | Staging/manual note |
|---|---|---:|---|
| `GET /api/health` | 200, `status=ok`, DB/schema info | Yes | Run first; confirms target is up. |
| Register workspace / login | 200 with session cookie + CSRF token | Yes | Script registers disposable workspace unless credentials provided. |
| Invite + join member | Admin can invite; invitee can join; member session established | Yes | Requires admin credentials with invitation permission. |
| Missing/empty CSRF on mutating request | 401/403 rejected | Yes | Script checks empty `X-CSRF-Token` on project create. |
| Logout/session expiry | Session invalidated after logout/expiry | Partial/manual | Add browser/manual check for cookie clearing and expired-session UX. |
| Origin/Sec-Fetch-Site enforcement | Cross-origin/cross-site mutating request denied | Manual/staging config | Verify with browser/devtools or controlled proxy; script does not spoof browser origin headers aggressively. |

### 2) RBAC / Tenant Isolation

| Check | Expected | Automated | Staging/manual note |
|---|---|---:|---|
| Member cannot access admin-only endpoint (`/api/audit`) | 401/403 | Yes | |
| Member cannot create invitations | 401/403 | Yes | |
| Cross-org resource access | 403/404, no data leak | Local only | Script creates a second local org in `--start-local` mode. On staging, use two real orgs and verify explicitly. |
| Role-specific finance/admin actions | Only allowed roles succeed | Partial | Existing integration tests cover deeply; staging smoke should include role matrix for target deployment roles. |
| Deactivated member access revoked | No access after deactivation | Manual | Covered by existing integration/security tests; validate on staging with disposable user. |

### 3) Idempotent Retries

| Check | Expected | Automated | Staging/manual note |
|---|---|---:|---|
| Same `Idempotency-Key`, same endpoint+payload | Same 200 response/body replayed; no duplicate record | Yes | Script replays customer create. |
| Same key, different payload | 409 conflict | Yes | |
| Reuse key after role revocation / authz change | Replay denied (403/409 as applicable) | Manual/staging | Covered in `tests/test_financial_idempotency.py`; staging validation needs controlled role change. |
| Crash/rollback before commit | No side effect, key released/retryable | Local test-only | Requires fault injection; not safe on staging. See existing tests. |
| Unsupported endpoints reject idempotency where unsafe | 400/409 as designed | Manual | Assistant/session-changing endpoints intentionally reject idempotency keys. |

### 4) PO / Invoice / Payment Races

| Check | Expected | Automated | Staging/manual note |
|---|---|---:|---|
| PO double issue for same approved requisition | Exactly one PO created; concurrent other gets conflict/validation failure | Yes | Script runs concurrent order attempts with different idempotency keys. |
| Invoice issue then concurrent payment with same idempotency key | Same paid response replayed; no duplicate payment side effects | Yes | |
| Invoice concurrent payment with distinct idempotency keys | One success, other conflict; single payment effect | Yes | |
| Requisition patch/submit race | No invalid state transition | Manual/local tests | Covered in `tests/test_financial_idempotency.py`; staging smoke can sample but avoid noisy contention. |
| Ledger/invoice invariants | Balanced ledger, immutable entries, no duplicate posting | Partial | Script observes API outcomes; DB invariant check requires DB access (`manage.py check`/SQL). |

### 5) Upload Scanner Configured / Missing

| Check | Expected | Automated | Staging/manual note |
|---|---|---:|---|
| Clean upload with scanner configured | Upload accepted (200) | Yes (local) | Local smoke starts with clean Python scanner command. |
| Scanner missing/unavailable and required | Upload rejected with 503; no storage | Manual/staging env | Set `NEXUS_UPLOAD_SCAN_REQUIRED=1` and missing/bad `NEXUS_UPLOAD_SCAN_ARGV` in controlled env. |
| Scanner rejects file | 400, generic client error; no storage | Manual/local tests | Covered by regression tests; staging can use approved EICAR-equivalent only in isolated approved scanner env. |
| Legacy `NEXUS_UPLOAD_SCAN_CMD` | Fail closed/rejected as designed | Manual/local tests | Do not configure legacy cmd on staging. |
| Large/invalid file format | 400/413/415 as appropriate | Partial | Existing tests cover; staging smoke should include one invalid-type upload. |

### 6) Assistant Offline / Local / External Mode Selection

| Check | Expected | Automated | Staging/manual note |
|---|---|---:|---|
| `GET /api/assistant/status` | Returns configured modes; default offline | Yes | |
| Offline summary/search/help | Works with no provider/network; deterministic/bounded response | Yes (summary) | Script seeds message if conversation empty. |
| Local mode selected but unconfigured | Rejected (400/503) without fallback | Yes on staging/unconfigured env; local smoke configures stub | |
| External mode selected but unconfigured | Rejected (400/503) without fallback | Yes | |
| Local mode configured (stub/mock) | Explicit local selection returns provider response | Yes in `--start-local` | Uses loopback HTTP stub; **no real model download**. |
| External mode configured (stub/mock) | Explicit external selection returns provider response | Yes in `--start-local` | Uses loopback HTTP stub allowed by gateway for smoke; real staging external provider should be separately validated. |
| Invalid provider config does not break offline | Offline remains available | Local tests/manual | Covered by `tests/test_scanner_assistant_security_regression.py`. |
| Provider errors/no fallback | No silent mode fallback; clear error | Manual/staging | Exercise by pointing configured mode at unreachable stub in controlled env. |

## Existing automated coverage to run before staging

SQLite:

```powershell
python -m unittest discover -s tests -v
```

SQLite + PostgreSQL (required matrix when Postgres available):

```powershell
python test_matrix.py --postgres-url "postgresql://user:pass@127.0.0.1:5432/postgres"
```

Focused regressions relevant to this smoke scope:

```powershell
python -m unittest tests.test_security_hardening tests.test_financial_idempotency tests.test_scanner_assistant_security_regression tests.test_local_agent -v
```

## Evidence to capture

- Smoke script output (PASS/FAIL/SKIP summary).
- Target URL/environment name (no secrets), commit/SHA, DB backend, schema version.
- For failures: request IDs, HTTP status/body (redacted), server logs, and DB integrity check output.
- For race/idempotency checks: record IDs and confirmation there is exactly one business side effect.
- For upload scanner: configured argv/required mode (redacted as needed), reject/accept outcome, and confirmation no file stored on reject.
- For assistant: selected mode, provider destination label from status/response, and confirmation no fallback occurred.

## Gaps / real staging or browser credentials required

- **Real staging credentials/RBAC matrix**: staging roles, invitations, deactivated users, and org memberships should be validated with real assigned accounts.
- **Two-org staging isolation**: script only proves cross-org locally; staging needs two real workspaces/orgs.
- **Browser/E2E UX**: CSRF/origin behavior in real browser, session cookie attributes over HTTPS, file upload UX, conflict banners, assistant UI mode selection/disclosure, and accessibility/visual checks require browser automation or manual QA.
- **Scanner deployment config**: real scanner binary/container, timeout, required-mode behavior, and fail-closed ops runbook must be validated in the staging runtime.
- **External provider policy**: real external model endpoint/key, data retention/DPA constraints, and network egress rules require staging environment configuration and security review; smoke script uses stubs only.
- **PostgreSQL concurrency**: run idempotency/race tests against staging-like Postgres; SQLite smoke is necessary but not sufficient.
- **Rate limiting / WAF / TLS / proxies**: staging ingress, secure cookies, `NEXUS_ALLOWED_HOSTS`, reverse proxy headers, and centralized rate limiting need environment validation.
- **Observability**: confirm request IDs, audit log entries, and log redaction in staging log aggregation.

## Safety notes

- No production deploy, no commits/pushes performed by this smoke flow.
- No real model download. Local/external assistant smoke uses local HTTP stubs.
- Do not put credentials in command history or files; prefer env vars/secret manager injection.
- Clean up disposable smoke data where your staging policy allows, or use a dedicated smoke workspace.