# Deployment Runbook — Nexus System

## 1) Pre-deploy (local verified)
- [x] Code pushed (`main` at `c31efb9`, CI green).
- [x] `python manage.py check` passes (SQLite/local Postgres).
- [x] Full Python suite + Node UI regression + local smoke pass.
- [ ] Render account/production domain access confirmed (BLOCKED externally).

## 2) Managed Postgres
- Provision managed PostgreSQL (TLS, backups/PITR, least-privilege user).
- Set `NEXUS_DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require`.
- Set `NEXUS_ALLOWED_HOSTS=<app-domain>`.
- Set `NEXUS_SECURE_COOKIE=1`, `NEXUS_DISABLE_DEMO=1`, `NEXUS_TRUST_PROXY_HEADERS=1` (trusted proxy only).
- Run: `python manage.py check` against the target DB.

## 3) Migration (if preserving existing SQLite data)
Only migrate from a **current-schema** SQLite DB.
1. `python migrate_sqlite_to_postgres.py --sqlite <source.sqlite3> --postgres "$NEXUS_DATABASE_URL" --verify-only`
2. `python migrate_sqlite_to_postgres.py --sqlite <source.sqlite3> --postgres "$NEXUS_DATABASE_URL" --truncate`
3. `python migrate_sqlite_to_postgres.py --sqlite <source.sqlite3> --postgres "$NEXUS_DATABASE_URL" --verify-only`

## 4) Deploy
- Build: `pip install -r requirements.txt`
- Start: `python -u render_start.py`
- Health: `GET /api/health` => `200 {"status":"ok","database":"postgres","schema_version":6,...}`

## 5) Post-deploy smoke (required)
```bash
python scripts/smoke_nexus.py --base-url https://<app-domain> \
  --admin-email <admin> --admin-password <password> \
  --member-email <member> --member-password <password> --timeout 20
```

Manual browser/mobile critical journeys:
- Register/login/logout/session expiry, CSRF-protected actions.
- Nav drawer/mobile layout; requisitions list/detail/approve flow.
- Connect chat send/reply/attach; audit details.
- Documents upload/download.
- Admin/member RBAC boundaries (cross-tenant/role-denied checks).

## 6) Security/ops verification
- Confirm HTTPS only + HSTS observed.
- Confirm secrets not in logs/CI/response bodies.
- Confirm rate limits and auth throttling active.
- Configure upload scanner (`NEXUS_UPLOAD_SCAN_ARGV`) or document accepted risk.
- Configure alerting for 5xx, auth failures, rate-limit spikes, DB errors.

## 7) Rollback
- Stop traffic to bad release; redeploy previous known-good commit.
- Restore DB snapshot/PITR only if data corruption occurred (isolated decision).
- Re-run `manage.py check` and smoke before reopening traffic.

## Outstanding BLOCKED items
- Deployed HTTPS smoke and real browser/mobile regression.
- Managed Postgres production validation and PITR restore.
- Load/concurrency testing on production-like infra.
- Proxy/WAF/rate-limit behavior under real network conditions.
