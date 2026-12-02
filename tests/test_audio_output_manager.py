"""Routing tests never start playback or change the Windows default endpoint."""
import importlib
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QObject, Signal, QCoreApplication, QEvent, QThread
from PySide6.QtMultimedia import QAudioDevice, QAudioOutput, QMediaDevices
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

APP = QApplication.instance() or QApplication([])


class Device:
    def __init__(self, identity, name):
        self.identity, self.name = identity, name

    def id(self): return self.identity
    def description(self): return self.name
    def isNull(self): return not self.identity


class Devices(QObject):
    audioOutputsChanged = Signal()

    def __init__(self):
        super().__init__()
        self.speakers = Device(b'speaker', 'Speakers')
        self.headset = Device(b'\x00headset\xff', 'Headset')
        self.items = [self.speakers, self.headset]
        self.default = self.speakers

    def audioOutputs(self): return list(self.items)
    def defaultAudioOutput(self): return self.default


class Output(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.device = None
        self.volume, self.muted = .37, True
        self.route_thread = None

    def setDevice(self, device):
        self.device = device
        self.route_thread = QThread.currentThread()
        if hasattr(self, 'routed'):
            self.routed.set()


class AudioOutputManagerTests(unittest.TestCase):
    def setUp(self):
        try:
            self.module = importlib.import_module('app.logic.audio_output_manager')
        except ModuleNotFoundError:
            self.fail('Unified audio output manager is missing')
        self.config = SimpleNamespace(data={})
        self.config.get = lambda key, default=None: self.config.data.get(key, default)
        self.config.set = lambda key, value: self.config.data.__setitem__(key, value)
        self.devices = Devices()
        self.manager = self.module.AudioOutputManager(
            self.config, devices=self.devices, output_factory=Output)
        self.addCleanup(self.manager.deleteLater)

    def tearDown(self):
        self.doCleanups()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_default_routes_existing_and_new_outputs_to_current_system_default(self):
        first = self.manager.create_audio_output()
        self.assertIs(first.device, self.devices.speakers)
        self.devices.default = self.devices.headset
        self.devices.audioOutputsChanged.emit()
        self.assertIs(first.device, self.devices.headset)
        self.assertIs(self.manager.create_audio_output().device, self.devices.headset)
        self.assertEqual(self.config.data, {})

    def test_selection_persists_binary_id_and_routes_existing_and_new_outputs(self):
        output = self.manager.create_audio_output()
        self.manager.select_device('AGhlYWRzZXT/')
        self.assertEqual(self.config.get('audio_output_device'), 'AGhlYWRzZXT/')
        self.assertIs(output.device, self.devices.headset)
        self.assertIs(self.manager.create_audio_output().device, self.devices.headset)
        self.assertEqual((output.volume, output.muted), (.37, True))

    def test_missing_device_falls_back_without_losing_preference_and_recovers(self):
        self.manager.select_device('AGhlYWRzZXT/')
        output = self.manager.create_audio_output()
        self.devices.items = [self.devices.speakers]
        self.devices.audioOutputsChanged.emit()
        self.assertIs(output.device, self.devices.speakers)
        self.assertEqual(self.config.get('audio_output_device'), 'AGhlYWRzZXT/')
        self.devices.items.append(self.devices.headset)
        self.devices.audioOutputsChanged.emit()
        self.assertIs(output.device, self.devices.headset)

    def test_saved_device_preference_is_applied_at_startup(self):
        self.config.data['audio_output_device'] = 'AGhlYWRzZXT/'
        self.manager.configure(self.config)
        self.assertIs(self.manager.create_audio_output().device, self.devices.headset)

    def test_duplicate_descriptions_use_device_ids(self):
        self.devices.headset.name = 'Speakers'
        self.assertEqual(self.manager.device_choices(), [
            ('', '跟随系统默认'), ('c3BlYWtlcg==', 'Speakers'), ('AGhlYWRzZXT/', 'Speakers')])
        self.manager.select_device('AGhlYWRzZXT/')
        self.assertIs(self.manager.create_audio_output().device, self.devices.headset)

    def test_invalid_saved_preference_falls_back_and_stays_visible(self):
        self.config.data['audio_output_device'] = 'not a base64 endpoint'
        self.manager.configure(self.config)
        self.assertIs(self.manager.create_audio_output().device, self.devices.speakers)
        self.assertEqual(self.manager.device_choices()[-1],
                         ('not a base64 endpoint', '已选设备不可用（暂用系统默认）'))

    def test_returning_to_default_immediately_reroutes(self):
        self.manager.select_device('AGhlYWRzZXT/')
        output = self.manager.create_audio_output()
        self.manager.select_device('')
        self.assertIs(output.device, self.devices.speakers)
        self.assertEqual(self.config.get('audio_output_device'), '')

    def test_no_devices_uses_null_device_and_recovers(self):
        self.devices.items = []
        self.devices.default = QAudioDevice()
        output = self.manager.create_audio_output()
        self.assertTrue(output.device.isNull())
        self.devices.items = [self.devices.speakers]
        self.devices.default = self.devices.speakers
        self.devices.audioOutputsChanged.emit()
        self.assertIs(output.device, self.devices.speakers)

    def test_destroyed_output_is_not_kept_alive_or_accessed_by_refresh(self):
        parent = QObject()
        output = self.manager.create_audio_output(parent)
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(isValid(output))
        self.devices.audioOutputsChanged.emit()
        self.manager.select_device('AGhlYWRzZXT/')

    def test_selection_from_worker_is_queued_to_manager_thread(self):
        output = self.manager.create_audio_output()
        worker = threading.Thread(target=lambda: self.manager.select_device('AGhlYWRzZXT/'))
        worker.start()
        worker.join()
        APP.processEvents()
        self.assertIs(output.device, self.devices.headset)
        self.assertEqual(output.route_thread, APP.thread())

    def test_output_in_another_qt_thread_is_updated_in_its_own_thread(self):
        output = self.manager.create_audio_output()
        output.routed = threading.Event()
        thread = QThread()
        thread.start()
        output.moveToThread(thread)
        def cleanup():
            output.deleteLater()
            thread.quit()
            self.assertTrue(thread.wait(3000), 'Output worker thread did not stop')
        self.addCleanup(cleanup)
        self.manager.select_device('AGhlYWRzZXT/')
        self.assertTrue(output.routed.wait(1), 'Route was not delivered to output worker thread')
        self.assertEqual(output.route_thread, thread)
        self.assertIs(output.device, self.devices.headset)

    def test_real_qt_output_keeps_volume_mute_and_parent_when_rerouted(self):
        manager = self.module.AudioOutputManager(self.config, devices=QMediaDevices())
        self.addCleanup(manager.deleteLater)
        parent = QObject()
        self.addCleanup(parent.deleteLater)
        output = manager.create_audio_output(parent)
        self.assertIsInstance(output, QAudioOutput)
        self.assertIs(output.parent(), parent)
        output.setVolume(.23)
        output.setMuted(True)
        for identity, _ in manager.device_choices():
            manager.select_device(identity)
        manager.select_device('')
        self.assertAlmostEqual(output.volume(), .23, places=5)
        self.assertTrue(output.isMuted())
        self.assertEqual(bytes(output.device().id()), bytes(QMediaDevices.defaultAudioOutput().id()))


class AudioConfigProtectionTests(unittest.TestCase):
    def setUp(self):
        from app.logic.config_manager import ConfigManager
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = self.temp.name
        class IsolatedConfig(ConfigManager):
            def _resolve_work_dir(self, name): return root
            def _migrate_legacy_work_dir(self): pass
        self.config = IsolatedConfig()

    def test_new_configuration_defaults_to_system_output(self):
        self.assertEqual(self.config.get('audio_output_device'), '')

    def test_endpoint_id_is_excluded_from_export_and_foreign_import(self):
        import json
        import zipfile
        self.config.set('audio_output_device', 'local-endpoint')
        archive = Path(self.temp.name) / 'profile.zip'
        self.assertTrue(self.config.export_config(str(archive), 'Profile')[0])
        with zipfile.ZipFile(archive) as bundle:
            self.assertNotIn('audio_output_device', json.loads(bundle.read('config.json')))
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.writestr('.cs2toolkit_profile', '')
            bundle.writestr('config.json', json.dumps({'audio_output_device': 'foreign-endpoint'}))
        self.assertTrue(self.config.import_config(str(archive))[0])
        self.assertEqual(self.config.get('audio_output_device'), 'local-endpoint')

    def test_reset_configuration_immediately_reroutes_existing_output(self):
        try:
            module = importlib.import_module('app.logic.audio_output_manager')
        except ModuleNotFoundError:
            self.fail('Unified audio output manager is missing')
        devices = Devices()
        manager = module.AudioOutputManager(self.config, devices=devices, output_factory=Output)
        self.addCleanup(manager.deleteLater)
        self.config.set('audio_output_device', 'AGhlYWRzZXT/')
        output = manager.create_audio_output()
        self.assertIs(output.device, devices.headset)
        self.config.reset_all()
        self.assertEqual(self.config.get('audio_output_device'), '')
        self.assertIs(output.device, devices.speakers)


if __name__ == '__main__':
    unittest.main()
