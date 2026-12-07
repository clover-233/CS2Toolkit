"""Generated CFG must pass the whole selected sound path as one argument."""
from pathlib import Path
import tempfile
import unittest

from app.logic.sound_replacer import SoundReplacer


class StartupSoundPathTests(unittest.TestCase):
    def test_space_and_unicode_names_generate_one_quoted_play_argument(self):
        for name in ('CCTV news.vsnd_c', '启动 新闻.vsnd_c', 'normal.vsnd_c'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                base=Path(folder);game=base/'game';source=base/name
                source.write_bytes(b'test compiled audio')
                result=SoundReplacer(str(game)).replace_sound(str(source))
                self.assertTrue(result['success'],result)
                text=(game/'game/csgo/cfg/op.cfg').read_text(encoding='utf-8')
                self.assertEqual(text.splitlines()[-1],f'play "sounds/customsounds/{name}"')
                self.assertEqual((game/'game/csgo/sounds/customsounds'/name).read_bytes(),source.read_bytes())
                self.assertEqual(source.name,name)
                self.assertTrue(SoundReplacer(str(game)).restore_sound()['success'])
                self.assertFalse((game/'game/csgo/cfg/op.cfg').exists())

    def test_newline_in_sound_name_is_rejected_without_modifying_game(self):
        with tempfile.TemporaryDirectory() as folder:
            game=Path(folder)/'game'
            # An invalid path is rejected before backup or CFG writes.
            result=SoundReplacer(str(game)).replace_sound(str(Path(folder)/'bad\nexec other.vsnd_c'))
            self.assertFalse(result['success'])
            self.assertFalse(game.exists())


if __name__=='__main__':unittest.main()
