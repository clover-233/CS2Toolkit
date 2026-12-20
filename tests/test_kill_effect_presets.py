import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import copy


class Config:
    def __init__(self, data): self.config = copy.deepcopy(data)
    def get(self, key, default=None): return self.config.get(key, default)
    def set(self, key, value): self.config[key] = copy.deepcopy(value)


class KillEffectPresetTests(unittest.TestCase):
    def test_builtin_audio_respects_advanced_kill_master(self):
        self.api.select_builtin_icon(self.config, self.icon)
        event = self.config.get('gsi_events')[0]
        event.update(is_advanced=True, volume=80)
        self.assertEqual(self.api.builtin_audio_override(self.config, 1)[1], 80)
        event['master_volume'] = 25
        self.assertEqual(self.api.builtin_audio_override(self.config, 1)[1], 20)

    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.kill_effect_presets'), 'Paired built-in/custom schemes are missing')
        self.api = importlib.import_module('app.logic.kill_effect_presets')
        directory = tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        self.root = Path(directory.name); (self.root/'icons').mkdir(); (self.root/'audio').mkdir()
        self.icon = dict(id='cf-icon',kind='icon',style='crossfire',name='普通击杀',file='icons/cf.png')
        self.audio1 = dict(id='cf-audio1',kind='audio',style='crossfire',name='一杀',file='audio/cf1.wav',slots=['kill_1'],pack='default')
        self.audio2 = dict(id='cf-audio2',kind='audio',style='crossfire',name='二杀',file='audio/cf2.wav',slots=['kill_2'],pack='default')
        self.items = [self.icon,self.audio1,self.audio2]
        for item in self.items:(self.root/item['file']).write_bytes(b'fixture')
        (self.root/'catalog.json').write_text(json.dumps({'version':1,'items':self.items}),encoding='utf-8')
        patcher=patch('app.logic.builtin_media.library_root',return_value=self.root);patcher.start();self.addCleanup(patcher.stop)
        self.original = {'visual':{'kill_icon_path':'user.gif','kill_icons_1_5':[{'path':'one.png'}],
                          'kill_icon_width':321,'kill_icon_height':316,'kill_icon_offset_x':43,'kill_icon_bottom':150},
                         'gsi_events':[{'event':'kill','sound':'user.wav','volume':77},{'event':'active','sound':'other.wav'}]}
        self.config=Config(self.original)

    def test_builtin_choice_pairs_sound_and_custom_restores_untouched_original_preferences(self):
        self.api.select_builtin_icon(self.config,self.icon)
        effective=self.api.effective_kill_settings(self.config.get('visual'))
        self.assertEqual(effective['kill_icon_path'],str(self.root/self.icon['file']))
        self.assertEqual(self.api.builtin_audio_override(self.config,2),(str(self.root/self.audio2['file']),77))
        for key,value in self.original['visual'].items():self.assertEqual(self.config.get('visual')[key],value)
        self.assertEqual(self.config.get('gsi_events'),self.original['gsi_events'])
        self.api.set_scheme(self.config,'custom')
        self.assertEqual(self.api.effective_kill_settings(self.config.get('visual'))['kill_icon_path'],'user.gif')
        self.assertIsNone(self.api.builtin_audio_override(self.config,1))

    def test_geometry_changes_to_builtin_do_not_change_custom_size_or_position(self):
        self.api.select_builtin_icon(self.config,self.icon)
        visual=self.config.get('visual')
        self.api.set_kill_option(visual,'kill_icon_width',444)
        self.api.set_kill_option(visual,'kill_icon_offset_x',-80)
        self.assertEqual(visual['kill_icon_width'],321)
        self.assertEqual(visual['kill_icon_offset_x'],43)
        self.assertEqual(self.api.effective_kill_settings(visual)['kill_icon_width'],444)

    def test_missing_custom_defaults_do_not_couple_later_custom_changes_into_builtin(self):
        config=Config({'visual':{}})
        self.api.select_builtin_icon(config,self.icon)
        self.api.set_scheme(config,'custom')
        config.get('visual')['kill_icon_width']=444
        self.api.set_scheme(config,'builtin')
        self.assertEqual(self.api.effective_kill_settings(config.get('visual'))['kill_icon_width'],120)

    def test_advanced_builtin_slots_match_the_selected_style_and_preserve_custom_slots(self):
        self.api.select_builtin_icon(self.config,self.icon,3)
        active=self.api.effective_kill_settings(self.config.get('visual'))
        self.assertTrue(active['kill_icon_is_advanced'])
        self.assertEqual(active['kill_icons_1_5'][3]['path'],str(self.root/self.icon['file']))
        self.assertEqual(self.config.get('visual')['kill_icons_1_5'],[{'path':'one.png'}])

    def test_missing_builtin_audio_keeps_game_default_instead_of_playing_custom_audio(self):
        missing=dict(self.icon,style='no-sound-style',id='no-sound')
        self.items.append(missing)
        (self.root/'catalog.json').write_text(json.dumps({'version':1,'items':self.items}),encoding='utf-8')
        self.api.select_builtin_icon(self.config,missing)
        self.assertEqual(self.api.builtin_audio_override(self.config,1),('',77))

    def test_builtin_tenth_kill_is_not_clamped_to_five_and_later_uses_highest_available(self):
        tenth=dict(self.audio2,id='cf-audio10',file='audio/cf10.wav',slots=['kill_10'])
        (self.root/tenth['file']).write_bytes(b'tenth')
        self.items.append(tenth)
        (self.root/'catalog.json').write_text(json.dumps({'version':1,'items':self.items}),encoding='utf-8')
        self.api.select_builtin_icon(self.config,self.icon)
        for count in (10,18):
            self.assertEqual(self.api.builtin_audio_override(self.config,count),(str(self.root/tenth['file']),77))


if __name__=='__main__':unittest.main()
