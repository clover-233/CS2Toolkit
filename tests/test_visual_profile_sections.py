import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
from app.logic.config_manager import ConfigManager


class VisualProfileSectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = ConfigManager.__new__(ConfigManager)
        self.manager.work_dir = str(self.root)
        self.manager.presets_file = str(self.root/'preconfig.json')
        self.manager.config = {'visual': {}, 'launch_use_vulkan': False}
        for name in ('flash.png', 'kill.gif', 'death.webm'):
            (self.root/name).write_bytes(name.encode())
        self.visual = {'flash_enabled':True, 'flash_path':str(self.root/'flash.png'),
            'flash_reduce_volume_percent':30, 'kill_icon_enabled':True,
            'kill_icon_path':str(self.root/'kill.gif'), 'kill_icons_1_5':[{'path':str(self.root/'kill.gif'),'duration':2}],
            'kill_icon_width':320, 'death_media_enabled':True,
            'death_media_path':str(self.root/'death.webm'), 'boss_key_url':'https://example.com',
            'visual_master_enabled':True}
        self.manager.config['visual'] = copy.deepcopy(self.visual)
        self.path = self.root/'profile.zip'

    def export(self, selections):
        ok,msg = self.manager.export_config(str(self.path),'test',selections=selections)
        self.assertTrue(ok,msg)
        with zipfile.ZipFile(self.path) as archive:
            return json.loads(archive.read('config.json')),archive.namelist()

    def test_export_each_group_includes_only_its_fields_and_media(self):
        for group,prefixes,resource in (
            ('visual_flash',('flash_',),'flash.png'),
            ('visual_kill',('kill_icon','kill_icons'),'kill.gif'),
            ('visual_death',('death_','boss_key_'),'death.webm')):
            with self.subTest(group=group):
                data, files = self.export({group:True})
                self.assertTrue(data.get('visual'))
                self.assertTrue(all(k.startswith(prefixes) for k in data['visual']))
                self.assertEqual([Path(n).name for n in files if n.startswith('resources/')],[resource])
                self.assertNotIn('launch_use_vulkan',data)
                self.assertEqual(self.manager.config['visual'], self.visual)

    def test_partial_import_preserves_unselected_groups_and_shared_settings(self):
        self.export({'visual':True})
        local = {'flash_enabled':False,'kill_icon_enabled':False,'kill_icon_width':777,
                 'death_media_path':'local death','boss_key_url':'local url','visual_master_enabled':False}
        self.manager.config['visual'] = copy.deepcopy(local)
        ok,msg = self.manager.import_config(str(self.path),{'visual_flash':True})
        self.assertTrue(ok,msg)
        actual = self.manager.config['visual']
        self.assertTrue(actual['flash_enabled'])
        self.assertEqual(Path(actual['flash_path']).read_bytes(), b'flash.png')
        for key in local:
            if not key.startswith('flash_'):
                self.assertEqual(actual[key], local[key], key)
        self.assertFalse(self.manager.config['launch_use_vulkan'])

    def test_availability_uses_actual_sections_including_legacy_profiles(self):
        self.export({'visual_flash':True})
        sections = self.manager.get_importable_sections(str(self.path))
        self.assertTrue(sections.get('visual_flash'))
        self.assertFalse(sections.get('visual_kill'))
        self.assertFalse(sections.get('visual_death'))
        self.export({'visual':True})
        sections = self.manager.get_importable_sections(str(self.path))
        self.assertTrue(all(sections.get(k) for k in ('visual_flash','visual_kill','visual_death')))

    def test_legacy_false_disables_all_and_default_export_keeps_all(self):
        data,files = self.export({'visual':False})
        self.assertNotIn('visual',data)
        data,files = self.export(None)
        self.assertTrue(data['visual']['flash_enabled'])
        self.assertTrue(data['visual']['kill_icon_enabled'])
        self.assertTrue(data['visual']['death_media_enabled'])
        self.manager.config['visual'] = {'flash_enabled':False}
        ok,msg=self.manager.import_config(str(self.path),{'visual':False})
        self.assertTrue(ok,msg)
        self.assertEqual(self.manager.config['visual'],{'flash_enabled':False})

    def test_import_death_includes_web_switch_and_preserves_kill_gif(self):
        self.export({'visual':True})
        self.manager.config['visual'] = {'kill_icons_1_5':[{'path':'local.gif'}],'flash_path':'local.png'}
        ok,msg=self.manager.import_config(str(self.path),{'visual_death':True})
        self.assertTrue(ok,msg)
        result=self.manager.config['visual']
        self.assertEqual(result['boss_key_url'],'https://example.com')
        self.assertEqual(result['kill_icons_1_5'],[{'path':'local.gif'}])
        self.assertEqual(result['flash_path'],'local.png')

    def test_dialogs_have_three_independent_checkboxes(self):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        from app.ui.pages.setting_page import ExportConfigDialog, ImportConfirmDialog
        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        export = ExportConfigDialog(parent)
        self.addCleanup(export.deleteLater)
        self.assertNotIn('visual',export.checkboxes)
        self.assertTrue(all(k in export.checkboxes for k in ('visual_flash','visual_kill','visual_death')))
        dialog=ImportConfirmDialog({}, {'visual_flash':True,'visual_kill':False,'visual_death':True},parent)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.checkboxes['visual_kill'].isEnabled())
        self.assertTrue(dialog.checkboxes['visual_death'].isChecked())
