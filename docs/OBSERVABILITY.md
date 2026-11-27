# Nexus observability and operations readiness

Scope: Nexus at `C:\Users\hp\AppData\Local\Temp\opencode\nexus-system-push` (local-first Python stdlib server, SQLite default / optional PostgreSQL). This is an engineering readiness assessment, not production assurance.

## Current state (observed in code)

### Request correlation and logging

- **Request IDs**: `server.py` accepts `X-Request-ID` matching `^[A-Za-z0-9._:-]{8,128}$`, otherwise generates a 16-byte hex ID. It is returned on every response as `X-Request-ID` and included in JSON error bodies (`request_id`). Request IDs are also added to audit-log details (`Service.audit`).
- **Structured request logs (added)**: dispatch now emits one JSON line per request: `{"ts","event":"request.complete","request_id","method","path","status","duration_ms"}`. 500/unhandled DB operational errors also emit `request.error` with `error_type` before traceback. `log_message` was reduced to avoid duplicate unstructured access logs.
- **Sensitive-data caution**: current logs avoid request bodies, query strings, and credentials. Path-only logging is preserved. Do not add invitation tokens, passwords, message bodies, document contents, or AI prompts to logs.

### Health and deployment

- **Health endpoint**: `GET /api/health` returns `{"status":"ok","database":<backend>,"schema_version":6,"release":"2.1"}`. It is unauthenticated and is configured as Render health check (`render.yaml` `healthCheckPath: /api/health`).
- **Limitation**: health is a lightweight liveness signal; it does not verify DB connectivity/queryability, storage, worker state, or dependency readiness. A DB outage can still return 200 until a request hits the DB path.
- **Render adapter**: `render_start.py` validates `RENDER_EXTERNAL_HOSTNAME`, binds `0.0.0.0:$PORT`, sets secure-cookie/demo-disable defaults, and fails fast on invalid config.

### Error handling

- **Application errors**: `APIError(status,message)` returns JSON error with request ID. Common statuses include 400/401/403/404/409/413/415/429/503.
- **Conflict/integrity mapping**: SQLite/Postgres integrity errors are mapped to 409 with specific messages for PO duplicate, invoice number duplicate, ledger duplicate action, and approval conflicts; other integrity errors return generic conflict 409.
- **Operational DB errors**: SQLite/Postgres operational errors return 503 `Database is busy or unavailable. Please retry.`
- **Unhandled exceptions**: return 500 `Unexpected server error. The change was not saved.`; traceback is printed server-side. No request body/credentials are intentionally included.

### Security/rate-limit signals

- **Process-local API rate limit**: in-memory per-IP+method buckets (`NEXUS_RATE_GET` default 1200/min, `NEXUS_RATE_MUTATE` default 600/min). Returns 429. Not shared across instances/processes.
- **Auth throttling**: DB-backed `login_attempts` keyed by email+IP and IP; 429 after threshold windows. Login/join failures return 401 and increment attempt counters. Passwords/emails are not logged.
- **CSRF/origin/host checks**: mutating requests require CSRF and same-origin/Sec-Fetch-Site checks; host allowlist enforced.
- **Security headers**: CSP, nosniff, frame options, referrer, COOP/CORP, permissions policy, HSTS when secure cookie enabled.

### Domain integrity signals

- **Idempotency**: mutating endpoints support `Idempotency-Key` (except auth/session-changing and assistant generation). Keys are scoped by org+user+key, store method/path/fingerprint/status/body, replay only after authz gate, and conflict on mismatch/incomplete. TTL pruning via `NEXUS_IDEMPOTENCY_TTL_HOURS`.
- **Concurrency/conflicts**: CAS/rowcount guards and 409 responses for stale requisition/invoice transitions; Postgres uses `FOR UPDATE`/advisory xact lock patterns in selected flows. Integrity conflicts mapped to 409.
- **Audit log**: append-only audit table records business actions, actor, org, record, details, and request ID. Useful for forensics, not a metrics system.
- **Upload scanning**: optional `upload_scanner.py` hook. Default no malware scan; `NEXUS_UPLOAD_SCAN_REQUIRED=1` fails closed. Scanner misconfig/timeout/launch failure -> 503, positive detection/nonzero -> 400. Scans run synchronously inside request transaction by design.
- **Automation worker**: background thread runs `workflows.schedule_once` every 60s; exceptions are traceback-printed and loop continues. No liveness metric/alert.

### Existing ops tooling

