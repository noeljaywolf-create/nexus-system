"""Isolated security regressions: no application DB, provider or live service."""
import base64
from email.message import Message
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

import ai_gateway
import document_store
import server
import upload_scanner


class ScannerSecurityRegressionTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def configure_python(self, script, timeout='2'):
        os.environ['NEXUS_UPLOAD_SCAN_ARGV'] = json.dumps([sys.executable, '-B', '-c', script, '{file}'])
        os.environ['NEXUS_UPLOAD_SCAN_TIMEOUT'] = timeout

    def test_malicious_filename_is_not_a_command_or_suffix(self):
        self.configure_python("import pathlib, sys; p=pathlib.Path(sys.argv[1]); assert p.name=='upload.bin'; assert p.read_bytes()==b'clean'")
        real_popen = subprocess.Popen
        with patch.object(upload_scanner.subprocess, 'Popen', wraps=real_popen) as launch:
            upload_scanner.scan_upload(b'clean', 'report.txt&echo AUDIT_INJECTION_CONFIRMED')
        args, kwargs = launch.call_args
        self.assertFalse(kwargs['shell'])
        self.assertIsInstance(args[0], list)
        self.assertNotIn('AUDIT_INJECTION_CONFIRMED', str(args[0]))
        self.assertEqual(Path(args[0][-1]).name, 'upload.bin')
        self.assertFalse(Path(args[0][-1]).exists())

    def test_timeout_is_bounded_even_with_inherited_child_pipes(self):
        # The short-lived child is harmless and self-terminates even if OS tree
        # cleanup fails. Previously captured pipes made the timeout wait for it.
        self.configure_python("import subprocess, sys, time; subprocess.Popen([sys.executable,'-B','-c','import time; time.sleep(4)']); time.sleep(4)", '0.1')
        started = time.monotonic()
        with self.assertRaises(upload_scanner.ScanError) as failure:
            upload_scanner.scan_upload(b'clean')
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertEqual(failure.exception.status, 503)

    def test_optional_default_and_required_missing_scanner(self):
        with patch.object(upload_scanner.subprocess, 'Popen') as launch:
            upload_scanner.scan_upload(b'clean')
            launch.assert_not_called()
            os.environ['NEXUS_UPLOAD_SCAN_REQUIRED'] = '1'
            with self.assertRaises(upload_scanner.ScanError):
                upload_scanner.scan_upload(b'clean')
            launch.assert_not_called()

    def test_invalid_configuration_fails_closed_without_launch(self):
        invalid = ['not json', '"scanner {file}"', '[]', '["scanner"]',
                   '["scanner", "--file={file}"]', '["scanner", "{file}", "{file}"]',
                   '["definitely-missing-nexus-scanner-7941", "{file}"]']
        with patch.object(upload_scanner.subprocess, 'Popen') as launch:
            for config in invalid:
                with self.subTest(config=config):
                    os.environ['NEXUS_UPLOAD_SCAN_ARGV'] = config
                    with self.assertRaises(upload_scanner.ScanError):
                        upload_scanner.scan_upload(b'clean')
            launch.assert_not_called()

    def test_legacy_shell_setting_is_not_silently_ignored(self):
        os.environ['NEXUS_UPLOAD_SCAN_CMD'] = 'scanner {file}'
        with self.assertRaises(upload_scanner.ScanError):
            upload_scanner.scan_upload(b'clean')

    def test_timeout_configuration_is_strictly_bounded(self):
        self.configure_python('pass')
        for value in ('0', '-1', 'nan', 'inf', '21', 'invalid'):
            with self.subTest(timeout=value), patch.dict(os.environ, {'NEXUS_UPLOAD_SCAN_TIMEOUT': value}):
                with self.assertRaises(upload_scanner.ScanError):
                    upload_scanner.scan_upload(b'clean')

    def test_rejection_and_launch_failure_have_safe_errors(self):
        self.configure_python("import sys; print('private scanner diagnostic'); sys.exit(1)")
        with self.assertRaises(upload_scanner.ScanError) as failure:
            upload_scanner.scan_upload(b'clean')
        self.assertEqual(failure.exception.status, 400)
        self.assertNotIn('private', str(failure.exception))
        with patch.object(upload_scanner.subprocess, 'Popen', side_effect=OSError('private executable path')):
            with self.assertRaises(upload_scanner.ScanError) as failure:
                upload_scanner.scan_upload(b'clean')
        self.assertEqual(failure.exception.status, 503)
        self.assertNotIn('private', str(failure.exception))


class UploadAuthorizationSecurityRegressionTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.service = server.Service(self.db, {'org_id':'org', 'user_id':'user', 'role':'member'})
        self.data = {'filename':'file.txt', 'content':base64.b64encode(b'clean').decode()}
        self.store = self.service.document_store()

    def assert_not_scanned(self, operation):
        with patch.object(document_store, 'scan_upload') as scan:
            with self.assertRaises(server.APIError):
                operation()
            scan.assert_not_called()
        self.db.commit.assert_not_called()

    def test_inaccessible_document_never_scanned(self):
        self.store.authorize = Mock(side_effect=server.APIError(404, 'Record not found'))
        self.assert_not_scanned(lambda: self.store.upload(self.data, 'private'))

    def test_nonowner_and_archived_document_never_scanned(self):
        self.store.authorize = Mock(return_value={'created_by':'other'})
        self.assert_not_scanned(lambda: self.store.upload(self.data, 'doc'))
        self.store.authorize.return_value = {'created_by':'user'}
        self.store.metadata = Mock(return_value={'archived_at':'yesterday'})
        self.assert_not_scanned(lambda: self.store.upload(self.data, 'doc'))

    def test_new_document_project_and_link_authorized_before_scan(self):
        self.service.project_id = Mock(side_effect=server.APIError(404, 'Record not found'))
        self.assert_not_scanned(lambda: self.store.upload({**self.data, 'project_id':'private'}))
        self.service.project_id = Mock(return_value=None)
        self.service.business_record = Mock(side_effect=server.APIError(403, 'Denied'))
        self.assert_not_scanned(lambda: self.store.upload({**self.data, 'record_kind':'invoice', 'record_id':'private'}))

    def test_configured_missing_scanner_rejects_document_before_insert(self):
        self.store.authorize = Mock(return_value={'created_by':'user'})
        self.store.metadata = Mock(return_value={'archived_at':None})
        with patch.dict(os.environ, {'NEXUS_UPLOAD_SCAN_ARGV':'["missing-nexus-scanner-7941", "{file}"]'}, clear=True):
            with self.assertRaises(server.APIError) as failure:
                self.store.upload(self.data, 'doc')
        self.assertEqual(failure.exception.status, 503)
        self.db.execute.assert_not_called()

    def test_attachment_resource_authorization_precedes_scan(self):
        self.service.message = Mock(return_value={'author_id':'other', 'deleted_at':None})
        with patch.object(server, 'scan_upload') as scan:
            with self.assertRaises(server.APIError):
                self.service.post('/api/messages/message/attachments', self.data)
            scan.assert_not_called()
        self.service.message.return_value = {'id':'message', 'conversation_id':'conversation', 'author_id':'user', 'deleted_at':None}
        with patch.dict(os.environ, {'NEXUS_UPLOAD_SCAN_REQUIRED':'1'}, clear=True):
            with self.assertRaises(server.APIError) as failure:
                self.service.post('/api/messages/message/attachments', self.data)
        self.assertEqual(failure.exception.status, 503)
        self.db.execute.assert_not_called()

    def test_authorized_new_document_scans_before_storage(self):
        self.service.project_id = Mock(return_value=None)
        self.service.record_conversation = Mock()
        self.db.execute.return_value.fetchone.return_value = None
        events = []
        self.db.execute.side_effect = lambda *args: events.append('database_write') or Mock(fetchone=Mock(return_value=None))
        with patch.object(document_store, 'scan_upload', side_effect=lambda *args: events.append('scan')):
            result = self.store.upload({**self.data, 'title':'Clean file'})
        self.assertEqual(events[0], 'scan')
        self.assertEqual(result['version'], 1)
        self.db.commit.assert_not_called()

    def test_authorized_attachment_scans_before_storage(self):
        self.service.message = Mock(return_value={'id':'message', 'conversation_id':'conversation', 'author_id':'user', 'deleted_at':None})
        events = []
        self.db.execute.side_effect = lambda *args: events.append('database_write')
        with patch.object(server, 'scan_upload', side_effect=lambda *args: events.append('scan')):
            result = self.service.post('/api/messages/message/attachments', self.data)
        self.assertEqual(events[0], 'scan')
        self.assertEqual(result['filename'], 'file.txt')
        self.db.commit.assert_not_called()


