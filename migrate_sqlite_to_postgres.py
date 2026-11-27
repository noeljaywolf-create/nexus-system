"""Strict, atomic Nexus SQLite -> PostgreSQL migration.

Unsupported source drift is rejected, never silently discarded. The source is
opened read-only in a snapshot; schema, replacement, import and verification on
the destination share one transaction. No FK or application trigger is disabled.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

import db as nexus_db

ROOT = Path(__file__).resolve().parent
TABLES = [
    'schema_version', 'organizations', 'users', 'memberships', 'sessions',
    'login_attempts', 'invitations', 'customers', 'suppliers', 'products',
    'stock_movements', 'projects', 'project_members', 'conversations',
    'conversation_members', 'messages', 'message_history', 'reactions',
    'attachments', 'tasks', 'requisitions', 'approvals', 'purchase_orders',
    'invoices', 'ledger_entries', 'ledger_lines', 'documents', 'meetings',
    'meeting_attendees', 'notifications', 'audit_log', 'organization_units',
    'assets', 'contracts', 'installed_packages', 'extension_records',
    'conversation_records', 'document_metadata', 'document_files',
    'demo_workspaces', 'workflow_rules', 'workflow_versions', 'workflow_runs',
    'workflow_effects', 'idempotency_keys',
]
IMMUTABLE = {
    'stock_movements': 'id', 'approvals': 'id', 'ledger_entries': 'id',
    'ledger_lines': 'id', 'audit_log': 'id', 'document_files': 'id',
    'workflow_versions': 'version', 'workflow_runs': 'id',
}


class MigrationError(RuntimeError):
    pass


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def relation(table):
    return 'public.' + quote(table)


@contextmanager
def source_snapshot(path):
    src = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
    src.row_factory = sqlite3.Row
    try:
        src.execute('BEGIN')
        yield src
    finally:
        src.close()


def source_preflight(src):
    """Require the supported schema, including empty required tables/columns."""
    issues = []
    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
    for table in sorted(tables - set(TABLES)):
        if src.execute(f'SELECT 1 FROM {quote(table)} LIMIT 1').fetchone():
            issues.append(f'unsupported populated source table: {table}')
    for table in sorted(set(TABLES) - tables):
        issues.append(f'missing required source table: {table}')
    canonical = sqlite3.connect(':memory:')
    try:
        canonical.executescript((ROOT / 'schema.sql').read_text('utf-8'))
        for table in set(TABLES) & tables:
            actual = {r[1] for r in src.execute(f'PRAGMA table_xinfo({quote(table)})')}
            expected = {r[1] for r in canonical.execute(f'PRAGMA table_info({quote(table)})')}
            if actual - expected:
                issues.append(f'{table}: unmapped source columns: {sorted(actual - expected)}')
            if expected - actual:
                issues.append(f'{table}: missing required source columns: {sorted(expected - actual)}')
    finally:
        canonical.close()
    integrity = [r[0] for r in src.execute('PRAGMA integrity_check')]
    if integrity != ['ok']:
        issues.append(f'SQLite integrity_check failed: {integrity}')
    violations = src.execute('PRAGMA foreign_key_check').fetchall()
    if violations:
        issues.append(f'SQLite foreign_key_check failed: {[tuple(r) for r in violations[:10]]}')
    if issues:
        raise MigrationError('Source preflight failed; no destination changes made:\n' + '\n'.join(issues))


def pg_table_cols(pg, table):
    return [r['column_name'] for r in pg.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position",
        (table,)).fetchall()]


def target_preflight(src, pg):
    if pg.execute("SELECT current_setting('session_replication_role')").fetchone()[0] != 'origin':
        raise MigrationError('Target must enforce origin triggers/FKs')
    for table in TABLES:
        source = {r[1] for r in src.execute(f'PRAGMA table_xinfo({quote(table)})')}
        target = set(pg_table_cols(pg, table))
        if source != target:
            raise MigrationError(f'{table}: unsupported target columns; missing={sorted(source-target)}, extra={sorted(target-source)}')
    for row in pg.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall():
        table = row['tablename']
        if table not in TABLES and pg.execute(f'SELECT 1 FROM {relation(table)} LIMIT 1').fetchone():
            raise MigrationError(f'unsupported populated target table: {table}')
    disabled = pg.execute("""SELECT t.tgname FROM pg_trigger t
        JOIN pg_constraint c ON c.oid=t.tgconstraint
        JOIN pg_class r ON r.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=r.relnamespace
        WHERE n.nspname='public' AND c.contype='f'
          AND t.tgenabled NOT IN ('O','A') LIMIT 1""").fetchone()
    if disabled:
        raise MigrationError(f'disabled target foreign-key trigger: {disabled[0]}')
    # Validate required FK definitions as well as rows: a dropped constraint
    # must not make the subsequent integrity scan silently vacuous.
    actual_fks = pg.execute("""SELECT t.relname, pn.nspname AS parent_schema, pt.relname AS parent_table,
        ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(num,ord)
              JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.num ORDER BY k.ord) AS child_cols,
        ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY k(num,ord)
              JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.num ORDER BY k.ord) AS parent_cols
        FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
        JOIN pg_namespace n ON n.oid=t.relnamespace
        JOIN pg_class pt ON pt.oid=c.confrelid JOIN pg_namespace pn ON pn.oid=pt.relnamespace
        WHERE n.nspname='public' AND c.contype='f'""").fetchall()
    actual = {(r['relname'], r['parent_table'], tuple(r['child_cols']), tuple(r['parent_cols']))
              for r in actual_fks if r['parent_schema'] == 'public'}
    canonical = sqlite3.connect(':memory:')
    try:
        canonical.executescript((ROOT / 'schema.sql').read_text('utf-8'))
        for table in TABLES:
            groups = {}
            for row in canonical.execute(f'PRAGMA foreign_key_list({quote(table)})'):
                groups.setdefault(row[0], []).append(row)
            for rows in groups.values():
                rows.sort(key=lambda r: r[1])
                expected = (table, rows[0][2], tuple(r[3] for r in rows), tuple(r[4] for r in rows))
                if expected not in actual:
                    raise MigrationError(f'{table}: missing required target foreign key {expected[2]} -> {expected[1]}{expected[3]}')
    finally:
        canonical.close()


def target_integrity(pg):
    """Scan actual rows, including pre-existing NOT VALID/trigger-bypassed data."""
    issues = []
    constraints = pg.execute("""
        SELECT c.oid, c.conname, c.contype, c.confmatchtype, n.nspname, t.relname,
               pn.nspname AS parent_schema, pt.relname AS parent_table,
               pg_get_expr(c.conbin,c.conrelid) AS expression,
               ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(num,ord)
                     JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.num ORDER BY k.ord) AS child_cols,
               ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY k(num,ord)
                     JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.num ORDER BY k.ord) AS parent_cols
        FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
        JOIN pg_namespace n ON n.oid=t.relnamespace
        LEFT JOIN pg_class pt ON pt.oid=c.confrelid
        LEFT JOIN pg_namespace pn ON pn.oid=pt.relnamespace
        WHERE n.nspname='public' AND c.contype IN ('f','c')
    """).fetchall()
    for c in constraints:
        table = quote(c['nspname']) + '.' + quote(c['relname'])
        if c['contype'] == 'c':
            sql = f'SELECT 1 FROM {table} WHERE NOT ({c["expression"]}) LIMIT 1'
        else:
            pairs = list(zip(c['child_cols'], c['parent_cols']))
            nonnull = ' AND '.join('s.' + quote(a) + ' IS NOT NULL' for a, _ in pairs)
            match = ' AND '.join('s.' + quote(a) + '=p.' + quote(b) for a, b in pairs)
            parent = quote(c['parent_schema']) + '.' + quote(c['parent_table'])
            violation = f'({nonnull} AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE {match}))'
            if c['confmatchtype'] == 'f':
                # MATCH FULL additionally rejects partially-null composite keys.
                any_nonnull = ' OR '.join('s.' + quote(a) + ' IS NOT NULL' for a, _ in pairs)
                any_null = ' OR '.join('s.' + quote(a) + ' IS NULL' for a, _ in pairs)
                violation += f' OR (({any_nonnull}) AND ({any_null}))'
            sql = f'SELECT 1 FROM {table} s WHERE {violation} LIMIT 1'
        if pg.execute(sql).fetchone():
            issues.append(f'{c["relname"]}: violated constraint {c["conname"]}')
    unbalanced = pg.execute('''SELECT e.id FROM public.ledger_entries e
        LEFT JOIN public.ledger_lines l ON l.entry_id=e.id GROUP BY e.id
        HAVING COUNT(l.id)!=2 OR COALESCE(SUM(l.debit),0)!=COALESCE(SUM(l.credit),0) LIMIT 1''').fetchone()
    if unbalanced:
        issues.append(f'unbalanced journal entry: {unbalanced[0]}')
    return issues


def immutability_checks(pg):
    """No-op UPDATEs in savepoints; only the expected trigger error counts.

    Empty tables cannot exercise row triggers: require enabled UPDATE and DELETE
    triggers invoking the known raising function, and report catalog-only coverage.
    """
    checks, issues = {}, []
    for table, column in IMMUTABLE.items():
        triggers = pg.execute("""SELECT t.tgtype, t.tgenabled, p.proname,
            pg_get_functiondef(p.oid) AS definition
            FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid=%s::regclass AND NOT t.tgisinternal""", (relation(table),)).fetchall()
        enabled = [t for t in triggers if t['tgenabled'] in ('O', 'A')
                   and t['proname'] == 'prevent_mutation'
                   and "RAISE EXCEPTION '% is immutable', TG_TABLE_NAME;" in t['definition']
                   and t['tgtype'] & 1 and t['tgtype'] & 2]
        structural = all(any(t['tgtype'] & event for t in enabled) for event in (8, 16))
        row = pg.execute(f'SELECT {quote(column)} FROM {relation(table)} LIMIT 1').fetchone()
        passed = structural
        if row is not None:
            pg.execute('SAVEPOINT nexus_immutable_probe')
            try:
                pg.execute(f'UPDATE {relation(table)} SET {quote(column)}={quote(column)} WHERE {quote(column)}=%s', (row[0],))
                passed = False
            except Exception as exc:
                state = getattr(exc, 'sqlstate', None) or getattr(exc, 'pgcode', None)
                message = getattr(getattr(exc, 'diag', None), 'message_primary', '')
                passed = structural and state == 'P0001' and message == f'{table} is immutable'
            finally:
                pg.execute('ROLLBACK TO SAVEPOINT nexus_immutable_probe')
                pg.execute('RELEASE SAVEPOINT nexus_immutable_probe')
        checks[table] = {'ok': passed, 'coverage': 'row probe + catalog' if row is not None else 'catalog only (empty table)'}
        if not passed:
            issues.append(f'{table}: immutability verification failed')
    return checks, issues


def _norm(value, timestamp=False):
    if isinstance(value, memoryview):
        value = bytes(value)
    if isinstance(value, bytes):
        return ('blob', hashlib.sha256(value).hexdigest(), len(value))
    if timestamp and isinstance(value, str):
        # Normalize typed timestamp columns, never timestamp-looking body/text.
        if len(value) > 10 and value[4:5] == '-' and ':' in value:
            try:
                return datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError:
                pass
    return value


def verify_connections(src, pg):
    target_preflight(src, pg)
    report = {'ok': True, 'tables': {}, 'issues': []}
    for table in TABLES:
        cols = [r[1] for r in src.execute(f'PRAGMA table_xinfo({quote(table)})')]
        timestamps = {r['column_name'] for r in pg.execute("""SELECT column_name
            FROM information_schema.columns WHERE table_schema='public' AND table_name=%s
            AND data_type IN ('timestamp with time zone','timestamp without time zone')""", (table,)).fetchall()}
        source = src.execute(f'SELECT * FROM {quote(table)}').fetchall()
        target = pg.execute(f'SELECT {",".join(map(quote, cols))} FROM {relation(table)}').fetchall()
        # A multiset preserves duplicates and avoids assuming id/seq is the PK.
        a = Counter(tuple(_norm(r[c], c in timestamps) for c in cols) for r in source)
        b = Counter(tuple(_norm(r[c], c in timestamps) for c in cols) for r in target)
        ok = a == b
        report['tables'][table] = {'sqlite': len(source), 'postgres': len(target), 'ok': ok}
        if not ok:
            report['issues'].append(f'{table}: row/field fidelity mismatch')
    report['issues'].extend(target_integrity(pg))
    report['constraints'], issues = immutability_checks(pg)
    report['issues'].extend(issues)
    report['ok'] = not report['issues']
    return report


def ordered_rows(src, table):
    rows = src.execute(f'SELECT * FROM {quote(table)}').fetchall()
    if table != 'messages':
        return rows
    # SQLite can contain a child inserted after a parent but stored earlier in
    # row order. Keep immediate PostgreSQL self-FKs enabled while loading.
    pending = {r['id']: r for r in rows}
    result, seen = [], set()
    while pending:
        ready = [r for r in pending.values() if r['parent_id'] is None or r['parent_id'] in seen or r['parent_id'] == r['id']]
        if not ready:
            raise MigrationError('messages: cyclic parent references are unsupported')
        for row in ready:
            result.append(row)
            seen.add(row['id'])
            del pending[row['id']]
    return result


def migrate(sqlite_path: Path, pg_url: str, *, apply_schema=True, truncate=False, return_report=False):
    with source_snapshot(sqlite_path) as src:
        source_preflight(src)
        with nexus_db.connect_postgres(pg_url) as pg:
            pg.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            pg.execute('SET LOCAL search_path = public')
            if apply_schema:
                pg.executescript((ROOT / 'schema.postgres.sql').read_text('utf-8'))
            target_preflight(src, pg)
            # Serialize writers through verification; no CASCADE into unknown data.
            names = ','.join(map(relation, TABLES))
            pg.execute(f'LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE')
            if truncate:
                pg.execute(f'TRUNCATE TABLE {names} RESTART IDENTITY')
            counts = {}
            for table in TABLES:
                rows = ordered_rows(src, table)
                cols = [r[1] for r in src.execute(f'PRAGMA table_xinfo({quote(table)})')]
                override = ' OVERRIDING SYSTEM VALUE' if table == 'audit_log' else ''
                # Schema bootstrap inserts version markers. No business conflict
                # is ignored: collisions abort and roll back the whole migration.
                conflict = ' ON CONFLICT DO NOTHING' if table == 'schema_version' else ''
                sql = f'INSERT INTO {relation(table)} ({",".join(map(quote, cols))}){override} VALUES ({",".join(["%s"] * len(cols))}){conflict}'
                for row in rows:
                    pg.execute(sql, [row[c] for c in cols])
                counts[table] = {'rows': len(rows)}
            report = verify_connections(src, pg)
            if not report['ok']:
                raise MigrationError('Migration rolled back: ' + '; '.join(report['issues']))
            # ALTER SEQUENCE RESTART is transactional, unlike setval().
            seq = pg.execute("""SELECT n.nspname,c.relname FROM pg_class c
                JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE c.oid=pg_get_serial_sequence('public.audit_log','seq')::regclass""").fetchone()
            next_seq = pg.execute('SELECT COALESCE(MAX(seq),0)+1 FROM public.audit_log').fetchone()[0]
            if not seq:
                raise MigrationError('Missing audit identity sequence')
            pg.execute(f'ALTER SEQUENCE {quote(seq[0])}.{quote(seq[1])} RESTART WITH {int(next_seq)}')
            # Context manager commits only after every check has succeeded.
        return (counts, report) if return_report else counts


def verify(sqlite_path: Path, pg_url: str):
    with source_snapshot(sqlite_path) as src:
        source_preflight(src)
        with nexus_db.connect_postgres(pg_url) as pg:
            pg.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            try:
                return verify_connections(src, pg)
            finally:
                # Probes always roll back, including unexpected verification errors.
                pg.rollback()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--sqlite', default=str(ROOT / 'data' / 'nexus.sqlite3'))
    ap.add_argument('--postgres', required=True)
    ap.add_argument('--no-schema', action='store_true')
    ap.add_argument('--truncate', action='store_true', help='Atomically replace ALL supported tables (no CASCADE)')
    ap.add_argument('--verify-only', action='store_true')
    ap.add_argument('--report')
    args = ap.parse_args()
    if args.verify_only and args.truncate:
        ap.error('--verify-only cannot be combined with --truncate')
    try:
        if not args.verify_only:
            counts, report = migrate(Path(args.sqlite), args.postgres, apply_schema=not args.no_schema, truncate=args.truncate, return_report=True)
            print('Committed migration counts:', json.dumps(counts))
        else:
            report = verify(Path(args.sqlite), args.postgres)
    except (MigrationError, sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(report, indent=2, default=str))
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')
    if not report['ok']:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
