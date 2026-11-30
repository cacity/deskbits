"""Regression checks for yielding taskbar space to controls and other windows."""
import os
import unittest
from unittest.mock import Mock, patch

import pywintypes
import win32con

from taskbar_occupancy import overlaps, overlay_regions, taskbar_control_regions, visible_window_rect
from taskbar_status import left_taskbar_space


BAR = (0, 1032, 1920, 1080)


class TaskbarOccupancyTests(unittest.TestCase):
    def controls(self, items, bounds=BAR):
        def enumerate_children(_taskbar, callback, argument):
            for hwnd in items:
                callback(hwnd, argument)
        with patch('taskbar_occupancy.win32gui.EnumChildWindows', side_effect=enumerate_children), \
             patch('taskbar_occupancy.win32gui.IsWindowVisible', side_effect=lambda hwnd: items[hwnd][2]), \
             patch('taskbar_occupancy.win32gui.GetClassName', side_effect=lambda hwnd: items[hwnd][0]), \
             patch('taskbar_occupancy.win32gui.GetWindowRect', side_effect=lambda hwnd: items[hwnd][1]):
            return taskbar_control_regions(1, bounds)

    def test_custom_taskbar_tools_are_included_and_button_strip_is_reserved(self):
        result = self.controls({
            2: ('Windows.UI.Composition.DesktopWindowContentBridge', BAR, True),
            3: ('ReBarWindow32', (500, 1032, 650, 1080), True),
            4: ('ThirdPartyToolbar', (0, 1032, 80, 1080), True),
        })
        self.assertEqual(result, [(500, 1032, 1920, 1080), (0, 1032, 80, 1080)])

    def test_hidden_empty_and_off_taskbar_children_are_ignored(self):
        result = self.controls({
            2: ('Tool', (0, 1032, 80, 1080), False),
            3: ('Tool', (0, 1032, 0, 1080), True),
            4: ('Tool', (0, 900, 80, 1000), True),
            5: ('WorkerW', BAR, True),
        })
        self.assertEqual(result, [])

    def test_secondary_taskbar_uses_negative_coordinates(self):
        bounds = (-1920, 1032, 0, 1080)
        controls = self.controls({2: ('MSTaskListWClass', (-1400, 1032, -1268, 1080), True)}, bounds)
        self.assertEqual(controls, [(-1400, 1032, 0, 1080)])
        self.assertEqual(left_taskbar_space(bounds, controls + [(-1920, 1032, -1840, 1080)], 334), (88, 2, 334, 44))

    def test_foreign_overlay_below_monitor_is_detected_without_detecting_itself(self):
        names = {2: 'DeskBitsTaskbarStatus-fixture', 3: '#32768', 4: 'OtherMonitor', 5: 'WorkerW'}
        previous = {1: 2, 2: 3, 3: 4, 4: 5, 5: 0}
        with patch('taskbar_occupancy.win32gui.GetWindow', side_effect=lambda hwnd, _: previous[hwnd]), \
             patch('taskbar_occupancy.win32gui.GetClassName', side_effect=lambda hwnd: names[hwnd]), \
             patch('taskbar_occupancy.win32process.GetWindowThreadProcessId', side_effect=lambda hwnd: (1, os.getpid() if hwnd == 3 else -1)), \
             patch('taskbar_occupancy.visible_window_rect', return_value=(0, 1032, 80, 1080)) as region:
            self.assertEqual(overlay_regions(1, BAR), [(0, 1032, 80, 1080)])
            region.assert_called_once_with(4)

    def test_z_order_changes_cannot_cause_an_infinite_scan(self):
        previous = {1: 2, 2: 3, 3: 2}
        with patch('taskbar_occupancy.win32gui.GetWindow', side_effect=lambda hwnd, _: previous[hwnd]), \
             patch('taskbar_occupancy.win32gui.GetClassName', return_value='Tool'), \
             patch('taskbar_occupancy.win32process.GetWindowThreadProcessId', return_value=(1, -1)), \
             patch('taskbar_occupancy.visible_window_rect', return_value=(0, 1032, 80, 1080)):
            self.assertEqual(len(overlay_regions(1, BAR)), 2)

    def test_invisible_minimized_cloaked_and_zero_alpha_windows_are_ignored(self):
        with patch('taskbar_occupancy.win32gui.IsWindowVisible', return_value=False):
            self.assertIsNone(visible_window_rect(1))
        with patch('taskbar_occupancy.win32gui.IsWindowVisible', return_value=True), \
             patch('taskbar_occupancy.win32gui.IsIconic', return_value=True):
            self.assertIsNone(visible_window_rect(1))
        def cloaked(_hwnd, attribute, pointer, _size):
            pointer._obj.value = 1
            return 0
        with patch('taskbar_occupancy.win32gui.IsWindowVisible', return_value=True), \
             patch('taskbar_occupancy.win32gui.IsIconic', return_value=False), \
             patch('taskbar_occupancy._attribute', side_effect=cloaked):
            self.assertIsNone(visible_window_rect(1))
        with patch('taskbar_occupancy.win32gui.IsWindowVisible', return_value=True), \
             patch('taskbar_occupancy.win32gui.IsIconic', return_value=False), \
             patch('taskbar_occupancy._attribute', return_value=1), \
             patch('taskbar_occupancy.win32gui.GetWindowLong', return_value=win32con.WS_EX_LAYERED), \
             patch('taskbar_occupancy.win32gui.GetLayeredWindowAttributes', return_value=(0, 0, win32con.LWA_ALPHA)):
            self.assertIsNone(visible_window_rect(1))

    def test_visible_frame_bounds_exclude_maximized_window_resize_borders(self):
        def frame(_hwnd, attribute, pointer, _size):
            if attribute == 14:
                pointer._obj.value = 0
            else:
                rect = pointer._obj
                rect.left, rect.top, rect.right, rect.bottom = 0, 0, 1920, 1032
            return 0
        with patch('taskbar_occupancy.win32gui.IsWindowVisible', return_value=True), \
             patch('taskbar_occupancy.win32gui.IsIconic', return_value=False), \
             patch('taskbar_occupancy._attribute', side_effect=frame), \
             patch('taskbar_occupancy.win32gui.GetWindowLong', return_value=0), \
             patch('taskbar_occupancy.win32gui.GetWindowRect') as legacy:
            rect = visible_window_rect(1)
            self.assertFalse(overlaps(rect, BAR))
            legacy.assert_not_called()

    def test_unavailable_dwm_and_alpha_queries_fall_back_to_window_bounds(self):
        with patch('taskbar_occupancy.win32gui.IsWindowVisible', return_value=True), \
             patch('taskbar_occupancy.win32gui.IsIconic', return_value=False), \
             patch('taskbar_occupancy._attribute', return_value=1), \
             patch('taskbar_occupancy.win32gui.GetWindowLong', return_value=win32con.WS_EX_LAYERED), \
             patch('taskbar_occupancy.win32gui.GetLayeredWindowAttributes', side_effect=pywintypes.error(1, '', '')), \
             patch('taskbar_occupancy.win32gui.GetWindowRect', return_value=(0, 1032, 80, 1080)):
            self.assertEqual(visible_window_rect(1), (0, 1032, 80, 1080))

    def test_move_hide_and_recover_use_only_free_taskbar_space(self):
        buttons = [(500, 1032, 1920, 1080)]
        self.assertEqual(left_taskbar_space(BAR, buttons, 334), (8, 2, 334, 44))
        self.assertEqual(left_taskbar_space(BAR, buttons + [(0, 1032, 80, 1080)], 334), (88, 2, 334, 44))
        self.assertIsNone(left_taskbar_space(BAR, buttons + [(0, 1032, 480, 1080)], 334))
        self.assertEqual(left_taskbar_space(BAR, buttons, 334), (8, 2, 334, 44))

    def test_touching_edges_and_other_monitors_do_not_count_as_overlap(self):
        self.assertFalse(overlaps(BAR, (0, 0, 1920, 1032)))
        self.assertFalse(overlaps(BAR, (-1920, 1032, 0, 1080)))
        self.assertTrue(overlaps(BAR, (0, 1031, 80, 1040)))
