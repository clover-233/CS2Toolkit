import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import importlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

APP = QApplication.instance() or QApplication([])


class KillConfirmProtocolTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.killconfirm_bridge'),
                             'KillConfirm binding interface is missing')
        self.api = importlib.import_module('app.logic.killconfirm_bridge')
        directory = tempfile.TemporaryDirectory(prefix='kc-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.game = self.root / 'game-root'
        self.cfg_dir = self.game / 'game/csgo/cfg'
        self.cfg_dir.mkdir(parents=True)
        self.state = self.root / 'LocalState'
        self.state.mkdir()
        self.token = 'abcdef0123456789' * 4
        (self.state / 'service-auth-token.txt').write_text(self.token, encoding='utf-8')
        self.requests = []
        self.health_service = 'kill-confirm-gamebar'
        self.status = 200
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                owner.requests.append((self.command, self.path, self.headers.get('x-killconfirm-token')))
                status = owner.status
                if self.headers.get('x-killconfirm-token') != owner.token:
                    status = 401
                body = {'/health': {'ok': True, 'service': owner.health_service},
                        '/port': {'port': owner.port},
                        '/gsi-status': {'posts': 2, 'parse_errors': 0, 'last_post_age_ms': 10}}.get(self.path, {})
                self.send_response(status)
                if status == 302:
                    self.send_header('Location', '/unexpected')
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cfg = self.cfg_dir / 'gamestate_integration_killconfirm.cfg'
        self.cfg.write_text(self.cfg_text(), encoding='utf-8')

    def cfg_text(self):
        return '''"KillConfirmGameBar" {
          "uri" "http://127.0.0.1:%d/"
          "auth" { "token" "killconfirm" }
          "data" { "provider" "1" "map" "1" "round" "1" "bomb" "1"
          "player_id" "1" "player_state" "1" "player_weapons" "1" "player_match_stats" "1" }
        }''' % self.port

    def probe(self, port=None, toolkit_port=3000):
        return self.api.probe_binding(port or self.port, self.state, self.game, toolkit_port)

    def test_authenticated_read_only_probe_reuses_existing_cfg_without_writes(self):
        before = self.cfg.read_bytes()
        result = self.probe()
        self.assertEqual(result['port'], self.port)
        self.assertEqual(result['gsi_posts'], 2)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertEqual([path for _, path, _ in self.requests], ['/health', '/port', '/gsi-status'])
        self.assertTrue(all(method == 'GET' and token == self.token for method, _, token in self.requests))
        self.assertNotIn(self.token, json.dumps(result))

    def test_rejects_toolkit_port_before_connecting(self):
        with self.assertRaises(self.api.BindingError):
            self.probe(toolkit_port=self.port)
        self.assertEqual(self.requests, [])

    def test_duplicate_native_gsi_cfg_is_rejected_instead_of_forwarding_twice(self):
        (self.cfg_dir / 'gamestate_integration_duplicate.cfg').write_text(self.cfg_text(), encoding='utf-8')
        with self.assertRaises(self.api.BindingError):
            self.probe()

    def test_unrelated_cfg_and_comment_uri_are_not_duplicates(self):
        text = '// "uri" "http://127.0.0.1:%d/"\n"Other" { "uri" "http://127.0.0.1:55599/" }' % self.port
        (self.cfg_dir / 'gamestate_integration_other.cfg').write_text(text, encoding='utf-8')
        self.assertEqual(self.probe()['port'], self.port)

    def test_missing_or_insufficient_gsi_configuration_is_rejected(self):
        self.cfg.write_text(self.cfg_text().replace('"player_state" "1"', '"player_state" "0"'), encoding='utf-8')
        with self.assertRaises(self.api.BindingError):
            self.probe()
        self.cfg.unlink()
        with self.assertRaises(self.api.BindingError):
            self.probe()

    def test_wrong_service_auth_failure_and_redirect_cannot_bind(self):
        self.health_service = 'unrelated-service'
        with self.assertRaises(self.api.BindingError):
            self.probe()
        self.health_service = 'kill-confirm-gamebar'
        for status in (401, 302, 500):
            with self.subTest(status=status):
                self.status = status
                self.requests.clear()
                with self.assertRaises(self.api.BindingError):
                    self.probe()
                self.assertNotIn('/unexpected', [path for _, path, _ in self.requests])

    def test_bad_token_and_invalid_port_are_rejected_without_network(self):
        (self.state / 'service-auth-token.txt').write_text('not-a-control-token', encoding='utf-8')
        for port in (True, 0, 65536, '10087'):
            with self.subTest(port=port), self.assertRaises(self.api.BindingError):
                self.api.probe_binding(port, self.state, self.game, 3000)
        with self.assertRaises(self.api.BindingError):
            self.probe()
        self.assertEqual(self.requests, [])


class KillConfirmAsyncTests(unittest.TestCase):
    setUp = KillConfirmProtocolTests.setUp
    cfg_text = KillConfirmProtocolTests.cfg_text

    def bridge(self):
        from app.logic.config_manager import ConfigManager
        config = ConfigManager.__new__(ConfigManager)
        config.work_dir = str(self.root)
        config.presets_file = str(self.root / 'preconfig.json')
        config.config = {'steam_path': str(self.game)}
        bridge = self.api.KillConfirmBridge(config, lambda: 3000)
        config.killconfirm_bridge = bridge
        self.addCleanup(bridge.close)
        return config, bridge

    def wait(self, bridge):
        deadline = time.monotonic() + 5
        while bridge.busy and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(bridge.busy)

    def test_check_is_read_only_bind_saves_no_token_and_running_service_blocks_unbind(self):
        config, bridge = self.bridge()
        bridge.request('check', self.port, str(self.state), str(self.game)); self.wait(bridge)
        self.assertFalse(self.api.owns_kills(config))
        bridge.request('bind', self.port, str(self.state), str(self.game)); self.wait(bridge)
        self.assertTrue(self.api.owns_kills(config))
        self.assertNotIn(self.token, json.dumps(config.config))
        bridge.request('unbind'); self.wait(bridge)
        self.assertTrue(self.api.owns_kills(config))
        self.assertIn('完全退出', bridge.status)
        with patch('app.logic.killconfirm_bridge.external_port_open', return_value=False):
            bridge.request('unbind'); self.wait(bridge)
        self.assertFalse(self.api.owns_kills(config))

    def test_cancel_and_exit_cannot_apply_a_late_worker_result(self):
        for close in (False, True):
            with self.subTest(close=close):
                config, bridge = self.bridge()
                started, release, ended = threading.Event(), threading.Event(), threading.Event()
                def slow(*args):
                    started.set(); release.wait(2); ended.set()
                    return {'protocol': self.api.PROTOCOL, 'port': self.port, 'state_dir': str(self.state), 'gsi_posts': 0}
                with patch('app.logic.killconfirm_bridge.probe_binding', side_effect=slow):
                    bridge.request('bind', self.port, str(self.state), str(self.game))
                    self.assertTrue(started.wait(1))
                    bridge.close() if close else bridge.cancel()
                    release.set(); self.assertTrue(ended.wait(1)); QTest.qWait(50)
                self.assertFalse(self.api.owns_kills(config))

    def test_network_delay_does_not_block_gui_timer(self):
        from PySide6.QtCore import QTimer
        config, bridge = self.bridge()
        ticks = []
        timer = QTimer(); timer.setInterval(10); timer.timeout.connect(lambda: ticks.append(1)); timer.start()
        def slow(*args):
            time.sleep(.25)
            raise self.api.BindingError('offline')
        try:
            with patch('app.logic.killconfirm_bridge.probe_binding', side_effect=slow):
                bridge.request('bind', self.port, str(self.state), str(self.game)); self.wait(bridge)
            self.assertGreaterEqual(len(ticks), 5)
        finally:
            timer.stop()

    def test_binding_is_excluded_from_export_and_cannot_be_injected_by_import(self):
        import zipfile
        config, bridge = self.bridge()
        bridge.request('bind', self.port, str(self.state), str(self.game)); self.wait(bridge)
        config.set('killconfirm_auto_bind', False)
        original = dict(config.get(self.api.CONFIG_KEY))
        package = self.root / 'profile.zip'
        ok, _ = config.export_config(str(package), 'test', selections={'visual_kill': True})
        self.assertTrue(ok)
        with zipfile.ZipFile(package) as archive:
            exported = json.loads(archive.read('config.json'))
        self.assertNotIn(self.api.CONFIG_KEY, exported)
        self.assertNotIn('killconfirm_auto_bind', exported)
        injected = self.root / 'injected.zip'
        with zipfile.ZipFile(injected, 'w') as archive:
            archive.writestr('.cs2toolkit_profile', '1')
            archive.writestr('config.json', json.dumps({self.api.CONFIG_KEY: {'enabled': False}, 'killconfirm_auto_bind': True}))
        ok, _ = config.import_config(str(injected), {'visual_kill': True})
        self.assertTrue(ok)
        self.assertEqual(config.get(self.api.CONFIG_KEY), original)
        self.assertFalse(config.get('killconfirm_auto_bind'))

    def test_dialog_is_manual_and_does_not_bind_on_open(self):
        from app.ui.killconfirm_binding_dialog import KillConfirmBindingDialog
        config, bridge = self.bridge()
        config.killconfirm_bridge = bridge
        parent = QWidget(); self.addCleanup(parent.deleteLater)
        dialog = KillConfirmBindingDialog(config, parent); self.addCleanup(dialog.deleteLater)
        self.assertFalse(self.api.owns_kills(config))
        dialog.port_spin.setValue(self.port); dialog.state_entry.setText(str(self.state))
        dialog.bind_btn.click(); self.wait(bridge)
        self.assertTrue(self.api.owns_kills(config))
        self.assertTrue(dialog.unbind_btn.isEnabled())
        dialog.close()

    def test_process_offer_once_per_launch_and_never_when_already_bound(self):
        config, bridge = self.bridge()
        offers = []
        self.assertTrue(hasattr(bridge, 'binding_offered'), 'Process-start binding reminder is missing')
        bridge.binding_offered.connect(offers.append)
        for _ in range(4): bridge._poll_process_state(True)
        self.assertEqual(len(offers), 1)
        self.assertFalse(self.api.owns_kills(config))
        bridge._poll_process_state(False); bridge._poll_process_state(True)
        self.assertEqual(len(offers), 2)
        config.set(self.api.CONFIG_KEY, {'enabled': True, 'protocol': self.api.PROTOCOL})
        bridge._poll_process_state(False); bridge._poll_process_state(True)
        self.assertEqual(len(offers), 2)

    def test_opted_in_auto_binding_still_uses_authenticated_validation(self):
        config, bridge = self.bridge()
        config.set('killconfirm_auto_bind', True)
        config.set(self.api.CONFIG_KEY, {'state_dir': str(self.state), 'port': self.port})
        self.assertTrue(hasattr(bridge, '_poll_process_state'), 'Automatic binding is missing')
        bridge._poll_process_state(True); self.wait(bridge)
        self.assertTrue(self.api.owns_kills(config))
        self.assertEqual([path for _, path, _ in self.requests], ['/health', '/port', '/gsi-status'])

    def test_bound_external_port_stays_reserved_while_external_service_is_stopped(self):
        from app.logic.gsi_manager import GSIManager
        config, bridge = self.bridge()
        config.set(self.api.CONFIG_KEY, {'enabled': True, 'protocol': self.api.PROTOCOL, 'port': self.port})
        manager = GSIManager.__new__(GSIManager); manager.config_manager = config
        with patch('app.logic.gsi_manager.socket.socket') as socket:
            socket.return_value.__enter__.return_value.connect_ex.return_value = 1
            self.assertFalse(manager._check_port_available('127.0.0.1', self.port))
            self.assertNotEqual(manager._find_available_port(start_port=self.port), self.port)

    def test_external_exit_restores_local_effects_without_forgetting_binding_or_claiming_port(self):
        config, bridge = self.bridge()
        bridge.request('bind', self.port, str(self.state), str(self.game)); self.wait(bridge)
        self.assertTrue(self.api.owns_kills(config))
        saved = dict(config.get(self.api.CONFIG_KEY))
        bridge._poll_process_state(False)
        self.assertFalse(self.api.owns_kills(config))
        self.assertTrue(self.api.is_bound(config))
        self.assertEqual(self.api.reserved_port(config), self.port)
        self.assertEqual(config.get(self.api.CONFIG_KEY), saved)
        bridge._poll_process_state(True); self.wait(bridge)
        self.assertTrue(self.api.owns_kills(config))

    def test_absent_external_without_local_configuration_changes_nothing(self):
        config, bridge = self.bridge()
        before = dict(config.config)
        bridge._poll_process_state(False)
        self.assertFalse(self.api.owns_kills(config))
        self.assertEqual(config.config, before)

    def test_opting_out_cannot_complete_an_inflight_automatic_bind(self):
        config, bridge = self.bridge()
        config.set('killconfirm_auto_bind', True)
        config.set(self.api.CONFIG_KEY, {'state_dir': str(self.state), 'port': self.port})
        started, release = threading.Event(), threading.Event()
        def slow(*args):
            started.set(); release.wait(2)
            return {'protocol': self.api.PROTOCOL, 'port': self.port, 'state_dir': str(self.state), 'gsi_posts': 0}
        with patch('app.logic.killconfirm_bridge.probe_binding', side_effect=slow):
            bridge.try_auto_bind(); self.assertTrue(started.wait(1))
            config.set('killconfirm_auto_bind', False); release.set(); self.wait(bridge)
        self.assertFalse(self.api.is_bound(config))

    def test_auto_binding_retries_listener_readiness_without_repeated_offers(self):
        config, bridge = self.bridge()
        config.set('killconfirm_auto_bind', True)
        config.set(self.api.CONFIG_KEY, {'state_dir': str(self.state), 'port': self.port})
        offers = []; bridge.binding_offered.connect(offers.append)
        result = {'protocol': self.api.PROTOCOL, 'port': self.port, 'state_dir': str(self.state), 'gsi_posts': 0}
        with patch('app.logic.killconfirm_bridge.probe_binding', side_effect=[self.api.BindingError('starting'), result]) as probe:
            bridge._poll_process_state(True); self.wait(bridge)
            self.assertFalse(self.api.is_bound(config))
            self.assertEqual(offers, [])
            bridge._auto_retry_at = 0
            bridge._poll_process_state(True); self.wait(bridge)
            self.assertTrue(self.api.is_bound(config))
            self.assertEqual(probe.call_count, 2)

    def test_auto_binding_retries_token_discovery_and_stops_on_process_exit(self):
        config, bridge = self.bridge()
        config.set('killconfirm_auto_bind', True)
        (self.state / 'widget_port.txt').write_text(str(self.port), encoding='utf-8')
        offers = []; bridge.binding_offered.connect(offers.append)
        with patch('app.logic.killconfirm_bridge.discover_state_dirs', side_effect=[[], [self.state]]):
            bridge._poll_process_state(True)
            self.assertEqual(offers, [])
            bridge._auto_retry_at = 0; bridge._poll_process_state(True); self.wait(bridge)
        self.assertTrue(self.api.is_bound(config))
        config.set(self.api.CONFIG_KEY, {})
        with patch('app.logic.killconfirm_bridge.discover_state_dirs', return_value=[]):
            bridge.try_auto_bind(); bridge._poll_process_state(False)
            self.assertIsNone(bridge._auto_retry_at)

    def test_failed_config_save_does_not_grant_ownership(self):
        config, bridge = self.bridge()
        result = {'protocol': self.api.PROTOCOL, 'port': self.port, 'state_dir': str(self.state), 'gsi_posts': 0}
        with patch.object(config, 'save_config', side_effect=PermissionError('read-only')):
            bridge._finish(0, 'bind', result, None)
        self.assertFalse(self.api.is_bound(config))
        self.assertIn('保存', bridge.status)


if __name__ == '__main__':
    unittest.main()
