import unittest

from app.logic.music_box_events import MusicEventEngine


def packet(phase, *, mode='retakes', number=1, bomb=None, map_phase='live'):
    state = {
        'map': {'name': 'de_dust2', 'mode': mode, 'phase': map_phase, 'round': number},
        'player': {'team': 'CT', 'activity': 'playing', 'state': {'health': 100}},
        'round': {'phase': phase},
    }
    if bomb:
        state['round']['bomb'] = bomb
    return state


class RetakesMusicTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.engine = MusicEventEngine(clock=lambda: self.now, gsi_plant_delay_ms=1875)

    def test_live_edge_plays_once_and_late_confirmation_keeps_original_clock(self):
        engine = self.engine
        for number, delay in enumerate((1.531, 2.184, 1.807), 1):
            self.assertEqual(engine.process(packet('freezetime', number=number)).event, 'freeze_time')
            self.now += 5
            start = self.now
            self.assertEqual(engine.process(packet('live', number=number)).event, 'bomb_planted')
            self.assertFalse(engine.server_bomb_planted)
            self.assertIsNone(engine.confirm_bomb_visual(start))
            self.now += .5
            self.assertIsNone(engine.process(packet('live', number=number)))
            self.now = start + delay
            self.assertIsNone(engine.process(packet('live', number=number, bomb='planted')))
            self.assertTrue(engine.server_bomb_planted)
            self.assertEqual(engine.bomb_deadline, start + 40)
            self.now = start + 30
            self.assertEqual(engine.process(packet('live', number=number)).event, 'bomb_ten_seconds')
            self.assertIsNone(engine.process(packet('live', number=number, bomb='planted')))
            engine.process(packet('over', number=number))
            self.assertIsNone(engine.bomb_deadline)

    def test_real_countdown_corrects_estimate_without_restarting(self):
        self.engine.process(packet('freezetime'))
        self.engine.process(packet('live'))
        self.now += 2
        state = packet('live', bomb='planted')
        state['phase_countdowns'] = {'phase': 'bomb', 'phase_ends_in': '35.5'}
        self.assertIsNone(self.engine.process(state))
        self.assertEqual(self.engine.bomb_deadline, 137.5)
        self.assertFalse(self.engine.bomb_estimated)

    def test_simultaneous_confirmation_does_not_subtract_learned_delay(self):
        self.engine.process(packet('freezetime'))
        self.assertEqual(self.engine.process(packet('live', bomb='planted')).event, 'bomb_planted')
        self.assertEqual(self.engine.bomb_deadline, 140)

    def test_mid_round_join_warmup_and_other_modes_do_not_predict(self):
        self.assertIsNone(self.engine.process(packet('live')))
        self.assertIsNone(self.engine.bomb_deadline)
        for kwargs in ({'map_phase': 'warmup'}, {'mode': 'competitive'}, {'mode': 'deathmatch'}):
            self.engine.process(packet('freezetime', **kwargs))
            self.assertEqual(self.engine.process(packet('live', **kwargs)).event, 'round_start')
            self.assertIsNone(self.engine.bomb_deadline)

    def test_early_round_end_and_disabled_estimates(self):
        self.engine.estimate_timers = False
        self.engine.process(packet('freezetime'))
        self.assertEqual(self.engine.process(packet('live')).event, 'bomb_planted')
        self.assertIsNone(self.engine.bomb_deadline)
        self.engine.process(packet('over'))
        self.engine.process(packet('live', number=2))
        self.assertNotEqual(self.engine.bomb_state, 'planted')
