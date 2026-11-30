from __future__ import annotations
import json
import os
import queue
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QObject, Signal, QTimer, QLockFile, QRect, QSignalBlocker
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QComboBox, QTextEdit, QSpinBox, QCheckBox, QMessageBox, QMenu,
    QDialog, QDialogButtonBox, QLineEdit, QFormLayout)
from engine import OfflineEngine, capture, devices, resample, trim_overlap
from translation import TranslationStore, TranslationRouter, TranslationError, MODELS

ROOT = (Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent)
DATA = Path(os.environ['LOCALAPPDATA']) / 'DeskBits' / 'live-caption'
DATA.mkdir(parents=True, exist_ok=True)
STUDY_CONTEXT_SIZE = 4


@dataclass
class CaptionEntry:
    id: int | None
    timestamp: str
    english: str
    chinese: str
    revised: bool = False


class TranslationDialog(QDialog):
    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle('翻译设置 · DeepSeek / 本地')
        self.setMinimumWidth(540)
        layout = QVBoxLayout(self)
        note = QLabel('DeepSeek：英文识别仍在本机完成，识别出的英文片段将发送至 DeepSeek 官方 API。\n'
                      '学习模式还会发送最近几段英文和译文，用于校订前文。\n'
                      '按官方 API 用量计费；本软件不保存录音或字幕。')
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.provider = QComboBox()
        self.provider.addItem('DeepSeek 官方 API', 'deepseek')
        self.provider.addItem('本地离线 OPUS-MT', 'local')
        self.model = QComboBox()
        self.model.addItem('deepseek-flash（字幕推荐，关闭思考）', MODELS[0])
        self.model.addItem('deepseek-v4-pro（关闭思考）', MODELS[1])
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText('已保存密钥，留空继续使用' if store.has_key() else '在此粘贴官方 API Key，不要发到聊天中')
        form.addRow('翻译方式', self.provider)
        form.addRow('模型', self.model)
        form.addRow('API Key', self.key)
        layout.addLayout(form)
        layout.addWidget(QLabel('密钥使用 Windows 当前用户加密保存。保存不会发送测试请求。\n'
                               '切换后保持暂停；右键字幕选择“开始 / 继续翻译”启用。'))
        self.error = QLabel()
        self.error.setStyleSheet('color:#F0A78C;')
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存并切换')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        try:
            config = store.load()
            # First-time setup opens on DeepSeek while existing configured selections are preserved.
            if store.path.exists():
                self.provider.setCurrentIndex(self.provider.findData(config['provider']))
            self.model.setCurrentIndex(self.model.findData(config['model']))
        except TranslationError as ex:
            self.error.setText(str(ex))
        self.provider.currentIndexChanged.connect(self.update_fields)
        self.update_fields()

    def update_fields(self):
        remote = self.provider.currentData() == 'deepseek'
        self.model.setEnabled(remote)
        self.key.setEnabled(remote)

    def save(self):
        try:
            self.store.save(self.provider.currentData(), self.model.currentData(),
                            self.key.text() if self.provider.currentData() == 'deepseek' else '')
        except (TranslationError, OSError) as ex:
            self.error.setText(str(ex) if isinstance(ex, TranslationError) else '设置保存失败，请检查本机目录权限。')
            return
        self.key.clear()
        self.accept()

    def done(self, result):
        self.key.clear()
        super().done(result)


class Bridge(QObject):
    ready = Signal()
    error = Signal(str)
    level = Signal(float)
    recognized = Signal(int, str)
    translated = Signal(int, str, str, float)
    study_translated = Signal(int, int, int, str, str, float, dict)
    behind = Signal(int)


