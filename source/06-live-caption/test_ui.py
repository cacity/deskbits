import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from caption import CaptionWindow, TranslationDialog
from translation import TranslationStore, MODELS


class StubPipeline:
    def __init__(self, bridge):
        import threading
        self.initialized, self.active = True, False
        self.session, self.dropped, self.failure = 0, 0, ''
        self.shutdown = threading.Event()
    def start(self, device):
        self.active = True
        self.session += 1
    def stop(self):
        self.active = False
        self.session += 1


class WindowChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='MeetingCaption-ui-')
        self.data_patch = patch('caption.DATA', Path(self.temp.name))
        self.data_patch.start()
        self.pipeline_patch = patch('caption.Pipeline', StubPipeline)
        self.devices_patch = patch('caption.devices', return_value=([{'name':'Test output [Loopback]', 'index':1}], 1))
        self.settings_patch = patch.object(CaptionWindow, 'restore_preferences')
        for p in (self.pipeline_patch, self.devices_patch, self.settings_patch): p.start()
        self.window = CaptionWindow()
        self.window.timer.stop()
        self.window.show()
        self.window.ready()
        self.app.processEvents()
    def tearDown(self):
        self.window.pipeline.stop()
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()
        for p in (self.pipeline_patch, self.devices_patch, self.settings_patch): p.stop()
        self.data_patch.stop()
        self.temp.cleanup()
    def test_pin_toggle_does_not_hide_window(self):
        self.window.pin.setChecked(False)
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.window.pin.setChecked(True)
        self.assertTrue(self.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
    def test_start_pause_and_device_lock(self):
        self.window.toggle()
        self.assertTrue(self.window.pipeline.active)
        self.assertFalse(self.window.source.isEnabled())
        self.window.toggle()
        self.assertFalse(self.window.pipeline.active)
        self.assertTrue(self.window.source.isEnabled())
    def test_subtitles_are_plain_text_and_stale_result_is_ignored(self):
        self.window.toggle()
        session = self.window.pipeline.session
        self.window.translated(session, '<script>test</script>', '测试字幕', 0.2)
        self.assertEqual(self.window.zh.text(), '测试字幕')
        self.assertIn('<script>test</script>', self.window.history.toPlainText())
        self.window.toggle()
        self.window.translated(session, 'stale', '过期字幕', 0.2)
        self.assertEqual(self.window.zh.text(), '测试字幕')
    def test_history_and_clear(self):
        self.window.toggle_history()
        self.assertTrue(self.window.history.isVisible())
        self.window.history.setPlainText('fixture only')
        self.window.clear()
        self.assertEqual(self.window.history.toPlainText(), '')

    def test_subtitle_mode_hides_all_chrome_and_keeps_live_translation(self):
        self.window.toggle()
        session = self.window.pipeline.session
        self.window.set_subtitle_only(True)
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(self.window.zh.isVisible())
        self.assertTrue(all(not p.isVisible() for p in (self.window.header, self.window.source_row, self.window.footer, self.window.en, self.window.history)))
        self.window.translated(session, 'Live example', '仍在实时翻译', 0.2)
        self.assertEqual(self.window.zh.text(), '仍在实时翻译')
        self.assertTrue(self.window.pipeline.active)
        self.window.set_subtitle_only(False)
        self.app.processEvents()
        self.assertTrue(self.window.header.isVisible())
        self.assertTrue(self.window.isVisible())

    def test_right_menu_can_recover_settings_and_toggle_english(self):
        self.window.set_subtitle_only(True)
        menu = self.window.build_context_menu()
        actions = {a.text(): a for a in menu.actions()}
        actions['同时显示英文'].trigger()
        self.assertTrue(self.window.en.isVisible())
        self.window.pin.setChecked(False)
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.header.isVisible())
        actions['显示设置面板'].trigger()
        self.assertFalse(self.window.subtitle_only)
        self.assertTrue(self.window.source_row.isVisible())
        menu.deleteLater()

    def test_study_overlay_revises_subtitles_and_switches_back_to_latest(self):
        self.window.set_subtitle_only(True)
        self.window.resize(800, 170)
        self.window.toggle()
        session = self.window.pipeline.session
        menu = self.window.build_context_menu()
        next(action for action in menu.actions() if action.text() == '学习模式（多行）').trigger()
        self.app.processEvents()
        self.assertEqual(self.window.height(), 340)
        self.assertTrue(self.window.study_view.isVisible())
        self.assertFalse(self.window.zh.isVisible())
        generation = self.window.study_generation
        self.window.study_translated(session, generation, 1, 'charge', '收费', 0.2, {})
        self.window.study_translated(session, generation, 2, '<voltage>', '电压', 0.2, {1: '电荷'})
        self.window.set_english(True)
        rendered = self.window.study_view.toPlainText()
        self.assertIn('已修订\n电荷\ncharge', rendered)
        self.assertIn('电压\n<voltage>', rendered)
        self.assertNotIn('收费', rendered)
        self.window.set_study_opacity(45)
        image = self.window.grab().toImage()
        self.assertAlmostEqual(image.pixelColor(3, 3).alpha() / 255, 0.45, delta=0.02)
        self.assertAlmostEqual(image.pixelColor(35, 90).alpha() / 255, 0.45, delta=0.02)
        self.window.open_display_mode(False)
        self.assertEqual(self.window.height(), 170)
        self.assertEqual(self.window.zh.text(), '电压')
        self.assertTrue(self.window.pipeline.active)
        menu.deleteLater()

    def test_study_preserves_reading_position_and_clear_discards_inflight_revision(self):
        self.window.open_display_mode(True)
        self.window.toggle()
        session, generation = self.window.pipeline.session, self.window.study_generation
        for number in range(20):
            self.window.study_translated(session, generation, number, 'example', f'字幕 {number}', 0.2, {})
        self.app.processEvents()
        bar = self.window.study_view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 100)
        self.assertEqual(bar.value(), bar.maximum())
        bar.setValue(40)
        self.window.study_translated(session, generation, 20, 'more', '最新段落', 0.2, {1: '已更正'})
        self.assertEqual(bar.value(), 40)
        self.window.scroll_to_latest()
        self.assertEqual(bar.value(), bar.maximum())
        self.window.clear()
        self.window.study_translated(session, generation, 21, 'stale', '过期译文', 0.2, {1: '旧译文'})
        self.assertEqual(len(self.window.entries), 0)
        self.assertIn('字幕已清空', self.window.study_view.toPlainText())

    def test_study_preferences_are_restored_with_independent_overlay_sizes(self):
        self.window.open_display_mode(False)
        self.window.resize(750, 110)
        self.window.open_display_mode(True)
        self.window.resize(840, 300)
        self.window.set_study_opacity(60)
        self.settings_patch.stop()
        try:
            restored = CaptionWindow()
            restored.timer.stop()
            restored.show()
            self.assertTrue(restored.study_mode)
            self.assertTrue(restored.subtitle_only)
            self.assertEqual(restored.study_opacity, 60)
            self.assertEqual((restored.width(), restored.height()), (840, 300))
            restored.open_display_mode(False)
            self.assertEqual((restored.width(), restored.height()), (750, 110))
            restored.close()
            restored.deleteLater()
        finally:
            self.settings_patch.start()

    def test_translation_settings_stays_paused_even_when_model_finishes_loading(self):
        self.window.auto_start = True
        self.window.toggle()
        with patch('caption.TranslationDialog') as dialog:
            dialog.return_value.exec.return_value = 0
            self.window.configure_translation()
        self.window.ready()
        self.assertFalse(self.window.pipeline.active)
        self.assertTrue(self.window.suppress_autostart)

    def test_key_dialog_masks_key_and_saving_does_not_call_api(self):
        store = TranslationStore(Path(self.temp.name))
        dialog = TranslationDialog(store, self.window)
        self.assertEqual(dialog.provider.currentData(), 'deepseek')
        self.assertEqual(dialog.key.echoMode(), dialog.key.EchoMode.Password)
        with patch('requests.post') as network:
            dialog.save()
            self.assertFalse(store.path.exists())
            self.assertTrue(dialog.error.text())
            dialog.key.setText('fixture-not-a-real-secret')
            dialog.save()
            network.assert_not_called()
        self.assertEqual(store.load()['provider'], 'deepseek')
        self.assertEqual(dialog.key.text(), '')
        self.assertNotIn('fixture-not-a-real-secret', (Path(self.temp.name) / 'settings.json').read_text() if (Path(self.temp.name) / 'settings.json').exists() else '')
        dialog.deleteLater()

    def test_status_reports_cloud_backend_without_secret(self):
        store = TranslationStore(Path(self.temp.name))
        store.save('deepseek', MODELS[0], 'fixture-not-a-real-secret')
        self.window.update_backend_note()
        self.window.tick()
        state_text = (Path(self.temp.name) / 'status.json').read_text(encoding='utf-8')
        state = json.loads(state_text)
        self.assertEqual(state['translationProvider'], 'deepseek')
        self.assertTrue(state['cloudTextTranslation'])
        self.assertNotIn('fixture-not-a-real-secret', state_text)

    def test_subtitle_preferences_and_autostart_survive_restart(self):
        self.window.auto_start = True
        self.window.set_subtitle_only(True)
        self.window.resize(800, 170)
        self.window.save_preferences()
        data = json.loads((Path(self.temp.name) / 'settings.json').read_text(encoding='utf-8'))
        self.assertTrue(data['subtitle_only'])
        self.assertTrue(data['auto_start'])
        self.assertEqual(data['pure_width'], 800)
        self.assertEqual(data['device'], 'Test output')
        self.window.set_subtitle_only(False)
        self.settings_patch.stop()
        try:
            # Restore the saved pure configuration rather than the temporary expanded one.
            (Path(self.temp.name) / 'settings.json').write_text(json.dumps(data), encoding='utf-8')
            restored = CaptionWindow()
            restored.timer.stop()
            restored.show()
            restored.ready()
            self.assertTrue(restored.subtitle_only)
            self.assertTrue(restored.pipeline.active)
            self.assertFalse(restored.en.isVisible())
            restored.hide()
            restored.deleteLater()
        finally:
            self.settings_patch.start()


if __name__ == '__main__': unittest.main(verbosity=2)
