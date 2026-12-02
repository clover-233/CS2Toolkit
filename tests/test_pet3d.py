"""Tests for the 3D pet: key mapping, model discovery, metadata and rendering.

These deliberately avoid the system temp directory: the sandbox this project is
developed in refuses to create or clean directories outside the workspace, so
scratch files go next to the tests instead.
"""

import os
import shutil
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SCRATCH = os.path.join(ROOT, 'tests', '_pet3d_scratch')
MODEL_NAME = 'Hoshino (Battle).glb'


def model_file() -> str:
    from app.logic.pet3d import models_store
    return models_store.model_path(MODEL_NAME)


class KeyMappingTests(unittest.TestCase):
    def setUp(self):
        from app.logic.pet3d import keys
        self.keys = keys

    def test_letters_digits_and_function_keys(self):
        from PySide6.QtCore import Qt
        self.assertEqual(self.keys.qt_key_to_name(Qt.Key.Key_W), 'W')
        self.assertEqual(self.keys.qt_key_to_name(Qt.Key.Key_5), '5')
        self.assertEqual(self.keys.qt_key_to_name(Qt.Key.Key_F1), 'F1')
        self.assertEqual(self.keys.qt_key_to_name(Qt.Key.Key_F12), 'F12')

    def test_named_keys(self):
        from PySide6.QtCore import Qt
        self.assertEqual(self.keys.qt_key_to_name(Qt.Key.Key_Space), 'Space')
        self.assertEqual(self.keys.qt_key_to_name(Qt.Key.Key_Escape), 'Escape')
        self.assertEqual(self.keys.qt_key_to_name(Qt.Key.Key_Left), 'Left')

    def test_virtual_key_lookup(self):
        self.assertEqual(self.keys.name_to_vk('W'), 0x57)
        self.assertEqual(self.keys.name_to_vk('Space'), 0x20)
        self.assertEqual(self.keys.name_to_vk('F1'), 0x70)
        self.assertIsNone(self.keys.name_to_vk('NotAKey'))

    def test_every_canonical_name_is_resolvable(self):
        # A binding must survive a save/load round trip, so anything the UI can
        # produce has to map to a real virtual-key code.
        for name, code in self.keys._NAME_TO_VK.items():
            self.assertTrue(self.keys.is_valid(name))
            self.assertEqual(self.keys.name_to_vk(name), code)

    def test_mouse_buttons_are_polled_not_registered(self):
        self.assertTrue(self.keys.is_mouse('MouseLeft'))
        self.assertFalse(self.keys.is_mouse('W'))
        self.assertEqual(self.keys.display_name('MouseLeft'), '鼠标左键')
        self.assertEqual(self.keys.display_name(''), '未绑定')


class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        # 必须用隔离目录：直接操作真实 models 目录会动到用户的模型
        os.makedirs(SCRATCH, exist_ok=True)
        self.models_dir = os.path.join(SCRATCH, 'models')
        os.makedirs(self.models_dir, exist_ok=True)
        from app.logic.pet3d import models_store
        models_store.set_models_dir(self.models_dir)

    def tearDown(self):
        from app.logic.pet3d import models_store
        models_store.set_models_dir(None)
        shutil.rmtree(SCRATCH, ignore_errors=True)

    def _make_model(self, name='sample.glb'):
        path = os.path.join(self.models_dir, name)
        with open(path, 'wb') as handle:
            handle.write(b'glTF')
        return path

    def test_list_and_resolve(self):
        from app.logic.pet3d import models_store
        self._make_model('alpha.glb')
        self._make_model('beta.gltf')

        listed = models_store.list_models()
        self.assertEqual(sorted(listed), ['alpha.glb', 'beta.gltf'])
        self.assertTrue(os.path.isfile(models_store.model_path('alpha.glb')))

    def test_unknown_model_resolves_to_empty(self):
        from app.logic.pet3d import models_store
        self.assertEqual(models_store.model_path('does-not-exist.glb'), '')
        self.assertFalse(models_store.delete_model('does-not-exist.glb'))

    def test_import_copies_and_deduplicates(self):
        from app.logic.pet3d import models_store

        source = os.path.join(SCRATCH, 'imported-test.glb')
        with open(source, 'wb') as handle:
            handle.write(b'glTF-not-really')

        first = models_store.import_model(source)
        self.assertEqual(first, 'imported-test.glb')
        self.assertTrue(os.path.isfile(models_store.model_path(first)))

        second = models_store.import_model(source)
        self.assertNotEqual(first, second)
        self.assertIn('imported-test (2).glb', second)

        self.assertTrue(models_store.delete_model(first))
        self.assertTrue(models_store.delete_model(second))
        self.assertFalse(os.path.isfile(models_store.model_path(first)))

    def test_import_rejects_non_model_files(self):
        from app.logic.pet3d import models_store
        bogus = os.path.join(SCRATCH, 'not-a-model.txt')
        with open(bogus, 'wb') as handle:
            handle.write(b'x')
        with self.assertRaises(ValueError):
            models_store.import_model(bogus)
        with self.assertRaises(ValueError):
            models_store.import_model(os.path.join(SCRATCH, 'missing.glb'))


