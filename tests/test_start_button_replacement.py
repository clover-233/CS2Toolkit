import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.logic.resource_originals import ResourceOriginals, restore_game_resources
from app.logic.video_replacer import VideoReplacer


class StartButtonReplacementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='sb-')
        self.addCleanup(directory.cleanup)
        self.library = Path(directory.name)
        self.game = self.library / 'steamapps/common/Counter-Strike Global Offensive'
        self.videos = self.game / 'game/csgo/panorama/videos'
        self.videos.mkdir(parents=True)
        self.target = self.videos / 'linemap.webm'
        self.target.write_bytes(b'original button')
        self.intro = self.videos / 'intro.webm'
        self.intro.write_bytes(b'original intro')
        self.source = self.library / 'new.webm'
        self.source.write_bytes(b'new button')
        self.replacer = VideoReplacer(str(self.library))

    def replace(self, source=None):
        action = getattr(self.replacer, 'replace_start_button', None)
        self.assertTrue(callable(action), 'Start-button replacement is not implemented')
        return action(str(source or self.source))

    def test_replaces_only_linemap_and_restores_first_original_after_repeated_changes(self):
        self.assertTrue(self.replace()['success'])
        self.assertEqual(self.target.read_bytes(), b'new button')
        self.source.write_bytes(b'another button')
        self.assertTrue(self.replace()['success'])
        self.assertEqual(self.intro.read_bytes(), b'original intro')
        self.assertTrue(self.replacer.restore_start_button()['success'])
        self.assertEqual(self.target.read_bytes(), b'original button')

    def test_reset_restores_button_even_without_saved_configuration(self):
        self.assertTrue(self.replace()['success'])
        self.assertEqual(restore_game_resources(self.game, {}), [])
        self.assertEqual(self.target.read_bytes(), b'original button')

    def test_reset_clears_button_selection(self):
        self.assertTrue(self.replace()['success'])
        config = {'current_start_button': self.source.name,
                  'current_start_button_path': str(self.source)}
        self.assertEqual(restore_game_resources(self.game, config), [])
        self.assertNotIn('current_start_button', config)
        self.assertNotIn('current_start_button_path', config)

    def test_rejects_non_webm_without_touching_game(self):
        wrong = self.library / 'new.mp4'
        wrong.write_bytes(b'unsupported')
        self.assertFalse(self.replace(wrong)['success'])
        self.assertEqual(self.target.read_bytes(), b'original button')
        self.assertFalse((self.game / '.cs2toolkit-resource-backups/start_button/active.json').exists())

    def test_rejects_missing_original_and_same_source_destination(self):
        self.assertFalse(self.replace(self.target)['success'])
        self.target.unlink()
        self.assertFalse(self.replace()['success'])
        self.assertFalse(self.target.exists())

    def test_failed_copy_rolls_back_and_preserves_original_backup(self):
        import shutil
        copy = shutil.copy2

        def broken(source, destination, *args, **kwargs):
            if Path(source) == self.source and Path(destination) == self.target:
                self.target.write_bytes(b'partial')
                raise OSError('write failed')
            return copy(source, destination, *args, **kwargs)

        with patch('app.logic.video_replacer.shutil.copy2', side_effect=broken):
            self.assertFalse(self.replace()['success'])
        self.assertEqual(self.target.read_bytes(), b'original button')
        self.assertTrue(ResourceOriginals(self.game, 'start_button').marker.exists())

    def test_intro_restore_does_not_change_button(self):
        self.assertTrue(self.replacer.replace_video(str(self.source), 'intl')['success'])
        self.assertTrue(self.replace()['success'])
        self.assertTrue(self.replacer.restore_video()['success'])
        self.assertEqual(self.target.read_bytes(), b'new button')

    def test_button_backup_rejects_other_game_files(self):
        self.assertTrue(self.replace()['success'])
        with self.assertRaises(ValueError):
            ResourceOriginals(self.game, 'start_button').prepare([self.intro])


if __name__ == '__main__':
    unittest.main()
