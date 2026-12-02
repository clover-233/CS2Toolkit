"""Real Qt players and settings; the endpoint boundary is isolated from hardware."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QObject, QCoreApplication, QEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QApplication, QWidget

from test_audio_output_manager import Devices
from app.logic.config_manager import ConfigManager

APP = QApplication.instance() or QApplication([])


class EndpointOutput(QAudioOutput):
    """Intercept the OS endpoint boundary, while retaining the real Qt output API."""
    def setDevice(self, device):
        self.routed_id = bytes(device.id())


class AudioOutputIntegrationTests(unittest.TestCase):
    def setUp(self):
        from app.logic import audio_output_manager as api
        self.api = api
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = self.temp.name
        class IsolatedConfig(ConfigManager):
            def _resolve_work_dir(self, name): return root
            def _migrate_legacy_work_dir(self): pass
        self.config = IsolatedConfig()
        self.devices = Devices()
        self.manager = api.AudioOutputManager(self.config, devices=self.devices,
                                               output_factory=EndpointOutput)
        self.addCleanup(self.manager.deleteLater)
        replacement = patch.object(api, '_manager', self.manager)
        replacement.start()
        self.addCleanup(replacement.stop)
        # Playback is suppressed; routing tests do not need decoder/file access.
        playback = patch.object(QMediaPlayer, 'play')
        playback.start()
        self.addCleanup(playback.stop)
        self.manager.select_device('AGhlYWRzZXT/')
        self.parent = QWidget()
        self.parent.config_manager = self.config
        self.addCleanup(self.parent.deleteLater)

    def tearDown(self):
        self.doCleanups()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def assert_routes(self, outputs):
        for output in outputs:
            self.assertEqual(getattr(output, 'routed_id', None), b'\x00headset\xff')
        self.manager.select_device('')
        for output in outputs:
            self.assertEqual(output.routed_id, b'speaker')

    def test_music_box_routes_both_channels_and_preserves_fade_targets(self):
        from app.logic.music_box_player import MusicBoxPlayer
        player = MusicBoxPlayer(self.parent)
        player.outputs[0].setVolume(.25)
        player.outputs[1].setVolume(.61)
        self.assert_routes(player.outputs)
        self.assertAlmostEqual(player.outputs[0].volume(), .25)
        self.assertAlmostEqual(player.outputs[1].volume(), .61, places=5)
        for index, fade in enumerate(player.fades):
            self.assertIs(fade.targetObject(), player.outputs[index])

    def test_sound_player_routes_new_sounds_without_changing_volume(self):
        from app.logic.sound_player import SoundPlayer
        path = Path(self.temp.name) / 'inert.wav'
        path.write_bytes(b'')
        player = SoundPlayer()
        def cleanup():
            for item in player._players:
                item['player'].stop()
                item['player'].deleteLater()
                item['audio_output'].deleteLater()
        self.addCleanup(cleanup)
        # Windows may keep an asynchronously opened source locked until deferred
        # decoder destruction. This test checks routing, not media decoding.
        with patch.object(QMediaPlayer, 'setSource'):
            player.play_sound(str(path), 42)
        output = player._players[0]['audio_output']
        self.assert_routes([output])
        self.assertAlmostEqual(output.volume(), .42, places=5)

    def test_visual_videos_share_routing_and_kill_preview_remains_silent(self):
        from app.logic.visual_handler import OverlayWindow
        overlay = OverlayWindow()
        self.addCleanup(overlay.deleteLater)
        self.addCleanup(overlay.close)
        self.assert_routes([overlay.audio_output, overlay.kill_audio_output])
        self.assertEqual(overlay.kill_audio_output.volume(), 0)

    def test_go_pet_video_shares_routing_and_remains_silent(self):
        from app.ui.go_pet_overlay import _BasePetWindow
        pet = _BasePetWindow()
        self.addCleanup(pet.deleteLater)
        self.assert_routes([pet.pet_audio_output])
        self.assertEqual(pet.pet_audio_output.volume(), 0)

    def test_screen_preview_routes_its_muted_output(self):
        from app.ui.kill_icon_screen_preview import KillIconScreenPreview
        preview = KillIconScreenPreview()
        self.addCleanup(preview.deleteLater)
        self.assert_routes([preview._audio])
        self.assertEqual(preview._audio.volume(), 0)

    def test_builtin_sound_preview_shares_routing(self):
        from app.ui.builtin_media_dialog import BuiltinMediaDialog
        entry = {'name': 'fixture', 'style': 'fixture', 'file': 'inert.wav'}
        with patch('app.ui.builtin_media_dialog.catalog_choices', return_value=[entry]):
            dialog = BuiltinMediaDialog('sound', self.parent, library_root=self.temp.name)
        self.addCleanup(dialog.deleteLater)
        with patch('app.ui.builtin_media_dialog.media_path', return_value=Path(self.temp.name) / 'inert.wav'):
            dialog._preview()
        self.assert_routes([dialog.audio_output])
        self.assertEqual(dialog.audio_output.volume(), .5)

    def settings(self):
        from app.ui.pages.setting_page import SettingPage
        page = SettingPage(self.parent)
        self.assertTrue(hasattr(page, 'audioOutputCard'), 'Settings has no audio output device selector')
        return page

    def test_settings_selection_reroutes_existing_music_and_survives_hotplug(self):
        from app.logic.music_box_player import MusicBoxPlayer
        player = MusicBoxPlayer(self.parent)
        page = self.settings()
        combo = page.audioOutputCard.comboBox
        self.assertEqual(combo.currentData(), 'AGhlYWRzZXT/')
        self.devices.items = [self.devices.speakers]
        self.devices.audioOutputsChanged.emit()
        self.assertEqual(combo.currentData(), 'AGhlYWRzZXT/')
        self.assertIn('不可用', combo.currentText())
        self.assertEqual(self.config.get('audio_output_device'), 'AGhlYWRzZXT/')
        self.assertEqual(player.outputs[0].routed_id, b'speaker')
        self.devices.items.append(self.devices.headset)
        self.devices.audioOutputsChanged.emit()
        self.assertEqual(combo.currentText(), 'Headset')
        self.assertEqual(player.outputs[0].routed_id, b'\x00headset\xff')
        combo.setCurrentIndex(0)
        self.assertEqual(self.config.get('audio_output_device'), '')
        self.assertEqual(player.outputs[0].routed_id, b'speaker')

    def test_settings_default_and_reset_do_not_persist_refresh_side_effects(self):
        self.manager.select_device('')
        page = self.settings()
        combo = page.audioOutputCard.comboBox
        self.assertEqual(combo.currentIndex(), 0)
        combo.setCurrentIndex(2)
        self.assertEqual(self.config.get('audio_output_device'), 'AGhlYWRzZXT/')
        self.config.reset_all()
        self.assertEqual(combo.currentIndex(), 0)
        self.assertEqual(self.config.get('audio_output_device'), '')

    def test_main_window_configures_saved_endpoint_before_player_construction(self):
        from app.main_window import CS2Tool
        self.manager.configure(None)
        observed = []
        class StartupProbe(Exception): pass
        def before_resources(window):
            self.addCleanup(window.deleteLater)
            output = self.api.create_audio_output(window)
            observed.append(output.routed_id)
            raise StartupProbe()
        with patch('app.main_window.ConfigManager', return_value=self.config), \
                patch('app.main_window.pet3d_models.configure_models_root'), \
                patch.object(CS2Tool, '_configure_builtin_resources', before_resources):
            with self.assertRaises(StartupProbe):
                CS2Tool()
        self.assertEqual(observed, [b'\x00headset\xff'])

    def test_long_device_name_fits_narrow_settings_and_remains_available_in_tooltip(self):
        self.devices.headset.name = '4 - ZQ27F210P (3- AMD High Definition Audio Device)'
        page = self.settings()
        card = page.audioOutputCard
        card.ensurePolished()
        self.assertLessEqual(card.minimumSizeHint().width(), 660)
        self.assertIn(self.devices.headset.name, card.comboBox.toolTip())


if __name__ == '__main__':
    unittest.main()