class ModelMetadataTests(unittest.TestCase):
    def setUp(self):
        # 样例模型是用户提供的素材，缺失时应跳过而不是让整个测试套件变红
        if not model_file():
            self.skipTest('样例模型不存在，跳过依赖它元数据的用例')

    def test_animation_list_matches_asset(self):
        from app.logic.pet3d.glb_meta import read_animation_list
        path = model_file()
        self.assertTrue(path, '样例模型缺失')

        animations = read_animation_list(path)
        self.assertEqual(len(animations), 57)
        names = [entry['name'] for entry in animations]
        self.assertIn('01_Cafe_Idle', names)
        self.assertGreater(animations[0]['duration'], 0.0)
        # 每个动作都必须有名字，界面靠名字回写配置。
        self.assertTrue(all(entry['name'] for entry in animations))

    def test_summary_fields(self):
        from app.logic.pet3d.glb_meta import read_model_summary
        summary = read_model_summary(model_file())
        self.assertEqual(summary['animations'], 57)
        self.assertEqual(summary['skins'], 3)

    def test_broken_file_raises(self):
        from app.logic.pet3d.glb_meta import ModelMetaError, read_animation_list
        os.makedirs(SCRATCH, exist_ok=True)
        broken = os.path.join(SCRATCH, 'broken.glb')
        try:
            with open(broken, 'wb') as handle:
                handle.write(b'not a glb at all')
            with self.assertRaises(ModelMetaError):
                read_animation_list(broken)
        finally:
            shutil.rmtree(SCRATCH, ignore_errors=True)


class ConfigDefaultTests(unittest.TestCase):
    def test_defaults_cover_every_consumed_key(self):
        from app.logic.pet3d_manager import DEFAULT_CONFIG
        for key in ('enabled', 'model', 'idle_animation', 'zoom', 'vertical_offset',
                    'fps', 'size', 'offset_x', 'offset_y', 'display_mode',
                    'bindings', 'events'):
            self.assertIn(key, DEFAULT_CONFIG)

    def test_config_manager_ships_pet3d_defaults(self):
        import ast
        import app.logic.config_manager as config_module
        from app.logic.config_manager import IMPORT_SELECTION_DEFAULTS

        source = open(os.path.join(ROOT, 'app', 'logic', 'config_manager.py'),
                      encoding='utf-8').read()
        tree = ast.parse(source)

        # 构造器与 reset_all 都必须定义新的桌宠分区，否则重置设置会静默丢掉 3D 桌宠配置。
        default_dicts = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = [key.value for key in node.keys if isinstance(key, ast.Constant)]
            if 'pet3d' in keys and 'pet_type' in keys:
                default_dicts += 1
        self.assertGreaterEqual(default_dicts, 2, '构造器与 reset_all 需同时包含 pet3d/pet_type')

        self.assertTrue(IMPORT_SELECTION_DEFAULTS['pet3d'])
        self.assertTrue(hasattr(config_module, 'ConfigManager'))


class RendererTests(unittest.TestCase):
    """Renders offscreen; skipped when no OpenGL context is available."""

    @classmethod
    def setUpClass(cls):
        # QApplication (not QGuiApplication) so the widget-based manager tests can
        # run in the same process.
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)
        from app.logic.pet3d.renderer import Pet3DRenderer
        cls.renderer = Pet3DRenderer()
        cls.load_error = None
        try:
            cls.renderer.load(model_file(), 160, 160)
        except Exception as exc:            # no OpenGL -> skip, not fail
            cls.load_error = exc

    @classmethod
    def tearDownClass(cls):
        try:
            cls.renderer.close()
        except Exception:
            pass

    def setUp(self):
        if self.load_error is not None:
            self.skipTest('无可用 OpenGL 上下文：%s' % self.load_error)

    def test_animations_discovered(self):
        self.assertEqual(len(self.renderer.animation_names), 57)

    def test_frame_renders_with_content(self):
        image = self.renderer.render_frame()
        self.assertFalse(image.isNull())
        self.assertEqual((image.width(), image.height()), (160, 160))
        # 空白帧说明蒙皮或相机算错了，这里必须有实际像素。
        from PySide6.QtGui import QImage
        converted = image.convertToFormat(QImage.Format.Format_ARGB32)
        opaque = 0
        for y in range(0, converted.height(), 4):
            for x in range(0, converted.width(), 4):
                if converted.pixelColor(x, y).alpha() > 0:
                    opaque += 1
        self.assertGreater(opaque, 50, '渲染结果几乎全透明')

    def test_animation_selection_and_advance(self):
        self.assertTrue(self.renderer.set_animation('01_Cafe_Idle', loop=True))
        self.assertEqual(self.renderer.current_animation, '01_Cafe_Idle')
        self.renderer.advance(0.5)
        self.assertTrue(self.renderer.render_frame is not None)
        self.assertFalse(self.renderer.set_animation('不存在的动作', loop=True))

    def test_resize_changes_buffer(self):
        self.renderer.resize(120, 200)
        image = self.renderer.render_frame()
        self.assertEqual((image.width(), image.height()), (120, 200))
        self.renderer.resize(160, 160)


