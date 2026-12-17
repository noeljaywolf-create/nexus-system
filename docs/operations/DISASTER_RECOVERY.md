# Disaster Recovery — Nexus System

## Scope
Local drill executed on 2026-12-17 with PostgreSQL 17 (127.0.0.1). Managed-provider PITR/failover is BLOCKED (no provider access).

## Executed local drill (PASS)
1. Created fresh Postgres DB `nexus_prod_drill`.
2. Migrated current-schema SQLite fixture to Postgres with:
   - `python migrate_sqlite_to_postgres.py --sqlite data/nexus_migration_drill.sqlite3 --postgres "postgresql://..." --truncate`
   - `python migrate_sqlite_to_postgres.py --sqlite data/nexus_migration_drill.sqlite3 --postgres "postgresql://..." --verify-only`
3. Integrity check: `python manage.py check` (Postgres) => **PASS** (schema v6).
4. Backup: `pg_dump -Fc -f ... nexus_prod_drill` => file created (114469 bytes).
5. Restore: `pg_restore --no-owner --no-privileges` into fresh `nexus_restore_drill` DB => completed.
6. Post-restore integrity: `python manage.py check` on restored DB => **PASS**.

## Production recovery procedure (operator)
1. **Prepare:** ensure `NEXUS_DATABASE_URL` points to managed Postgres, take pre-maintenance backup, and record schema/app version.
2. **Migrate:** run migration with `--verify-only` (source/target) before cutover, then migrate, then verify-only again.
3. **Start:** deploy app, check `GET /api/health`.
4. **Smoke:** run `python scripts/smoke_nexus.py --base-url https://<app> ...` and manual critical journeys.
5. **Restore test:** in isolated environment, restore latest backup/PITR snapshot and run `python manage.py check` + smoke.

## RPO/RTO targets
Not established (BLOCKED) — requires business owner and provider capabilities.

## Not executed (BLOCKED)
- Managed-provider PITR restore.
- Failover/replica promotion.
- Real production data backup/restore.
- Deployed restart behavior under real traffic.

## Non-negotiable rule
Never run destructive recovery tests against real production data. Use restored snapshots/isolated environments only.
