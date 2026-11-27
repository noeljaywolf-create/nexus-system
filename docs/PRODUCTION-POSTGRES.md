# Nexus production PostgreSQL runbook

This runbook covers **Nexus** (`nexus-system-push`) deployment on a managed PostgreSQL service. It is operational guidance, not a security or compliance approval. Nexus remains a Python stdlib `ThreadingHTTPServer` application; review [PRODUCTION-COMPARISON.md](../PRODUCTION-COMPARISON.md) before exposing it beyond controlled testing.

## Scope and current behavior

- **DB selection**: `NEXUS_DATABASE_URL` or `NEXUS_DB_URL` with a `postgres://` / `postgresql://` URL enables PostgreSQL. Otherwise Nexus uses SQLite at `NEXUS_DB` (default `data/nexus.sqlite3`). See `db.py`.
- **Schema/init**: `server.initialize()` calls `db.initialize()`. For Postgres it applies `schema.postgres.sql` and ensures `idempotency_keys.fingerprint` exists. For SQLite it applies `schema.sql`.
- **Migrations**: `migrate_sqlite_to_postgres.py` performs strict preflight, atomic import, full-row fidelity verification, FK/CHECK integrity scan, immutability probes, and audit sequence restart. It refuses unsupported source/target drift.
- **Backup/check**: `manage.py check` runs Postgres connectivity, schema version, and `target_integrity`. `manage.py backup` refuses Postgres and directs operators to `pg_dump`.
- **Runtime**: HTTP requests open DB connections through `db.connect_postgres()`/`connect_db()`; there is no built-in application connection pool. Postgres session timeouts are set per connection.

## Environment variables

Set secrets in the deployment platform's secret store. Do not commit `.env`, database URLs, passwords, dumps, or SQLite files.

| Variable | Required | Purpose | Notes |
|---|---:|---|---|
| `NEXUS_DATABASE_URL` or `NEXUS_DB_URL` | Yes (PG) | PostgreSQL connection URL | Prefer `NEXUS_DATABASE_URL`. Use TLS/SSL required by provider (`sslmode=require` or provider parameter). Keep credentials private. |
| `NEXUS_PG_CONNECT_TIMEOUT` | No | Connect timeout seconds | Default `10`. |
| `NEXUS_PG_STATEMENT_TIMEOUT_MS` | No | Per-statement timeout | Default `15000`. Tune carefully for migrations/maintenance; avoid disabling in production. |
| `NEXUS_PG_LOCK_TIMEOUT_MS` | No | Lock wait timeout | Default `5000`. |
| `NEXUS_PG_IDLE_TX_TIMEOUT_MS` | No | Idle-in-transaction timeout | Default `30000`. Protects against leaked transactions. |
| `NEXUS_PG_APPNAME` | No | `application_name` | Default `nexus`. Useful for DB observability. |
| `NEXUS_ALLOWED_HOSTS` | Yes (hosted) | Comma-separated allowed Host headers | Include public app hostname(s). `render_start.py` appends `RENDER_EXTERNAL_HOSTNAME`. |
| `NEXUS_SECURE_COOKIE` | Yes (HTTPS) | Secure cookie + HSTS | Set `1` behind HTTPS. `render_start.py` defaults to `1`. |
| `NEXUS_DISABLE_DEMO` | Recommended | Disable demo workspace endpoints | Set `1` for hosted/production-like environments. |
| `NEXUS_RATE_GET` / `NEXUS_RATE_MUTATE` | No | Process-local per-IP limits/min | Defaults `1200`/`600`. Not shared across instances. |
| `NEXUS_IDEMPOTENCY_TTL_HOURS` | No | Idempotency key retention | Default `72`. |
| `NEXUS_UPLOAD_SCAN_ARGV` | Optional | Upload scanner argv JSON | Must be a JSON array; `{file}` placeholder required. Legacy `NEXUS_UPLOAD_SCAN_CMD` is rejected by `upload_scanner.py`. |
| `NEXUS_UPLOAD_SCAN_REQUIRED` | Optional | Fail closed when scanner not configured | `1` requires scanner configuration. |
| `NEXUS_UPLOAD_SCAN_TIMEOUT` | Optional | Scanner timeout seconds | Default/max governed by `upload_scanner.py` (`MAX_TIMEOUT=20`). |
| `NEXUS_AI_*` / `NEXUS_LOCAL_AI_*` | Optional | AI provider config | Keep disabled unless reviewed; assistant/provider calls have separate security boundaries. |

## Managed PostgreSQL setup

