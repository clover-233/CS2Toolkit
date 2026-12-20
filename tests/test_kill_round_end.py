import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from tests.test_result_audio import IntegratedSoundPage, snapshot


class RoundEndKillTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clips = [str(Path(folder.name, f'{i}.wav')) for i in range(1, 6)]
        for clip in self.clips:
            Path(clip).touch()
        self.page = IntegratedSoundPage()
        self.addCleanup(self.page.deleteLater)
        self.page.sound_player = Mock()
        self.play = self.page.sound_player.play_sound
        self.page._runtime_events = [dict(event='kill', is_advanced=True, master_volume=50,
                                          sounds_1_5=[dict(path=p, volume=80) for p in self.clips])]
        self.send = self.page.process_game_state
        self.send(self.packet(0, 'freezetime'))
        for n in range(5):
            self.send(self.packet(n))
        self.assertEqual([c.args[0] for c in self.play.call_args_list], self.clips[:4])
        self.play.reset_mock()

    @staticmethod
    def packet(n, phase='live'):
        data = snapshot(30 - n, 12 + n, name='weapon_ak47')
        data['round']['phase'] = phase
        if phase == 'over':
            data['map']['round'] += 1
        return data

    def test_fifth_in_over_packet_and_repeat(self):
        self.send(self.packet(5, 'over'))
        self.send(self.packet(5, 'over'))
        self.play.assert_called_once_with(self.clips[4], 40, channel='kill')
        self.assertEqual(self.page.round_kills, 0)

    def test_first_kill_can_end_round_and_match(self):
        self.send(self.packet(4, 'freezetime'))
        self.send(self.packet(4))
        packet = self.packet(5, 'over')
        packet['map']['phase'] = 'gameover'
        self.send(packet)
        self.send(packet)
        self.play.assert_called_once_with(self.clips[0], 40, channel='kill')

    def test_dead_or_spectating_players_cannot_supply_last_kill(self):
        packet = self.packet(5, 'over')
        packet['player']['state']['health'] = 0
        self.send(packet)
        self.play.assert_not_called()

    def test_final_awp_result_and_global_fifth_play_once(self):
        self.page._runtime_events = self.page._runtime_events + [
            dict(event='awp_result', sound=self.clips[0], volume=20)]
        self.send(snapshot(5, 16))
        self.send(dict(snapshot(4, 17), round={'phase': 'over'}))
        self.assertEqual(self.play.call_args_list, [
            call(self.clips[0], 20, channel='awp_kill', duration=0),
            call(self.clips[4], 40, channel='kill')])

    def test_delayed_fifth_after_first_over_packet(self):
        self.send(self.packet(4, 'over'))
        self.play.assert_not_called()
        self.send(self.packet(5, 'over'))
        self.play.assert_called_once_with(self.clips[4], 40, channel='kill')

    def test_live_fifth_not_replayed_or_carried_to_next_round(self):
        self.send(self.packet(5))
        self.send(self.packet(5, 'over'))
        self.play.assert_called_once_with(self.clips[4], 40, channel='kill')
        self.send(self.packet(5, 'freezetime'))
        self.send(self.packet(6))
        self.play.assert_called_with(self.clips[0], 40, channel='kill')
        self.assertEqual(self.page.round_kills, 1)

    def test_foreign_or_late_kill_not_accepted(self):
        packet = self.packet(5, 'over')
        packet['player']['steamid'] = 'other'
        self.send(packet)
        with patch('app.ui.integrated_sound_page.time.monotonic', return_value=10**12):
            self.send(self.packet(5, 'over'))
        self.play.assert_not_called()

    def test_partial_stats_cannot_start_a_false_streak(self):
        packet = self.packet(4)
        packet['player'].pop('match_stats')
        self.send(packet)
        self.send(self.packet(4, 'over'))
        self.play.assert_not_called()

    def test_end_headshot_respects_override(self):
        self.page._runtime_events.append(dict(event='headshot', sound=self.clips[0], volume=64))
        packet = self.packet(5, 'over')
        packet['player']['state']['round_killhs'] = 1
        self.send(packet)
        self.play.assert_called_once_with(self.clips[0], 64, channel='kill')