- **`manage.py check`**: SQLite integrity/foreign-key/journal balance check; Postgres basic connectivity/schema/integrity checks. Backup command for SQLite only; Postgres backup delegated to `pg_dump`.
- **Tests**: security hardening covers request IDs, headers, 429 auth rate limit, authz boundaries, fuzz. Other tests cover idempotency, scanner regressions, render start, financial/idempotency races. No dedicated observability/metrics tests were present before this audit.

## Gaps against requested SLO/ops signals

| Signal | Current state | Gap | Risk |
|---|---|---|---|
| 4xx/5xx rate | Status returned to clients; structured request log now includes status; in-process counters now exposed via admin endpoint | No external metrics backend/alerting; counters reset on restart; no per-endpoint SLO dashboard | Incidents detected late; no burn-rate alerting |
| Latency | Request duration now logged as `duration_ms` and aggregated in-process (count/total/max/avg) | No histogram/percentiles, no per-route latency, no DB/external dependency timing | p95/p99 regressions invisible |
| Lock/conflict rates | 409s returned for CAS/integrity/idempotency conflicts; conflict counters now in-process | No distinction by conflict type beyond coarse counters; no DB lock wait/timeout metrics; no Postgres lock/statement timeout visibility | Concurrency regressions and contention hotspots hard to diagnose |
| Idempotency conflicts/replays | 409/ replay behavior exists; replay/conflict counters now in-process | No persistent metric, no alert on spike, no dashboard for replay ratio | Client retry bugs or key misuse may go unnoticed |
| Scan failures | Scanner returns 400/503; scan failure counter now in-process | No structured scan failure reason codes (safe), no scanner latency/timeout metrics, no alerting | Upload availability/security control degradation silent |
| Auth failures | DB login attempt counters exist; 401/429 returned; auth failure/rate-limit counters now in-process | No structured auth audit/event stream, no anomaly detection, no per-account/IP alerting integration | Credential stuffing or auth outage detection delayed |
| Health/readiness | `/api/health` liveness exists | No DB-readiness probe, no dependency checks, no worker heartbeat, no startup/readiness separation | Render/process may be "up" while unusable |
| Traces/log aggregation | Request IDs present | No OpenTelemetry traces/spans, no log shipping config, no correlation IDs in background worker errors | Cross-component diagnosis difficult |
| Runbooks/SLOs | Deployment docs exist | No SLO targets, alert thresholds, dashboards, or incident runbooks | Operators lack actionable response playbook |

## Recommended SLOs and alerts (initial)

These are starting targets for a small deployment; tune from observed traffic.

| SLI/SLO | Target | Alert suggestion |
|---|---:|---|
| Availability (liveness) | `/api/health` 99.5% monthly for single instance; higher only with HA architecture | Alert if health check fails 3 consecutive checks or >5 min |
| Request success | 99% of non-4xx-excepted API requests complete <500 over 5m windows | Alert on 5xx ratio >1% for 5m (page), >5% for 2m (urgent) |
| Latency | p95 < 500ms for read API, p95 < 1500ms for mutating API (excluding uploads/scans/AI) | Alert when p95 doubles baseline for 10m or exceeds threshold for 15m |
| Conflict rate | <1% mutating requests return 409, excluding expected validation conflicts | Alert on conflict ratio >2% for 10m or sudden spike vs baseline |
| Idempotency conflicts | Near-zero unexpected key-payload conflicts | Alert on any sustained increase; investigate client retry/key reuse |
| Scan failures | 503 scan-unavailable near zero when scanning required | Alert immediately if `scan_failures_total` increases while uploads expected |
| Auth failures | Baseline-dependent | Alert on auth 401/429 spike, especially from many IPs/accounts; protect with WAF/rate-limit at edge |
| DB operational errors | Zero 503 "DB busy/unavailable" | Alert on any occurrence in production; page if sustained |

## Minimal safe instrumentation added

Low-risk, additive changes in `server.py`:

1. **Structured request completion log**: `request.complete` JSON with request ID, method, path, status, duration_ms. `request.error` JSON for 500/DB operational failures. Removed duplicate unstructured `log_message` output.
2. **In-process metrics snapshot**: counters for requests, status classes/codes, duration count/total/max/avg, rate-limit rejections, auth failures/auth rate limits, idempotency conflicts/replays, scan failures, conflicts, server errors.
3. **Admin-only endpoint**: `GET /api/ops/metrics` (requires authenticated admin role) returns the in-process metrics snapshot. No secrets or request bodies exposed.

Caveats: in-process metrics reset on restart, are not shared across instances, have no histogram percentiles, and are not persisted. Use them for local diagnostics and as a bridge until external telemetry is added.