1. **Provision a dedicated database** for Nexus. Do not share with unrelated schemas/data; migration preflight rejects unsupported populated target tables and schema drift.
2. **Require TLS** from the app to the database. Configure provider CA/cert settings as required; include `sslmode=require` (or provider-recommended mode) in `NEXUS_DATABASE_URL`.
3. **Create least-privilege role** for the app. It needs rights to create/alter objects used by Nexus schema bootstrap and normal CRUD. For strict migration/import operations, use a role with permission to create schema objects in the target database; routine runtime may be narrower after schema is established, but verify before reducing.
4. **Set connection limits consciously**. Nexus uses one DB connection per request context and no internal pool. Managed Postgres instances often have low connection caps. Calculate: `max app instances * peak concurrent request threads/connections + admin/headroom < provider max connections`.
5. **Prefer a pooler for multi-instance or bursty traffic**. Use the provider's managed pooler or PgBouncer. For transaction pooling, validate compatibility with session settings/timeouts and any session-level behavior. Nexus sets session timeouts on connect; confirm pooler mode preserves expected behavior.
6. **Configure backups/PITR** in the managed provider before cutover. Verify retention, PITR window, restore target options (new DB/point-in-time), and encryption.
7. **Network access**. Restrict DB ingress to app egress IPs/private network. Do not expose DB publicly.
8. **Time/locale**. Nexus stores timestamps as UTC/ISO semantics; Postgres schema uses `TIMESTAMPTZ` where applicable. Keep DB timezone/defaults compatible.

## Deployment checklist

1. Build/install deps: `pip install -r requirements.txt "psycopg[binary]"`.
2. Set env vars: `NEXUS_DATABASE_URL`, `NEXUS_ALLOWED_HOSTS`, `NEXUS_SECURE_COOKIE=1`, `NEXUS_DISABLE_DEMO=1`, and PG timeout/appname values as needed.
3. Start command: `python server.py --host 0.0.0.0 --port $PORT` (or platform equivalent). On Render, use `python -u render_start.py`.
4. Confirm health: `GET /api/health` returns `{"status":"ok","database":"postgres","schema_version":6,...}`.
5. Run smoke checks (below) before directing users.

## SQLite to managed Postgres migration procedure

Use a staging/empty dedicated target DB first. Never point migration at an unknown populated DB without review.

### Pre-migration

1. **Freeze writes** on the source Nexus SQLite deployment (maintenance window). The migration script takes a consistent SQLite snapshot, but you need application-level write freeze for cutover correctness.
2. **Back up SQLite**: `python manage.py backup --output backups/nexus-pre-migration.sqlite3` (SQLite mode). Keep the backup immutable.
3. **Check SQLite integrity** before migration:
   ```powershell
   $env:NEXUS_DB="data\nexus.sqlite3"
   python manage.py check
   ```
4. **Provision target Postgres** and set `NEXUS_DATABASE_URL` only in a controlled shell/session.
5. **Confirm driver**: `pip install "psycopg[binary]"`.

### Dry validation / preflight

Run verify-only against an initialized target is not enough before first import; instead run migration into a disposable staging DB first. For an existing target, use `--verify-only`:

```powershell
python migrate_sqlite_to_postgres.py --sqlite data\nexus.sqlite3 --postgres "$env:NEXUS_DATABASE_URL" --verify-only
```

`--verify-only` rolls back probe work and never applies schema. It requires supported source/target schemas.

### Migration

For a fresh dedicated target:

```powershell
python migrate_sqlite_to_postgres.py --sqlite data\nexus.sqlite3 --postgres "$env:NEXUS_DATABASE_URL" --report migration-report.json
```

For an explicit full replacement of supported Nexus tables in a dedicated target (destructive to Nexus tables in that target DB):

```powershell
python migrate_sqlite_to_postgres.py --sqlite data\nexus.sqlite3 --postgres "$env:NEXUS_DATABASE_URL" --truncate --report migration-report.json
```

Notes from `migrate_sqlite_to_postgres.py`:
- Rejects missing required tables/columns, unmapped source columns, unknown populated source tables, SQLite integrity/FK failures.
- Rejects unknown populated target tables, disabled FK triggers, non-origin replication role, target schema drift/missing FK definitions.
- `--truncate` uses transactional `TRUNCATE ... RESTART IDENTITY` with no `CASCADE` and holds locks until commit; failures roll back.
- Message parent FKs are satisfied by topological insert; cyclic parents are rejected.
- Report includes per-table row counts/fidelity, constraint/immutability checks, and issues.

### Post-migration validation

1. Inspect `migration-report.json`; require `"ok": true` and no issues.
2. Run verify-only again:
   ```powershell
   python migrate_sqlite_to_postgres.py --sqlite data\nexus.sqlite3 --postgres "$env:NEXUS_DATABASE_URL" --verify-only
   ```
3. Run Nexus check:
   ```powershell
   $env:NEXUS_DATABASE_URL="postgresql://..."
   python manage.py check
   ```
