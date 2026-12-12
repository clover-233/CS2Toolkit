"""Exercise 3D integration against the current application, with isolated config."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import unittest
from unittest.mock import patch

import test_gsi_config_sync as fixture


class Pet3DIntegrationTests(unittest.TestCase):
    def setUp(self):
        # Earlier widget-only tests leave Qt/Python cycles. Reclaim them before
        # FluentWindow reapplies the global weak-key stylesheet registry.
        import gc
        fixture.APP.processEvents()
        gc.collect()
        fixture.GsiAutoSyncIntegrationTests.setUp(self)
    close_window=fixture.GsiAutoSyncIntegrationTests.close_window

    def test_default_off_pet_page_preserves_current_services_and_version(self):
        window=self.window
        self.assertEqual(window.version,'1.7.0')
        self.assertTrue(hasattr(window,'pet3d_manager'))
        self.assertTrue(hasattr(window,'pet_page'))
        self.assertTrue(hasattr(window,'go_pet_tab'))
        self.assertTrue(hasattr(window,'killconfirm_bridge'))
        self.assertTrue(hasattr(window,'builtin_resources'))
        self.assertTrue(hasattr(window,'_update_download_bar'))
        self.assertFalse(window.pet3d_manager._enabled)
        self.assertIsNone(window.pet3d_manager.renderer.scene)
        self.assertIsNone(window.pet3d_manager.renderer._context)

    def test_shared_gsi_delivery_reaches_pet_without_starting_another_server(self):
        window=self.window
        self.assertTrue(hasattr(window,'pet3d_manager'))
        payload={'player':{'activity':'playing','state':{'health':100},'match_stats':{}},
                 'map':{'phase':'live','name':'de_dust2'},'round':{'phase':'live'}}
        with patch.object(window.pet3d_manager,'process_gsi') as process:
            window.handle_gsi_data_on_ui_thread(payload)
        process.assert_called_once_with(payload)

    def test_global_display_and_loop_controls_reach_live_manager_without_enabling_pet(self):
        window=self.window
        page=window.pet_page
        page.global_display_card.switchButton.setChecked(True)
        self.assertTrue(window.config_manager.get('pet3d')['show_globally'])
        self.assertTrue(window.pet3d_manager._config['show_globally'])
        self.assertFalse(window.pet3d_manager._frame_timer.isActive())
        page.pet3d_widget.preview_loop_check.setChecked(True)
        self.assertTrue(window.pet3d_manager._config['preview_loop'])
        page.reload_from_config()
        self.assertTrue(page.global_display_card.switchButton.isChecked())

    def test_explicit_reset_synchronizes_disabled_runtime(self):
        window=self.window
        self.assertTrue(hasattr(window,'pet3d_manager'))
        window.config_manager.set('pet3d',{'enabled':True,'model':'missing.glb'})
        # Runtime flag deliberately differs, as it can after an external reset.
        window.pet3d_manager._enabled=True
        window.config_manager.reset_all()
        window._sync_pet_config()
        self.assertFalse(window.pet3d_manager._enabled)
        self.assertFalse(window.pet3d_manager._frame_timer.isActive())

    def test_sync_refreshes_go_snapshot_after_mutual_exclusion(self):
        window=self.window
        window.config_manager.set('go_pet',{'enabled':True,'display_mode':'game','events':[]})
        window.config_manager.set('pet3d',{'enabled':True,'model':'missing.glb'})
        window.config_manager.set('pet_type','pet3d')
        window.go_pet_tab.reload_from_config()
        window._sync_pet_config()
        self.assertFalse(window.go_pet_tab.pet_config['enabled'])

    def test_enabling_go_cancels_an_independent_3d_preview(self):
        window=self.window
        window.pet3d_manager._previewing=True
        window.pet3d_manager._enabled=False
        window.pet_page._on_go_pet_enabled(True)
        self.assertFalse(window.pet3d_manager._previewing)
        self.assertFalse(window.pet3d_manager._frame_timer.isActive())

    def test_global_config_roundtrip_reports_pet_and_normalizes_import(self):
        import json,zipfile
        from pathlib import Path
        from app.logic.config_manager import IMPORT_SELECTION_DEFAULTS
        manager=self.window.config_manager
        archive=Path(self.temp.name)/'pet-config.zip'
        selection={key:key=='pet3d' for key in IMPORT_SELECTION_DEFAULTS}
        with zipfile.ZipFile(archive,'w') as output:
            output.writestr('config.json',json.dumps({'pet_type':'invalid','pet3d':{
                'model':'pet.glb','bindings':'invalid','events':{}}}))
        self.assertTrue(manager.get_importable_sections(str(archive))['pet3d'])
        success,message=manager.import_config(str(archive),selection)
        self.assertTrue(success,message)
        self.assertEqual(manager.get('pet_type'),'go')
        self.assertEqual(manager.get('pet3d')['bindings'],[])
        self.assertEqual(manager.get('pet3d')['events'],[])
        self.assertFalse(manager.get('pet3d')['enabled'])
        manager.set('pet3d',{'model':'pet.glb','offset_x':123,'offset_y':456,
                             'profiles':[{'id':'x','offset_x':321,'offset_y':654}]})
        success,message=manager.export_config(str(archive),'pet config',selections=selection)
        self.assertTrue(success,message)
        with zipfile.ZipFile(archive) as incoming:
            meta=json.loads(incoming.read('meta.json'))
            config=json.loads(incoming.read('config.json'))
        self.assertEqual(len([v for v in meta['included_resources'] if '3D' in v]),1)
        self.assertNotIn('offset_x',config['pet3d'])
        self.assertNotIn('offset_x',config['pet3d']['profiles'][0])


class Pet3DImportSelectionTests(unittest.TestCase):
    def test_defaults_and_import_selection_include_disabled_pet(self):
        import ast
        from pathlib import Path
        import app.logic.config_manager as module
        self.assertTrue(module.IMPORT_SELECTION_DEFAULTS.get('pet3d'))
        tree=ast.parse(Path(module.__file__).read_text(encoding='utf-8'))
        blocks=[node for node in ast.walk(tree) if isinstance(node,ast.Dict)
                and {'pet_type','pet3d'}.issubset({k.value for k in node.keys if isinstance(k,ast.Constant)})]
        self.assertGreaterEqual(len(blocks),2)
