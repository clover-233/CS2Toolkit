from pathlib import Path
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

from app.logic.font_config import FontConfigManager
from app.logic.font_replacer import FontReplacer


def font_bytes(family, collection=False):
    face = 16 if collection else 0
    name = family.encode('utf-16-be')
    table = struct.pack('>HHH', 0, 1, 18) + struct.pack('>HHHHHH', 3, 10, 0x409, 1, len(name), 0) + name
    sfnt = b'OTTO' + struct.pack('>HHHH', 1, 0, 0, 0)
    sfnt += b'name' + struct.pack('>III', 0, face+28, len(table)) + table
    return (b'ttcf' + struct.pack('>III', 0x10000, 1, face) if collection else b'') + sfnt


class FontFormatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.game = self.root/'steamapps/common/Counter-Strike Global Offensive/game'
        self.game.mkdir(parents=True)
        self.replacer = FontReplacer(str(self.root))

    def test_otf_ttc_names_and_extensions_are_accepted(self):
        for ext in ('otf', 'ttc'):
            with self.subTest(ext=ext):
                path = self.root/('custom.'+ext)
                path.write_bytes(font_bytes('Family 中文', ext == 'ttc'))
                self.assertTrue(self.replacer.validate_paths(str(path)))
                self.assertEqual(self.replacer.extract_font_name(str(path)), 'Family 中文')

    def test_xml_special_characters_in_family_and_filename_are_escaped(self):
        tree = ET.fromstring(FontConfigManager.generate_fonts_conf('A&B <家族>', 'A&B.ttf'))
        values = [x.text for x in tree.iter('fontpattern')]
        self.assertIn('A&B.ttf', values)
        self.assertIn('A&B <家族>', values)
        ET.fromstring(FontConfigManager.generate_global_conf('A&B <家族>'))

    def test_collection_without_faces_falls_back_to_filename(self):
        path = self.root/'fallback.ttc'
        path.write_bytes(b'ttcf'+struct.pack('>II', 0x10000, 0))
        self.assertEqual(self.replacer.extract_font_name(str(path)), 'fallback')

    def test_legacy_mac_family_names_use_macroman(self):
        name = 'Café'.encode('mac_roman')
        table = struct.pack('>HHH', 0, 1, 18) + struct.pack('>HHHHHH', 1, 0, 0, 1, len(name), 0) + name
        path = self.root/'mac.ttf'
        path.write_bytes(b'\x00\x01\x00\x00'+struct.pack('>HHHH', 1, 0, 0, 0)
                         + b'name'+struct.pack('>III', 0, 28, len(table))+table)
        self.assertEqual(self.replacer.extract_font_name(str(path)), 'Café')

    def test_custom_scale_is_applied_once_even_for_stratum_family(self):
        generated = [ET.fromstring(FontConfigManager.generate_fonts_conf('Stratum2 Bold', 'font.ttf', 1.2)),
                     ET.fromstring(FontConfigManager.generate_global_conf('Stratum2 Bold', 1.2))]
        scale_values = [x.text for root in generated for edit in root.iter('edit')
                        if edit.get('name') == 'pixelsize' for x in edit.iter('double') if x.text == '1.2']
        self.assertEqual(scale_values, ['1.2'])

    def test_scale_repair_preserves_first_original_backup(self):
        source = self.root/'custom.otf'
        source.write_bytes(font_bytes('Custom Family'))
        fonts = self.game/'csgo/panorama/fonts'
        fonts.mkdir(parents=True)
        original = fonts/'fonts.conf'
        original.write_bytes(b'original font config')
        result = self.replacer.replace_font(str(source), ui_scale=1.2)
        self.assertTrue(result['success'], result)
        global_conf = Path(self.replacer.get_global_conf_path())
        self.assertIn('<double>1.2</double>', global_conf.read_text(encoding='utf-8'))
        original.write_text('stale config', encoding='utf-8')
        result = self.replacer.ensure_font_replaced(str(source), ui_scale=1.2)
        self.assertTrue(result['repaired'])
        self.assertTrue(self.replacer.restore_font()['success'])
        self.assertEqual(original.read_bytes(), b'original font config')
        self.assertFalse((fonts/'custom.otf').exists())

    def test_diagnostic_records_failed_stage_without_full_paths(self):
        import app.logic.flash_diagnostics as diagnostics
        events = []
        def capture(event, **details):
            events.append((event, details))
        with patch.object(diagnostics, 'record', side_effect=capture):
            try:
                self.replacer.replace_font(str(self.root/'missing.ttf'))
            except ValueError:
                pass
        failures = [detail for event, detail in events if event == 'font_replace_failed']
        self.assertTrue(failures, events)
        self.assertEqual(failures[0]['stage'], 'validate_paths')
        self.assertNotIn(str(self.root), str(events))

    def test_diagnostic_reports_write_failure_and_keeps_original(self):
        import app.logic.flash_diagnostics as diagnostics
        events = []
        source = self.root/'font.ttf'; source.write_bytes(font_bytes('Example'))
        with patch.object(diagnostics, 'record', side_effect=lambda event, **details: events.append((event, details))), \
             patch.object(self.replacer, 'copy_font_file', side_effect=PermissionError('access denied')):
            result = self.replacer.replace_font(str(source))
        self.assertFalse(result['success'])
        failure = next(detail for event, detail in events if event == 'font_replace_failed')
        self.assertEqual(failure['stage'], 'copy_font')
        self.assertEqual(failure['error'], 'PermissionError')

    def test_non_ascii_font_filename_is_installed_under_stable_ascii_name(self):
        source = self.root/'字体.ttf'; source.write_bytes(font_bytes('Family 中文'))
        fonts = self.game/'csgo/panorama/fonts'; fonts.mkdir(parents=True)
        (fonts/'valve.ttf').write_bytes(b'unchanged')
        result = self.replacer.replace_font(str(source))
        self.assertTrue(result['success'], result)
        self.assertTrue(result['font_filename'].isascii())
        installed = fonts/result['font_filename']
        self.assertEqual(installed.read_bytes(), source.read_bytes())
        conf = ET.fromstring((fonts/'fonts.conf').read_text(encoding='utf-8'))
        self.assertIn(result['font_filename'], [x.text for x in conf.iter('fontpattern')])
        self.assertTrue(self.replacer.is_font_replacement_intact(str(source)))
        again = self.replacer.replace_font(str(source))
        self.assertEqual(again['font_filename'], result['font_filename'])
        self.assertTrue(self.replacer.restore_font()['success'])
        self.assertFalse(installed.exists())
        self.assertEqual((fonts/'valve.ttf').read_bytes(), b'unchanged')


if __name__ == '__main__':
    unittest.main()
