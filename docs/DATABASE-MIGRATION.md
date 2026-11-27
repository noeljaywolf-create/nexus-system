# Strict SQLite → PostgreSQL migration

`migrate_sqlite_to_postgres.py` accepts only the supported Nexus schema. It opens
SQLite read-only and holds a consistent source snapshot. Before contacting the
destination it checks SQLite integrity and foreign keys and rejects:

- Missing required tables, even empty/transient tables such as `idempotency_keys`.
- Missing required columns or any unmapped source column, even on empty tables.
- Unknown **populated** tables. Unknown empty tables are not migrated.

An older or customized database must be upgraded/exported through a separately
reviewed mapping first. Do not delete unsupported tables or columns merely to
bypass preflight: their data is not covered by this migration. For example, the
repository's local `data/nexus.sqlite3` was observed missing `idempotency_keys`;
preflight rejects it without changing it. No implicit repair occurs.

```powershell
python migrate_sqlite_to_postgres.py --sqlite path/to/source.sqlite3 --postgres postgresql://...
```

The destination should be dedicated to Nexus and have the supported columns.
Unknown populated destination tables, disabled FK triggers, and non-origin
replication roles are rejected. Schema bootstrap, import, fidelity validation,
and identity-sequence restart share one transaction. Business-key conflicts are
errors, not ignored rows. Existing matching business rows are not merged.

`--truncate` explicitly replaces **all** supported destination tables. It uses
transactional `TRUNCATE ... RESTART IDENTITY`, never `CASCADE`, and holds exclusive
table locks until verification/commit. Unknown dependent tables can therefore
cause a safe rollback instead of being emptied. All destination changes roll
back on any import or fidelity failure, including schema creation and sequence
restart. No FK or immutability trigger is disabled. Immediate message-parent FKs
are satisfied by topological insertion; cyclic parents are rejected.

Verification compares full-row multisets, scans actual target FK/CHECK
constraints (including `NOT VALID` constraints), and checks journal balances.
No-op immutability UPDATE probes are rolled back to individual savepoints and
only the expected trigger SQLSTATE/message counts as success. Enabled BEFORE
ROW UPDATE/DELETE trigger/function definitions are also required. Empty immutable
tables report **catalog only**, not a claim that a row trigger was exercised.
`--verify-only` rolls back all probe work and never applies a schema.

## Targeted regression tests

SQLite fixtures and a psycopg2-shaped cursor regression:

```powershell
python -B -m unittest discover -s tests -p test_db_migration.py -v
```

Real local PostgreSQL tests (the role needs CREATEDB; the bypass-corruption test
also needs permission to change `session_replication_role`):

```powershell
$env:NEXUS_MIGRATION_TEST_URL='postgresql://USER:PASSWORD@localhost/postgres'
python -B -m unittest discover -s tests -p test_db_migration.py -v
```

Each integration test creates its own `nexus_migration_<UUID>` database and drops
only that exact database in cleanup. No input/pre-existing database is initialized
or truncated, and cleanup never terminates unrelated sessions. PostgreSQL tests
are opt-in and restricted to loopback hosts. No shared HTTP/system suite is needed.

`test_matrix.py` requires PostgreSQL by default: provide `--postgres-url` or
`NEXUS_TEST_DATABASE_URL`. To intentionally run SQLite only, use
`--skip-postgres`; its result is explicitly labeled SQLite-only. Conflicting
skip/URL options are rejected. A missing PostgreSQL URL is an error before tests
start, not a successful two-backend matrix.
