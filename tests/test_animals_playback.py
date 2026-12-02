import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import copy
import unittest
from unittest.mock import Mock, patch
from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])


class AnimalsPlaybackTests(unittest.TestCase):
    def test_original_rate_rises_for_first_four_kills_and_returns_to_original_at_five(self):
        from app.logic import kill_effect_presets as api
        self.assertTrue(hasattr(api, 'builtin_audio_rate'), 'Original animals pitch routing is missing')
        config = Mock()
        config.get.side_effect = lambda key, default=None: {'kill_icon_scheme': 'builtin',
            'kill_icon_builtin': {'icon_id': 'preset:dagoujiao_animals'}} if key == 'visual' else default
        self.assertEqual([api.builtin_audio_rate(config, count) for count in (1,2,3,4,5,6,20)],
                         [.5, 1., 1.5, 2., 1., 1., 1.])

    def test_other_styles_and_custom_audio_keep_normal_rate(self):
        from app.logic import kill_effect_presets as api
        self.assertTrue(hasattr(api, 'builtin_audio_rate'))
        config=Mock(get=lambda key, default=None: {'kill_icon_scheme':'custom'} if key=='visual' else default)
        self.assertEqual(api.builtin_audio_rate(config, 4), 1.)

    def test_default_dog_streak_audio_is_not_replaced_by_the_same_headshot_on_every_kill(self):
        from app.logic import kill_effect_presets as api
        config=Mock(get=lambda key, default=None: {'kill_icon_scheme':'builtin',
            'kill_icon_builtin':{'icon_id':'preset:dagoujiao'}} if key=='visual' else default)
        self.assertIn('common.wav', api.builtin_audio_override(config,2,headshot=True)[0])
        for count in (5,6,20):
            self.assertIn('epic.wav', api.builtin_audio_override(config,count,headshot=True)[0])
            self.assertIn('epic.wav', api.builtin_audio_override(config,count)[0])
        self.assertEqual(api.builtin_audio_rate(config,4,headshot=True),2.)

    def test_qt_backend_disables_pitch_compensation_when_supported(self):
        from app.logic.sound_player import SoundPlayer
        player, output = Mock(), Mock()
        with patch('app.logic.sound_player.QMediaPlayer', return_value=player), \
                patch('app.logic.sound_player.create_audio_output', return_value=output), \
                patch('app.logic.sound_player.os.path.exists', return_value=True):
            sound = SoundPlayer()
            import inspect
            self.assertIn('playback_rate', inspect.signature(sound.play_sound).parameters,
                          'SoundPlayer has no variable rate support')
            sound.play_sound('fixture.mp3', 50, channel='kill', playback_rate=1.5)
        player.setPlaybackRate.assert_called_once_with(1.5)
        player.setPitchCompensation.assert_called_once_with(False)


if __name__ == '__main__': unittest.main()
