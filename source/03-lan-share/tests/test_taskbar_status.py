"""Protect taskbar controls and preserve metrics in the compact two-line view."""
import unittest
from unittest.mock import Mock, patch

import pywintypes

from system_status import taskbar_lines
from taskbar_status import TaskbarStatusView, SETTINGS_MESSAGE, left_taskbar_space, taskbar_exposed, monitor_command, start_background_monitor
import win32con
import win32gui


class TaskbarStatusTests(unittest.TestCase):
    def test_gdi_preserves_selected_language_specific_font_family(self):
        from taskbar_status import fitted_monitor_font
        from taskbar_preferences import validate_preferences
        family = 'Times New Roman Baltic'
        dc = win32gui.GetDC(0)
        font = None
        try:
            installed = []
            def collect(value, *args):
                installed.append(value.lfFaceName)
                return 0
            win32gui.EnumFontFamilies(dc, family, collect, None)
            if family not in installed:
                self.skipTest('Language-specific font is not installed')
            font, _ = fitted_monitor_font(dc, validate_preferences({'font_family': family}), 44, 2, 96)
            previous = win32gui.SelectObject(dc, font)
            try:
                self.assertEqual(win32gui.GetTextFace(dc), family)
            finally:
                win32gui.SelectObject(dc, previous)
        finally:
            if font:
                win32gui.DeleteObject(font)
            win32gui.ReleaseDC(0, dc)

    def test_native_window_actions_defer_tk_work_until_its_poll_callback(self):
        view = TaskbarStatusView.__new__(TaskbarStatusView)
        view.root = Mock()
        view.host = 123
        view.pending_actions = []
        view.on_settings = Mock()
        view.on_open = Mock()
        view.handle_message(0, SETTINGS_MESSAGE, 0, 0)
        view.handle_message(0, win32con.WM_LBUTTONDBLCLK, 0, 0)
        self.assertEqual(view.root.mock_calls, [])
        view.on_settings.assert_not_called()
        view.on_open.assert_not_called()
        view.dispatch_actions()
        view.on_settings.assert_called_once_with(123)
        view.on_open.assert_called_once()
        view.dispatch_actions()
        view.on_open.assert_called_once()

    def test_left_gap_keeps_widget_inside_taskbar_and_before_app_buttons(self):
        taskbar = (0, 1032, 1920, 1080)
        controls = [(498, 1032, 674, 1080), (1663, 1032, 1920, 1080)]
        self.assertEqual(left_taskbar_space(taskbar, controls, 334), (8, 2, 334, 44))

    def test_occupied_left_area_is_skipped_and_overlapping_controls_are_merged(self):
        taskbar = (0, 1032, 1920, 1080)
        controls = [(0, 1032, 180, 1080), (170, 1032, 230, 1080), (800, 1032, 1920, 1080)]
        self.assertEqual(left_taskbar_space(taskbar, controls, 334), (238, 2, 334, 44))

    def test_insufficient_room_never_places_widget_over_existing_controls(self):
        self.assertIsNone(left_taskbar_space((0, 0, 800, 48), [(0, 0, 800, 48)], 334))
        self.assertEqual(left_taskbar_space((-1920, 1000, 0, 1048), [], 334), (8, 2, 334, 44))

    def test_compact_lines_keep_cpu_frequency_memory_and_gpu_information(self):
        lines = taskbar_lines({'cpu_load': 12.5, 'cpu_mhz': 4500, 'cpu_clock_estimated': True,
                               'memory_used': 27 * 1024**3,
                               'gpu': {'load': 0, 'temperature': 48, 'memory_used': 3 * 1024**3}})
        self.assertIn('CPU 12.5%', lines[0])
        self.assertIn('CLK≈4.50GHz', lines[0])
        self.assertIn('内存 27.0GB', lines[0])
        self.assertIn('CPU --', lines[1])
        self.assertIn('GPU 0% / 48°C', lines[1])
        self.assertIn('显存 3.0GB', lines[1])

    def test_double_click_show_action_restores_the_main_window(self):
        view = TaskbarStatusView.__new__(TaskbarStatusView)
        view.root = Mock()
        view.show_main()
        view.root.deiconify.assert_called_once()
        view.root.lift.assert_called_once()

    def test_taskbar_is_visible_below_a_maximized_work_area_window(self):
        self.assertTrue(taskbar_exposed((0, 1032, 1920, 1080), (0, 0, 1920, 1080), (-8, -8, 1928, 1040)))
        self.assertTrue(taskbar_exposed((0, 1032, 1920, 1080), (0, 0, 1920, 1080),
                                       (0, 0, 1920, 1080), 'Progman'))

    def test_auto_hidden_taskbar_hides_the_monitor(self):
        self.assertFalse(taskbar_exposed((0, 1078, 1920, 1126), (0, 0, 1920, 1080)))

    def test_fullscreen_foreground_window_hides_the_monitor(self):
        self.assertFalse(taskbar_exposed((0, 1032, 1920, 1080), (0, 0, 1920, 1080), (0, 0, 1920, 1080)))
        self.assertFalse(taskbar_exposed((-3360, 1818, 0, 1890), (-3360, 0, 0, 1890), (-3360, 0, 0, 1890)))

    def test_background_command_runs_only_the_hardware_monitor(self):
        with patch('taskbar_status.sys.frozen', False, create=True):
            command = monitor_command()
            self.assertTrue(command[1].endswith('app.py'))
            self.assertEqual(command[-1], '--taskbar-only')
        with patch('taskbar_status.sys.frozen', True, create=True), patch('taskbar_status.sys.executable', 'monitor.exe'):
            self.assertEqual(monitor_command(), ['monitor.exe', '--taskbar-only'])

    def test_existing_background_service_is_reused(self):
        handle = Mock()
        with patch('taskbar_status.win32event.OpenMutex', return_value=handle), patch('taskbar_status.subprocess.Popen') as launch:
            start_background_monitor()
            launch.assert_not_called()
            handle.Close.assert_called_once()

    def test_missing_background_service_starts_an_independent_process(self):
        with patch('taskbar_status.win32event.OpenMutex', side_effect=pywintypes.error(2, 'OpenMutex', 'not found')), \
             patch('taskbar_status.monitor_command', return_value=['program.exe', '--taskbar-only']), \
             patch('taskbar_status.subprocess.Popen') as launch:
            start_background_monitor()
            self.assertEqual(launch.call_args.args[0], ['program.exe', '--taskbar-only'])
            self.assertTrue(launch.call_args.kwargs['close_fds'])

    def test_background_monitor_double_click_opens_toolbox_instead_of_empty_root(self):
        view = TaskbarStatusView.__new__(TaskbarStatusView)
        view.root = Mock()
        view.on_open = Mock()
        view.show_main()
        view.on_open.assert_called_once()
        view.root.deiconify.assert_not_called()