class Pipeline:
    def __init__(self, bridge):
        self.bridge = bridge
        self.pending = queue.Queue(maxsize=2)
        self.session = 0
        self.active = False
        self.initialized = False
        self.capture_stop = threading.Event()
        self.shutdown = threading.Event()
        self.recorder = None
        self.dropped = 0
        self.failure = ''
        self.study_state = (False, 0)
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def run(self):
        try:
            engine = OfflineEngine()
            translator = TranslationRouter(TranslationStore(DATA), engine)
            self.initialized = True
            self.bridge.ready.emit()
        except Exception as ex:
            self.failure = '本地模型未能加载：' + str(ex)
            self.bridge.error.emit(self.failure)
            return
        previous, previous_session = '', -1
        context = deque(maxlen=STUDY_CONTEXT_SIZE)
        context_scope = None
        sequence = 0
        while not self.shutdown.is_set():
            try:
                session, chunk = self.pending.get(timeout=0.25)
            except queue.Empty:
                continue
            if session != self.session or not self.active:
                continue
            if session != previous_session:
                previous, previous_session = '', session
            try:
                text = engine.recognize(resample(chunk), chunk.overlap)
                if chunk.overlap:
                    text = trim_overlap(previous, text)
                if not text or session != self.session or not self.active:
                    continue
                previous = text
                self.bridge.recognized.emit(session, text)
                if session != self.session or not self.active:
                    continue
                study, generation = self.study_state
                if (session, generation) != context_scope:
                    context.clear()
                    context_scope = (session, generation)
                if study:
                    translated, revisions = translator.translate_study(text, tuple(context))
                else:
                    translated, revisions = translator.translate(text), {}
                if session != self.session or not self.active:
                    continue
                latency = time.monotonic() - chunk.captured_at
                if study:
                    sequence += 1
                    if (study, generation) == self.study_state:
                        for index, (entry_id, en, zh) in enumerate(context):
                            if entry_id in revisions:
                                context[index] = (entry_id, en, revisions[entry_id])
                        context.append((sequence, text, translated))
                    self.bridge.study_translated.emit(session, generation, sequence, text, translated, latency, revisions)
                else:
                    self.bridge.translated.emit(session, text, translated, latency)
            except Exception as ex:
                if session == self.session and self.active:
                    self.failure = '翻译中断：' + str(ex)
                    self.stop()
                    self.bridge.error.emit(self.failure)

    def submit(self, session, chunk):
        if not self.active or session != self.session:
            return
        try:
            self.pending.put_nowait((session, chunk))
        except queue.Full:
            try:
                self.pending.get_nowait()
            except queue.Empty:
                pass
            self.dropped += 1
            self.bridge.behind.emit(self.dropped)
            try:
                self.pending.put_nowait((session, chunk))
            except queue.Full:
                pass

    def start(self, device):
        if not self.initialized or self.active:
            return
        if self.recorder is not None and self.recorder.is_alive():
            raise RuntimeError('音频设备正在释放，请稍后再开始。')
        self.session += 1
        session = self.session
        self.active = True
        self.failure = ''
        self.capture_stop = threading.Event()
        stop = self.capture_stop
        def record():
            try:
                capture(device, stop, lambda chunk: self.submit(session, chunk), self.bridge.level.emit)
            except Exception as ex:
                if not stop.is_set() and session == self.session:
                    self.failure = '无法读取播放声音：' + str(ex)
                    self.stop()
                    self.bridge.error.emit(self.failure)
        self.recorder = threading.Thread(target=record, daemon=True)
        self.recorder.start()

    def stop(self):
        self.active = False
        self.session += 1
        self.capture_stop.set()
        while True:
            try:
                self.pending.get_nowait()
            except queue.Empty:
                break


class CaptionWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.subtitle_only = False
        self.study_mode = False
        self.study_generation = 0
        self.cleared_generation = 0
        self.study_opacity = 72
        self.entries = deque(maxlen=160)
        self.show_english = False
        self.auto_start = False
        self.configuring_translation = '--translation-settings' in sys.argv
        self.suppress_autostart = self.configuring_translation
        self._preferences = {}
        self.normal_geometry = None
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle('会议同声字幕 · 英译中')
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(960, 380)
        self.setMinimumSize(640, 300)
        self.setStyleSheet('''
            QWidget { color:#ECEEF2; font-family:"Microsoft YaHei UI"; font-size:12px; }
            QDialog, QMenu { background:#15171C; }
            QPushButton { background:#2B303B; border:1px solid #3A414E; border-radius:7px; padding:7px 12px; }
            QPushButton:hover { background:#3A4352; } QPushButton:disabled { color:#69707C; }
            QComboBox,QSpinBox { background:#20242C; border:1px solid #3A414E; border-radius:5px; padding:5px; }
            QTextEdit { background:#1C2027; border:1px solid #333A46; border-radius:7px; padding:8px; }
        ''')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 15, 22, 12)
        layout.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel('会议同声字幕')
        title.setStyleSheet('font-size:19px;font-weight:600;')
        header.addWidget(title)
        self.backend_note = QLabel()
        self.backend_note.setStyleSheet('color:#9AA6B9;')
        header.addWidget(self.backend_note)
        self.update_backend_note()
        header.addStretch()
        self.pin = QCheckBox('置顶')
        self.pin.setChecked(True)
        self.pin.toggled.connect(self.set_pin)
        header.addWidget(self.pin)
        mode_button = QPushButton('字幕模式')
        mode_menu = QMenu(mode_button)
        self.add_display_modes(mode_menu)
        mode_button.setMenu(mode_menu)
        header.addWidget(mode_button)
        self.translation_button = QPushButton('翻译设置')
        self.translation_button.clicked.connect(self.configure_translation)
        header.addWidget(self.translation_button)
        self.start_button = QPushButton('准备模型…')
        self.start_button.setStyleSheet('QPushButton {background:#355D83;border-color:#567C9F;}')
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.toggle)
        header.addWidget(self.start_button)
        self.header = QWidget()
        header.setContentsMargins(0, 0, 0, 0)
        self.header.setLayout(header)
        layout.addWidget(self.header)
        source_row = QHBoxLayout()
        source_row.addWidget(QLabel('播放声音'))
        self.source = QComboBox()
        self.source.setMinimumWidth(260)
        source_row.addWidget(self.source, 1)
        refresh = QPushButton('刷新设备')
        refresh.clicked.connect(self.load_devices)
        source_row.addWidget(refresh)
        self.reload_button = refresh
        self.source_row = QWidget()
        self.source_row.setLayout(source_row)
        source_row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.source_row)
        self.zh = QLabel('点击“开始翻译”，在这里看中文字幕。')
        self.zh.setWordWrap(True)
        self.zh.setTextFormat(Qt.TextFormat.PlainText)
        self.zh.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.zh.setStyleSheet('font-size:27px;font-weight:500;color:#F1E4C8;')
        layout.addWidget(self.zh, 2)
        self.en = QLabel('选择与腾讯会议相同的扬声器或耳机；无需打开麦克风。')
        self.en.setWordWrap(True)
        self.en.setTextFormat(Qt.TextFormat.PlainText)
        self.en.setStyleSheet('font-size:17px;color:#AAB6C9;')
        self.en.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.en, 1)
        self.history = QTextEdit()
        self.history.setReadOnly(True)
        self.history.document().setMaximumBlockCount(160)
        self.history.setMinimumHeight(130)
        self.history.hide()
        layout.addWidget(self.history, 2)
        self.study_bar = QWidget()
        study_bar = QHBoxLayout(self.study_bar)
        study_bar.setContentsMargins(0, 0, 0, 0)
        self.study_title = QLabel('学习模式 · 滚动回看')
        self.study_title.setStyleSheet('color:#B4C2D4;')
        self.study_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.study_bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        study_bar.addWidget(self.study_title)
        layout.addWidget(self.study_bar)
        self.study_view = QTextEdit()
        self.study_view.setReadOnly(True)
        self.study_view.setFrameShape(QTextEdit.Shape.NoFrame)
        self.study_view.setStyleSheet('''
            QTextEdit { background:transparent; border:0; padding:0; }
            QScrollBar:vertical { background:transparent; width:8px; margin:0; }
            QScrollBar::handle:vertical { background:#667385; border-radius:4px; min-height:24px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
        ''')
        self.study_view.viewport().setAutoFillBackground(False)
        self.study_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.study_view.customContextMenuRequested.connect(self.study_context_menu)
        layout.addWidget(self.study_view, 3)
        self.study_bar.hide()
        self.study_view.hide()
        footer = QHBoxLayout()
        self.status = QLabel('正在加载本地模型，首次需稍等…')
        self.status.setStyleSheet('color:#93A8BF;')
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.font_size = QSpinBox()
        self.font_size.setRange(18, 44)
        self.font_size.setValue(27)
        self.font_size.setPrefix('字号 ')
        self.font_size.valueChanged.connect(lambda n: self.zh.setStyleSheet(f'font-size:{n}px;color:#F1E4C8;font-weight:500;'))
        self.font_size.valueChanged.connect(self.refresh_study_view)
        footer.addWidget(self.font_size)
        self.history_button = QPushButton('展开记录')
        self.history_button.clicked.connect(self.toggle_history)
        footer.addWidget(self.history_button)
        clear = QPushButton('清空')
        clear.clicked.connect(self.clear)
        footer.addWidget(clear)
        self.footer = QWidget()
        footer.setContentsMargins(0, 0, 0, 0)
        self.footer.setLayout(footer)
        layout.addWidget(self.footer)
        self.bridge = Bridge()
        self.bridge.ready.connect(self.ready)
        self.bridge.error.connect(self.failed)
        self.bridge.recognized.connect(self.recognized)
        self.bridge.translated.connect(self.translated)
        self.bridge.study_translated.connect(self.study_translated)
        self.bridge.level.connect(self.level)
        self.bridge.behind.connect(self.behind)
        self.level_value = 0
        self.last_signal = time.monotonic()
        self.last_translation = 0
        self.result_count = 0
        self.load_devices()
        self.pipeline = Pipeline(self.bridge)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.restore_preferences()

    def restore_preferences(self):
        try:
            data = json.loads((DATA / 'settings.json').read_text(encoding='utf-8'))
            self._preferences = data
            self.auto_start = bool(data.get('auto_start', False))
            self.show_english = bool(data.get('show_english', False))
            self.study_opacity = max(25, min(100, int(data.get('study_opacity', 72))))
            self.font_size.setValue(int(data.get('font_size', 27)))
            with QSignalBlocker(self.pin):
                self.pin.setChecked(data.get('pinned', True))
            self.set_pin(self.pin.isChecked(), persist=False)
            self.resize(max(640, data.get('width', 960)), max(300, data.get('height', 380)))
            selected = self.source.findText(data.get('device', ''))
            if selected >= 0:
                self.source.setCurrentIndex(selected)
            self.set_study_mode(bool(data.get('study_mode', False)), persist=False)
            self.set_subtitle_only(bool(data.get('subtitle_only', False)), persist=False)
        except (OSError, ValueError, TypeError):
            pass

    def set_subtitle_only(self, enabled, persist=True):
        if self.subtitle_only == enabled:
            return
        visible = self.isVisible()
        if enabled:
            self.normal_geometry = QRect(self.geometry())
        else:
            self.remember_overlay_geometry()
        self.subtitle_only = enabled
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, enabled)
        for panel in (self.header, self.source_row, self.footer):
            panel.setVisible(not enabled)
        self.history.hide()
        self.history_button.setText('展开记录')
        self.layout().setContentsMargins(20, 12, 20, 12) if enabled else self.layout().setContentsMargins(22, 15, 22, 12)
        self.layout().setSpacing(6 if enabled else 12)
        for label in (self.zh, self.en):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction if enabled else Qt.TextInteractionFlag.TextSelectableByMouse)
        if enabled:
            self.restore_overlay_geometry()
        elif self.normal_geometry is not None:
            self.setMinimumSize(640, 300)
            self.setGeometry(self.normal_geometry)
        self.update_display_mode()
        if visible:
            self.show()
        if persist:
            self.save_preferences()

    def remember_overlay_geometry(self):
        prefix = 'study' if self.study_mode else 'pure'
        for key, value in zip(('width', 'height', 'x', 'y'), (self.width(), self.height(), self.x(), self.y())):
            self._preferences[f'{prefix}_{key}'] = value

    def restore_overlay_geometry(self):
        prefix = 'study' if self.study_mode else 'pure'
        minimum = 180 if self.study_mode else 90
        default_height = 340 if self.study_mode else 150
        self.setMinimumSize(400, minimum)
        self.resize(max(400, self._preferences.get(f'{prefix}_width', 960)),
                    max(minimum, self._preferences.get(f'{prefix}_height', default_height)))
        screen = self.screen().availableGeometry()
        default_x = screen.center().x() - self.width() // 2
        default_y = screen.bottom() - self.height() - 45
        x = self._preferences.get(f'{prefix}_x', default_x)
        y = self._preferences.get(f'{prefix}_y', default_y)
        if not any(s.availableGeometry().intersects(QRect(x, y, self.width(), self.height())) for s in QApplication.screens()):
            x, y = default_x, default_y
        self.move(x, y)

    def set_study_mode(self, enabled, persist=True):
        if self.study_mode == enabled:
            return
        if self.subtitle_only:
            self.remember_overlay_geometry()
        self.study_mode = enabled
        self.reset_study_context()
        if self.subtitle_only:
            self.restore_overlay_geometry()
        self.update_display_mode()
        if persist:
            self.save_preferences()

    def reset_study_context(self):
        self.study_generation += 1
        self.pipeline.study_state = (self.study_mode, self.study_generation)

    def open_display_mode(self, study):
        self.set_study_mode(study)
        self.set_subtitle_only(True)

    def update_display_mode(self):
        self.zh.setVisible(not self.study_mode)
        self.en.setVisible(not self.study_mode and (not self.subtitle_only or self.show_english))
        self.study_bar.setVisible(self.study_mode)
        self.study_view.setVisible(self.study_mode)
        self.setWindowOpacity(0.94 if self.subtitle_only and not self.study_mode else 1.0)
        if self.study_mode:
            self.history.hide()
            self.history_button.setText('展开记录')
        self.history_button.setEnabled(not self.study_mode)
        self.refresh_study_view()
        self.update()

    def paintEvent(self, event):
        background = QColor('#15171C')
        if self.study_mode and self.subtitle_only:
            background.setAlphaF(self.study_opacity / 100)
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(event.rect(), background)

    def set_study_opacity(self, opacity):
        self.study_opacity = opacity
        self.update()
        self.save_preferences()

    def add_display_modes(self, menu):
        actions = []
        for label, study in (('单行模式', False), ('学习模式（多行）', True)):
            action = menu.addAction(label, lambda checked=False, study=study: self.open_display_mode(study))
            action.setCheckable(True)
            action.setChecked(self.study_mode == study)
            actions.append((action, study))
        def update_checks():
            for action, study in actions:
                action.setChecked(self.study_mode == study)
        menu.aboutToShow.connect(update_checks)

    def build_context_menu(self):
        menu = QMenu(self)
        self.add_display_modes(menu)
        if self.study_mode:
            menu.addAction('跳到最新字幕', self.scroll_to_latest)
            opacity = menu.addMenu('学习模式背景不透明度')
            for value in (25, 45, 60, 72, 85, 100):
                option = opacity.addAction(f'{value}%', lambda checked=False, value=value: self.set_study_opacity(value))
                option.setCheckable(True)
                option.setChecked(self.study_opacity == value)
        menu.addSeparator()
        mode = menu.addAction('纯字幕模式')
        mode.setCheckable(True)
        mode.setChecked(self.subtitle_only)
        mode.triggered.connect(self.set_subtitle_only)
        english = menu.addAction('同时显示英文')
        english.setCheckable(True)
        english.setChecked(self.show_english)
        english.triggered.connect(self.set_english)
        menu.addSeparator()
        pause = menu.addAction('暂停翻译' if self.pipeline.active else '开始 / 继续翻译')
        pause.setEnabled(self.pipeline.initialized)
        pause.triggered.connect(self.toggle)
        menu.addAction('字幕放大', lambda: self.adjust_font(2))
        menu.addAction('字幕缩小', lambda: self.adjust_font(-2))
        pinned = menu.addAction('始终置顶')
        pinned.setCheckable(True)
        pinned.setChecked(self.pin.isChecked())
        pinned.triggered.connect(self.pin.setChecked)
        startup = menu.addAction('打开后自动开始翻译')
        startup.setCheckable(True)
        startup.setChecked(self.auto_start)
        startup.triggered.connect(self.set_auto_start)
        menu.addSeparator()
        menu.addAction('翻译设置（DeepSeek / 本地）', self.configure_translation)
        menu.addAction('显示设置面板', lambda: self.set_subtitle_only(False))
        menu.addAction('清空字幕', self.clear)
        menu.addAction('退出', self.close)
        return menu

    def translation_config(self):
        try:
            return TranslationStore(DATA).load()
        except TranslationError:
            return {'provider': 'invalid', 'model': ''}

    def update_backend_note(self):
        config = self.translation_config()
        if config['provider'] == 'deepseek':
            text = 'EN → 中文 · DeepSeek ' + config['model']
        elif config['provider'] == 'local':
            text = 'EN → 中文 · 本地离线'
        else:
            text = '翻译设置无效，请重新配置'
        self.backend_note.setText(text)

    def configure_translation(self):
        self.configuring_translation = True
        self.suppress_autostart = True
        if self.pipeline.active:
            self.toggle()
        try:
            dialog = TranslationDialog(TranslationStore(DATA), self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.update_backend_note()
                self.zh.setText('翻译方式已更新，右键选择“开始 / 继续翻译”。')
                self.status.setText('设置已保存 · 当前暂停，尚未发送 API 请求')
                self.clear_sensitive_display()
            dialog.deleteLater()
        finally:
            self.configuring_translation = False
        self.tick()

    def clear_sensitive_display(self):
        self.reset_study_context()
        self.cleared_generation = self.study_generation
        self.entries.clear()
        self.history.clear()
        self.en.clear()
        self.refresh_study_view()

    def contextMenuEvent(self, event):
        self.show_context_menu(event.globalPos())

    def study_context_menu(self, position):
        self.show_context_menu(self.study_view.viewport().mapToGlobal(position))

    def show_context_menu(self, position):
        menu = self.build_context_menu()
        menu.exec(position)
        menu.deleteLater()

    def set_english(self, enabled):
        self.show_english = enabled
        self.en.setVisible(not self.study_mode and (not self.subtitle_only or enabled))
        self.refresh_study_view()
        self.save_preferences()

    def set_auto_start(self, enabled):
        self.auto_start = enabled
        self.save_preferences()

    def adjust_font(self, delta):
        self.font_size.setValue(self.font_size.value() + delta)
        self.save_preferences()

    def mousePressEvent(self, event):
        if self.subtitle_only and event.button() == Qt.MouseButton.LeftButton and self.windowHandle():
            edge = self.resize_edges(event.position())
            if edge:
                self.windowHandle().startSystemResize(edge)
            else:
                self.windowHandle().startSystemMove()
            event.accept()
        else:
            super().mousePressEvent(event)

    def resize_edges(self, position):
        edges = Qt.Edge(0)
        if position.x() < 8: edges |= Qt.Edge.LeftEdge
        if position.x() > self.width() - 8: edges |= Qt.Edge.RightEdge
        if position.y() < 8: edges |= Qt.Edge.TopEdge
        if position.y() > self.height() - 8: edges |= Qt.Edge.BottomEdge
        return edges

    def mouseMoveEvent(self, event):
        edges = self.resize_edges(event.position()) if self.subtitle_only else Qt.Edge(0)
        horizontal = bool(edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
        vertical = bool(edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
        cursor = Qt.CursorShape.SizeAllCursor
        if horizontal and vertical:
            cursor = Qt.CursorShape.SizeFDiagCursor if bool(edges & Qt.Edge.LeftEdge) == bool(edges & Qt.Edge.TopEdge) else Qt.CursorShape.SizeBDiagCursor
        elif horizontal: cursor = Qt.CursorShape.SizeHorCursor
        elif vertical: cursor = Qt.CursorShape.SizeVerCursor
        self.setCursor(cursor if self.subtitle_only else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def load_devices(self):
        try:
            outputs, default = devices()
            self.source.clear()
            for info in outputs:
                self.source.addItem(info['name'].replace(' [Loopback]', ''), int(info['index']))
                if info['index'] == default:
                    self.source.setCurrentIndex(self.source.count() - 1)
            if not outputs:
                self.status.setText('未找到播放设备，请连接扬声器或耳机后刷新。')
        except Exception as ex:
            self.status.setText('设备读取失败：' + str(ex))

    def ready(self):
        self.start_button.setText('开始翻译')
        self.start_button.setEnabled(self.source.count() > 0)
        self.status.setText('已准备好 · ' + self.backend_note.text())
        if self.auto_start and not self.configuring_translation and not self.suppress_autostart and self.source.count() > 0:
            self.zh.setText('等待英文讲话…')
            self.toggle()

    def toggle(self):
        if self.pipeline.active:
            self.pipeline.stop()
            self.start_button.setText('继续翻译')
            self.source.setEnabled(True)
            self.reload_button.setEnabled(True)
            self.status.setText('已暂停 · 未读取播放声音')
            self.study_title.setText('学习模式 · 已暂停')
        else:
            try:
                device = self.source.currentData()
                if device is None:
                    raise RuntimeError('请先选择播放设备。')
                self.pipeline.start(device)
                self.start_button.setText('暂停')
                self.source.setEnabled(False)
                self.reload_button.setEnabled(False)
                self.last_signal = time.monotonic()
                self.status.setText('正在聆听 · 等待英文讲话…')
                self.study_title.setText('学习模式 · 滚动回看')
                self.refresh_study_view()
            except Exception as ex:
                self.failed(str(ex))

    def failed(self, message):
        self.start_button.setText('重新开始')
        self.start_button.setEnabled(self.pipeline.initialized)
        self.source.setEnabled(True)
        self.reload_button.setEnabled(True)
        self.status.setText(message[:240])
        if self.subtitle_only:
            self.zh.setText('翻译已暂停，右键打开设置查看原因。')
        self.study_title.setText('翻译已暂停 · 右键查看设置')
        self.refresh_study_view()

    def recognized(self, session, english):
        if session == self.pipeline.session and self.pipeline.active:
            self.en.setText(english)
            self.status.setText('已识别英文 · 正在翻译…')

    def study_translated(self, session, generation, entry_id, english, chinese, latency, revisions):
        if session != self.pipeline.session or not self.pipeline.active or generation < self.cleared_generation:
            return
        if generation != self.study_generation:
            self.translated(session, english, chinese, latency)
            return
        for entry in self.entries:
            if entry.id in revisions:
                entry.chinese = revisions[entry.id]
                entry.revised = True
        if revisions:
            self.history.clear()
            for entry in self.entries:
                self.append_history(entry)
        self.translated(session, english, chinese, latency, entry_id)

    def translated(self, session, english, chinese, latency, entry_id=None):
        if session != self.pipeline.session or not self.pipeline.active:
            return
        self.en.setText(english)
        self.zh.setText(chinese or '本句暂无译文')
        entry = CaptionEntry(entry_id, time.strftime('%H:%M:%S'), english, self.zh.text())
        self.entries.append(entry)
        self.append_history(entry)
        if self.study_mode:
            self.refresh_study_view()
        self.result_count += 1
        self.last_translation = time.monotonic()
        mode = 'DeepSeek 云端翻译' if self.translation_config()['provider'] == 'deepseek' else '本地离线翻译'
        self.status.setText(f'{mode} · 本句处理 {latency:.1f}秒')

    def append_history(self, entry):
        cursor = self.history.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(f'{entry.timestamp}\n{entry.chinese}\n{entry.english}\n\n')
        self.history.setTextCursor(cursor)

    def scroll_to_latest(self):
        bar = self.study_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def refresh_study_view(self):
        if not self.study_mode:
            return
        bar = self.study_view.verticalScrollBar()
        scroll_position = bar.value()
        follow = scroll_position >= bar.maximum() - 2
        self.study_view.clear()
        cursor = self.study_view.textCursor()
        subtitle = QTextCharFormat()
        subtitle.setFontPointSize(self.font_size.value() * 0.75)
        subtitle.setForeground(QColor('#F1E4C8'))
        detail = QTextCharFormat()
        detail.setFontPointSize(max(9, self.font_size.value() * 0.47))
        detail.setForeground(QColor('#B4C2D4'))
        if not self.entries:
            cursor.insertText(self.zh.text(), subtitle)
        for index, entry in enumerate(self.entries):
            if index:
                cursor.insertText('\n\n', detail)
            marker = ' · 已修订' if entry.revised else ''
            cursor.insertText(f'{entry.timestamp}{marker}\n', detail)
            cursor.insertText(entry.chinese, subtitle)
            if self.show_english:
                cursor.insertText('\n' + entry.english, detail)
        if follow:
            self.scroll_to_latest()
        else:
            bar.setValue(scroll_position)

    def level(self, value):
        self.level_value = value
        if value > 0.0025:
            self.last_signal = time.monotonic()

    def behind(self, count):
        self.status.setText(f'处理稍慢，已跳过{count}段旧声音以跟上直播')

    def tick(self):
        if self.pipeline.active and time.monotonic() - self.last_signal > 12:
            self.status.setText('暂未检测到声音 · 请确认所选设备与腾讯会议一致')
        try:
            state = {'checkedAt': time.strftime('%Y-%m-%dT%H:%M:%S'), 'modelReady': self.pipeline.initialized,
                     'listening': self.pipeline.active, 'results': self.result_count,
                     'level': round(self.level_value, 5), 'droppedChunks': self.pipeline.dropped,
                     'device': self.source.currentText(), 'error': self.pipeline.failure,
                     'processing': 'Whisper CPU int8; translation=' + self.translation_config()['provider'],
                     'translationProvider': self.translation_config()['provider'],
                     'translationModel': self.translation_config()['model'] if self.translation_config()['provider'] == 'deepseek' else 'OPUS-MT en-zh',
                     'cloudTextTranslation': self.translation_config()['provider'] == 'deepseek',
                     'audioSaved': False, 'transcriptSaved': False}
            state['windowVisible'] = self.isVisible()
            state.update(subtitleOnly=self.subtitle_only, englishVisible=self.en.isVisible(),
                         controlsVisible=any(p.isVisible() for p in (self.header, self.source_row, self.footer)),
                         frameless=bool(self.windowFlags() & Qt.WindowType.FramelessWindowHint), autoStart=self.auto_start,
                         studyMode=self.study_mode)
            temporary = DATA / 'status.tmp'
            temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temporary, DATA / 'status.json')
        except OSError:
            pass

    def toggle_history(self):
        if self.subtitle_only or self.study_mode:
            return
        visible = not self.history.isVisible()
        self.history.setVisible(visible)
        self.history_button.setText('收起记录' if visible else '展开记录')
        self.resize(self.width(), 540 if visible else 380)

    def clear(self):
        self.zh.setText('字幕已清空，等待下一句…')
        self.clear_sensitive_display()

    def set_pin(self, checked, persist=True):
        visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        if visible:
            self.show()
        if persist and hasattr(self, 'pipeline'):
            self.save_preferences()

    def save_preferences(self):
        normal = self.normal_geometry if self.subtitle_only and self.normal_geometry is not None else self.geometry()
        if self.subtitle_only:
            self.remember_overlay_geometry()
        settings = dict(self._preferences)
        settings.update(font_size=self.font_size.value(), pinned=self.pin.isChecked(),
                        width=normal.width(), height=normal.height(), device=self.source.currentText(),
                        subtitle_only=self.subtitle_only, show_english=self.show_english, auto_start=self.auto_start,
                        study_mode=self.study_mode, study_opacity=self.study_opacity)
        try:
            temporary = DATA / 'settings.tmp'
            temporary.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
            os.replace(temporary, DATA / 'settings.json')
            self._preferences = settings
        except OSError:
            pass

    def closeEvent(self, event):
        self.pipeline.stop()
        self.pipeline.shutdown.set()
        self.save_preferences()
        self.tick()
        event.accept()


def main():
    app = QApplication(sys.argv)
    def show_error(kind, value, trace):
        import traceback
        try:
            with (DATA / 'startup-error.log').open('a', encoding='utf-8') as file:
                traceback.print_exception(kind, value, trace, file=file)
        finally:
            QMessageBox.critical(None, '会议同声字幕', '程序遇到问题，请查看本地 startup-error.log。\n' + str(value)[:200])
            app.quit()
    sys.excepthook = show_error
    # Also provides fonts to Qt's headless preview backend on Windows.
    font_path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts/msyh.ttc'
    if font_path.exists():
        QFontDatabase.addApplicationFont(str(font_path))
    app.setFont(QFont('Microsoft YaHei UI', 10))
    lock = QLockFile(str(DATA / 'app.lock'))
    if not lock.tryLock(100):
        QMessageBox.information(None, '会议同声字幕', '软件已经打开，请在任务栏找到“会议同声字幕”。')
        return 0
    window = CaptionWindow()
    window.show()
    if '--translation-settings' in sys.argv:
        QTimer.singleShot(0, window.configure_translation)
    if '--preview' in sys.argv:
        def preview():
            window.zh.setText('这是英译中悬浮字幕的布局示例。\n实际翻译会随着演讲逐句显示。')
            window.en.setText('This is a layout example. Live subtitles will appear as the speaker talks.')
            window.grab().save(str(ROOT / 'preview.png'))
            app.quit()
        QTimer.singleShot(1200, preview)
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
