import unittest
from unittest.mock import patch
from app.logic.music_box_events import MusicEventEngine
import test_music_finish_before_switch as fixture

def packet(mode='deathmatch',phase='live',countdown=None,bomb=None):
    data={'provider':{'steamid':'self'},'player':{'steamid':'self','team':'T','activity':'playing','state':{'health':100}},
          'map':{'name':'de_dust2','mode':mode,'phase':'live','round':1},'round':{'phase':phase}}
    if countdown is not None:data['phase_countdowns']={'phase':'live','phase_ends_in':str(countdown)}
    if bomb:data['round']['bomb']=bomb
    return data

class HudWarningGuardTests(unittest.TestCase):
    def setUp(self):
        self.now=100.;self.engine=MusicEventEngine(clock=lambda:self.now)
        self.engine.process(packet())
    def event(self,**kwargs):
        cue=self.engine.process(packet(**kwargs))
        return cue.event if cue else None
    def test_wrong_277_second_anchor_never_plays_at_actual_five_minutes_remaining(self):
        self.engine.confirm_round_clock(277,self.now)
        self.now+=267
        self.assertNotEqual(self.event(),'round_ten_seconds')
        self.assertIsNone(self.engine.tick())
        self.assertNotIn('round_ten_seconds',self.engine.ten_played)
    def test_bounded_recheck_starts_only_near_deadline(self):
        self.engine.confirm_round_clock(277,self.now)
        self.now=361.;self.assertFalse(self.engine.needs_round_clock_recheck)
        self.now=362.;self.assertTrue(self.engine.needs_round_clock_recheck)
    def test_recheck_can_correct_short_anchor_to_more_than_five_minutes(self):
        self.engine.confirm_round_clock(277,self.now)
        self.now=367.;self.event()
        self.engine.confirm_round_clock(326,self.now)
        self.assertEqual(self.engine.round_deadline,self.now+326)
        self.assertFalse(self.engine.needs_round_clock_recheck)
        self.now+=1;self.assertNotEqual(self.event(),'round_ten_seconds')
    def test_fresh_near_end_read_allows_ten_second_music_once(self):
        self.engine.confirm_round_clock(277,self.now)
        self.now=365.;self.event();self.engine.confirm_round_clock(12,self.now)
        self.now=367.;self.assertEqual(self.event(),'round_ten_seconds')
        self.assertIsNone(self.engine.tick())
    def test_first_low_anchor_needs_another_read_before_music(self):
        self.assertIsNone(self.engine.confirm_round_clock(10,self.now))
        self.now+=1;self.event()
        cue=self.engine.confirm_round_clock(9,self.now)
        self.assertEqual(cue.event,'round_ten_seconds')
    def test_stale_recheck_cannot_validate_wrong_clock(self):
        self.engine.confirm_round_clock(277,self.now)
        self.now=367.;self.event()
        self.assertIsNone(self.engine.confirm_round_clock(9,self.now-3))
        self.assertIsNone(self.engine.tick())
    def test_expired_verification_requires_another_read(self):
        self.engine.confirm_round_clock(277,self.now)
        self.now=362.;self.event();self.engine.confirm_round_clock(15,self.now)
        self.now=371.;self.engine.last_update=self.now
        self.assertIsNone(self.engine.tick())
        self.assertTrue(self.engine.needs_round_clock_recheck)
    def test_gsi_observer_and_demo_clock_does_not_require_hud_verification(self):
        self.assertNotEqual(self.event(countdown=20),'round_ten_seconds')
        self.now+=10;self.assertEqual(self.event(countdown=10),'round_ten_seconds')
        self.assertFalse(self.engine.needs_round_clock_recheck)
    def test_bomb_ten_second_warning_keeps_existing_timer(self):
        self.engine.confirm_round_clock(277,self.now)
        self.event(bomb='planted');self.now+=30
        self.assertEqual(self.event(bomb='planted'),'bomb_ten_seconds')
    def test_completed_round_does_not_leak_verification_to_next_round(self):
        self.engine.confirm_round_clock(277,self.now)
        self.now=365.;self.event();self.engine.confirm_round_clock(12,self.now)
        self.event(phase='freezetime');self.event()
        self.assertIsNone(self.engine.confirm_round_clock(9,self.now))

class HudRecheckControllerTests(unittest.TestCase):
    assign=fixture.FinishBeforeSwitchTests.assign
    def setUp(self):
        fixture.FinishBeforeSwitchTests.setUp(self)
        self.now=100.;self.controller.engine.clock=lambda:self.now
        p=patch('app.logic.music_box_controller.time.monotonic',side_effect=lambda:self.now)
        p.start();self.addCleanup(p.stop)
        p=patch('app.logic.music_box_controller.startup_game_session',return_value='test-game')
        p.start();self.addCleanup(p.stop)
        self.contexts=[];self.events=[]
        self.controller.clock_monitor.set_context=lambda *args,**kwargs:self.contexts.append((args,kwargs))
        self.controller.diagnostic.connect(lambda event,data:self.events.append((event,data)))
    def test_long_clock_stops_capture_and_last_fifteen_restarts_then_correction_stops_it(self):
        c=self.controller;c.process_gsi(packet());key=(c.engine.map_name,c.engine.round_number)
        c._on_round_clock(key,277,self.now);self.assertFalse(self.contexts[-1][0][1])
        self.now=362.;c.process_gsi(packet());self.assertTrue(self.contexts[-1][0][1])
        c._on_round_clock(key,326,self.now)
        self.assertFalse(self.contexts[-1][0][1]);self.assertEqual(c.round_seconds_remaining,326)
        self.assertTrue(any(event=='music_round_clock_corrected' for event,_ in self.events))
    def test_gsi_last_ten_never_starts_screen_clock_capture(self):
        self.controller.process_gsi(packet(countdown=10))
        self.assertFalse(self.contexts[-1][0][1])

    def test_clock_diagnostic_distinguishes_missing_track_from_unreadable_hud(self):
        for count in (0, 1):
            if count:
                self.assign('round_ten_seconds', protected=False)
            self.controller._on_clock_diagnostic({'attempt': 1, 'parsed_seconds': None})
            event, data = self.events[-1]
            self.assertEqual(event, 'music_round_clock_read')
            self.assertEqual(data['round_ten_clip_count'], count)
            self.assertIsNone(data['parsed_seconds'])

    def test_competitive_hud_recheck_starts_configured_track_once(self):
        self.assign('round_ten_seconds', protected=False)
        c = self.controller
        c.process_gsi(packet(mode='competitive'))
        key = (c.engine.map_name, c.engine.round_number)
        c._on_round_clock(key, 114, self.now)
        for elapsed in range(1, 115):
            self.now = 100. + elapsed
            c.process_gsi(packet(mode='competitive'))
            if elapsed == 101:
                self.assertTrue(self.contexts[-1][0][1])
                c._on_round_clock(key, 13, self.now)
            plays = [x for _, x in self.player.calls if x['name'] == 'round_ten_seconds']
            self.assertEqual(len(plays), int(elapsed >= 104))

if __name__=='__main__':unittest.main()
