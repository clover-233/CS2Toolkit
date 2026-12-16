import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import wave

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QWidget
from app.logic.sound_player import SoundPlayer
from app.ui.components import EventConfigWidget
from app.ui.event_dialog import AddEventDialog
from app.ui.integrated_sound_page import IntegratedSoundPage
from tests.test_kill_feedback import packet

APP = QApplication.instance() or QApplication([])


def pump(milliseconds):
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def snapshot(ammo, kills=0, *, health=100, deaths=0, state='active', name='weapon_awp'):
    data = packet(kills)
    player = data['player']
    player['weapons']['weapon_0'].update(name=name, ammo_clip=ammo, state=state)
    player['state']['health'] = health
    player['match_stats']['deaths'] = deaths
    return data


class ResultAudioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.kill, self.miss, self.death, self.normal = [
            str(Path(temp.name) / (name + '.wav')) for name in ('击杀', '未击杀', '死亡', '全局')]
        for path in (self.kill, self.miss, self.death, self.normal):
            Path(path).touch()
        self.page = IntegratedSoundPage()
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page._result_audio.reset)
        self.page.sound_player = Mock()
        self.result = dict(event='awp_result', sound=self.kill, duration=.8, volume=70,
                           miss_sound=self.miss, miss_duration=.15, miss_volume=20)
        self.page._runtime_events = [self.result, dict(event='player_death', sound=self.death),
                                     dict(event='kill', sound=self.normal)]
        self.play = self.page.sound_player.play_sound
        self.send = self.page.process_game_state

    def test_one_shot_two_kills_no_duplicate_and_streak_preserved(self):
        self.send(snapshot(5))
        self.send(snapshot(4, 2))
        self.send(snapshot(4, 2))
        self.play.assert_called_once_with(self.kill, 70, channel='awp_kill', duration=.8)
        self.assertEqual(self.page.round_kills, 2)
        self.assertFalse(self.page._result_audio.timer.isActive())

    def test_switch_before_confirmation_and_delayed_kill(self):
        self.send(snapshot(5))
        self.send(snapshot(4, state='holstered'))
        self.play.assert_not_called()
        self.send(snapshot(4, 1, state='holstered'))
        self.play.assert_called_once_with(self.kill, 70, channel='awp_kill', duration=.8)
        self.assertFalse(self.page._result_audio.timer.isActive())

    def test_timeout_works_without_more_gsi_packets(self):
        self.send(snapshot(5))
        self.send(snapshot(4))
        self.send(snapshot(4))
        self.play.assert_not_called()
        pump(520)
        self.play.assert_called_once_with(self.miss, 20, channel='awp_miss', duration=.15)

    def test_death_before_kill_confirmation_clears_timer_and_rearms_on_respawn(self):
        self.send(snapshot(5))
        self.send(snapshot(4))
        self.send(snapshot(4, health=0))
        self.send(snapshot(4, health=0, deaths=1))
        self.send(snapshot(4, health=0, deaths=1))
        self.assertFalse(self.page._result_audio.timer.isActive())
        self.send(snapshot(5, deaths=1))
        self.send(snapshot(5, health=0, deaths=2))
        self.assertEqual(self.play.call_args_list, [call(self.death, 50, channel='death', duration=0)] * 2)

    def test_spectating_round_change_and_reload_cancel_or_ignore(self):
        self.send(snapshot(4))
        self.send(snapshot(5, state='reloading'))
        self.send(snapshot(5))
        spectator = snapshot(4, 1, health=0, deaths=1)
        spectator['player']['steamid'] = 'other'
        self.send(spectator)
        self.send(snapshot(5))
        self.send(snapshot(4))
        changed = snapshot(4)
        changed['map']['round'] = 2
        self.send(changed)
        self.assertFalse(self.page._result_audio.timer.isActive())
        self.play.assert_not_called()

    def test_no_ammo_drop_or_missing_clip_keeps_normal_kill(self):
        self.send(snapshot(5))
        self.send(snapshot(5, 1))
        self.result['sound'] = ''
        self.send(snapshot(4, 2))
        self.assertEqual(self.play.call_args_list, [call(self.normal, 50, channel='kill')] * 2)

    def test_external_kill_ownership(self):
        self.send(snapshot(5))
        with patch('app.ui.integrated_sound_page.owns_kills', return_value=True):
            self.send(snapshot(4, 1))
        self.play.assert_not_called()
        self.assertFalse(self.page._result_audio.timer.isActive())

    def test_profile_preserves_distinct_files_with_same_basename(self):
        from app.logic.config_manager import ConfigManager
        root = Path(self.kill).parent
        for key in ('sound', 'miss_sound'):
            path = root / key / '音效.wav'
            path.parent.mkdir()
            path.write_bytes(key.encode())
            self.result[key] = str(path)
        manager = ConfigManager.__new__(ConfigManager)
        manager.work_dir = str(root)
        manager.presets_file = str(root / 'config.json')
        manager.config = {'gsi_events': [self.result]}
        package = str(root / 'events.zip')
        ok, message = manager.export_config(package, 'test', selections={'gsi': True})
        self.assertTrue(ok, message)
        manager.config = {}
        ok, message = manager.import_config(package, {'gsi': True})
        self.assertTrue(ok, message)
        restored = manager.config['gsi_events'][0]
        for key in ('sound', 'miss_sound'):
            self.assertEqual(Path(restored[key]).read_bytes(), key.encode())
        self.assertEqual((restored['duration'], restored['miss_duration']), (.8, .15))

    def test_editor_list_and_reopen_preserve_both_clips(self):
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        editor = AddEventDialog(parent)
        row = EventConfigWidget(parent)
        editor.set_config(self.result)
        row.set_config(editor.get_config())
        editor.set_config(row.get_config())
        self.assertTrue(editor.weapon_name_input.isHidden())
        self.assertFalse(editor.result_container.isHidden())
        self.assertEqual(editor.get_config()['weapon'], 'weapon_awp')
        for key, value in self.result.items():
            self.assertEqual(editor.get_config()[key], value)
        editor.set_config(dict(event='player_death', sound=self.death))
        row.set_config(editor.get_config())
        self.assertTrue(editor.result_container.isHidden())
        self.assertTrue(row.weapon_name_input.isHidden())
        self.assertEqual(row.get_config()['event'], 'player_death')
        self.assertNotIn('miss_sound', row.get_config())

    def test_duration_limit_isolated_from_other_channels_and_replacements(self):
        with wave.open(self.kill, 'wb') as stream:
            stream.setparams((1, 2, 8000, 0, 'NONE', ''))
            stream.writeframes(b'\0\0' * 24000)
        player = SoundPlayer()
        self.addCleanup(pump, 150)  # Qt releases the file on deferred deletion.
        for channel in ('kill', 'death'):
            self.addCleanup(player.stop_channel, channel)
        player.play_sound(self.kill, 0, channel='death')
        player.play_sound(self.kill, 0, channel='kill', duration=.12)
        pump(480)
        self.assertEqual([p['channel'] for p in player._players if not p['finished']], ['death'])
        player.play_sound(self.kill, 0, channel='kill', duration=.15)
        pump(60)
        player.play_sound(self.kill, 0, channel='kill')
        pump(300)
        self.assertEqual([p['channel'] for p in player._players if not p['finished']], ['death', 'kill'])
