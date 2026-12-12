import json,unittest
from pathlib import Path
from unittest.mock import patch
import test_mvp_banner as fixture
from app.logic.music_box_library import MusicKitLibrary
from app.ui.mvp_banner import MvpBanner
from app.ui.pages.music_box_page import MvpBannerDialog

class MvpLocalCounterTests(unittest.TestCase):
    setUp=fixture.MvpBannerTests.setUp
    assign=fixture.MvpBannerTests.assign
    packet=fixture.MvpBannerTests.packet
    def enable(self):
        self.controller.set_mvp_banner(dict(enabled=True,count_enabled=True))
    def win(self):
        self.packet('freezetime',0,mvps=0);self.packet('live',1,mvps=0)
        self.packet('over',2,mvps=1)
    def count(self):return self.controller.local_mvp_count()
    def test_default_off_and_preview_never_increment(self):
        self.assertFalse(self.controller.current_mvp_banner()['count_enabled'])
        self.win();self.assertEqual(self.count(),0)
        self.enable()
        for _ in range(3):self.controller.mvp_banner_content(self.controller.current_mvp_banner(),'示例',3)
        self.assertEqual(self.count(),0)
    def test_local_award_increments_once_before_banner_and_survives_restart(self):
        self.enable();shown=[]
        self.controller.mvp_banner_requested.connect(lambda content,*_:shown.append(content))
        self.win();self.packet('over',2,mvps=1);self.assertEqual(self.count(),1)
        self.assertEqual(shown[-1]['mvp_count'],1)
        from app.logic.mvp_counter import MvpCounterStore
        self.assertEqual(MvpCounterStore(self.config.work_dir).count(self.kit['id']),1)
    def test_observed_player_disable_and_packet_replay_do_not_count(self):
        self.enable();self.packet('live',0)
        self.packet('over',99,mvps=9,player='someone_else');self.assertEqual(self.count(),0)
        self.controller.set_enabled(False);self.packet('over',1,mvps=1);self.assertEqual(self.count(),0)
        self.controller.set_enabled(True);self.packet('over',1,mvps=1);self.assertEqual(self.count(),0)
    def test_each_kit_counts_separately_and_export_contains_no_count(self):
        self.enable();self.win();second=self.controller.library.create('second')
        self.controller.select_kit(second['id']);self.enable();self.assertEqual(self.count(),0)
        self.packet('freezetime',2,mvps=1,round_number=2);self.packet('over',3,mvps=2,round_number=2)
        self.assertEqual(self.count(),1)
        self.controller.select_kit(self.kit['id']);self.assertEqual(self.count(),1)
        archive=Path(self.temp.name)/'kit.zip';self.controller.library.export(self.kit['id'],archive)
        import zipfile
        with zipfile.ZipFile(archive) as z:
            self.assertFalse(any('mvp-count' in n for n in z.namelist()))
            self.assertNotIn('mvp_count',json.loads(z.read('kit.json')))
        imported=self.controller.library.import_zip(archive)
        self.controller.select_kit(imported['id']);self.assertEqual(self.count(),0)
    def test_counter_updates_cached_banner_and_can_hide_without_losing_count(self):
        banner=MvpBanner();self.addCleanup(banner.deleteLater)
        banner.set_content('','玩家','音乐盒','回合 MVP',mvp_count=1)
        banner.resize(640,96);banner.play(5000);banner._animation.setCurrentTime(1500);one=banner.grab().toImage()
        cache=banner._panel_details.cacheKey()
        banner.set_content('','玩家','音乐盒','回合 MVP',mvp_count=2)
        two=banner.grab().toImage();self.assertNotEqual(cache,banner._panel_details.cacheKey())
        self.assertIn('2',banner.accessibleName())
        banner.set_content('','玩家','音乐盒','回合 MVP')
        self.assertIsNone(banner._mvp_count)
    def test_dialog_saves_switch_and_displays_current_count(self):
        self.enable();self.win()
        from PySide6.QtWidgets import QWidget
        parent=QWidget();parent.resize(900,900);self.addCleanup(parent.deleteLater)
        dialog=MvpBannerDialog(self.controller,parent);self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.count_switch.isChecked());self.assertIn('1',dialog.count_label.text())
        dialog.count_switch.setChecked(False)
        self.assertFalse(dialog.settings()['count_enabled']);self.assertEqual(self.count(),1)
    def test_same_award_after_engine_reconnect_is_not_counted_twice(self):
        self.enable();self.win();self.controller.engine.reset()
        self.packet('live',1,mvps=0);self.packet('over',2,mvps=1)
        self.assertEqual(self.count(),1)
    def test_storage_failure_does_not_stop_mvp_music_or_banner(self):
        self.enable()
        with patch('app.logic.mvp_counter.os.replace',side_effect=PermissionError('read only')):
            self.win()
        self.assertEqual(self.controller.engine.current_cue.event,'mvp')
    def test_corrupt_store_is_not_overwritten_and_raw_player_identity_is_not_saved(self):
        self.enable();self.win()
        path=Path(self.temp.name)/'mvp-counts.json'
        self.assertNotIn('self',path.read_text(encoding='utf-8'))
        path.write_text('broken json',encoding='utf-8')
        from app.logic.mvp_counter import MvpCounterStore
        store=MvpCounterStore(self.temp.name)
        with self.assertRaises(OSError):store.increment(self.kit['id'],'event')
        self.assertEqual(path.read_text(),'broken json')
    def test_turning_off_keeps_total_and_a_new_round_can_add_another_award(self):
        self.enable();self.win()
        self.controller.set_mvp_banner(dict(enabled=True,count_enabled=False))
        self.assertNotIn('mvp_count',self.controller.mvp_banner_content(self.controller.current_mvp_banner()))
        self.enable();self.packet('freezetime',2,mvps=1,round_number=2)
        self.packet('over',4,mvps=2,round_number=2)
        self.assertEqual(self.count(),2)

if __name__=='__main__':unittest.main()