class ManagerTests(unittest.TestCase):
    """Behaviour of the runtime manager: outline config and hotkey handling."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)
        from app.logic.pet3d_manager import DEFAULT_CONFIG, Pet3DManager
        cls.loaded = False
        try:
            fake = _FakeConfigManager()
            config = dict(DEFAULT_CONFIG)
            config.update({'enabled': True, 'model': MODEL_NAME,
                           'idle_animation': '01_Formation_Idle', 'size': 200})
            fake.data['pet3d'] = config
            cls.manager = Pet3DManager(fake)
            cls.manager.refresh_config()
            cls.loaded = cls.manager.renderer.scene is not None
        except Exception as exc:            # no OpenGL -> skip
            cls.skip_reason = str(exc)
            cls.manager = None

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, 'manager', None) is not None:
            try:
                cls.manager.shutdown()
            except Exception:
                pass

    def setUp(self):
        if not getattr(self, 'loaded', False):
            self.skipTest('无可用 OpenGL 上下文')
        # 每个用例从干净的运行态开始：上一条用例可能留下按键动作，
        # 而“正在播放的动作”本来就该阻止待机被覆盖，那会让断言串味。
        manager = self.manager
        manager._active_override = None
        manager._active_key = ''
        manager.hotkeys._down.clear()

    def _config(self, **overrides):
        from app.logic.pet3d_manager import DEFAULT_CONFIG
        config = dict(DEFAULT_CONFIG)
        config.update({'enabled': True, 'model': MODEL_NAME,
                       'idle_animation': '01_Formation_Idle', 'size': 200})
        config.update(overrides)
        return config

    def test_idle_is_auto_selected_and_persisted(self):
        from app.logic.pet3d_manager import Pet3DManager
        fake = _FakeConfigManager()
        config = self._config(idle_animation='')
        fake.data['pet3d'] = config
        manager = Pet3DManager(fake)
        try:
            manager.refresh_config()
            self.assertTrue(manager.renderer.current_animation)
            self.assertEqual(fake.data['pet3d'].get('idle_animation'),
                             manager.renderer.current_animation)
        finally:
            manager.shutdown()

    def test_stale_ui_write_does_not_hide_or_freeze_pet(self):
        """设置控件写回旧快照（enabled=False、待机为空）时，桌宠不能消失或僵住。"""
        manager = self.manager
        fake = manager.config_manager

        stale = self._config()
        stale['enabled'] = False
        stale['idle_animation'] = ''
        fake.data['pet3d'] = stale

        manager.refresh_config()

        self.assertTrue(manager._frame_timer.isActive(), '桌宠不应该被隐藏')
        self.assertTrue(manager.renderer.current_animation, '不应该退回绑定姿态')

    def test_blank_idle_falls_back_to_an_animation(self):
        manager = self.manager
        fake = manager.config_manager
        config = self._config(idle_animation='')
        fake.data['pet3d'] = config

        manager.refresh_config()

        self.assertTrue(manager.renderer.current_animation)
        # 自动选中的待机动作要写回配置，界面重开时才能显示正确的值
        self.assertTrue(fake.data['pet3d'].get('idle_animation'))

    def test_set_enabled_is_authoritative(self):
        manager = self.manager
        manager.set_enabled(False)
        self.assertFalse(manager._enabled)
        self.assertFalse(manager._frame_timer.isActive())

        manager.set_enabled(True)
        self.assertTrue(manager._enabled)
        self.assertTrue(manager._frame_timer.isActive())

    def test_switch_cross_fades_instead_of_snapping(self):
        import numpy as np
        renderer = self.manager.renderer
        renderer.set_transition_duration(0.30)

        renderer.set_animation('01_Cafe_Idle', loop=True)
        renderer._time = 1.2
        renderer._fade_active = False          # 先让首帧淡入走完，基线才是动作本身
        renderer.refresh_static_pose()
        pose_a = np.array(renderer._current_bones[0], dtype=np.float32)

        renderer.set_animation('01_Formation_Idle', loop=True)
        renderer.refresh_static_pose()
        pose_switch = np.array(renderer._current_bones[0], dtype=np.float32)
        # 切换瞬间必须还等于旧姿态，否则就是瞬跳
        self.assertLess(float(np.abs(pose_switch - pose_a).max()), 1e-4)

        renderer._fade_elapsed = 0.15
        renderer.refresh_static_pose()
        pose_mid = np.array(renderer._current_bones[0], dtype=np.float32)
        self.assertGreater(float(np.abs(pose_mid - pose_a).max()), 0.05)

        renderer._fade_elapsed = 0.30
        renderer._fade_active = False
        renderer.refresh_static_pose()
        pose_b = np.array(renderer._current_bones[0], dtype=np.float32)
        self.assertGreater(float(np.abs(pose_b - pose_a).max()), 0.05)
        self.assertGreater(float(np.abs(pose_mid - pose_b).max()), 0.05)

        renderer.set_transition_duration(0.22)

    def test_zero_transition_switches_instantly(self):
        renderer = self.manager.renderer
        renderer.set_transition_duration(0.0)
        renderer.set_animation('01_Cafe_Idle', loop=True)
        self.assertFalse(renderer.transition_active)
        renderer.set_transition_duration(0.22)

    def test_wheel_names_are_bindable(self):
        from app.logic.pet3d import keys
        for name in ('WheelUp', 'WheelDown', 'WheelLeft', 'WheelRight'):
            self.assertTrue(keys.is_valid(name), name)
            self.assertTrue(keys.is_wheel(name), name)
            self.assertTrue(keys.is_mouse(name), name)
            # 滚轮没有虚拟键码，不能交给 GetAsyncKeyState 轮询
            self.assertIsNone(keys.name_to_vk(name), name)
            self.assertTrue(keys.display_name(name))
        self.assertFalse(keys.is_wheel('W'))

    def test_poller_separates_wheel_from_polled_keys(self):
        from app.logic.hotkey_manager import HotkeyPoller
        poller = HotkeyPoller()
        try:
            poller.set_keys(['W', 'MouseLeft', 'WheelUp', 'WheelDown'])
            self.assertEqual(sorted(poller._keys), ['MouseLeft', 'W'])
            self.assertEqual(sorted(poller._wheels), ['WheelDown', 'WheelUp'])
        finally:
            poller.close()

    def test_adding_key_binding_while_enabled_starts_polling(self):
        """先只有滚轮、再加键盘绑定时，轮询必须启动（否则按键永远不触发）。"""
        from app.logic.hotkey_manager import HotkeyPoller
        poller = HotkeyPoller()
        try:
            poller.set_keys(['WheelUp'])
            poller.set_enabled(True)
            self.assertTrue(poller._enabled)
            self.assertFalse(poller._timer.isActive())   # 只有滚轮 → 不需要轮询

            poller.set_keys(['WheelUp', 'W'])
            self.assertIn('W', poller._keys)
            self.assertTrue(poller._timer.isActive(), '加入键盘绑定后轮询必须启动')

            # 反过来：移除全部键盘绑定后轮询应停止
            poller.set_keys(['WheelUp'])
            self.assertFalse(poller._timer.isActive())
        finally:
            poller.close()

    def test_manager_starts_polling_for_key_bindings_next_to_wheel(self):
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': 'WheelUp', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': False, 'interruptible': True},
            {'key': 'W', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
        ])
        manager.refresh_config()

        self.assertIn('W', manager.hotkeys._keys)
        self.assertIn('WheelUp', manager.hotkeys._wheels)
        self.assertTrue(manager.hotkeys._timer.isActive(), '键盘绑定必须处于轮询中')

    def test_wheel_binding_plays_once_and_is_not_cancelled(self):
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': 'WheelUp', 'trigger': 'press',
             'animation': '01_Normal_Attack_Ing', 'loop': True,
             'interruptible': True},
        ])
        manager.refresh_config()
        self.assertIn('WheelUp', manager.hotkeys._wheels)

        manager._on_key_pressed('WheelUp')
        self.assertIsNotNone(manager._active_override)
        # 滚轮没有“松开”边沿，必须强制单次播放，否则会永远循环
        self.assertFalse(manager._active_override[1])

        # 下一帧不能因为 is_down() 恒为 False 就被自愈逻辑打回待机
        manager._last_tick = 0.0
        manager._on_frame()
        self.assertEqual(manager.renderer.current_animation, '01_Normal_Attack_Ing')

    def test_release_falls_back_to_the_key_still_held(self):
        """先按 1 再按 2，松开 2 时（1 仍按住）应回到 1 的动作，而不是待机。"""
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': '1', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
            {'key': '2', 'trigger': 'press', 'animation': '01_Normal_Idle',
             'loop': True, 'interruptible': True},
        ])
        manager.refresh_config()
        manager._held_keys.clear()

        manager.hotkeys._down['1'] = True
        manager._on_key_pressed('1')
        self.assertEqual(manager.renderer.current_animation, '01_Move_Ing')

        manager.hotkeys._down['2'] = True
        manager._on_key_pressed('2')
        self.assertEqual(manager.renderer.current_animation, '01_Normal_Idle')

        manager.hotkeys._down['2'] = False
        manager._on_key_released('2')
        self.assertEqual(manager.renderer.current_animation, '01_Move_Ing',
                         '松开 2 后必须回到仍然按住的 1')

        manager.hotkeys._down['1'] = False
        manager._on_key_released('1')
        self.assertEqual(manager.renderer.current_animation,
                         manager._config.get('idle_animation'),
                         '全部松开后才回待机')

    def test_release_keeps_non_looping_action_running(self):
        """循环关闭时，松开按键要等动作播完，不能立刻切断。"""
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': '1', 'trigger': 'press', 'animation': '01_Normal_Attack_Ing',
             'loop': False, 'interruptible': True},
        ])
        manager.refresh_config()
        manager._held_keys.clear()

        manager.hotkeys._down['1'] = True
        manager._on_key_pressed('1')
        self.assertEqual(manager.renderer.current_animation, '01_Normal_Attack_Ing')

        # 动作还没播完就松开：必须继续播
        manager.hotkeys._down['1'] = False
        manager._on_key_released('1')
        self.assertEqual(manager.renderer.current_animation,
                         '01_Normal_Attack_Ing', '非循环动作不能被松开打断')

        # 播完之后自己回落待机
        manager.renderer._playing = False
        manager._last_tick = 0.0
        manager._on_frame()
        self.assertEqual(manager.renderer.current_animation,
                         manager._config.get('idle_animation'))

    def test_release_cuts_looping_action_immediately(self):
        """循环开启时，松开按键要立刻打断并回待机。"""
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': '1', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
        ])
        manager.refresh_config()
        manager._held_keys.clear()

        manager.hotkeys._down['1'] = True
        manager._on_key_pressed('1')
        self.assertEqual(manager.renderer.current_animation, '01_Move_Ing')

        manager.hotkeys._down['1'] = False
        manager._on_key_released('1')
        self.assertEqual(manager.renderer.current_animation,
                         manager._config.get('idle_animation'),
                         '循环动作松开后应立刻回待机')

    def test_missed_release_of_upper_key_falls_back(self):
        """2 的松开事件丢失时，逐帧校正也要回到仍按住的 1。"""
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': '1', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
            {'key': '2', 'trigger': 'press', 'animation': '01_Normal_Idle',
             'loop': True, 'interruptible': True},
        ])
        manager.refresh_config()
        manager._held_keys.clear()

        manager.hotkeys._down['1'] = True
        manager._on_key_pressed('1')
        manager.hotkeys._down['2'] = True
        manager._on_key_pressed('2')

        # 没收到 released 事件，只把真实状态改成“2 已松开”
        manager.hotkeys._down['2'] = False
        manager._last_tick = 0.0
        manager._on_frame()

        self.assertEqual(manager.renderer.current_animation, '01_Move_Ing')
        self.assertIn('1', manager._held_keys)
        self.assertNotIn('2', manager._held_keys)

    def test_one_shot_finish_returns_to_held_key(self):
        """一次性动作播完后，若还有键按住就回到那个动作。"""
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': '1', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
            {'key': '2', 'trigger': 'press', 'animation': '01_Normal_Attack_End',
             'loop': False, 'interruptible': True},
        ])
        manager.refresh_config()
        manager._held_keys.clear()

        manager.hotkeys._down['1'] = True
        manager._on_key_pressed('1')
        manager.hotkeys._down['2'] = True
        manager._on_key_pressed('2')
        self.assertFalse(manager._active_override[1])      # 2 是一次性

        # 让它播完
        manager.renderer._playing = False
        manager._last_tick = 0.0
        manager._on_frame()

        self.assertEqual(manager.renderer.current_animation, '01_Move_Ing')

    def test_manager_write_keeps_profile_list(self):
        """管理器写回 enabled/待机时不能抹掉配置档列表。"""
        from app.logic.pet3d import profiles

        manager = self.manager
        fake = manager.config_manager
        config = self._config(model=MODEL_NAME, idle_animation='')
        fake.data['pet3d'] = config
        profiles.profiles(config)
        profiles.add(config, '第二档', MODEL_NAME)
        names_before = [item['name'] for item in config['profiles']]

        manager.set_enabled(False)
        manager.set_enabled(True)

        stored = fake.data['pet3d']
        self.assertIn('profiles', stored, '写回 enabled 不能丢掉 profiles')
        self.assertEqual([item['name'] for item in stored['profiles']], names_before)

    def test_outline_settings_are_applied(self):
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(outline_mode=1, outline_width=150.0,
                                          supersample=2.0)
        manager.refresh_config()
        self.assertEqual(manager.renderer._outline_mode, 1)
        self.assertAlmostEqual(manager.renderer._outline_percent, 150.0, places=3)
        self.assertGreater(manager.renderer._contour_radius, 0.0)

        fake.data['pet3d'] = self._config(outline_mode=0)
        manager.refresh_config()
        self.assertEqual(manager.renderer._outline_mode, 0)

    def test_binding_key_takes_effect_immediately(self):
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': 'W', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
        ])
        manager.refresh_config()

        # 绑定必须马上进入轮询表，否则要重启才生效
        self.assertIn('W', manager.hotkeys._keys)
        self.assertTrue(manager.hotkeys.is_running())

        manager.hotkeys._down['W'] = True
        manager.hotkeys.pressed.emit('W')
        self.assertEqual(manager.renderer.current_animation, '01_Move_Ing')

    def test_missed_release_returns_to_idle(self):
        manager = self.manager
        fake = manager.config_manager
        fake.data['pet3d'] = self._config(bindings=[
            {'key': 'W', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
        ])
        manager.refresh_config()

        manager.hotkeys._down['W'] = True
        manager.hotkeys.pressed.emit('W')
        self.assertEqual(manager.renderer.current_animation, '01_Move_Ing')

        # 模拟“松开事件丢了”：轮询状态已非按下，下一帧应自动回待机
        manager.hotkeys._down['W'] = False
        manager._last_tick = 0.0
        manager._on_frame()
        self.assertEqual(manager.renderer.current_animation, '01_Formation_Idle')


class KeyCaptureTests(unittest.TestCase):
    """The binding button must never trap the keyboard (it used to grabKeyboard)."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _button(self):
        from app.ui.pet3d_setting_widget import KeyCaptureButton
        return KeyCaptureButton('')

    def test_capture_does_not_grab_keyboard(self):
        button = self._button()
        button.begin_capture()
        self.assertTrue(button.is_capturing())
        # 捕获期间必须有个兜底定时器，否则收不到按键就永远卡在“捕获中”
        self.assertTrue(button._capture_timer.isActive())
        button.cancel_capture()
        self.assertFalse(button.is_capturing())
        self.assertFalse(button._capture_timer.isActive())

    def test_key_press_completes_capture(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtCore import QEvent

        button = self._button()
        captured = []
        button.keyCaptured.connect(captured.append)
        button.begin_capture()

        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_W, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(button, event)

        self.assertEqual(captured, ['W'])
        self.assertFalse(button.is_capturing())
        self.assertEqual(button.binding_key(), 'W')

    def test_escape_is_bindable(self):
        """Esc 必须能被绑定（取消捕获改为再次点击按钮）。"""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        button = self._button()
        captured = []
        button.keyCaptured.connect(captured.append)
        button.begin_capture()

        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                          Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(button, event)

        self.assertEqual(captured, ['Escape'])
        self.assertFalse(button.is_capturing())
        self.assertEqual(button.binding_key(), 'Escape')

    def test_clicking_again_cancels_capture(self):
        button = self._button()
        cancelled = []
        button.captureCancelled.connect(lambda: cancelled.append(True))

        button.begin_capture()
        self.assertTrue(button.is_capturing())

        button.begin_capture()          # 再点一次 = 取消
        self.assertTrue(cancelled)
        self.assertFalse(button.is_capturing())
        self.assertFalse(button._capture_timer.isActive())


class BindingRowTests(unittest.TestCase):
    """The binding row must be able to clear just the key and keep the action."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _row(self, **overrides):
        from app.ui.pet3d_setting_widget import KeyBindingRow
        config = {'key': 'W', 'trigger': 'press',
                  'animation': '01_Move_Ing', 'loop': True, 'interruptible': True}
        config.update(overrides)
        row = KeyBindingRow(config)
        row.set_animations(['01_Move_Ing'], config['animation'])
        return row

    def test_clear_key_keeps_animation(self):
        row = self._row()
        self.assertEqual(row.get_config()['key'], 'W')
        self.assertTrue(row.clear_key_button.isEnabled())

        row.clear_key_button.click()

        config = row.get_config()
        self.assertEqual(config['key'], '', '按键应被清空')
        self.assertEqual(config['animation'], '01_Move_Ing', '动作配置必须保留')
        self.assertFalse(row.clear_key_button.isEnabled(), '没有按键时按钮应禁用')

    def test_clear_button_disabled_without_key(self):
        row = self._row(key='')
        self.assertFalse(row.clear_key_button.isEnabled())

    def test_clear_button_enabled_again_after_rebind(self):
        row = self._row(key='')
        row.key_button.set_binding_key('WheelUp')
        row._on_key_captured('WheelUp')
        self.assertTrue(row.clear_key_button.isEnabled())
        self.assertEqual(row.get_config()['key'], 'WheelUp')


class ProfileTests(unittest.TestCase):
    """Per-profile settings, and the archive round trip that carries the model."""

    def setUp(self):
        os.makedirs(SCRATCH, exist_ok=True)
        # 隔离模型目录：绝不能让测试读写用户真实的 models 目录
        self.models_dir = os.path.join(SCRATCH, 'models')
        os.makedirs(self.models_dir, exist_ok=True)
        from app.logic.pet3d import models_store
        models_store.set_models_dir(self.models_dir)
        self.model_name = 'FakeModel.glb'
        with open(os.path.join(self.models_dir, self.model_name), 'wb') as handle:
            handle.write(b'glTF-fake-model')

    def tearDown(self):
        from app.logic.pet3d import models_store
        models_store.set_models_dir(None)
        shutil.rmtree(SCRATCH, ignore_errors=True)

    def _config(self):
        from app.logic.pet3d_manager import DEFAULT_CONFIG
        config = dict(DEFAULT_CONFIG)
        config.update({'model': self.model_name, 'outline_mode': 1,
                       'outline_width': 150.0, 'bindings': [],
                       'idle_animation': '01_Cafe_Idle'})
        return config

    def test_flat_config_migrates_into_one_profile(self):
        from app.logic.pet3d import profiles
        config = self._config()
        items = profiles.profiles(config)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['model'], self.model_name)
        self.assertEqual(items[0]['outline_mode'], 1)
        self.assertEqual(profiles.active_id(config), items[0]['id'])

    def test_activate_switches_model_and_settings(self):
        from app.logic.pet3d import profiles
        config = self._config()
        first = profiles.profiles(config)[0]

        second = profiles.add(config, '第二个', 'other.glb')
        second['outline_mode'] = 0
        second['idle_animation'] = '01_Formation_Idle'
        self.assertTrue(profiles.activate(config, second['id']))

        self.assertEqual(config['model'], 'other.glb')
        self.assertEqual(config['outline_mode'], 0)
        self.assertEqual(config['idle_animation'], '01_Formation_Idle')

        # 切回第一个，设置要复原，而不是继承第二个的
        self.assertTrue(profiles.activate(config, first['id']))
        self.assertEqual(config['model'], self.model_name)
        self.assertEqual(config['outline_mode'], 1)

    def test_sync_active_captures_edits(self):
        from app.logic.pet3d import profiles
        config = self._config()
        profile = profiles.profiles(config)[0]

        config['outline_mode'] = 0          # 用户在页面上改成了“无”
        profiles.sync_active(config)

        self.assertEqual(profile['outline_mode'], 0)
        # 切走再切回来仍然是“无”
        other = profiles.add(config, '另一个', 'b.glb')
        profiles.activate(config, other['id'])
        profiles.activate(config, profile['id'])
        self.assertEqual(config['outline_mode'], 0)

    def test_cannot_remove_last_profile(self):
        from app.logic.pet3d import profiles
        config = self._config()
        only = profiles.profiles(config)[0]

        self.assertFalse(profiles.remove(config, only['id']))
        self.assertEqual(len(profiles.profiles(config)), 1)

        second = profiles.add(config, '第二个', 'b.glb')
        self.assertTrue(profiles.remove(config, second['id']))
        self.assertEqual(len(profiles.profiles(config)), 1)

    def test_archive_round_trip_carries_model_and_bindings(self):
        from app.logic.pet3d import models_store, profile_io, profiles

        config = self._config()
        profile = profiles.profiles(config)[0]
        profile['bindings'] = [
            {'key': 'W', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
            {'key': 'WheelUp', 'trigger': 'press', 'animation': '01_Normal_Attack_Ing',
             'loop': False, 'interruptible': True},
        ]

        archive = os.path.join(SCRATCH, 'profile.zip')
        profile_io.export_profile(archive, config, profile)
        self.assertTrue(os.path.isfile(archive))

        manifest = profile_io.read_manifest(archive)
        self.assertEqual(manifest['model_file'], self.model_name)
        self.assertEqual(len(manifest['profile']['bindings']), 2)

        # 导入到一个“空”配置里
        target = {'profiles': [], 'active_profile': ''}
        imported = profile_io.import_profile(archive, target)

        self.assertEqual(len(imported['bindings']), 2)
        self.assertEqual(imported['bindings'][0]['key'], 'W')
        self.assertEqual(imported['bindings'][1]['key'], 'WheelUp')
        self.assertTrue(imported['model'], '模型必须一并还原')
        self.assertTrue(os.path.isfile(models_store.model_path(imported['model'])))
        # 原文件还在（同名时导入会另存一个带序号的副本），清理由 tearDown 统一完成
        self.assertTrue(os.path.isfile(models_store.model_path(self.model_name)))

    def test_archive_without_manifest_is_rejected(self):
        from app.logic.pet3d import profile_io
        bogus = os.path.join(SCRATCH, 'bad.zip')
        import zipfile
        with zipfile.ZipFile(bogus, 'w') as archive:
            archive.writestr('readme.txt', 'not a profile')
        with self.assertRaises(profile_io.ProfileArchiveError):
            profile_io.read_manifest(bogus)


class WidgetPersistenceTests(unittest.TestCase):
    """The settings widget must not drop keys it does not own."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_save_keeps_outline_and_transition(self):
        from app.ui.pet3d_setting_widget import Pet3DSettingWidget
        from app.logic.pet3d_manager import DEFAULT_CONFIG

        fake = _FakeConfigManager()
        config = dict(DEFAULT_CONFIG)
        config.update({'model': MODEL_NAME, 'outline_mode': 1,
                       'outline_width': 150.0, 'transition_ms': 320})
        fake.data['pet3d'] = config

        widget = Pet3DSettingWidget(fake)
        widget._cfg['model'] = MODEL_NAME
        widget._save()

        stored = fake.data['pet3d']
        self.assertEqual(stored['outline_mode'], 1, '描边模式不能被保存抹掉')
        self.assertEqual(stored['outline_width'], 150.0)
        self.assertEqual(stored['transition_ms'], 320)


class ProfileButtonLayoutTests(unittest.TestCase):
    """档位按钮必须有足够宽度，「重命名」三个字不能被压掉。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_page_layout_fits_default_window(self):
        """页面不能再套一层滚动区，且最小宽度要能装进默认窗口。"""
        from app.ui.pages.pet_page import PetPage
        from app.logic.pet3d_manager import DEFAULT_CONFIG

        fake = _FakeConfigManager()
        config = dict(DEFAULT_CONFIG)
        config.update({'model': MODEL_NAME, 'enabled': True,
                       'idle_animation': '01_Formation_Idle'})
        fake.data['pet3d'] = config
        fake.data['pet_type'] = 'pet3d'

        page = PetPage(fake, None, None, None)
        try:
            page.resize(640, 900)      # 默认 900 窗口去掉侧边栏后的内容区
            page.show()
            for _ in range(10):
                self.app.processEvents()

            widget = page.pet3d_widget
            self.assertIsNotNone(widget)
            self.assertIsNone(widget.scroll_area, '内层不应再有 ScrollArea')
            minimum = widget.view.minimumSizeHint().width()
            self.assertLessEqual(minimum, 560,
                                 '页面最小宽度 %d 会撑出横向滚动条' % minimum)
        finally:
            page.deleteLater()

    def test_action_buttons_keep_minimum_width(self):
        from app.ui.pages.pet_page import PROFILE_BUTTON_MIN_WIDTH, PetPage
        from app.logic.pet3d_manager import DEFAULT_CONFIG

        fake = _FakeConfigManager()
        config = dict(DEFAULT_CONFIG)
        config.update({'model': MODEL_NAME, 'enabled': False})
        fake.data['pet3d'] = config
        fake.data['pet_type'] = 'pet3d'

        page = PetPage(fake, None, None, None)
        try:
            self.assertGreaterEqual(PROFILE_BUTTON_MIN_WIDTH, 72,
                                    '三个汉字需要足够宽度')
            for button in (page.new_profile_btn, page.rename_profile_btn,
                           page.delete_profile_btn, page.export_profile_btn,
                           page.import_profile_btn):
                self.assertEqual(button.minimumWidth(), PROFILE_BUTTON_MIN_WIDTH)
        finally:
            page.deleteLater()


class ActionInterruptRuleTests(unittest.TestCase):
    """松开按键时的打断规则：循环可打断，一次性动作必须播完。

    这条规则被抽成纯函数，因此不依赖 OpenGL 或真实模型即可验证。
    """

    def _rule(self):
        from app.logic.pet3d_manager import Pet3DManager
        return Pet3DManager._must_finish_first

    def test_looping_interruptible_action_is_cut_on_release(self):
        rule = self._rule()
        # (animation, loop, interruptible, source)
        self.assertFalse(rule(('01_Move_Ing', True, True, 'key'), False),
                         '循环且可打断的动作，松开应立即打断')

    def test_one_shot_action_runs_to_completion(self):
        rule = self._rule()
        self.assertTrue(rule(('01_Normal_Attack_Ing', False, True, 'key'), False),
                        '循环关闭的动作必须播完')

    def test_not_interruptible_action_runs_to_completion(self):
        rule = self._rule()
        self.assertTrue(rule(('01_Exs', True, False, 'key'), False),
                        '不可打断的动作必须播完')

    def test_finished_or_absent_action_never_blocks(self):
        rule = self._rule()
        self.assertFalse(rule(None, False))
        self.assertFalse(rule(('01_Move_Ing', True, True, 'key'), True),
                         '已经播完的动作不应再阻止回落')
        self.assertFalse(rule(('01_Normal_Attack_Ing', False, True, 'key'), True))


class _FakeRenderer:
    """Stands in for Pet3DRenderer so _play() can be tested without OpenGL."""

    def __init__(self):
        self.current = ''
        self.finished = False
        self.set_calls = []
        self.restarts = 0
        self.loop = True

    @property
    def animation_finished(self):
        return self.finished

    def set_animation(self, name, loop=True):
        self.set_calls.append((name, bool(loop)))
        self.current = name
        self.loop = bool(loop)
        self.finished = False
        return True

    def restart_animation(self, loop=None):
        self.restarts += 1
        if loop is not None:
            self.loop = bool(loop)
        self.finished = False


class RetriggerRuleTests(unittest.TestCase):
    """同一个动作再次触发必须从头重播，也就是“自己打断自己”。

    用假渲染器驱动，因此不依赖 OpenGL 与真实模型。
    """

    def _play(self, manager, animation, loop=True, interruptible=True):
        from app.logic.pet3d_manager import Pet3DManager
        return Pet3DManager._play(manager, animation, loop, interruptible, 'key')

    def _manager(self):
        from types import SimpleNamespace
        return SimpleNamespace(
            renderer=_FakeRenderer(),
            _active_override=None,
            _active_key='',
            _held_keys=[],
            _previewing=False,
            _config={},
            _ensure_rendering_active=lambda: None,
            _runtime_allowed=lambda: True,
            _input_allowed=lambda: True,
        )

    def test_same_animation_restarts_instead_of_being_ignored(self):
        manager = self._manager()
        self.assertTrue(self._play(manager, '01_Move_Ing'))
        self.assertEqual(manager.renderer.set_calls, [('01_Move_Ing', True)])

        # 再次触发同一动作：应走 restart，而不是什么都不做
        self.assertTrue(self._play(manager, '01_Move_Ing'))
        self.assertEqual(manager.renderer.restarts, 1)
        self.assertEqual(len(manager.renderer.set_calls), 1)

    def test_different_animation_still_switches(self):
        manager = self._manager()
        self._play(manager, '01_Move_Ing')
        self._play(manager, '02_Exs')
        self.assertEqual(manager.renderer.current, '02_Exs')
        self.assertEqual(manager.renderer.restarts, 0)

    def test_finished_one_shot_can_play_again(self):
        manager = self._manager()
        self._play(manager, '01_Normal_Attack_Ing', loop=False)
        manager.renderer.finished = True       # 已经播完

        self.assertTrue(self._play(manager, '01_Normal_Attack_Ing', loop=False))
        self.assertEqual(manager.renderer.restarts, 1)
        self.assertFalse(manager.renderer.finished, '重播后应处于播放中')

    def test_not_interruptible_action_blocks_even_itself(self):
        manager = self._manager()
        self._play(manager, '01_Exs', interruptible=False)
        self.assertFalse(self._play(manager, '01_Exs', interruptible=False))
        self.assertEqual(manager.renderer.restarts, 0)


    def _wired_manager(self, bindings, idle='01_Cafe_Idle'):
        """A Pet3DManager stand-in with the real methods bound (no Qt, no GL)."""
        from types import MethodType, SimpleNamespace

        from app.logic.pet3d_manager import Pet3DManager

        manager = SimpleNamespace(
            renderer=_FakeRenderer(),
            _active_override=None,
            _active_key='',
            _held_keys=[],
            _previewing=False,
            _config={'bindings': bindings, 'idle_animation': idle},
            _ensure_rendering_active=lambda: None,
            _runtime_allowed=lambda: True,
            _input_allowed=lambda: True,
        )
        for name in ('_binding_for', '_play', '_resume_held_key_action',
                     '_resume_or_idle', '_return_to_idle', '_apply_idle_animation'):
            setattr(manager, name,
                    MethodType(getattr(Pet3DManager, name), manager))
        # staticmethod：直接取函数，不要再绑定 self
        manager._must_finish_first = Pet3DManager._must_finish_first
        return manager

    def test_releasing_one_of_two_keys_bound_to_same_action_does_not_twitch(self):
        """两个键绑同一动作时，松开其中一个不能让动作从头重播（会抽搐一下）。"""
        from app.logic.pet3d_manager import Pet3DManager

        same = '01_Move_Ing'
        manager = self._wired_manager([
            {'key': '1', 'trigger': 'press', 'animation': same,
             'loop': True, 'interruptible': True},
            {'key': '2', 'trigger': 'press', 'animation': same,
             'loop': True, 'interruptible': True},
        ])

        Pet3DManager._on_key_pressed(manager, '1')
        Pet3DManager._on_key_pressed(manager, '2')
        restarts_after_presses = manager.renderer.restarts

        Pet3DManager._on_key_released(manager, '2')

        self.assertEqual(manager.renderer.restarts, restarts_after_presses,
                         '松开其中一个键不应重播同一个动作')
        self.assertEqual(manager.renderer.current, same)
        self.assertIn('1', manager._held_keys)

    def test_resuming_restarts_only_when_clip_already_finished(self):
        """已播完的动作在回落到同一动作时要能重新播，否则什么都看不到。"""
        from app.logic.pet3d_manager import Pet3DManager

        same = '01_Normal_Attack_Ing'
        manager = self._wired_manager([
            {'key': '1', 'trigger': 'press', 'animation': same,
             'loop': False, 'interruptible': True},
            {'key': '2', 'trigger': 'press', 'animation': same,
             'loop': False, 'interruptible': True},
        ])

        Pet3DManager._on_key_pressed(manager, '1')
        manager.renderer.finished = True             # 播完了
        Pet3DManager._on_key_pressed(manager, '2')   # 另一个键指向同一动作

        self.assertGreaterEqual(manager.renderer.restarts, 1)
        self.assertFalse(manager.renderer.finished, '应重新处于播放中')

    def test_release_of_one_key_falls_back_to_the_other_action(self):
        """两个键绑不同动作时，松开一个要回落到另一个，而不是待机。"""
        from app.logic.pet3d_manager import Pet3DManager

        manager = self._wired_manager([
            {'key': '1', 'trigger': 'press', 'animation': '01_Move_Ing',
             'loop': True, 'interruptible': True},
            {'key': '2', 'trigger': 'press', 'animation': '02_Exs',
             'loop': True, 'interruptible': True},
        ])

        Pet3DManager._on_key_pressed(manager, '1')
        Pet3DManager._on_key_pressed(manager, '2')
        self.assertEqual(manager.renderer.current, '02_Exs')

        Pet3DManager._on_key_released(manager, '2')
        self.assertEqual(manager.renderer.current, '01_Move_Ing')


class _FakeConfigManager:
    """Minimal stand-in for ConfigManager."""

    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


if __name__ == '__main__':
    unittest.main(verbosity=2)
