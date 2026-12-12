import unittest
from unittest.mock import patch
from PySide6.QtCore import Qt
import test_update_controller as fixture
import test_update_desktop as desktop
import test_update_multipart as multipart
from PySide6.QtWidgets import QWidget

class MultipartProgressBridgeTests(unittest.TestCase):
    setUp=multipart.MultipartReleaseTests.setUp
    publish=multipart.MultipartReleaseTests.publish
    def test_real_client_reports_cumulative_parts_through_updater_callback(self):
        import threading
        from pathlib import Path
        for extension in ('7z','zip'):
            payload=self.publish(extension);release=next(self.client.candidates('1.6.6'));updates=[]
            self.client.progress_callback=lambda done,total:updates.append((done,total))
            self.client.download(release,Path(self.temp.name)/('merged.'+extension),threading.Event())
            self.assertEqual(updates[-1],(len(payload),len(payload)))
            self.assertEqual(sorted(updates),updates)

class UpdateProgressControllerTests(unittest.TestCase):
    setUp=fixture.UpdateControllerTests.setUp
    def test_download_progress_is_throttled_and_verified_separately_from_ready(self):
        events=[];self.updater.progress.connect(events.append);owner=self
        class Client:
            errors=[]
            def candidates(self,current):yield owner.release
            def download(self,release,destination,cancel):
                for i in range(1,1001):self.progress_callback(i,1000)
                destination.write_bytes(owner.archive.read_bytes())
            def close(self):pass
        self.updater.client_factory=Client
        fixture.UpdateControllerTests.check(self)
        self.assertEqual(events[0]['stage'],'download')
        self.assertTrue(any(e.get('received_bytes')==1000 for e in events))
        self.assertLess(len(events),10)
        self.assertEqual(events[-1]['stage'],'verify')
        self.assertEqual(self.states[-1][0],'ready')

class UpdateProgressWidgetTests(unittest.TestCase):
    def test_known_size_shows_percentage_and_unknown_size_is_indeterminate(self):
        from app.ui.update_progress import UpdateProgressView
        widget=UpdateProgressView();self.addCleanup(widget.deleteLater)
        widget.apply({'stage':'download','received_bytes':5*1048576,'total_bytes':20*1048576,'version':'1.7.0'})
        self.assertEqual(widget.bar.value(),25);self.assertIn('5.0 / 20.0',widget.label.text())
        widget.apply({'stage':'verify','version':'1.7.0'})
        self.assertEqual(widget.bar.maximum(),0);self.assertIn('校验',widget.label.text())
        widget.apply({'stage':'download','received_bytes':100,'total_bytes':0})
        self.assertEqual(widget.bar.maximum(),0)
    def test_progress_survives_dismissed_notification_and_never_claims_success_early(self):
        from app.main_window import CS2Tool
        case=desktop.UpdateDesktopTests('test_manual_check_starts_same_updater_without_browser_dialog')
        case.setUp();self.addCleanup(case.doCleanups)
        window=case.window
        with patch.object(window.tray_icon,'showMessage'):
            window._update_status('downloading',{'version':'1.7.0'})
            window._update_progress({'stage':'download','version':'1.7.0','received_bytes':50,'total_bytes':100})
            self.assertEqual(window.about_tab.update_progress.bar.value(),50)
            window._update_download_bar.close()
            window._update_progress({'stage':'verify','version':'1.7.0'})
            self.assertIn('校验',window.about_tab.update_progress.label.text())
            window._update_status('ready',{'version':'1.7.0'})
            self.assertIn('就绪',window.about_tab.update_progress.label.text())

if __name__=='__main__':unittest.main()
