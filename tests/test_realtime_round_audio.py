import tempfile
import time
import unittest
import wave
from pathlib import Path

from tests.test_result_audio import IntegratedSoundPage, SoundPlayer, pump, snapshot


class RoundAudioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(pump, 120)
        self.clip = str(Path(temp.name) / 'silent.wav')
        with wave.open(self.clip, 'wb') as stream:
            stream.setparams((1, 2, 8000, 0, 'NONE', ''))
            stream.writeframes(b'\0\0' * 64000)
        self.page = IntegratedSoundPage()
        self.page._runtime_events = [
            dict(event='awp_result', sound=self.clip, miss_sound=self.clip),
            dict(event='player_death', sound=self.clip),
            dict(event='kill', sound=self.clip)]
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page._result_audio.reset)
        self.player = self.page.sound_player
        self.addCleanup(self.release, self.player)
        self.send = self.page.process_game_state
        self.send(snapshot(5))

    @staticmethod
    def release(player):
        for info in list(player._players):
            player.stop_channel(info['channel'])

    def only(self):
        self.assertEqual(len(self.player._players), 1)
        return self.player._players[0]['player']

    def paired(self):
        self.assertCountEqual([p['channel'] for p in self.player._players], ['awp_kill', 'kill'])
        return tuple(next(p['player'] for p in self.player._players if p['channel'] == name)
                     for name in ('awp_kill', 'kill'))

    def test_misses_do_not_restart_or_extend_the_first_clip(self):
        self.page._runtime_events[0]['miss_duration'] = .85
        self.send(snapshot(4))
        pump(520)
        first = self.only()
        self.send(snapshot(3))
        pump(520)
        self.assertIs(self.only(), first)
        pump(450)
        self.assertFalse(self.player._players)

    def test_opposite_results_replace_each_other_but_repeat_kill_keeps_playing(self):
        self.send(snapshot(4))
        pump(520)
        miss = self.only()
        self.send(snapshot(3, 1))
        kill, first = self.paired()
        self.assertIsNot(kill, miss)
        self.send(snapshot(2, 2))
        continued, second = self.paired()
        self.assertIs(continued, kill)
        self.assertIsNot(first, second)
        self.assertEqual(self.page.round_kills, 2)
        self.send(snapshot(1, 2))
        pump(520)
        self.assertIsNot(self.only(), kill)

    def test_awp_duration_does_not_stop_global_clip(self):
        self.page._runtime_events[0]['duration'] = .18
        self.send(snapshot(4, 1))
        _, ordinary = self.paired()
        pump(480)
        self.assertIs(self.only(), ordinary)

    def test_awp_global_pair_stops_on_external_takeover(self):
        self.send(snapshot(4, 1))
        self.paired()
        self.player.stop_channel('kill')
        self.assertFalse(self.player._players)

    def test_final_awp_pair_continues_until_next_round(self):
        self.send(dict(snapshot(4, 1), round={'phase': 'over'}))
        pair = self.paired()
        pump(450)
        self.send(dict(snapshot(4, 1), round={'phase': 'over'}))
        self.assertEqual(pair, self.paired())
        self.send(dict(snapshot(5, 1), round={'phase': 'freezetime'}))
        self.assertFalse(self.player._players)

    def test_ordinary_kill_interrupts_miss_and_keeps_normal_streak_behavior(self):
        self.send(snapshot(4))
        pump(520)
        miss = self.only()
        self.send(snapshot(4, 1))
        ordinary = self.only()
        self.assertIsNot(ordinary, miss)
        self.send(snapshot(4, 2))
        self.assertIsNot(self.only(), ordinary)

    def test_final_kill_survives_immediate_round_fade_until_freeze(self):
        self.send(snapshot(5, 1))
        kill = self.only()
        self.send(dict(snapshot(5, 1), round={'phase': 'over'}))
        pump(450)
        self.assertIs(self.only(), kill)
        pump(2100)
        self.assertIs(self.only(), kill)
        self.send(dict(snapshot(5, 1), round={'phase': 'freezetime'}))
        self.assertFalse(self.player._players)

    def test_new_round_cancels_final_kill(self):
        self.send(dict(snapshot(5, 1), round={'phase': 'over'}))
        self.only()
        self.send(dict(snapshot(5, 1), round={'phase': 'freezetime'}))
        self.assertFalse(self.player._players)

    def test_over_fades_once_does_not_mute_preview_or_replay_late_results(self):
        preview = SoundPlayer()
        self.addCleanup(self.release, preview)
        preview.play_sound(self.clip, 60, channel='preview')
        for channel in ('weapon', 'death', 'grenade', 'kill'):
            self.player.play_sound(self.clip, 80, channel=channel)
        pump(100)
        self.send(snapshot(4))
        self.assertTrue(self.page._result_audio.timer.isActive())
        over = dict(snapshot(4, 1, health=0, deaths=1), round={'phase': 'over'})
        self.send(over)
        pump(140)
        self.assertEqual(len(self.player._players), 4)
        for info in self.player._players:
            self.assertTrue(0 < info['audio_output'].volume() < .79)
        self.send(over)
        pump(220)
        self.assertFalse(self.player._players)
        self.send(dict(snapshot(3, 2), round={}))
        pump(160)
        self.assertFalse(self.player._players)
        self.assertAlmostEqual(preview._players[0]['audio_output'].volume(), .6, places=4)

    def test_freeze_cancels_residual_audio_once_and_allows_next_round(self):
        self.player.play_sound(self.clip, channel='weapon')
        self.send(snapshot(4))
        freeze = dict(snapshot(5, 1), round={'phase': 'freezetime'})
        self.send(freeze)
        self.assertFalse(self.player._players)
        self.assertFalse(self.page._result_audio.timer.isActive())
        self.player.play_sound(self.clip, channel='weapon')
        self.send(freeze)
        self.only()
        self.send(snapshot(5, 1))
        self.send(snapshot(4, 2))
        self.assertCountEqual([p['channel'] for p in self.player._players], ['weapon', 'awp_kill', 'kill'])

    def test_final_death_is_audible_once_then_fades_even_if_round_advances(self):
        over = dict(snapshot(5, health=0, deaths=1), round={'phase': 'over'})
        over['map']['round'] = 2
        self.send(over)
        first = self.only()
        self.send(over)
        self.assertIs(self.only(), first)
        pump(400)
        self.assertFalse(self.player._players)

    def test_delayed_first_animation_frame_does_not_extend_round_audio(self):
        self.player.play_sound(self.clip, channel='death')
        pump(80)
        self.send(dict(snapshot(5), round={'phase': 'over'}))
        self.only()
        time.sleep(.34)  # The GUI cannot deliver the first animation tick in time.
        pump(40)
        self.assertFalse(self.player._players)

    def test_gameover_blocks_new_events_and_exit_interrupts_fade(self):
        self.send(snapshot(4))
        data = snapshot(4, 1)
        data['map']['phase'] = 'gameover'
        self.send(data)
        self.assertFalse(self.player._players)
        self.assertFalse(self.page._result_audio.timer.isActive())
        self.send({})
        self.send(snapshot(5))
        self.send(snapshot(4, 1))
        self.paired()
        self.send(dict(snapshot(4, 1), round={'phase': 'over'}))
        self.send({})
        self.assertFalse(self.player._players)

    def test_missed_phase_change_and_map_switch_stop_old_clip(self):
        self.send(snapshot(4, 1))
        self.paired()
        data = snapshot(5, 2)
        data['map']['round'] = 2
        self.send(data)
        self.assertFalse(self.player._players)
        self.player.play_sound(self.clip, channel='death')
        data['map']['name'] = 'new_map'
        self.send(data)
        self.assertFalse(self.player._players)

    def test_lost_heartbeat_stops_audio_and_reconnect_only_baselines(self):
        self.send(snapshot(4, 1))
        self.paired()
        pump(5300)
        self.assertFalse(self.player._players)
        self.send(snapshot(3, 3))
        self.assertFalse(self.player._players)