## Recommended next instrumentation (safe, incremental)

1. **Readiness endpoint**: add `GET /api/ready` (unauthenticated or internal-only) that performs `SELECT 1` and basic schema/version check with a short timeout; keep `/api/health` as liveness. Ensure Render/load balancer semantics are chosen deliberately.
2. **Metrics format/export**: add Prometheus text endpoint or OpenTelemetry SDK, protected by admin auth/network allowlist. Include histogram buckets for request latency and per-route/status labels with cardinality limits.
3. **Conflict taxonomy**: emit structured conflict reason codes (`idempotency_payload_mismatch`, `idempotency_incomplete`, `stale_transition`, `integrity_unique`, `scan_unavailable`, etc.) in logs/metrics.
4. **Auth/scan/audit events**: structured security events for login success/failure, rate-limit hits, scanner unavailable/detected, privilege-sensitive admin actions. Exclude PII/secrets.
5. **Background worker heartbeat**: record last successful `schedule_once` timestamp and consecutive failures; expose in readiness/metrics.
6. **DB telemetry**: record DB operation error classes, SQLite busy/locked counts, Postgres statement/lock timeout counters, and connection failures. Do not log SQL parameters.
7. **Log shipping**: send stdout JSON logs to centralized logging (ELK/Loki/CloudWatch/Stackdriver). Retain request IDs and timestamps; set retention and access controls.
8. **Alert routing/runbook ownership**: define on-call owner, severity levels, escalation, and dashboards for the SLOs above.

## Operator runbook (initial)

### Triage a 5xx spike

1. Check recent `request.error` / `request.complete` logs by `request_id`, `path`, `status`, `error_type`.
2. If 503 `Database is busy or unavailable`: check SQLite lock contention, disk, long-running transactions, Postgres lock/statement timeouts, pool exhaustion; inspect `manage.py check`.
3. If 500 unexpected: capture traceback, request ID, endpoint, deployment version; reproduce with same endpoint/payload shape in non-prod; do not log secrets.
4. Verify `/api/health` and, after adding it, `/api/ready`. Confirm Render instance restart/redeploy history.

### Triage conflict/idempotency spikes

1. Inspect 409 responses by path and message. Use `GET /api/ops/metrics` (admin) for `conflicts_total`, `idempotency_conflicts_total`, `idempotency_replays_total`.
2. For idempotency payload mismatch: confirm client is reusing key for different payload; keys must be stable per intent and unique per different mutation.
3. For stale transition conflicts: check concurrent users/retries; confirm UI refreshes record state after 409.
4. For integrity conflicts: check unique constraints (invoice number, PO requisition uniqueness, ledger idempotency) and data migration/import paths.

### Triage scan failures

1. Check 400 vs 503: 400 means scanner rejected file; 503 means scanner unavailable/misconfigured/timeout.
2. Validate `NEXUS_UPLOAD_SCAN_ARGV`, executable path, timeout (`NEXUS_UPLOAD_SCAN_TIMEOUT`), and `NEXUS_UPLOAD_SCAN_REQUIRED` policy.
3. Do not expose scanner stdout/stderr to clients. Review operator logs and scanner host health.

### Triage auth failure spikes

1. Check 401 vs 429 patterns. Use `auth_failures_total` and `auth_rate_limit_total`.
2. Confirm legitimate user lockouts vs credential stuffing. Review IP distribution at edge/proxy.
3. For distributed deployments, move rate limiting/auth attempt counters to shared store; process-local limits are insufficient.

### Health checks

- **Liveness**: `GET /api/health` returns 200 with JSON. Suitable for basic process check; not sufficient for readiness.
- **Ops diagnostics**: `GET /api/ops/metrics` as admin for quick signal snapshot.
- **DB integrity**: `python manage.py check` (SQLite or Postgres connectivity/integrity as supported).

## Files inspected

- `server.py`, `db.py`, `render_start.py`, `render.yaml`, `requirements.txt`
- `upload_scanner.py`, `ai_gateway.py`, `local_agent.py`, `manage.py`
- `docs/RENDER.md`, `docs/UPLOAD-SCANNER.md`, `docs/ASSISTANT.md`, `README.md`, `VERIFICATION.md`, `PRODUCTION-COMPARISON.md`
- Tests: `tests/test_security_hardening.py`, `tests/test_scanner_assistant_security_regression.py`, `tests/test_render_start.py`, `tests/test_financial_idempotency.py`, `tests/test_system.py` (targeted sections), `tests/test_local_agent.py`
