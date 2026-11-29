import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_update_controller as controller_fixture
import test_update_releases as release_fixture
from app.updates.releases import Release


class ReleaseDiagnosticsTests(unittest.TestCase):
    setUp = release_fixture.ReleaseClientTests.setUp
    release = release_fixture.ReleaseClientTests.release

    def test_source_error_records_phase_http_status_reason_and_redacted_request(self):
        events = []
        self.client.diagnostic = lambda event, detail: events.append((event, detail))
        self.routes['/gitee'] = (503, b'unavailable')
        self.routes['/github'] = (200, [self.release('github')])
        self.assertEqual(next(self.client.candidates('1.6.0')).source, 'github')
        error = self.client.errors[0]
        self.assertEqual(error.get('stage'), 'release_list')
        self.assertEqual(error.get('http_status'), 503)
        self.assertTrue(error.get('message'))
        self.assertTrue(any(event == 'source_error' for event, _ in events))

    def test_empty_source_has_an_explicit_skip_reason(self):
        events = []
        self.client.diagnostic = lambda event, detail: events.append((event, detail))
        self.routes['/gitee'] = (200, [])
        self.routes['/github'] = (200, [self.release('github')])
        next(self.client.candidates('1.6.0'))
        self.assertTrue(any(event == 'source_skip' and detail.get('source') == 'gitee'
                            and detail.get('reason') == 'no_applicable_package' for event, detail in events))


class ControllerFailureDiagnosticsTests(unittest.TestCase):
    setUp = controller_fixture.UpdateControllerTests.setUp
    check = controller_fixture.UpdateControllerTests.check

    def test_newer_download_failure_cannot_be_hidden_by_old_current_fallback(self):
        for path in self.built.iterdir():
            target = self.install / ('UserAlias.exe' if path.name == 'Official.exe' else path.name)
            target.write_bytes(path.read_bytes())
        (self.cache/'installed.json').write_text(json.dumps({'archive_sha256':self.release.sha256,
                                                          'build_id':self.manifest['build_id']}))
        newer = Release('github','1.6.3','CS2Toolkit.zip','https://example.com/file?token=fake-token','a'*64)
        old = self.release
        class Client:
            errors = []
            def candidates(inner, current):
                yield newer
                yield old
            def download(*args): raise TimeoutError('download timed out')
            def close(inner): pass
        self.updater.client_factory = Client
        self.check()
        state, detail = self.states[-1]
        self.assertEqual(state, 'failed')
        self.assertEqual(detail.get('version'), '1.6.3')
        self.assertEqual(detail['sources'][0]['error'], 'TimeoutError')
        self.assertEqual(detail['sources'][0]['stage'], 'download')
        self.assertNotIn('fake-token', json.dumps(detail))

    def test_archive_error_records_verification_stage(self):
        with patch('app.updates.controller.extract_verified_archive', side_effect=ValueError('damaged manifest')):
            self.check()
        fallback = next(detail for state, detail in self.states if state == 'fallback')
        self.assertEqual(fallback.get('stage'), 'verify_archive')
        self.assertIn('damaged manifest', fallback.get('message', ''))

    def test_plan_error_records_prepare_install_stage(self):
        with patch('app.updates.controller.create_install_plan', side_effect=PermissionError('denied')):
            self.check()
        fallback = next(detail for state, detail in self.states if state == 'fallback')
        self.assertEqual(fallback.get('stage'), 'prepare_install')
        self.assertEqual(fallback.get('error'), 'PermissionError')

    def test_failed_newer_recheck_does_not_install_previous_ready_plan(self):
        self.check()
        self.assertIsNotNone(self.updater._ready_plan)
        newer = Release('github','1.6.3','CS2Toolkit.zip','https://example.com/new','a'*64)
        class Client:
            errors = []
            def candidates(inner, current): yield newer
            def download(*args): raise TimeoutError('download timed out')
            def close(inner): pass
        self.updater.client_factory = Client
        self.states.clear()
        self.check()
        self.assertEqual(self.states[-1][0], 'failed')
        with patch('app.updates.controller.launch_install') as launch:
            self.updater.shutdown()
        launch.assert_not_called()

    def test_previous_install_failure_is_visible_and_deduplicated_on_next_launch(self):
        (self.cache/'install-result.json').write_text(json.dumps({'status':'failed','message':'locked runtime'}))
        self.check()
        failures = [detail for state, detail in self.states if state == 'install_failed']
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]['stage'], 'install')
        self.assertIn('locked runtime', failures[0]['message'])
        self.states.clear()
        self.check()
        self.assertFalse(any(state == 'install_failed' for state, _ in self.states))

    def test_failed_helper_launch_keeps_pending_and_records_failure_for_restart(self):
        self.check()
        with patch('app.updates.controller.launch_install', side_effect=PermissionError('helper blocked')):
            self.updater.shutdown()
        result = json.loads((self.cache/'install-result.json').read_text())
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['stage'], 'launch_install')
        self.assertIn('helper blocked', result['message'])
        self.assertTrue((self.cache/'pending.json').exists())
