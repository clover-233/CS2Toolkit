from PySide6.QtMultimedia import QMediaPlayer
from .audio_output_manager import create_audio_output
from .flash_diagnostics import record
from PySide6.QtCore import QPropertyAnimation, QUrl, QTimer, Qt
import os
import math

def clip_seconds(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.
    return min(3600., seconds) if math.isfinite(seconds) and seconds > 0 else 0.


class SoundPlayer:
    """
    使用 QtMultimedia 播放音效的封装类，支持同时播放多个音效。
    """
    def __init__(self):
        self._players = []  # 存储多个播放器实例
        self._max_players = 10  # 最大同时播放数量

    def play_sound(self, sound_path, volume=None, channel="default", *, playback_rate=1.0, duration=0):
        """
        播放指定路径的音效文件。
        支持 mp3, wav 等 QtMultimedia 支持的格式。
        每次播放都会创建新的播放器实例，支持同时播放多个音效。
        可以通过指定 channel 来实现同类音效的打断（如切枪打断上一次切枪）。
        :param sound_path: 音效文件路径
        :param volume: 音量 (0-100)，如果为None则使用默认音量50%
        :param channel: 音效通道分类，同通道的新音效会打断旧音效
        :param duration: 最长播放秒数，0 表示播放至文件结束
        """
        if not os.path.exists(sound_path):
            print(f"音效文件不存在: {sound_path}")
            return

        self._cleanup_finished_players()
        # Only repeated AWP outcomes keep the original playhead and deadline.
        # Ordinary streaks still replace the previous kill on every event.
        if channel in ('awp_kill', 'awp_miss') and any(
                info['channel'] == channel for info in self._players):
            return
        if channel == 'kill':
            # A new streak cue replaces the previous one, not the paired AWP track.
            self._stop_channels(('kill', 'awp_miss'))
        elif channel in ('awp_kill', 'awp_miss'):
            self.stop_channel('kill')
        elif channel != 'default':
            self.stop_channel(channel)
        
        # 如果播放器数量超过限制，移除最旧的
        if len(self._players) >= self._max_players:
            self._finish(self._players[0])

        # 创建新的播放器实例
        player = QMediaPlayer()
        audio_output = create_audio_output()
        player.setAudioOutput(audio_output)
        
        # 设置音量
        if volume is not None:
            audio_output.setVolume(volume / 100.0)
        else:
            audio_output.setVolume(0.5)  # 默认50%音量
        
        # 播放完成后自动清理
        player.mediaStatusChanged.connect(lambda status: self._on_media_status_changed(player, status))
        if channel == 'death':
            player.mediaStatusChanged.connect(
                lambda status: record('realtime_death', stage=status.name)
                if status in (QMediaPlayer.BufferedMedia, QMediaPlayer.InvalidMedia, QMediaPlayer.EndOfMedia) else None)
            player.errorOccurred.connect(lambda error, _: record('realtime_death', stage='error', error=error.name))
        elif channel in ('kill', 'awp_kill'):
            player.playbackStateChanged.connect(
                lambda state: record('realtime_kill_audio', stage='playing', channel=channel, volume=volume)
                if state == QMediaPlayer.PlayingState else None)
            player.errorOccurred.connect(
                lambda error, _: record('realtime_kill_audio', stage='error', channel=channel, error=error.name))
        
        # 存储播放器引用
        player_info = {
            'player': player,
            'audio_output': audio_output,
            'finished': False,
            'channel': channel
        }
        self._players.append(player_info)

        # Start the limit when audio is ready. A stale timeout can only
        # stop its own player, never a replacement on the same channel.
        seconds = clip_seconds(duration)
        if seconds:
            timer = QTimer(player)
            timer.setSingleShot(True)
            timer.setTimerType(Qt.PreciseTimer)

            def start_limit(status):
                if status == QMediaPlayer.BufferedMedia and not timer.isActive() and not player_info['finished']:
                    timer.start(max(1, round(seconds * 1000)))

            timer.timeout.connect(lambda: self._finish(player_info))
            player.mediaStatusChanged.connect(start_limit)
        
        # 播放音效
        url = QUrl.fromLocalFile(sound_path)
        player.setSource(url)
        try:
            rate = float(playback_rate)
            if not math.isfinite(rate): rate = 1.
        except (ValueError, TypeError, OverflowError):
            rate = 1.
        if hasattr(player, 'setPitchCompensation'):
            # These effects intentionally change pitch together with speed.
            player.setPitchCompensation(False)
        player.setPlaybackRate(max(.25, min(4., rate)))
        player.play()
        
        print(f"[音效播放] 创建新播放器播放: {sound_path}, 当前活跃播放器数量: {len(self._players)}")
    
    def _on_media_status_changed(self, player, status):
        # 媒体状态改变时的回调
        if status in (QMediaPlayer.MediaStatus.EndOfMedia, QMediaPlayer.MediaStatus.InvalidMedia):
            # 标记播放器为已完成
            for player_info in self._players:
                if player_info['player'] == player:
                    player_info['finished'] = True
                    break
            self._cleanup_finished_players()
    
    def _cleanup_finished_players(self):
        # 清理已完成播放的播放器
        finished_players = [p for p in self._players if p['finished']]
        for player_info in finished_players:
            fade = player_info.pop('fade', None)
            if fade is not None:
                fade.stop()
            player_info['player'].deleteLater()
            player_info['audio_output'].deleteLater()
            self._players.remove(player_info)
        
        if finished_players:
            print(f"[音效播放] 清理了 {len(finished_players)} 个已完成的播放器")
    
    def set_volume(self, volume):
        """
        设置音量。
        :param volume: 0到100的整数。
        """
        if 0 <= volume <= 100:
            # 为所有活跃的播放器设置音量
            for player_info in self._players:
                if not player_info['finished']:
                    player_info['audio_output'].setVolume(volume / 100.0)

    def _finish(self, info):
        if info['finished']:
            return
        info['finished'] = True
        info['player'].stop()
        self._cleanup_finished_players()

    def stop_channel(self, channel):
        """KillConfirm takes over the entire kill feedback group."""
        channels = ('kill', 'awp_kill', 'awp_miss') if channel == 'kill' else (channel,)
        self._stop_channels(channels)

    def _stop_channels(self, channels):
        for info in list(self._players):
            if info['channel'] in channels:
                self._finish(info)

    def stop_all(self, fade_ms=0, *, keep_kill=False):
        """Fade only the clips already owned by this player instance."""
        for info in list(self._players):
            if keep_kill and info['channel'] in ('kill', 'awp_kill'):
                continue
            if fade_ms <= 0:
                self._finish(info)
            elif 'fade' not in info:
                output = info['audio_output']
                fade = QPropertyAnimation(output, b'volume', info['player'])
                fade.setDuration(fade_ms)
                fade.setStartValue(output.volume())
                fade.setEndValue(0.)
                # Qt's animation clock can start late after a busy UI frame.
                # Measure the stop deadline from the event, not the first frame.
                deadline = QTimer(info['player'])
                deadline.setSingleShot(True)
                deadline.setTimerType(Qt.PreciseTimer)
                deadline.timeout.connect(lambda clip=info: self._finish(clip))
                deadline.start(fade_ms)
                info['fade'] = fade
                fade.start()
