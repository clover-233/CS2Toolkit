import importlib.util
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import time
import unittest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])


class NativeSceneTests(unittest.TestCase):
    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.native_hud_scene'),
                             'Independent HUD parts are missing')
        from app.logic import native_hud_scene
        return native_hud_scene

    def test_ow_cards_outlive_short_marker_and_keep_each_kills_age(self):
        api = self.api()
        root = Path(__file__).resolve().parents[1] / 'app/builtin_media'
        entry = 'icon:overwatch__killconfirm__textures__kill_effect_sheet.png'
        document = {'version':1, 'image_id':entry, 'animation':{'type':'native','profile':'overwatch'}}
        events = ({'image_id':entry,'age_ms':800,'feedback':{'target':'恐怖分子','headshot':True}},
                  {'image_id':entry,'age_ms':0,'feedback':{'target':'恐怖分子','headshot':False}})
        scene = api.prepare_scene(document, b'fixture', (320,320), root, events)
        self.assertEqual({part.name for part in scene.parts}, {'marker','cards'})
        self.assertEqual(scene.duration_ms, 3200)
        cards = next(part.effect for part in scene.parts if part.name=='cards')
        self.assertEqual(cards.duration_ms, 3200)
        self.assertLessEqual(scene.byte_count, 48*1024*1024)
        self.assertTrue(all(sum(part.effect.frame_durations_ms)==part.effect.duration_ms for part in scene.parts))

    def test_mw_has_separate_parts_and_only_moves_by_shared_configuration_offset(self):
        api = self.api()
        from types import SimpleNamespace
        parts = [SimpleNamespace(name='marker', anchor='center', offset=(0,0), size=(210,210)),
                 SimpleNamespace(name='cards', anchor='configured', offset=(0,0), size=(360,120))]
        scene = SimpleNamespace(parts=parts)
        first = api.scene_geometries(scene, (1920,1080), (800,660,320,320))
        moved = api.scene_geometries(scene, (1920,1080), (825,650,320,320))
        self.assertEqual(first[0], (855,435,210,210))
        for old,new in zip(first,moved):
            self.assertEqual((new[0]-old[0],new[1]-old[1]), (25,-10))
            self.assertEqual(new[2:],old[2:])

    def test_actual_markers_follow_user_position_instead_of_covering_crosshair(self):
        api=self.api()
        from app.logic import builtin_media as library
        for name in ('apex','overwatch','modernwarfare2019'):
            preset=library.find_entry('icon','preset:'+name)
            path=library.media_path(library.find_entry('icon',preset['series'][0]))
            document=json.loads(path.read_bytes())
            scene=api.prepare_scene(document,path.read_bytes(),(320,320),library.library_root())
            geometry=api.scene_geometries(scene,(1920,1080),(800,660,320,320))
            marker=next(rect for part,rect in zip(scene.parts,geometry) if part.name=='marker')
            self.assertEqual((marker[0]+marker[2]/2,marker[1]+marker[3]/2),(960,820),name)
            self.assertFalse(marker[0]<=960<marker[0]+marker[2] and marker[1]<=540<marker[1]+marker[3],name)

    def test_bridge_publishes_all_parts_with_one_clock_and_physical_pixel_mapping(self):
        from app.logic.gamebar_bridge import GameBarBridge
        from types import SimpleNamespace
        self.assertTrue(hasattr(GameBarBridge,'present_scene'), 'Atomic multi-part transport is missing')
        image=QImage(8,8,QImage.Format_ARGB32);image.fill(Qt.red)
        effect=SimpleNamespace(frames=(image,),duration_ms=3200,frame_durations_ms=(3200,))
        parts=[SimpleNamespace(name='marker',effect=effect),SimpleNamespace(name='cards',effect=effect)]
        with tempfile.TemporaryDirectory() as directory:
            bridge=GameBarBridge(root=Path(directory),auto_timer=False)
            try:
                bridge.configure(True,True,(1920,1080),origin=(-1920,0),pixel_ratio=1.5)
                bridge.present_scene(parts,[(100,200,50,50),(700,800,300,90)])
                deadline=time.monotonic()+5
                while time.monotonic()<deadline and bridge.stats()['pending']:
                    APP.processEvents();time.sleep(.01)
                channel=bridge._snapshot()['channels'][0]
                self.assertEqual([p['geometry'] for p in channel['parts']],
                                 [[150,300,75,75],[1050,1200,450,135]])
                self.assertEqual(len({p['media']['started_at_ms'] for p in channel['parts']}),1)
                self.assertLess(len(json.dumps(bridge._snapshot()).encode()),65536)
                clock=channel['parts'][0]['media']['started_at_ms']
                bridge.update_scene_geometry([(110,210,50,50),(710,810,300,90)])
                changed=bridge._snapshot()['channels'][0]['parts']
                self.assertEqual(changed[0]['geometry'],[165,315,75,75])
                self.assertEqual(changed[0]['media']['started_at_ms'],clock)
                bridge.clear('kill')
                self.assertFalse(bridge._snapshot()['channels'])
            finally:bridge.close(wait=True)


if __name__ == '__main__': unittest.main()
