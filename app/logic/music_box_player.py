"""One interruptible music channel with clip offsets, loops and short fades."""
from pathlib import Path

import numpy as np

from PySide6.QtCore import QObject, QUrl, QTimer, Signal, QPropertyAnimation
from PySide6.QtMultimedia import QAudioFormat, QMediaPlayer
from .audio_output_manager import create_audio_output
try:
    from PySide6.QtMultimedia import QAudioBufferOutput
except ImportError:  # Qt before 6.8 still uses the position-based fallback.
    QAudioBufferOutput = None


def buffer_has_audio(buffer):
    formats = {QAudioFormat.UInt8: (np.uint8, 128), QAudioFormat.Int16: (np.int16, 32768),
               QAudioFormat.Int32: (np.int32, 2147483648), QAudioFormat.Float: (np.float32, 1)}
    spec = formats.get(buffer.format().sampleFormat())
    if not buffer.isValid() or spec is None:
        return False
    samples = np.frombuffer(buffer.constData(), dtype=spec[0], count=buffer.sampleCount()).astype(np.float32)
    if spec[0] == np.uint8:
        samples -= 128
    return bool(samples.size and np.max(np.abs(samples)) > spec[1] * .0005)


class MusicBoxPlayer(QObject):
    finished = Signal()
    loop_finished = Signal()
    failed = Signal(str)
    started = Signal()
    faded_out = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.players = [QMediaPlayer(self), QMediaPlayer(self)]
        self.outputs = [create_audio_output(self), create_audio_output(self)]
        self.fades = [QPropertyAnimation(output, b'volume', self) for output in self.outputs]
        self.active = -1
        self.clip = None
        self.master_volume = 50
        self._token = 0
        self._loaded = False
        self._ended = False
        self._source = QUrl()
        self._handoff_pending = False
        self._handoff_queued = False
        self._pending_previous = -1
        self._fading_out = False
        self.buffer_outputs = [QAudioBufferOutput(self) if QAudioBufferOutput else None for _ in self.players]
        for index, player in enumerate(self.players):
            player.setAudioOutput(self.outputs[index])
            player.mediaStatusChanged.connect(lambda status, i=index: self._media_status(i, status))
            player.positionChanged.connect(lambda position, i=index: self._position(i, position))
            player.errorOccurred.connect(lambda error, message, i=index: self._error(i, message))
            if self.buffer_outputs[index] is not None:
                # Keep the output wiring stable across rapid source changes.
                player.setAudioBufferOutput(self.buffer_outputs[index])
                self.buffer_outputs[index].audioBufferReceived.connect(lambda buffer, i=index: self._buffer_ready(i, buffer))

    def set_volume(self, value):
        self.master_volume = max(0, min(100, int(value)))
        if self._fading_out:
            return
        if self.active >= 0 and self.clip:
            self.fades[self.active].stop()
            self.outputs[self.active].setVolume(self._volume())

    def _volume(self):
        return self.master_volume * float(self.clip.get('volume', 100)) / 10000

    def play(self, path, clip):
        if not Path(path).is_file():
            self.stop()
            self.failed.emit('音频文件已丢失，请重新选择切片')
            return False
        self._token += 1
        self._fading_out = False
        token = self._token
        previous = self.active
        current = (previous + 1) % 2
        # A reused channel can still hold the same URL. Clear it first so Qt
        # emits fresh load notifications and reapplies the offset and volume.
        self.active = -1
        self.fades[current].stop()
        self.players[current].stop()
        self.players[current].setSource(QUrl())
        self.active = current
        self.clip = dict(clip)
        self._source = QUrl.fromLocalFile(str(Path(path).resolve()))
        self._loaded = self._ended = False
        self._handoff_pending = bool(clip.get('seamless'))
        self._handoff_queued = False
        self._pending_previous = previous
        self.outputs[current].setVolume(0)
        if not self._handoff_pending:
            self._fade_out(previous, token, int(clip.get('fade_ms', 180)))
        self.players[current].setSource(self._source)
        self.players[current].play()
        return True

    def _fade_out(self, index, token, duration):
        if index < 0:
            return
        fade = self.fades[index]
        fade.stop()
        fade.setDuration(duration)
        fade.setStartValue(self.outputs[index].volume())
        fade.setEndValue(0)
        fade.start()
        QTimer.singleShot(duration + 20, lambda: self.players[index].stop() if token == self._token else None)

    def _begin_handoff(self):
        if not self._handoff_pending or self.active < 0:
            return
        self._handoff_pending = False
        # Decoded buffers can still be queued at the device. This short overlap
        # covers that output delay without cutting off the outgoing clip first.
        self._fade_out(self._pending_previous, self._token, 150)
        self._pending_previous = -1

    def _buffer_ready(self, index, buffer):
        if index != self.active or not self._loaded or not self._handoff_pending or not self.clip or not buffer.isValid():
            return
        start = round(self.clip.get('start', 0) * 1000000)
        # Ignore buffers queued before a nonzero clip offset was applied.
        if buffer.startTime() >= 0 and buffer.startTime() + buffer.duration() <= start:
            return
        if not self._handoff_queued and (buffer_has_audio(buffer) or buffer.startTime() >= start + 500000):
            self._handoff_queued = True
            token = self._token
            # Change playback only after returning from the buffer callback.
            QTimer.singleShot(0, self, lambda: self._begin_handoff() if token == self._token else None)

    def _media_status(self, index, status):
        if index != self.active or not self.clip or self.players[index].source() != self._source:
            return
        player = self.players[index]
        if status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia) and not self._loaded and not self._fading_out:
            self._loaded = True
            start = round(self.clip.get('start', 0) * 1000)
            if player.duration() > 0 and start >= player.duration():
                self._error(index, '起始位置超出了音频长度')
                return
            player.setPosition(start)
            fade = self.fades[index]
            fade.setDuration(15 if self._handoff_pending else int(self.clip.get('fade_ms', 180)))
            fade.setStartValue(0)
            fade.setEndValue(self._volume())
            fade.start()
            self.started.emit()
        elif status == QMediaPlayer.EndOfMedia:
            self._clip_end()

    def _position(self, index, position):
        if index != self.active or not self.clip or not self._loaded or self._ended:
            return
        # Also works on older Qt/backends without decoded-buffer notifications.
        if self._handoff_pending and position >= round(self.clip.get('start', 0) * 1000) + 500:
            self._begin_handoff()
        duration = float(self.clip.get('duration', 0))
        if duration > 0 and position >= round((self.clip.get('start', 0) + duration) * 1000):
            self._clip_end()

    def _clip_end(self):
        if self._ended or self.active < 0 or not self.clip:
            return
        if self._fading_out:
            self.stop()
            self.faded_out.emit()
            return
        if self.clip.get('loop'):
            token = self._token
            self.loop_finished.emit()
            # The controller may start another random slice synchronously.
            if token != self._token:
                return
            self.players[self.active].setPosition(round(self.clip.get('start', 0) * 1000))
            self.players[self.active].play()
        else:
            self._ended = True
            self.stop()
            self.finished.emit()

    def _error(self, index, message):
        if index == self.active:
            self.stop()
            self.failed.emit(message or '音频无法播放，请尝试 WAV 或 MP3 格式')

    def fade_stop(self, milliseconds=1200):
        if self.active < 0 or not self.clip or not self._loaded:
            self.stop()
            return False
        self._token += 1
        token = self._token
        self._fading_out = True
        self._handoff_pending = self._handoff_queued = False
        self._pending_previous = -1
        milliseconds = max(1, int(milliseconds))
        for fade, output in zip(self.fades, self.outputs):
            fade.stop()
            fade.setDuration(milliseconds)
            fade.setStartValue(output.volume())
            fade.setEndValue(0)
            fade.start()
        QTimer.singleShot(milliseconds, self, lambda: self._finish_fade(token))
        return True

    def _finish_fade(self, token):
        if token == self._token and self._fading_out:
            self.stop()
            self.faded_out.emit()

    def stop(self):
        self._token += 1
        self._fading_out = False
        self.active = -1
        self.clip = None
        self._source = QUrl()
        self._handoff_pending = False
        self._handoff_queued = False
        self._pending_previous = -1
        for index, (fade, player) in enumerate(zip(self.fades, self.players)):
            fade.stop()
            player.stop()
            player.setSource(QUrl())

    def cleanup(self):
        self.stop()
        for player in self.players:
            player.setSource(QUrl())
