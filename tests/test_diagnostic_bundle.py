import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile


class DiagnosticBundleTests(unittest.TestCase):
    def setUp(self):
        try:
            self.module = importlib.import_module('app.logic.diagnostic_bundle')
        except ModuleNotFoundError:
            self.module = None
        self.assertIsNotNone(self.module, 'A redacted, allowlisted log exporter is required')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.logs = self.root/'logs'
        self.logs.mkdir()
        self.target = self.root/'export.zip'

    def test_export_includes_only_logs_and_safe_update_result(self):
        (self.logs/'flashfix-events.jsonl').write_text(json.dumps({'event':'auto_update_failed','http_status':503}), encoding='utf-8')
        (self.logs/'flashfix-events.jsonl.1').write_text('older events', encoding='utf-8')
        (self.logs/'flashfix-errors.log').write_text('traceback', encoding='utf-8')
        (self.logs/'preconfig.json').write_text('private config', encoding='utf-8')
        (self.logs/'music.mp3').write_bytes(b'private audio')
        cache = self.root/'cache'
        cache.mkdir()
        (cache/'install-result.json').write_text(json.dumps({'status':'failed','message':'locked'}))
        (cache/'install-plan.json').write_text('private paths')
        self.module.export_logs([self.logs], self.target, '1.6.4', cache)
        with zipfile.ZipFile(self.target) as archive:
            self.assertIsNone(archive.testzip())
            names = archive.namelist()
            self.assertTrue(any(n.endswith('flashfix-events.jsonl.1') for n in names))
            self.assertTrue(any(n.endswith('install-result.json') for n in names))
            self.assertFalse(any('preconfig' in n or 'music' in n or 'install-plan' in n for n in names))
            info = json.loads(archive.read('diagnostic-info.json'))
            self.assertEqual(info['version'], '1.6.4')

    def test_export_redacts_json_tokens_player_identity_paths_and_signed_urls(self):
        event = {'event':'auto_update_failed','token':'fake-token-value','steamid':'76561198000000001',
                 'player_name':'fake-player-name', 'local_path':r'C:\Users\Alice\private\tool.exe',
                 'url':'https://user:fake-password@example.com/update.zip?sig=fake-signed-token#secret',
                 'error':'PermissionError','http_status':403}
        (self.logs/'flashfix-events.jsonl').write_text(json.dumps(event), encoding='utf-8')
        (self.logs/'flashfix-errors.log').write_text('Authorization: Bearer fake-bearer-token\nCookie: fake-cookie\nFile "C:\\Users\\Alice\\private\\main.py", line 8\n', encoding='utf-8')
        self.module.export_logs([self.logs], self.target, '1.6.4')
        with zipfile.ZipFile(self.target) as archive:
            text = '\n'.join(archive.read(name).decode('utf-8') for name in archive.namelist())
        for secret in ('fake-token-value','76561198000000001','fake-player-name','Alice',
                       'fake-password','fake-signed-token','fake-bearer-token','fake-cookie'):
            self.assertNotIn(secret, text, secret)
        self.assertIn('PermissionError', text)
        self.assertIn('403', text)

    def test_failed_export_preserves_existing_archive_and_cleans_temporary(self):
        self.target.write_bytes(b'old archive')
        with patch.object(self.module.os, 'replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                self.module.export_logs([self.logs], self.target, '1.6.4')
        self.assertEqual(self.target.read_bytes(), b'old archive')
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['export.zip','logs'])

    def test_exception_details_preserve_error_chain_but_strip_url_secrets(self):
        try:
            try:
                raise TimeoutError('https://user:fake-password@example.com/a?token=fake-query')
            except TimeoutError as cause:
                raise OSError('download failed') from cause
        except OSError as error:
            detail = self.module.error_details(error, stage='download', source='gitee')
        text = json.dumps(detail)
        self.assertIn('TimeoutError', text)
        self.assertIn('download', text)
        self.assertNotIn('fake-password', text)
        self.assertNotIn('fake-query', text)

    def test_plain_text_and_unc_paths_are_redacted(self):
        text = ('Authorization: Basic ZmFrZTpwYXNzd29yZA==\n'
                'context "player_name": "fake-player", "username": "fake-account", "cookie": "fake-cookie"\n'
                r'File "\\private-server\share\Alice\file.exe"' + '\n' +
                r'File "\\?\UNC\private-server\share\Alice\file.exe"')
        safe = self.module.redact_text(text)
        for secret in ('ZmFrZTpwYXNzd29yZA==', 'fake-player', 'fake-account', 'fake-cookie', 'private-server', 'Alice'):
            self.assertNotIn(secret, safe)

    def test_tail_read_discards_partial_json_and_redacts_remaining_text(self):
        data = 'x'*500 + ' "username": "fake-partial-account"\n'
        data += 'context "player_name": "fake-player"\nAuthorization: Basic fake-basic\n'
        (self.logs/'flashfix-events.jsonl').write_text(data, encoding='utf-8')
        with patch.object(self.module, 'MAX_LOG_BYTES', 110):
            self.module.export_logs([self.logs], self.target, '1.6.4')
        with zipfile.ZipFile(self.target) as archive:
            text = '\n'.join(archive.read(name).decode('utf-8') for name in archive.namelist())
        for secret in ('fake-partial-account','fake-player','fake-basic'):
            self.assertNotIn(secret, text)
