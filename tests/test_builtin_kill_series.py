import copy
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QWidget
from app.logic import builtin_media as library
from app.logic.kill_effect_presets import select_builtin_icon, effective_kill_settings, builtin_audio_override
from app.ui.builtin_media_dialog import BuiltinMediaDialog
from app.logic.visual_handler import VisualHandler

APP = QApplication.instance() or QApplication([])


class Config:
    def __init__(self): self.data = {'visual': {'kill_icon_path': 'my.gif'}}
    def get(self, key, default=None): return self.data.get(key, default)
    def set(self, key, value): self.data[key] = copy.deepcopy(value)


class BuiltinKillSeriesTests(unittest.TestCase):
    def test_real_library_lists_complete_schemes_not_raw_textures(self):
        parent = QWidget(); self.addCleanup(parent.deleteLater)
        dialog = BuiltinMediaDialog('icon', parent); self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.entries)
        self.assertTrue(all(entry.get('series') for entry in dialog.entries))
        self.assertEqual(sum(entry['style'] == 'valorant' for entry in dialog.entries), 1)
        self.assertFalse(any('BaseT1_FX' in entry['name'] for entry in dialog.entries))
        dialog.close()

    def test_choosing_doubao_configures_whole_streak_and_keeps_custom_files(self):
        preset = library.find_entry('icon', 'preset:doubao')
        self.assertIsNotNone(preset)
        config = Config(); select_builtin_icon(config, preset)
        active = effective_kill_settings(config.get('visual'))
        self.assertEqual(len(active['kill_icon_series']), 5)
        self.assertEqual(len(set(active['kill_icon_series'])), 5)
        self.assertTrue(active['kill_icon_series'][1].endswith('2kill__native.killfx'))
        self.assertEqual(config.get('visual')['kill_icon_path'], 'my.gif')
        self.assertIn('2kill.wav', builtin_audio_override(config, 2)[0])
        self.assertIn('5kill.wav', builtin_audio_override(config, 8)[0])

    def test_previously_selected_single_doubao_badge_now_resolves_whole_scheme(self):
        config = Config()
        config.data['visual'].update(kill_icon_scheme='builtin', kill_icon_builtin={
            'icon_id': 'native:icon:doubao__killconfirm__textures__1kill.png', 'advanced': True})
        active = effective_kill_settings(config.get('visual'))
        # Old advanced=True with no slot choices is an incomplete series choice,
        # not five explicit user overrides of the first badge.
        self.assertEqual(len(set(active['kill_icon_series'])), 5)
        self.assertFalse(active['kill_icon_is_advanced'])

    def test_crossfire_has_six_kill_badges_in_one_scheme(self):
        config = Config(); preset = library.find_entry('icon', 'preset:crossfire')
        self.assertIsNotNone(preset); select_builtin_icon(config, preset)
        self.assertEqual(len(effective_kill_settings(config.get('visual'))['kill_icon_series']), 6)

    def test_dagoujiao_default_reaches_epic_at_fifth_kill_with_matching_audio(self):
        config = Config()
        select_builtin_icon(config, library.find_entry('icon', 'preset:dagoujiao'))
        active = effective_kill_settings(config.get('visual'))
        self.assertEqual(len(active['kill_icon_series']), 5)
        self.assertTrue(all(path.endswith('common__native.killfx')
                            for path in active['kill_icon_series'][:4]))
        self.assertTrue(active['kill_icon_series'][4].endswith('epic__native.killfx'))
        for count in (1, 4, 5, 8):
            with self.subTest(kill_count=count):
                expected = 'common.wav' if count < 5 else 'epic.wav'
                self.assertTrue(builtin_audio_override(config, count)[0].endswith(expected))
        self.assertEqual(config.get('visual')['kill_icon_path'], 'my.gif')

    def test_dagoujiao_animals_pack_is_selectable_with_its_own_paired_sound(self):
        choices = [entry for entry in library.catalog_choices('icon') if entry['style'] == 'dagoujiao']
        animals = next((entry for entry in choices if entry['id'] == 'preset:dagoujiao_animals'), None)
        self.assertIsNotNone(animals)
        # Ice dog and the other editable source images are slot choices, not packs.
        self.assertEqual({entry['id'] for entry in choices}, {'preset:dagoujiao', 'preset:dagoujiao_animals'})
        config = Config(); select_builtin_icon(config, animals)
        paths = effective_kill_settings(config.get('visual'))['kill_icon_series']
        self.assertEqual(len(paths), 5)
        self.assertTrue(all(path.endswith('dagoujiao_animals__animals__native.killfx') for path in paths))
        for count in (1, 5, 8):
            with self.subTest(kill_count=count):
                self.assertTrue(builtin_audio_override(config, count)[0].endswith(
                    'dagoujiao__dagoujiao_animals__animals.mp3'))
        self.assertEqual(config.get('visual')['kill_icon_path'], 'my.gif')

    def test_old_dagoujiao_common_choice_migrates_to_the_complete_default_pack(self):
        config = Config()
        config.data['visual'].update(kill_icon_scheme='builtin', kill_icon_builtin={
            'icon_id': 'native:icon:dagoujiao__killconfirm__textures__common.png', 'advanced': True})
        paths = effective_kill_settings(config.get('visual'))['kill_icon_series']
        self.assertEqual(len(paths), 5)
        self.assertTrue(paths[-1].endswith('epic__native.killfx'))
        self.assertTrue(builtin_audio_override(config, 5)[0].endswith('dagoujiao__dagoujiao__epic.wav'))

    def test_one_advanced_override_keeps_sixth_stage_of_base_scheme(self):
        config = Config(); select_builtin_icon(config, library.find_entry('icon', 'preset:crossfire'))
        select_builtin_icon(config, library.find_entry('icon', 'preset:doubao'), 0)
        active = effective_kill_settings(config.get('visual'))
        self.assertTrue(active['kill_icon_is_advanced'])
        self.assertEqual(len(active['kill_icons_1_5']), 6)
        self.assertIn('badge_multi6', active['kill_icons_1_5'][5]['path'])
        self.assertIn('__6.wav', builtin_audio_override(config, 6)[0])

    def test_game_events_advance_preset_and_rejoining_same_map_prewarms_first_stage(self):
        config = Config(); config.data['visual']['kill_icon_enabled'] = True
        select_builtin_icon(config, library.find_entry('icon', 'preset:doubao'))
        paths = effective_kill_settings(config.get('visual'))['kill_icon_series']
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *a: None,
                                  foreground_game=lambda: None, place_overlay=lambda *a: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker), \
                patch('app.logic.visual_handler.record'):
            handler = VisualHandler(config)
            shown = []; handler.signals.show_kill_icon.connect(shown.append)
            def packet(kills):
                return {'provider': {'steamid': 'self'}, 'map': {'name': 'de_test'}, 'round': {'phase': 'live'},
                        'player': {'steamid': 'self', 'team': 'T', 'activity': 'playing',
                        'state': {'health': 100}, 'match_stats': {'kills': kills}}}
            try:
                handler.process_gsi(packet(0)); handler.process_gsi(packet(1)); handler.process_gsi(packet(2))
                self.assertEqual(shown, paths[:2])
                handler.process_gsi({})
                with patch.object(handler.overlay.kill_icon_label, 'prewarm_media') as warm:
                    handler.process_gsi(packet(2))
                    self.assertTrue(any(call.args[0] == [paths[0]] for call in warm.call_args_list))
            finally:
                handler.cleanup(); handler.deleteLater(); APP.processEvents()

    def test_fifth_stage_override_does_not_replace_sixth_stage_audio(self):
        config = Config(); select_builtin_icon(config, library.find_entry('icon', 'preset:crossfire'))
        select_builtin_icon(config, library.find_entry('icon', 'preset:doubao'), 4)
        self.assertIn('5kill.wav', builtin_audio_override(config, 5)[0])
        self.assertIn('crossfire__crossfire_swat_gr__6.wav', builtin_audio_override(config, 6)[0])

    def test_valorant_uses_compositions_instead_of_particles_or_masks(self):
        preset = library.find_entry('icon', 'preset:valorant')
        self.assertIsNotNone(preset)
        self.assertEqual(len(preset['series']), 6)
        for identity in preset['series']:
            entry = library.find_entry('icon', identity)
            data = json.loads(library.media_path(entry).read_text(encoding='utf-8'))
            self.assertEqual(data['animation']['type'], 'layers')
            ids = [layer['image_id'] for layer in data['layers']]
            self.assertTrue(any('Base_Emblem' in value for value in ids))
            self.assertTrue(any('Base_KillPip' in value for value in ids))

    def test_custommodule_sheet_is_decoded_using_its_actual_frame_metadata(self):
        entry = library.find_entry('icon', 'native:icon:custommodule__iconpacks__custommodule__1.png')
        data = json.loads(library.media_path(entry).read_text(encoding='utf-8'))
        self.assertEqual(data['animation']['type'], 'atlas')
        self.assertEqual((data['animation']['columns'], data['animation']['rows'], data['animation']['frames']), (11, 5, 46))


if __name__ == '__main__': unittest.main()
