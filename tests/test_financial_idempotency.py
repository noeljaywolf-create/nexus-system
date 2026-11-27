"""Focused regressions for idempotency atomicity, replay authorization, and financial races."""
import concurrent.futures
import http.client
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server

PG_TEST_URL = os.environ.get('NEXUS_TEST_DATABASE_URL') or os.environ.get('NEXUS_DATABASE_URL') or os.environ.get('NEXUS_DB_URL') or ''


def _is_pg_test():
    return server.nexus_db.is_postgres_url(PG_TEST_URL)


def _create_pg_test_db(base_url):
    from urllib.parse import urlsplit, urlunsplit
    import psycopg
    parts = urlsplit(base_url)
    dbname = 'nexus_fin_' + uuid.uuid4().hex[:12]
    admin_url = urlunsplit((parts.scheme, parts.netloc, '/postgres', parts.query, parts.fragment))
    test_url = urlunsplit((parts.scheme, parts.netloc, '/' + dbname, parts.query, parts.fragment))
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE {dbname}')
    return test_url, dbname, admin_url


def _drop_pg_test_db(test_url, dbname, admin_url):
    import psycopg
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid <> pg_backend_pid()", (dbname,))
        conn.execute(f'DROP DATABASE IF EXISTS {dbname}')


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ''
        self.csrf = ''

    def call(self, path, method='GET', data=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=60)
        hs = {'Content-Type': 'application/json', 'Cookie': self.cookie, 'X-CSRF-Token': self.csrf}
        if headers:
            hs.update(headers)
        body = json.dumps(data or {}) if method != 'GET' else None
        conn.request(method, '/api' + path, body, hs)
        response = conn.getresponse()
        payload = response.read()
        content_type = response.getheader('Content-Type', '')
        if response.getheader('Set-Cookie'):
            self.cookie = response.getheader('Set-Cookie').split(';')[0]
        result = json.loads(payload) if 'json' in content_type else payload
        if isinstance(result, dict) and result.get('csrf'):
            self.csrf = result['csrf']
        status = response.status
        conn.close()
        return status, result

    def ok(self, path, method='GET', data=None, headers=None):
        status, result = self.call(path, method, data, headers)
        if status != 200:
            raise AssertionError(f'{method} {path} -> {status}: {result}')
        return result


class FinancialIdempotencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pg_test = None
        cls._old_env = {k: os.environ.get(k) for k in ('NEXUS_DATABASE_URL', 'NEXUS_DB_URL', 'NEXUS_DB')}
        cls.old_db = server.DB_PATH
        cls.old_disable_demo = os.environ.get('NEXUS_DISABLE_DEMO')
        os.environ['NEXUS_DISABLE_DEMO'] = '0'
        temp_root = server.ROOT / '.test-runs'
        temp_root.mkdir(exist_ok=True)
        cls.test_dir = temp_root / ('fin-' + uuid.uuid4().hex)
        cls.test_dir.mkdir()
        if _is_pg_test():
            test_url, dbname, admin_url = _create_pg_test_db(PG_TEST_URL)
            cls.pg_test = (test_url, dbname, admin_url)
            os.environ['NEXUS_DATABASE_URL'] = test_url
            os.environ.pop('NEXUS_DB_URL', None)
        else:
            os.environ.pop('NEXUS_DATABASE_URL', None)
            os.environ.pop('NEXUS_DB_URL', None)
        server.DB_PATH = cls.test_dir / 'db.sqlite3'
        server.initialize(server.DB_PATH)
        cls.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        server.DB_PATH = cls.old_db
        for k, v in cls._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if cls.old_disable_demo is None:
            os.environ.pop('NEXUS_DISABLE_DEMO', None)
        else:
            os.environ['NEXUS_DISABLE_DEMO'] = cls.old_disable_demo
        if cls.pg_test:
            _drop_pg_test_db(*cls.pg_test)
        import shutil
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def setUp(self):
        self.admin = Client(self.port)
        suffix = uuid.uuid4().hex[:10]
        self.admin.ok('/auth/register', 'POST', {
            'name': 'Admin', 'organization': f'Fin-{suffix}', 'industry': 'Construction',
            'currency': 'USD', 'email': f'admin-{suffix}@example.com', 'password': 'StrongPass123!'
        })
        self.proj = self.admin.ok('/projects', 'POST', {'name': 'P', 'description': 'd', 'status': 'active', 'private': False})

    def test_same_key_two_sessions_same_user_replays_same_response(self):
        email = f'user-{uuid.uuid4().hex[:8]}@example.com'
        self.admin.ok('/auth/register', 'POST', {
            'name': 'User', 'organization': f'Org-{uuid.uuid4().hex[:6]}', 'industry': 'Tech',
            'currency': 'USD', 'email': email, 'password': 'StrongPass123!'
        })
        c1 = Client(self.port)
        c1.ok('/auth/login', 'POST', {'email': email, 'password': 'StrongPass123!'})
        c2 = Client(self.port)
        c2.ok('/auth/login', 'POST', {'email': email, 'password': 'StrongPass123!'})
        key = 'same-key-' + uuid.uuid4().hex
        body = {'name': 'Same Customer', 'email': 'same@example.com', 'stage': 'lead', 'notes': ''}
        statuses = {}
        results = {}

        def fire(name, client):
            s, r = client.call('/customers', 'POST', body, {'Idempotency-Key': key})
            statuses[name] = s
            results[name] = r

        t1 = threading.Thread(target=fire, args=('a', c1))
        t2 = threading.Thread(target=fire, args=('b', c2))
        t1.start(); t2.start(); t1.join(); t2.join()
        self.assertEqual(statuses['a'], 200)
        self.assertEqual(statuses['b'], 200)
        self.assertEqual(results['a']['id'], results['b']['id'])
        with server.connect_db() as db:
            count = db.execute("SELECT COUNT(*) FROM customers WHERE org_id=? AND email='same@example.com'", (c1.ok('/me')['organization']['id'],)).fetchone()[0]
            self.assertEqual(count, 1)

    def test_mismatched_payload_same_key_rejected(self):
        key = 'mismatch-' + uuid.uuid4().hex
        s1, r1 = self.admin.call('/customers', 'POST', {'name': 'A', 'email': 'a@example.com', 'stage': 'lead', 'notes': ''}, {'Idempotency-Key': key})
        self.assertEqual(s1, 200)
        s2, r2 = self.admin.call('/customers', 'POST', {'name': 'B', 'email': 'b@example.com', 'stage': 'lead', 'notes': ''}, {'Idempotency-Key': key})
        self.assertEqual(s2, 409)
        self.assertIn('different request payload', r2.get('error', ''))

    def test_replay_denied_after_role_revocation(self):
        suffix = uuid.uuid4().hex[:8]
        other = Client(self.port)
        invite = self.admin.ok('/invitations', 'POST', {'email': f'fin2-{suffix}@example.com', 'role': 'finance'})
        other.ok('/auth/join', 'POST', {'name': 'Fin', 'email': f'fin2-{suffix}@example.com', 'password': 'StrongPass123!', 'token': invite['token']})
        key = 'replay-revoke-' + uuid.uuid4().hex
        inv_body = {'customer_id': self.admin.ok('/customers', 'POST', {'name': 'C', 'email': '', 'stage': 'lead', 'notes': ''})['id'], 'number': f'INV-{suffix}', 'description': 'Svc', 'total': '100.00'}
        s, inv = other.call('/invoices', 'POST', inv_body, {'Idempotency-Key': key})
        self.assertEqual(s, 200)
        # demote finance to viewer
        people = self.admin.ok('/people')
        fin = [p for p in people if p['email'] == f'fin2-{suffix}@example.com'][0]
        self.admin.ok(f'/people/{fin["id"]}', 'PATCH', {'role': 'viewer'})
        s2, r2 = other.call('/invoices', 'POST', inv_body, {'Idempotency-Key': key})
        self.assertEqual(s2, 403)

    def test_crash_rollback_atomicity_before_commit(self):
        key = 'crash-' + uuid.uuid4().hex
        body = {'name': 'Crash Cust', 'email': 'crash@example.com', 'stage': 'lead', 'notes': ''}
        original_complete = server.Handler.complete

        def boom(self, db, value):
            idem = getattr(self, '_idem', None)
            if idem and idem[2] == key:
                raise RuntimeError('injected failure before commit')
            return original_complete(self, db, value)

        with patch.object(server.Handler, 'complete', boom):
            s, r = self.admin.call('/customers', 'POST', body, {'Idempotency-Key': key})
        self.assertEqual(s, 500)
        with server.connect_db() as db:
            org_id = self.admin.ok('/me')['organization']['id']
            count = db.execute("SELECT COUNT(*) FROM customers WHERE org_id=? AND email='crash@example.com'", (org_id,)).fetchone()[0]
            self.assertEqual(count, 0)
            idem = db.execute("SELECT COUNT(*) FROM idempotency_keys WHERE org_id=? AND key=?", (org_id, key)).fetchone()[0]
            self.assertEqual(idem, 0)
        # Retry with same key should succeed because claim rolled back
        s2, r2 = self.admin.call('/customers', 'POST', body, {'Idempotency-Key': key})
        self.assertEqual(s2, 200)
        self.assertEqual(r2['email'], 'crash@example.com')

    def test_requisition_patch_submit_race(self):
        # create requisition draft
        req = self.admin.ok('/requisitions', 'POST', {'project_id': self.proj['id'], 'item': 'Race item', 'quantity': 1, 'unit_price': '10.00', 'notes': ''})
        results = {}

        def submit():
            s, r = self.admin.call(f'/requisitions/{req["id"]}/submit', 'POST', {}, {'Idempotency-Key': 'sub-' + uuid.uuid4().hex})
            results['submit'] = (s, r)

        def patch():
            s, r = self.admin.call(f'/requisitions/{req["id"]}', 'PATCH', {'item': 'Edited', 'quantity': 2, 'unit_price': '20.00', 'notes': 'n'}, {'Idempotency-Key': 'patch-' + uuid.uuid4().hex})
            results['patch'] = (s, r)

        t1 = threading.Thread(target=submit)
        t2 = threading.Thread(target=patch)
        t1.start(); t2.start(); t1.join(); t2.join()
        statuses = {k: v[0] for k, v in results.items()}
        self.assertEqual(statuses['submit'], 200)
        self.assertIn(statuses['patch'], (200, 409))
        reqs = self.admin.ok('/requisitions')
        final = next(r for r in reqs if r['id'] == req['id'])
        self.assertIn(final['status'], ('draft', 'submitted'))
        if statuses['patch'] == 409:
            self.assertEqual(final['status'], 'submitted')

    def test_po_double_issue_race(self):
        # setup: supplier, requisition, approve
        sup = self.admin.ok('/suppliers', 'POST', {'name': 'Sup', 'email': '', 'notes': ''})
        req = self.admin.ok('/requisitions', 'POST', {'project_id': self.proj['id'], 'item': 'PO race', 'quantity': 1, 'unit_price': '50.00', 'notes': ''})
        self.admin.ok(f'/requisitions/{req["id"]}/submit', 'POST', {})
        # need a manager different from creator? admin created, admin cannot self-approve if same user; check
        # admin is creator - create manager
        suffix = uuid.uuid4().hex[:8]
        mgr = Client(self.port)
        inv = self.admin.ok('/invitations', 'POST', {'email': f'mgr-{suffix}@example.com', 'role': 'manager'})
        mgr.ok('/auth/join', 'POST', {'name': 'Mgr', 'email': f'mgr-{suffix}@example.com', 'password': 'StrongPass123!', 'token': inv['token']})
        mgr.ok(f'/requisitions/{req["id"]}/review', 'POST', {'decision': 'approved', 'comment': 'ok'})
        results = {}

        def order(name, key):
            s, r = mgr.call(f'/requisitions/{req["id"]}/order', 'POST', {'supplier_id': sup['id']}, {'Idempotency-Key': key})
            results[name] = (s, r)

        k1, k2 = 'po1-' + uuid.uuid4().hex, 'po2-' + uuid.uuid4().hex
        t1 = threading.Thread(target=order, args=('a', k1))
        t2 = threading.Thread(target=order, args=('b', k2))
        t1.start(); t2.start(); t1.join(); t2.join()
        successes = [k for k, v in results.items() if v[0] == 200]
        failures = [k for k, v in results.items() if v[0] != 200]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIn(results[failures[0]][0], (409, 400))
        with server.connect_db() as db:
            org_id = self.admin.ok('/me')['organization']['id']
            count = db.execute('SELECT COUNT(*) FROM purchase_orders WHERE org_id=? AND requisition_id=?', (org_id, req['id'])).fetchone()[0]
            self.assertEqual(count, 1)


if __name__ == '__main__':
    unittest.main()