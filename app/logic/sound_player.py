from PySide6.QtMultimedia import QMediaPlayer
from .audio_output_manager import create_audio_output
from PySide6.QtCore import QUrl, QTimer, Qt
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

        # 如果指定了专属通道，则停止该通道下正在播放的所有旧音效，实现打断机制
        if channel != "default":
            for player_info in self._players:
                if player_info.get('channel') == channel and not player_info['finished']:
                    player_info['player'].stop()
                    player_info['finished'] = True

        # 清理已完成播放的播放器
        self._cleanup_finished_players()
        
        # 如果播放器数量超过限制，移除最旧的
        if len(self._players) >= self._max_players:
            oldest_player = self._players.pop(0)
            oldest_player['player'].stop()
            oldest_player['player'].deleteLater()
            oldest_player['audio_output'].deleteLater()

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

            def finish_clip():
                if not player_info['finished']:
                    player_info['finished'] = True
                    player.stop()
                    self._cleanup_finished_players()

            def start_limit(status):
                if status == QMediaPlayer.BufferedMedia and not timer.isActive() and not player_info['finished']:
                    timer.start(max(1, round(seconds * 1000)))

            timer.timeout.connect(finish_clip)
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
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            # 标记播放器为已完成
            for player_info in self._players:
                if player_info['player'] == player:
                    player_info['finished'] = True
                    break
    
    def _cleanup_finished_players(self):
        # 清理已完成播放的播放器
        finished_players = [p for p in self._players if p['finished']]
        for player_info in finished_players:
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

    def stop_channel(self, channel):
        """Stop only the handed-over effects, leaving other audio untouched."""
        for info in self._players:
            if info.get('channel') == channel and not info['finished']:
                info['player'].stop()
                info['finished'] = True
        self._cleanup_finished_players()