class AssistantConfigurationSecurityRegressionTests(unittest.TestCase):
    def test_invalid_provider_is_separate_from_valid_other_mode_and_offline(self):
        invalid = ('https://[broken', 'https://example.test:bad/chat',
                   'https://secret:password@example.test/chat', 'http://remote.example/chat',
                   'https://example.test/chat?key=secret', 'https://example.test/\nsecret')
        for endpoint in invalid:
            with self.subTest(endpoint=endpoint), patch.dict(os.environ, {
                    'NEXUS_AI_ENDPOINT':endpoint, 'NEXUS_AI_MODEL':'bad', 'NEXUS_AI_API_KEY':'secret-key',
                    'NEXUS_LOCAL_AI_ENDPOINT':'http://127.0.0.1:11434/v1/chat/completions', 'NEXUS_LOCAL_AI_MODEL':'local'}, clear=True):
                status = ai_gateway.status()
                self.assertTrue(status['modes']['offline']['configured'])
                self.assertTrue(status['modes']['local']['configured'])
                self.assertFalse(status['modes']['external']['configured'])
                self.assertNotIn('secret', json.dumps(status))
                self.assertNotIn('endpoint', json.dumps(status))
                with patch.object(ai_gateway, 'build_opener') as network:
                    with self.assertRaises(ai_gateway.ProviderError):
                        ai_gateway.generate([], 'Summarize', 'external')
                    network.assert_not_called()

    def test_invalid_local_does_not_disable_external(self):
        with patch.dict(os.environ, {'NEXUS_LOCAL_AI_ENDPOINT':'https://[broken', 'NEXUS_LOCAL_AI_MODEL':'bad',
                                    'NEXUS_AI_ENDPOINT':'https://provider.example/chat', 'NEXUS_AI_MODEL':'external'}, clear=True):
            status = ai_gateway.status()
        self.assertFalse(status['modes']['local']['configured'])
        self.assertTrue(status['modes']['external']['configured'])

    def test_offline_http_dispatch_still_works_with_malformed_providers(self):
        # Real dispatch/status/extractor; mocked identity/service/DB only.
        handler = server.Handler.__new__(server.Handler)
        handler.path = '/api/assistant'
        handler.command = 'POST'
        handler.client_address = ('127.0.0.1', 12345)
        handler.headers = Message()
        handler.headers['Host'] = 'localhost'
        handler.body = Mock(return_value={'conversation_id':'conversation', 'action':'summary', 'mode':'offline'})
        handler.identity = Mock(return_value={'org_id':'org', 'user_id':'user', 'role':'member'})
        handler.reply = Mock()
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (0,)
        connection = MagicMock()
        connection.__enter__.return_value = db
        service = Mock()
        service.get.return_value = [{'id':'m1', 'author_name':'Person', 'body':'Please review.', 'deleted_at':None}]
        with patch.dict(os.environ, {'NEXUS_AI_ENDPOINT':'https://[broken', 'NEXUS_LOCAL_AI_ENDPOINT':'https://[broken'}, clear=True), \
                patch.object(server, 'connect_db', return_value=connection), \
                patch.object(server, 'Service', return_value=service), \
                patch.object(server, 'rate_allow', return_value=True), \
                patch.object(ai_gateway, 'build_opener', side_effect=AssertionError('Offline attempted network')):
            handler.dispatch()
        response = handler.reply.call_args.args[0]
        self.assertIn('[m1]', response['text'])
        self.assertEqual(response['mode'], 'offline')
        self.assertFalse(response['generated'])


if __name__ == '__main__':
    unittest.main()
