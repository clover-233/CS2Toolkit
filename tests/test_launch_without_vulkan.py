from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from app.main_window import CS2Tool


class LaunchWithoutVulkanTests(unittest.TestCase):
    def test_legacy_vulkan_setting_does_not_change_the_game_renderer(self):
        with tempfile.TemporaryDirectory() as folder:
            window=SimpleNamespace(steam_path=folder,config_manager=Mock(),show_success=Mock(),
                                   show_error=Mock(),show_warning=Mock(),update_home_status=Mock())
            window.config_manager.get.side_effect=lambda key,default=None: {'launch_use_vulkan':True,'launch_borderless':False}.get(key,default)
            with patch('app.main_window.LaunchManager.is_cs2_running',return_value=False), \
                 patch('app.main_window.LaunchManager.launch_cs2',return_value=(True,'ok')) as launch:
                CS2Tool.launch_cs2(window)
            self.assertNotIn('use_vulkan',launch.call_args.kwargs)
            self.assertFalse(launch.call_args.kwargs['borderless'])


if __name__=='__main__':unittest.main()
