"""Migration regressions; PostgreSQL tests create/drop only their own UUID DB.

Run directly: python -m unittest discover -s tests -p test_db_migration.py -v
Opt in to real PG tests with NEXUS_MIGRATION_TEST_URL (a CREATEDB admin URL).
No existing database is initialized, truncated, or otherwise modified.
"""
import contextlib
import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
import migrate_sqlite_to_postgres as migration
import test_matrix


def fixture(path):
    with contextlib.closing(sqlite3.connect(path)) as c, c:
        c.executescript((migration.ROOT / 'schema.sql').read_text('utf-8'))
        c.execute("INSERT INTO organizations(id,name,created_at) VALUES('org','Original','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO users VALUES('user','user@example.test','User','hash','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO memberships(org_id,user_id,role) VALUES('org','user','admin')")
        c.execute("INSERT INTO customers(id,org_id,name,created_at) VALUES('customer','org','Customer','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO invoices(id,org_id,number,customer_id,description,total,created_by,created_at) VALUES('invoice','org','INV-1','customer','Test',123,'user','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO ledger_entries VALUES('entry','org','invoice','issue','Test','user','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO ledger_lines VALUES('debit','entry','1100 Accounts receivable',123,0)")
        c.execute("INSERT INTO ledger_lines VALUES('credit','entry','4000 Revenue',0,123)")
        c.execute("INSERT INTO audit_log(id,org_id,actor_id,action,record_type,record_id,details,created_at) VALUES('audit','org','user','issue','invoice','invoice','{}','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO conversations(id,org_id,name,kind,created_by,created_at) VALUES('conv','org','Channel','channel','user','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO messages(id,org_id,conversation_id,author_id,body,created_at) VALUES('parent','org','conv','user','Parent','2026-01-01T00:00:00Z')")
        c.execute("INSERT INTO messages(id,org_id,conversation_id,author_id,body,parent_id,created_at) VALUES('child','org','conv','user','Child','parent','2026-01-01T00:00:00Z')")
        c.execute("UPDATE messages SET rowid=100 WHERE id='child'")
        c.execute("UPDATE messages SET rowid=200 WHERE id='parent'")
        c.execute("INSERT INTO attachments VALUES('file','org','conv','child','a.bin','application/octet-stream',?,'user','2026-01-01T00:00:00Z')", (b'\x00\xffpayload',))


class SQLiteMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='nexus-migration-')
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'source.sqlite3'
        fixture(self.path)

    def preflight(self):
        with migration.source_snapshot(self.path) as src:
            migration.source_preflight(src)

    def test_supported_fixture_and_read_only_snapshot(self):
        self.preflight()
        with migration.source_snapshot(self.path) as src:
            with self.assertRaises(sqlite3.OperationalError):
                src.execute('DELETE FROM organizations')

    def test_populated_unknown_table_rejected_before_target_connection(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute('CREATE TABLE future_business(id TEXT)')
            c.execute("INSERT INTO future_business VALUES('important')")
        with patch.object(db, 'connect_postgres') as connect:
            with self.assertRaisesRegex(migration.MigrationError, 'unsupported populated source table: future_business'):
                migration.migrate(self.path, 'postgresql://unused')
            connect.assert_not_called()

    def test_empty_unknown_table_is_not_data_loss(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute('CREATE TABLE empty_future(id TEXT)')
        self.preflight()

    def test_sqlite_like_prefix_does_not_hide_unknown_business_table(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute('CREATE TABLE sqliteXbusiness(id TEXT)')
            c.execute("INSERT INTO sqliteXbusiness VALUES('important')")
        with self.assertRaisesRegex(migration.MigrationError, 'unsupported populated source table: sqliteXbusiness'):
            self.preflight()

    def test_generated_source_columns_are_not_silently_omitted(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute("ALTER TABLE organizations ADD COLUMN future_value TEXT GENERATED ALWAYS AS (name || '-future') VIRTUAL")
        with self.assertRaisesRegex(migration.MigrationError, 'unmapped source columns.*future_value'):
            self.preflight()

    def test_unknown_column_rejected_even_on_empty_table(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute('ALTER TABLE notifications ADD COLUMN future_field TEXT')
        with self.assertRaisesRegex(migration.MigrationError, 'unmapped source columns.*future_field'):
            self.preflight()

    def test_missing_table_rejected_even_if_empty(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute('DROP TABLE notifications')
        with self.assertRaisesRegex(migration.MigrationError, 'missing required source table: notifications'):
            self.preflight()

    def test_missing_required_column_rejected(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute('ALTER TABLE notifications DROP COLUMN record_id')
        with self.assertRaisesRegex(migration.MigrationError, 'missing required source columns.*record_id'):
            self.preflight()

    def test_timestamp_normalization_does_not_mask_text_corruption(self):
        first, second = '2026-01-01T00:00:00Z', '2026-01-01T01:00:00+01:00'
        self.assertNotEqual(migration._norm(first), migration._norm(second))
        self.assertEqual(migration._norm(first, True), migration._norm(second, True))

    def test_source_orphan_rejected(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute("INSERT INTO sessions VALUES('token','missing-user','org','csrf',123,123)")
        with self.assertRaisesRegex(migration.MigrationError, 'foreign_key_check failed'):
            self.preflight()

    def test_missing_path_is_not_created(self):
        path = self.path.parent / 'missing.sqlite3'
        with self.assertRaises(sqlite3.OperationalError):
            with migration.source_snapshot(path):
                pass
        self.assertFalse(path.exists())

    def test_psycopg2_cursor_fallback(self):
        class Cursor:
            def execute(self, sql, params):
                self.executed = (sql, params)
        class Connection:
            def cursor(self):
                return cursor
        cursor = Cursor()
        db.PostgresConnection(Connection()).execute('SELECT ?', (123,))
        self.assertEqual(cursor.executed, ('SELECT %s', (123,)))

    def test_matrix_requires_explicit_postgres_exclusion(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'argv', ['test_matrix.py']), patch.object(test_matrix, 'run') as run:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                test_matrix.main()
            self.assertEqual(result.exception.code, 2)
            run.assert_not_called()

    def test_matrix_sqlite_only_label_and_exit(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'argv', ['test_matrix.py', '--skip-postgres']), patch.object(test_matrix, 'run', return_value=True) as run:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(test_matrix.main(), 0)
            self.assertIn('PostgreSQL explicitly excluded', output.getvalue())
            self.assertEqual(run.call_count, 1)

    def test_matrix_conflicting_options_rejected(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'argv', ['test_matrix.py', '--skip-postgres', '--postgres-url', 'postgresql://localhost/postgres']):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                test_matrix.main()
            self.assertEqual(result.exception.code, 2)

    def test_matrix_separates_backend_environments(self):
        with patch.dict(os.environ, {'NEXUS_MIGRATION_TEST_URL': 'must-not-leak'}, clear=True), patch.object(sys, 'argv', ['test_matrix.py', '--postgres-url', 'postgresql://localhost/postgres']), patch.object(test_matrix, 'run', return_value=True) as run:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(test_matrix.main(), 0)
            self.assertNotIn('NEXUS_MIGRATION_TEST_URL', run.call_args_list[0].args[1])
            self.assertEqual(run.call_args_list[1].args[1]['NEXUS_MIGRATION_TEST_URL'], 'postgresql://localhost/postgres')


PG_URL = os.environ.get('NEXUS_MIGRATION_TEST_URL', '')


@unittest.skipUnless(PG_URL, 'set NEXUS_MIGRATION_TEST_URL to opt into unique-DB PostgreSQL tests')
class PostgreSQLMigrationTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.driver = psycopg
        parts = urlsplit(PG_URL)
        if parts.hostname not in ('localhost', '127.0.0.1', '::1'):
            self.fail('Migration integration tests are restricted to local PostgreSQL')
        self.name = 'nexus_migration_' + uuid.uuid4().hex
        self.admin_url = urlunsplit((parts.scheme, parts.netloc, '/postgres', parts.query, ''))
        self.url = urlunsplit((parts.scheme, parts.netloc, '/' + self.name, parts.query, ''))
        with psycopg.connect(self.admin_url, autocommit=True) as c:
            c.execute('CREATE DATABASE ' + migration.quote(self.name))
        self.addCleanup(self.drop_owned_database)
        self.tmp = tempfile.TemporaryDirectory(prefix='nexus-pg-migration-')
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'source.sqlite3'
        fixture(self.path)

    def drop_owned_database(self):
        # Never terminate sessions or drop a database selected by an input URL.
        with self.driver.connect(self.admin_url, autocommit=True) as c:
            c.execute('DROP DATABASE ' + migration.quote(self.name))

    def connect(self):
        return db.connect_postgres(self.url)

    def seed(self):
        migration.migrate(self.path, self.url)

    def test_roundtrip_blob_money_timestamp_self_fk_and_sequence(self):
        self.seed()
        report = migration.verify(self.path, self.url)
        self.assertTrue(report['ok'], report)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT content FROM attachments').fetchone()[0], b'\x00\xffpayload')
            self.assertEqual(c.execute('SELECT total FROM invoices').fetchone()[0], 123)
            self.assertEqual(c.execute("SELECT nextval(pg_get_serial_sequence('audit_log','seq'))").fetchone()[0], 2)
            self.assertEqual(c.execute("SELECT current_setting('session_replication_role')").fetchone()[0], 'origin')

    def test_truncate_fidelity_failure_rolls_back_rows_and_sequence(self):
        self.seed()
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute("UPDATE organizations SET name='Replacement'")
        real_verify = migration.verify_connections
        def fail(src, pg):
            report = real_verify(src, pg)
            self.assertTrue(report['ok'], report)
            report['ok'] = False
            report['issues'].append('injected fidelity failure')
            return report
        with patch.object(migration, 'verify_connections', side_effect=fail):
            with self.assertRaisesRegex(migration.MigrationError, 'injected fidelity failure'):
                migration.migrate(self.path, self.url, truncate=True)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT name FROM organizations').fetchone()[0], 'Original')
            self.assertEqual(c.execute("SELECT nextval(pg_get_serial_sequence('audit_log','seq'))").fetchone()[0], 2)

    def test_first_migration_schema_rolls_back_on_fidelity_failure(self):
        with patch.object(migration, 'verify_connections', return_value={'ok': False, 'issues': ['failure']}):
            with self.assertRaises(migration.MigrationError):
                self.seed()
        with self.connect() as c:
            self.assertIsNone(c.execute("SELECT to_regclass('public.organizations')").fetchone()[0])

    def test_missing_trigger_cannot_pass_due_to_debit_check(self):
        self.seed()
        with self.connect() as c:
            c.execute('DROP TRIGGER immutable_ledger_line_update ON ledger_lines')
        report = migration.verify(self.path, self.url)
        self.assertFalse(report['ok'])
        self.assertFalse(report['constraints']['ledger_lines']['ok'])
        with self.connect() as c:
            self.assertEqual(c.execute("SELECT debit FROM ledger_lines WHERE id='debit'").fetchone()[0], 123)

    def test_actual_target_fk_validation_detects_preexisting_orphan(self):
        self.seed()
        with self.connect() as c:
            c.execute('SET LOCAL session_replication_role=replica')
            c.execute("INSERT INTO sessions VALUES('bad','absent','org','csrf',123,123)")
        with self.connect() as c:
            self.assertTrue(any('violated constraint' in issue for issue in migration.target_integrity(c)))

    def test_actual_target_check_validation_detects_not_valid_drift(self):
        self.seed()
        with self.connect() as c:
            # The existing row must precede the NOT VALID constraint.
            c.execute("INSERT INTO products(id,org_id,name,sku,created_at) VALUES('p','org','P','P',now())")
            c.execute('ALTER TABLE products ADD CONSTRAINT future_stock CHECK(stock<0) NOT VALID')
        with self.connect() as c:
            self.assertTrue(any('future_stock' in issue for issue in migration.target_integrity(c)))

    def test_schema_drift_rejected_before_truncate(self):
        self.seed()
        with self.connect() as c:
            c.execute('ALTER TABLE organizations ADD COLUMN private_note TEXT')
        with self.assertRaisesRegex(migration.MigrationError, 'unsupported target columns'):
            migration.migrate(self.path, self.url, truncate=True)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT name FROM organizations').fetchone()[0], 'Original')

    def test_disabled_fk_trigger_rejected(self):
        self.seed()
        with self.connect() as c:
            c.execute('ALTER TABLE sessions DISABLE TRIGGER ALL')
        with self.assertRaisesRegex(migration.MigrationError, 'disabled target foreign-key trigger'):
            migration.verify(self.path, self.url)

    def test_missing_fk_definition_is_not_vacuously_valid(self):
        self.seed()
        with self.connect() as c:
            c.execute('ALTER TABLE sessions DROP CONSTRAINT sessions_user_id_fkey')
        with self.assertRaisesRegex(migration.MigrationError, 'missing required target foreign key'):
            migration.verify(self.path, self.url)

    def test_check_constraint_cannot_masquerade_as_immutability(self):
        self.seed()
        with self.connect() as c:
            c.execute('DROP TRIGGER immutable_ledger_line_update ON ledger_lines')
            c.execute('ALTER TABLE ledger_lines ADD CONSTRAINT unrelated_failure CHECK(false) NOT VALID')
        with self.connect() as c:
            checks, issues = migration.immutability_checks(c)
            self.assertFalse(checks['ledger_lines']['ok'])
            self.assertTrue(issues)
            # Savepoints restored usability after the unrelated CHECK exception.
            self.assertEqual(c.execute('SELECT COUNT(*) FROM ledger_lines').fetchone()[0], 2)

    def test_successful_truncate_replaces_data(self):
        self.seed()
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute("UPDATE organizations SET name='Replacement'")
        migration.migrate(self.path, self.url, truncate=True)
        self.assertTrue(migration.verify(self.path, self.url)['ok'])
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT name FROM organizations').fetchone()[0], 'Replacement')

    def test_truncate_with_missing_trigger_rolls_back(self):
        self.seed()
        with self.connect() as c:
            c.execute('DROP TRIGGER immutable_audit_update ON audit_log')
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.execute("UPDATE organizations SET name='Replacement'")
        with self.assertRaisesRegex(migration.MigrationError, 'immutability'):
            migration.migrate(self.path, self.url, apply_schema=False, truncate=True)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT name FROM organizations').fetchone()[0], 'Original')

    def test_business_conflict_does_not_silently_skip_rows(self):
        self.seed()
        with self.assertRaises(self.driver.errors.UniqueViolation):
            migration.migrate(self.path, self.url)
        self.assertTrue(migration.verify(self.path, self.url)['ok'])

    def test_unknown_populated_target_rejected(self):
        self.seed()
        with self.connect() as c:
            c.execute('CREATE TABLE custom_data(id INTEGER)')
            c.execute('INSERT INTO custom_data VALUES(1)')
        with self.assertRaisesRegex(migration.MigrationError, 'unsupported populated target table: custom_data'):
            migration.migrate(self.path, self.url, truncate=True)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM custom_data').fetchone()[0], 1)

    def test_empty_source_and_target_have_catalog_only_trigger_checks(self):
        with contextlib.closing(sqlite3.connect(self.path)) as c, c:
            c.executescript('''PRAGMA foreign_keys=OFF;
                DROP TRIGGER immutable_audit_delete;
                DROP TRIGGER immutable_ledger_line_delete;
                DROP TRIGGER immutable_ledger_entry_delete;''')
            for table in reversed(migration.TABLES):
                if table != 'schema_version':
                    c.execute('DELETE FROM ' + migration.quote(table))
        self.seed()
        report = migration.verify(self.path, self.url)
        self.assertTrue(report['ok'], report)
        self.assertIn('catalog only', report['constraints']['ledger_lines']['coverage'])


if __name__ == '__main__':
    unittest.main()