4. Start Nexus against Postgres and run smoke checks.
5. Keep SQLite backup read-only until Postgres cutover is accepted.

## Backup, PITR, and restore drill

### Backup

Use managed-provider PITR as the primary production backup mechanism. Also take logical backups for portability and controlled restore drills.

Logical backup:

```powershell
pg_dump --format=custom --file=nexus-$(Get-Date -Format yyyyMMdd-HHmmss).dump "$env:NEXUS_DATABASE_URL"
```

Recommendations:
- Store dumps encrypted, access-controlled, and off-host.
- Include backup timestamp, app/schema version, migration report, and git commit in backup metadata.
- Test restore regularly; an untested backup is not a recovery plan.

### PITR

- Enable PITR/WAL archiving in the managed provider.
- Record RPO/RTO targets and provider restore procedure.
- Know whether restore creates a new endpoint/DB and how to repoint `NEXUS_DATABASE_URL`.
- Practice point-in-time restore into an isolated staging DB, not over production.

### Restore drill (isolated)

Run restores into a fresh disposable DB. Do not restore over an existing production DB unless it is the approved recovery procedure.

```powershell
# Example: create empty target DB in an isolated environment, then restore
pg_restore --dbname "$env:NEXUS_RESTORE_DATABASE_URL" --clean --if-exists --no-owner --no-privileges nexus.dump
```

After restore:
1. `python manage.py check` against restored DB.
2. `python migrate_sqlite_to_postgres.py --sqlite <source.sqlite3> --postgres "$env:NEXUS_RESTORE_DATABASE_URL" --verify-only` when you have the corresponding source snapshot.
3. Start app against restored DB and run smoke checks.
4. Drop disposable restore DB after evidence is captured.

## Rollback

Rollback depends on cutover phase:

- **Before cutover**: discard staging Postgres DB; keep SQLite primary.
- **After cutover, no destructive SQLite changes**: point `NEXUS_DATABASE_URL` back to prior known-good DB (or unset for SQLite only if SQLite remained authoritative and writable). Restart app. Verify sessions/users may need to re-authenticate.
- **After Postgres writes**: do not blindly switch back to stale SQLite. Either restore a Postgres PITR/logical backup to a new DB and cut over, or perform a deliberate data reconciliation/export. Nexus has no built-in bidirectional Postgres->SQLite sync.
- **Bad migration into fresh target**: migration is atomic; on failure it rolls back. With `--truncate`, supported table replacement is rolled back on failure.
- Always keep pre-cutover SQLite backup and migration report.

## Connection limits and pooling

- Nexus has **no built-in Postgres pool**. `db.connect_postgres()` creates connections; request handlers use DB connections in request scope.
- Server is `ThreadingHTTPServer` with thread-per-request style handling; concurrent requests can create concurrent DB connections.
- Postgres per-connection session settings from `db.py`: `statement_timeout` default 15000ms, `lock_timeout` 5000ms, `idle_in_transaction_session_timeout` 30000ms, `application_name` default `nexus`, connect timeout default 10s.
- For managed Postgres:
  - Size provider `max_connections` for expected concurrency plus maintenance/admin.
  - Use managed pooler/PgBouncer when connection caps are tight.
  - Monitor active/idle/idle-in-transaction connections and lock waits.
  - Keep transactions short; Nexus already uses `BEGIN IMMEDIATE`/row locks in critical paths.
  - If using transaction pooling, validate session-setting assumptions and avoid features requiring persistent session state.

## Secure cookie and demo-disabled settings

For internet-facing HTTPS deployments:

- `NEXUS_SECURE_COOKIE=1` - adds `Secure` to session cookie and sends HSTS. Also affects origin scheme check in `server.py`.
- `NEXUS_DISABLE_DEMO=1` - disables demo workspace creation/seed endpoints.
- `NEXUS_ALLOWED_HOSTS=app.example.com` - required; unknown hosts are rejected with 403.
- Run behind TLS termination that preserves `Host` correctly and forwards HTTPS traffic only.
- Do not set `NEXUS_SECURE_COOKIE=1` on plain HTTP local testing unless using HTTPS; cookies may not be sent as expected.

`render_start.py` sets `NEXUS_SECURE_COOKIE=1`, `NEXUS_DISABLE_DEMO=1`, binds `0.0.0.0:$PORT`, and appends `RENDER_EXTERNAL_HOSTNAME` to `NEXUS_ALLOWED_HOSTS`.

## Verification smoke checks

After deployment/migration/restore:

