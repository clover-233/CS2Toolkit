"""Route only this application's Qt multimedia outputs to a chosen endpoint."""
import base64
import weakref

from PySide6.QtCore import QObject, QCoreApplication, Signal, Slot
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices
from shiboken6 import isValid


def _device_key(device):
    return base64.b64encode(bytes(device.id())).decode('ascii')


class _OutputRoute(QObject):
    """A child of the output: Qt queues updates to its thread and disconnects on deletion."""
    def __init__(self, output, manager):
        super().__init__(output)
        self.manager = manager
        manager.routing_changed.connect(self.apply)
        self.apply()

    @Slot()
    def apply(self):
        # Resolve at delivery time, so queued updates cannot restore a stale endpoint.
        self.parent().setDevice(self.manager.effective_device())


class AudioOutputManager(QObject):
    devices_changed = Signal()
    routing_changed = Signal()
    configuration_changed = Signal()
    _selection_requested = Signal(str)

    def __init__(self, config_manager=None, *, devices=None, output_factory=QAudioOutput, parent=None):
        super().__init__(parent)
        self._devices = devices if devices is not None else QMediaDevices(self)
        self._output_factory = output_factory
        self._config = None
        self.preferred_device = ''
        self._devices.audioOutputsChanged.connect(self._refresh)
        self.configuration_changed.connect(self._reload_configuration)
        self._selection_requested.connect(self._select_device)
        reference = weakref.ref(self)

        def notify_configuration():
            manager = reference()
            if manager is not None and isValid(manager):
                manager.configuration_changed.emit()

        self._notify_configuration = notify_configuration
        self.configure(config_manager)

    def configure(self, config_manager):
        if self._config is not None and getattr(self._config, '_audio_output_changed', None) is self._notify_configuration:
            del self._config._audio_output_changed
        self._config = config_manager
        if config_manager is not None:
            config_manager._audio_output_changed = self._notify_configuration
        self.configuration_changed.emit()

    @Slot()
    def _reload_configuration(self):
        value = self._config.get('audio_output_device', '') if self._config is not None else ''
        self.preferred_device = value if isinstance(value, str) else ''
        self._refresh()

    @Slot()
    def _refresh(self):
        self.routing_changed.emit()
        self.devices_changed.emit()

    def effective_device(self):
        if self.preferred_device:
            for device in self._devices.audioOutputs():
                if _device_key(device) == self.preferred_device:
                    return device
        # Re-read on default changes as well as plug/unplug. Qt documents a null
        # QAudioDevice as selecting the default too; using the current endpoint
        # explicitly also reroutes already-created outputs after default changes.
        # https://doc.qt.io/qt-6/qaudiooutput.html#device-prop
        return self._devices.defaultAudioOutput()

    def device_choices(self):
        choices = [('', '跟随系统默认')]
        choices.extend((_device_key(device), device.description()) for device in self._devices.audioOutputs())
        if self.preferred_device and not any(key == self.preferred_device for key, _ in choices):
            choices.append((self.preferred_device, '已选设备不可用（暂用系统默认）'))
        return choices

    def select_device(self, device_key):
        self._selection_requested.emit(device_key)

    @Slot(str)
    def _select_device(self, device_key):
        if self._config is not None:
            self._config.set('audio_output_device', device_key)
        if self.preferred_device != device_key:
            self.preferred_device = device_key
            self._refresh()

    def create_audio_output(self, parent=None):
        output = self._output_factory(parent)
        output._audio_route = _OutputRoute(output, self)
        return output


_manager = None


def active_manager():
    global _manager
    if _manager is None or not isValid(_manager):
        # The application configures this on its GUI thread before constructing
        # any players. Lazy setup also supports standalone preview dialogs.
        _manager = AudioOutputManager(parent=QCoreApplication.instance())
    return _manager


def configure(config_manager):
    manager = active_manager()
    manager.configure(config_manager)
    return manager


def create_audio_output(parent=None):
    return active_manager().create_audio_output(parent)
