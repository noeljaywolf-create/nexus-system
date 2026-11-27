# Nexus

Nexus is a local-first business management system with a Python HTTP server, a SQLite database by default, and a browser-based workspace UI. It covers core business workflows (projects, tasks, procurement, finance, documents, people, meetings, audit) with tenant isolation, role-based access control, and append-only audit/ledger records.

> **Status:** working local application / engineering MVP. It is not a certified, hosted, or fully hardened enterprise SaaS. See [PRODUCTION-COMPARISON.md](PRODUCTION-COMPARISON.md) and [VERIFICATION.md](VERIFICATION.md).

## What Nexus Does

| Area | Capability |
|---|---|
| Identity & RBAC | Workspace registration, password hashing (PBKDF2-SHA256), expiring sessions, CSRF/origin checks, invitations, multi-workspace membership, per-org roles (`admin`, `manager`, `finance`, `member`, `viewer`) |
| Tenant isolation | Session-bound `org_id`; org-scoped queries; membership/role resolved per request; cross-org access denied |
| Projects & Tasks | Shared/private projects, membership, task assignment/status/priority/due dates, source-message traceability |
| Procurement | Draft → submit → independent review → purchase order; requester cannot self-approve; duplicate/order transitions guarded |
| Finance | Draft/issue/payment/void invoice lifecycle; balanced double-entry ledger; immutable ledger entries/lines; no duplicate posting |
| Documents | Upload, versioning, preview/download, metadata, linked records, archive/restore; optional upload scan hook (arg-array, fail-closed when required) |
| Connect | Channels, direct/project conversations, replies, reactions, pins, mentions, read receipts, edit/remove window, attachments |
| Audit & Integrity | Append-only audit log, immutable ledger/document/workflow history, request IDs in responses and audit details |
| Operations | Customers, suppliers, products, stock movements, assets, contracts, meetings, notifications |
| Assistant | Offline-first deterministic assistance by default (no LLM/network). Optional local Ollama-compatible and external provider modes are explicit opt-in, never fallback; no business-action execution |

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11+, standard library HTTP server (`ThreadingHTTPServer`, `BaseHTTPRequestHandler`) |
| Default DB | SQLite (WAL, foreign keys, busy timeout, `BEGIN IMMEDIATE` for writes) |
| RDBMS target | PostgreSQL 17+ via `db.py` abstraction; `schema.postgres.sql`; `psycopg`/`psycopg2` driver |
| Frontend | Vanilla HTML/CSS/JS (`web/`), accessibility-oriented UI, PDF.js vendor bundle for preview |
| Auth/Security | PBKDF2-SHA256 passwords, HttpOnly SameSite=Strict session cookie, CSRF token, origin/Sec-Fetch-Site checks, CSP/security headers, rate limiting, idempotency keys |
| Tests | `unittest` integration tests against real HTTP server + temp SQLite/Postgres DBs; security/fuzz/concurrency tests |

## Repository Layout

```text
.
├── .github/workflows/tests.yml      # CI matrix draft (SQLite + Postgres)
├── server.py                        # HTTP API, auth, dispatch, business endpoints
├── db.py                            # SQLite/Postgres abstraction, tx/placeholder compatibility
├── business.py                      # Shared business rules/helpers
├── workflows.py                     # Automation/workflow engine
├── document_store.py                # Document upload/versioning/authorization
├── upload_scanner.py                # Optional upload scanner hook (arg-array, no shell)
├── ai_gateway.py                    # Optional local/external AI provider adapter
├── local_agent.py                   # Offline deterministic assistant (no LLM)
├── demo_data.py / exports.py        # Demo seed and CSV exports
├── manage.py                        # check/backup utilities
├── migrate_sqlite_to_postgres.py    # SQLite -> Postgres migration + fidelity verification
├── schema.sql                       # SQLite schema (default)
├── schema.postgres.sql              # PostgreSQL schema (migration target)
├── test_matrix.py                   # Run test suite on SQLite and/or Postgres
├── scripts/smoke_nexus.py           # Staging/local smoke checks (safe, env-configured)
├── docs/                            # Operational and engineering documentation
├── tests/                           # Integration, security, concurrency, regression tests
├── web/                             # Browser UI (index, app, styles, vendor/pdfjs)
├── planning/                        # Product/spec planning docs
└── PRODUCTION-COMPARISON.md         # Known gaps vs production systems
```

