import unittest
from unittest.mock import patch
import test_music_finish_before_switch as fixture
from app.logic.music_box_events import MusicCue


class StartupMusicWaitTests(unittest.TestCase):
    assign=fixture.FinishBeforeSwitchTests.assign
    names=fixture.FinishBeforeSwitchTests.names
    def setUp(self):
        fixture.FinishBeforeSwitchTests.setUp(self)
        self.now=100.
        self.session='first-process'
        self.clock=patch('app.logic.music_box_controller.time.monotonic',side_effect=lambda:self.now)
        self.clock.start();self.addCleanup(self.clock.stop)
        p=patch('app.logic.music_box_controller.startup_game_session',side_effect=lambda:self.session,create=True)
        p.start();self.addCleanup(p.stop)
        self.config.values['current_sound']='startup'
        self.events=[]
        self.controller.diagnostic.connect(lambda event,data:self.events.append((event,data)))
    def menu(self):
        self.controller.process_gsi({'provider':{'steamid':'self'},'player':{'activity':'menu'}})
    def test_first_menu_waits_five_seconds_then_starts_at_configured_clip_offset(self):
        self.menu()
        self.assertEqual(self.names(),[])
        self.now=104.9;self.menu();self.controller._tick()
        self.assertEqual(self.names(),[])
        self.now=105.;self.menu();self.controller._tick()
        self.assertEqual(self.names(),['main_menu'])
        self.assertEqual(self.player.calls[0][1]['start'],.1)
        self.controller._tick();self.assertEqual(self.names(),['main_menu'])
    def test_no_startup_sound_or_zero_wait_does_not_delay(self):
        self.config.values['current_sound']=''
        self.menu();self.assertEqual(self.names(),['main_menu'])
    def test_custom_wait_is_saved_bounded_and_zero_releases_pending_menu(self):
        setter=getattr(self.controller,'set_startup_wait',None)
        self.assertIsNotNone(setter)
        setter(9);self.menu();self.now=105.;self.menu();self.controller._tick()
        self.assertEqual(self.names(),[])
        setter(0);self.controller._tick()
        self.assertEqual(self.names(),['main_menu'])
        setter(999);self.controller._save()
        self.assertEqual(self.config.get('music_box')['startup_wait_seconds'],120)
    def test_entering_map_cancels_pending_menu_without_waiting(self):
        self.menu()
        self.controller.engine.current_cue=MusicCue('team_select',self.now)
        self.controller._play_cue(self.controller.engine.current_cue)
        self.assertEqual(self.names(),['team_select'])
        self.now=110.;self.controller._last_gsi=self.now;self.controller._tick()
        self.assertEqual(self.names(),['team_select'])
    def test_gsi_reconnect_same_process_does_not_rearm_but_new_game_does(self):
        self.menu();self.now=105.;self.menu();self.controller._tick()
        self.controller.engine.reset();self.controller._last_gsi=None
        self.now=110.;self.menu();self.assertEqual(self.names(),['main_menu','main_menu'])
        self.controller.engine.reset();self.controller._last_gsi=None
        self.session='new-process';self.menu()
        self.assertEqual(len(self.names()),2)
    def test_manual_stop_cancels_delayed_music(self):
        self.menu();self.controller.stop()
        self.now=105.;self.menu();self.controller._tick()
        self.assertEqual(self.names(),[])
    def test_preview_is_immediate_and_pending_menu_does_not_interrupt_it(self):
        self.menu();self.controller.preview('main_menu')
        self.assertEqual(self.names(),['main_menu'])
        self.now=105.;self.menu();self.controller._tick()
        self.assertEqual(self.names(),['main_menu'])
    def test_joined_game_before_first_menu_does_not_wait_on_return_to_lobby(self):
        self.controller.process_gsi({'provider':{'steamid':'self'},'map':{'name':'de_dust2','phase':'live'},
            'round':{'phase':'freezetime'},'player':{'steamid':'self','team':'T','activity':'playing','state':{'health':100}}})
        self.player.calls.clear();self.menu()
        self.assertEqual(self.names(),['main_menu'])
    def test_setting_control_persists_seconds_and_reopens_with_saved_value(self):
        from app.ui.pages.music_box_page import MusicBoxPage
        self.controller.visual_monitor.status='测试监测器'
        page=MusicBoxPage(self.controller)
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.startup_wait.value(),5)
        page.startup_wait.setValue(12)
        self.controller._save()
        self.assertEqual(self.config.get('music_box')['startup_wait_seconds'],12)
        page.refresh();self.assertEqual(page.startup_wait.value(),12)


if __name__=='__main__':unittest.main()
