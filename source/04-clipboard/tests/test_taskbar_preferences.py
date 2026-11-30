"""Regression checks for fixed positioning and persistent monitor customization."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from taskbar_preferences import DEFAULTS, effective_colors, fixed_taskbar_position, left_offset, load_preferences, save_preferences, validate_preferences
from system_status import taskbar_lines


class TaskbarPreferenceTests(unittest.TestCase):
    def test_defaults_use_fixed_position_and_two_rows(self):
        settings = validate_preferences({})
        self.assertFalse(settings['auto_avoid'])
        self.assertEqual(settings['layout'], 'two_rows')
        self.assertEqual(len(settings['metrics']), 7)

    def test_selected_style_offsets_and_metrics_survive_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            value = validate_preferences({'font_family': 'Consolas', 'font_size': 12.5, 'bold': True,
                                          'system_colors': False, 'foreground': '#00ff00', 'background': '#112233',
                                          'left_offsets': {'display1': 280, 'display2': 160},
                                          'metrics': ['cpu_load', 'gpu_temperature'], 'layout': 'one_row'})
            save_preferences(value, path)
            self.assertEqual(load_preferences(path), value)
            self.assertEqual(load_preferences(path)['foreground'], '#00FF00')

    def test_missing_or_invalid_file_uses_defaults_and_older_fields_are_filled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            self.assertEqual(load_preferences(path), DEFAULTS)
            path.write_text('{unfinished', encoding='utf-8')
            self.assertEqual(load_preferences(path), DEFAULTS)
            path.write_text(json.dumps({'font_size': 12}), encoding='utf-8')
            self.assertEqual(load_preferences(path)['font_size'], 12)
            self.assertFalse(load_preferences(path)['auto_avoid'])

    def test_failed_replace_preserves_previously_saved_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            original = save_preferences({'font_size': 12}, path)
            with patch('taskbar_preferences.os.replace', side_effect=OSError('fixture failure')):
                with self.assertRaises(OSError):
                    save_preferences({'font_size': 14}, path)
            self.assertEqual(load_preferences(path), original)
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_per_screen_offsets_and_dpi_aware_defaults(self):
        settings = validate_preferences({'left_offsets': {'secondary': 180}})
        self.assertEqual(left_offset(settings, 'primary', 168), 280)
        self.assertEqual(left_offset(settings, 'other', 96), 160)
        self.assertEqual(left_offset(settings, 'secondary', 168), 180)

    def test_fixed_anchor_never_moves_when_text_width_changes(self):
        bounds = (-1920, 1032, 0, 1080)
        for width in (100, 334, 600, 1800):
            self.assertEqual(fixed_taskbar_position(bounds, width, 180)[0], 180)
        self.assertEqual(fixed_taskbar_position(bounds, 1800, 180)[2], 1732)

    def test_visible_metric_selection_and_single_row_are_honored(self):
        settings = validate_preferences({'metrics': ['cpu_load', 'gpu_temperature'], 'layout': 'one_row'})
        lines = taskbar_lines({'cpu_load': 12.3, 'gpu': {'temperature': 50}}, settings)
        self.assertEqual(len(lines), 1)
        self.assertIn('CPU 12.3%', lines[0])
        self.assertIn('GPU 50°C', lines[0])
        self.assertNotIn('内存', lines[0])
        self.assertNotIn('显存', lines[0])

    def test_invalid_values_are_rejected_before_saving(self):
        for value in ({'metrics': []}, {'metrics': [{}]}, {'font_size': float('nan')}, {'font_size': 0},
                      {'foreground': 'red'}, {'left_offsets': {'screen': -1}}, {'font_family': ''}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_preferences(value)

    def test_system_and_custom_colors_are_resolved_consistently(self):
        settings = validate_preferences({})
        self.assertEqual(effective_colors(settings, False), ('#F0F3F3', '#1F1F1F'))
        settings = validate_preferences({'system_colors': False, 'foreground': '#00FF00', 'background': '#112233'})
        self.assertEqual(effective_colors(settings, True), ('#00FF00', '#112233'))

    def test_normalizing_preferences_does_not_retain_mutable_caller_state(self):
        value = {'metrics': ['cpu_load'], 'left_offsets': {'screen': 200}}
        settings = validate_preferences(value)
        value['left_offsets']['screen'] = 500
        value['metrics'].clear()
        self.assertEqual(settings['left_offsets']['screen'], 200)
        self.assertEqual(settings['metrics'], ['cpu_load'])