## Quick Start (SQLite, default)

### Prerequisites
- Python 3.11+
- No Python package install required for SQLite mode

### Run

```powershell
python launcher.py
```

Or on Windows, double-click `Start Nexus.cmd`.

- Default URL: `http://127.0.0.1:4180`
- Default DB: `data/nexus.sqlite3` (override with `NEXUS_DB`)
- Create a workspace on first run. No default passwords.

### PostgreSQL mode

```powershell
pip install "psycopg[binary]"
$env:NEXUS_DATABASE_URL="postgresql://user:pass@localhost:5432/nexus"
python server.py --host 127.0.0.1 --port 4180
```

Postgres settings: `NEXUS_DATABASE_URL` / `NEXUS_DB_URL`, `NEXUS_PG_CONNECT_TIMEOUT`, `NEXUS_PG_STATEMENT_TIMEOUT_MS`, `NEXUS_PG_LOCK_TIMEOUT_MS`, `NEXUS_PG_IDLE_TX_TIMEOUT_MS`, `NEXUS_PG_APPNAME`.

## Engineering & Security Design

### Offline-first assistant

Nexus includes deterministic conversation digests, action candidates, draft reply
templates, recent-message search and workflow guidance with **no LLM required**.
Optional Ollama/local models and external providers are explicitly selected, never
automatic fallbacks. All modes retain company/conversation access checks and have
no business-action execution tools. See [Assistant setup and boundaries](docs/ASSISTANT.md).

## Documentation

| Document | Purpose |
|---|---|
| [docs/ASSISTANT.md](docs/ASSISTANT.md) | Offline-first assistant, optional local Ollama, optional external provider boundaries |
| [docs/UPLOAD-SCANNER.md](docs/UPLOAD-SCANNER.md) | Upload scan hook configuration, fail-closed behavior, security limits |
| [docs/RENDER.md](docs/RENDER.md) | Disposable Render free-plan test deployment (ephemeral SQLite) |
| [docs/DATABASE-MIGRATION.md](docs/DATABASE-MIGRATION.md) | SQLite → PostgreSQL migration preflight, verification, rollback behavior |
| [docs/PRODUCTION-POSTGRES.md](docs/PRODUCTION-POSTGRES.md) | Managed Postgres deployment, backup/PITR/restore drill, production checklist |
| [docs/STAGING-SMOKE.md](docs/STAGING-SMOKE.md) | Staging/local smoke checklist and automated smoke script usage |
| [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) | Request IDs, structured logs, metrics, SLO/alert/runbook guidance |
| [docs/SECURITY-READINESS.md](docs/SECURITY-READINESS.md) | Threat-model summary, security findings, and production hardening checklist |
| [PRODUCTION-COMPARISON.md](PRODUCTION-COMPARISON.md) | Known gaps vs production systems |
| [VERIFICATION.md](VERIFICATION.md) | Verification evidence and test scope |

### Tenant Isolation & RBAC
- Every authenticated request resolves identity from session + active membership in the same org.
- Service layer binds `org_id`, `user_id`, `role`; queries are org-scoped.
- Membership is composite `(org_id, user_id)` with per-org role and `active` flag.
- Workspace switch requires active membership and creates a new org-bound session.
- Deactivation revokes org sessions and blocks access immediately.