1. **Health**: `GET /api/health` returns status ok, `database` `postgres`, expected `schema_version`.
2. **Auth/session**: register/login on a test workspace (or verify existing user login), confirm session cookie has `HttpOnly; SameSite=Strict`; with secure cookie on HTTPS, also `Secure`.
3. **Basic workflow**: create/edit a low-risk record (task/project/customer) and confirm persistence after refresh.
4. **Finance sanity**: create draft invoice, issue/pay/void only in a disposable test workspace; confirm no duplicate posting and ledger remains balanced.
5. **DB integrity**:
   ```powershell
   $env:NEXUS_DATABASE_URL="postgresql://..."
   python manage.py check
   ```
6. **Migration fidelity** (when source snapshot available):
   ```powershell
   python migrate_sqlite_to_postgres.py --sqlite source.sqlite3 --postgres "$env:NEXUS_DATABASE_URL" --verify-only --report verify-report.json
   ```
7. **Backup artifact**: create `pg_dump --format=custom` and confirm file is readable by `pg_restore --list`.
8. **Logs/metrics**: check app logs for DB errors, timeouts, idempotency conflicts, and unexpected 5xx responses.

## Observed validation (local, isolated)

Date: 2026-11-27 (local workspace). No existing DBs were modified; temporary DBs were created and dropped.

Environment:
- Windows, PostgreSQL 17 client tools (`psql`, `pg_dump`, `pg_restore`) available.
- Local Postgres at `127.0.0.1:5432` accepting connections.
- `psycopg` installed.

Safe drill performed:
1. Created temp SQLite source with `db.init_sqlite()` and inserted minimal supported rows (org/user/membership/customer/invoice/ledger/audit).
2. Created disposable Postgres DBs `nexus_drill_*` and `nexus_restore_*` on local Postgres.
3. Ran migration:
   ```powershell
   python migrate_sqlite_to_postgres.py --sqlite <temp-source.sqlite3> --postgres postgresql://postgres@127.0.0.1:5432/<temp_db> --report <report.json>
   ```
   Result: **pass**. Report `ok=true`, table counts matched, integrity/immutability checks passed.
4. Ran verify-only:
   ```powershell
   python migrate_sqlite_to_postgres.py --sqlite <temp-source.sqlite3> --postgres postgresql://postgres@127.0.0.1:5432/<temp_db> --verify-only
   ```
   Result: **pass** (`ok=true`).
5. Ran logical backup/restore drill:
   ```powershell
   pg_dump -h 127.0.0.1 -U postgres -Fc -f <temp>.dump <temp_db>
   pg_restore -h 127.0.0.1 -U postgres -d <temp_restore_db> --clean --if-exists --no-owner --no-privileges <temp>.dump
   python migrate_sqlite_to_postgres.py --sqlite <temp-source.sqlite3> --postgres postgresql://postgres@127.0.0.1:5432/<temp_restore_db> --verify-only
   ```
   Result: **pass**. `pg_dump` produced custom-format dump; `pg_restore` exit 0; verify-only on restored DB returned `ok=true`.
6. Cleanup: dropped both temp DBs and removed temp files.

Not validated in this drill:
- Managed-provider PITR, TLS enforcement, private networking, pooler behavior, failover, and multi-instance connection limits.
- Full application smoke test through HTTP UI/API against a managed Postgres staging deployment.
- Browser/E2E smoke with real staging credentials and role matrix.

Workspace validation (separate from managed-provider drill):
- `python manage.py check` passes on SQLite and local PostgreSQL in this workspace (verified after observability metrics initialization). Keep it in deployment automation as a pre/post-migration check.

## Risks and gaps

- **No built-in connection pool**. High concurrency can exhaust managed Postgres connection limits. Use pooler and load-test.
- **Stdlib HTTP server**. Not a hardened production WSGI/ASGI deployment; no built-in horizontal scaling/process manager guidance beyond platform wrapper.
- **Process-local rate limits/idempotency caches**. Multi-instance deployments need shared enforcement/storage.
- **Demo/host/cookie misconfiguration risk**. Public deployments must set `NEXUS_ALLOWED_HOSTS`, `NEXUS_SECURE_COOKIE=1`, `NEXUS_DISABLE_DEMO=1`.
- **Upload scanning is hook-based**. No built-in malware scanner; misconfiguration can fail open unless `NEXUS_UPLOAD_SCAN_REQUIRED=1` and scanner is correct.
- **Migration strictness is protective but operationally demanding**. Source/target drift, unknown populated tables, or integrity issues block migration; plan remediation in staging.
- **Managed-provider validation still required**. Local migration/restore drills do not prove provider PITR/TLS/pooler/failover behavior or production staging smoke under real credentials and network policy.
- **No automated Postgres->SQLite rollback path**. Plan forward recovery with Postgres backups/PITR.
- **Secrets handling**. Database URLs/passwords must remain in secret stores; never in git, logs, or reports.