### Concurrency & Data Integrity
- **SQLite:** WAL, `busy_timeout`, `BEGIN IMMEDIATE` for writes, status guards, CAS-style `rowcount==1` checks, UNIQUE constraints, immutable triggers.
- **Postgres:** transaction wrapper + `SELECT ... FOR UPDATE` on contended invoice/requisition flows, UNIQUE constraints, trigger-based immutability.
- **Idempotency:** `Idempotency-Key` header supported for mutating requests; scoped by org+user+key; same endpoint+payload replays stored response; different endpoint/payload conflicts. UI sends stable per-action intent keys for key flows.
- **Ledger:** balanced double-entry lines; immutable entries/lines; invoice transitions guarded against duplicate posting.

### Security Controls
- CSRF token required for mutating requests + origin/Sec-Fetch-Site checks.
- Security headers: CSP, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control`, `Permissions-Policy`, COOP/CORP, HSTS when secure cookie enabled.
- Request ID (`X-Request-ID`) returned and included in audit details for correlation.
- Auth throttling and process-local API rate limits (`NEXUS_RATE_GET`, `NEXUS_RATE_MUTATE`).
- Optional upload scan hook: `NEXUS_UPLOAD_SCAN_ARGV` (JSON arg array, no shell) with `NEXUS_UPLOAD_SCAN_REQUIRED=1` for fail-closed enforcement. Legacy `NEXUS_UPLOAD_SCAN_CMD` is rejected.

## Testing

Run SQLite (default):

```powershell
python -m unittest discover -s tests -v
```

Run SQLite + Postgres matrix:

```powershell
python test_matrix.py --postgres-url "postgresql://postgres:postgres@127.0.0.1:5432/postgres"
```

CI draft: `.github/workflows/tests.yml` defines a SQLite + Postgres matrix. Validate in GitHub Actions before relying on it as required CI.

Smoke checks (local isolated or staging base URL):

```powershell
python scripts/smoke_nexus.py --start-local --timeout 20
```

Latest workspace verification (this branch): **128 tests OK, 15 skipped** on SQLite; PostgreSQL full suite passed with one transient `http.client.IncompleteRead` in `test_concurrent_last_admin_changes` that passed on isolated rerun. Suite coverage includes integration, RBAC/tenant isolation, concurrency races, idempotency atomicity/replay, security hardening/fuzz, upload scanner/assistant boundaries, migration fidelity, and workflow tests.

## Migration: SQLite -> PostgreSQL

```powershell
python migrate_sqlite_to_postgres.py --sqlite data/nexus.sqlite3 --postgres postgresql://user:pass@localhost:5432/nexus --report migration-report.json
```

The migration script imports in FK-safe order, preserves IDs/money cents/blob data, resets sequences, and verifies row/field/blob/hash fidelity and immutability spot checks.

## Challenges Faced & Solutions

| Challenge | What was happening | Solution implemented |
|---|---|---|
| **Concurrent same-action requests** (double approve/pay/issue) | Two users could race on the same record; stale UI could resubmit | Added DB write serialization/CAS guards, `SELECT ... FOR UPDATE` on Postgres critical paths, UNIQUE constraints, and UI in-flight + conflict refresh handling |
| **Duplicate request retries** | Network retries or double-clicks could create duplicate side effects | Added `Idempotency-Key` storage/replay with org+user+key scope, payload fingerprint conflict detection, and stable UI intent keys per action |
| **Tenant/RBAC data mixing risk** | Any missing org filter could leak data across workspaces | Enforced session-bound org identity, per-request membership/role resolution, org-scoped service queries, and adversarial cross-org tests |
| **Deactivated member still appeared active** | Membership patch didn’t fully revoke access semantics | Extended `PATCH /api/people/:id` to support `active`, revoke org sessions on deactivation, block inactive identity, and audit changes |
| **SQLite/Postgres parity** | SQLite-specific SQL/types/tx behavior blocked portability | Added `db.py` abstraction, placeholder/row normalization, Postgres schema, migration script, and dual-backend test harness |
| **Operational visibility** | Hard to correlate failing requests/audit events | Added `X-Request-ID` propagation and request ID in error/audit details |
| **Abuse & upload risk** | Basic auth throttling existed; uploads lacked scan hook | Added configurable rate limits, auth throttling improvements, and optional upload scan hook (`NEXUS_UPLOAD_SCAN_ARGV`, JSON arg-array, no shell, timeout/fail-closed options) |
| **Idempotency crash window / replay auth** | Same-key retries could race or replay stale authorization after commit/storage gaps | Added pending idempotency claim before mutation, same-tx response finalization, payload fingerprint conflicts, and replay reauthorization/fail-closed behavior |
| **Requisition edit/submit race** | Draft edit and submit could interleave on Postgres | Added lock + status CAS guard (`rowcount==1`) on requisition PATCH; regression tested |
| **Assistant scope creep** | “Local agent” request risked implicit external LLM calls or unsafe action execution | Implemented offline-first deterministic assistant; local/external model modes are explicit opt-in with no fallback and no business-action execution |
| **Production readiness evidence** | Security/ops claims needed repeatable artifacts | Added CI matrix draft, smoke script/checklist, observability/security/production-Postgres runbooks, and regression tests; managed-provider staging validation still required |

## Configuration Reference

| Variable | Purpose | Default |
|---|---|---|
| `NEXUS_DB` | SQLite DB path | `data/nexus.sqlite3` |
| `NEXUS_DATABASE_URL` / `NEXUS_DB_URL` | PostgreSQL connection URL | unset (SQLite) |
| `NEXUS_RATE_GET` / `NEXUS_RATE_MUTATE` | Per-IP API rate limits/min | `1200` / `600` |
| `NEXUS_IDEMPOTENCY_TTL_HOURS` | Prune old idempotency keys | `72` |
| `NEXUS_UPLOAD_SCAN_ARGV` | Optional upload scanner command as JSON arg array (`{file}` placeholder) | unset |
| `NEXUS_UPLOAD_SCAN_REQUIRED` | Fail closed when scanner is missing/misconfigured | `0` |
| `NEXUS_UPLOAD_SCAN_TIMEOUT` | Upload scan timeout seconds | `20` |
| `NEXUS_SECURE_COOKIE` | Set `Secure` cookie + HSTS | unset |
| `NEXUS_ALLOWED_HOSTS` | Allowed hostnames for deployment | localhost only |
| `NEXUS_DISABLE_DEMO` | Disable demo workspace creation | unset |
| `NEXUS_LOCAL_AI_ENDPOINT` / `NEXUS_LOCAL_AI_MODEL` / `NEXUS_LOCAL_AI_API_KEY` | Optional local loopback model (e.g. Ollama) | unset |
| `NEXUS_AI_ENDPOINT` / `NEXUS_AI_MODEL` / `NEXUS_AI_API_KEY` | Optional external AI provider (explicit opt-in) | unset |

## Known Boundaries / Next Hardening

- No MFA/SSO/password reset/email verification.
- Process-local rate limiting and in-process metrics; multi-instance deployments need shared enforcement/telemetry.
- Upload scanning is hook-based (arg-array, no shell); no built-in malware scanner. Use `NEXUS_UPLOAD_SCAN_REQUIRED=1` in production.
- Vendored `pdfjs-dist` should be reviewed/updated on a CVE cadence.
- CSP is strict but not nonce-based; external pentest/browser XSS audit still recommended before production exposure.
- SQLite is suitable for local/single-node use; managed PostgreSQL is required for durable multi-node production. Managed-provider PITR/TLS/pooler/failover and full staging HTTP/browser smoke still need real-environment validation.
- CI workflow is drafted but should be validated in GitHub Actions; investigate/confirm the transient PG `IncompleteRead` harness flake remains resolved.

## License / Notices

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for bundled third-party notices (including PDF.js). Add a project license file if/when you are ready to publish under a specific license.
