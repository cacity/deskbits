"""Browse the PDF service's existing on-disk records without starting its worker."""
from __future__ import annotations

import json
from contextlib import closing
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk


STATUS_LABELS = {
    'queued': '排队中',
    'running': '处理中',
    'completed': '已完成',
    'completed_with_errors': '部分失败',
    'failed': '失败',
    'interrupted': '已中断',
}
PROVIDER_LABELS = {
    'magpie': 'Magpie / WorkBuddy',
    'google_free_gtx': 'Google 翻译',
}


def history_record(data: Path, record: dict, kind: str) -> dict:
    record_id = record['id']
    if not isinstance(record_id, str) or not re.fullmatch(r'[0-9a-f]{32}', record_id):
        raise ValueError('Invalid task ID')
    options = record.get('options', {})
    if not isinstance(options, dict):
        raise ValueError('Invalid task options')
    batch = kind == 'batch'
    name = Path(record['folder']).name if batch else record['filename']
    output = record.get('output_dir') or str(
        data / ('batches' if batch else 'jobs') / record_id / ('results' if batch else 'output')
    )
    files = record.get('files', []) if batch else []
    search = ' '.join(str(item.get('relative_path', '')) for item in files)
    return {
        'key': f'{kind}:{record_id}',
        'name': name,
        'kind': kind,
        'operation': ('批量' if batch else '') + ('翻译' if options.get('translate') or options.get('polish') else '转换'),
        'status': record.get('status', 'unknown'),
        'created': float(record.get('created', 0)),
        'options': options,
        'output': Path(output),
        'error': record.get('error'),
        'total': record.get('total'),
        'search': f'{name} {record_id} {record.get("folder", "")} {search}'.casefold(),
    }


def load_history(data: Path) -> tuple[list[dict], list[str]]:
    """Read all saved jobs and batches, preserving live task state and old records."""
    data = Path(data)
    records = []
    warnings = []
    skipped = 0
    database = data / 'jobs.sqlite3'
    if database.is_file():
        try:
            # JobStore.__init__ changes queued/running jobs to interrupted. A read-only
            # connection lets this window coexist with an active conversion service.
            with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as connection:
                connection.row_factory = sqlite3.Row
                for row in connection.execute('SELECT * FROM jobs ORDER BY created DESC'):
                    try:
                        record = dict(row)
                        record.update(json.loads(record.pop('details')))
                        records.append(history_record(data, record, 'job'))
                    except (KeyError, TypeError, ValueError):
                        skipped += 1
        except sqlite3.Error:
            warnings.append('暂时无法读取单文件记录，请稍后刷新。')
    try:
        for path in (data / 'batches').glob('*.json'):
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
                records.append(history_record(data, record, 'batch'))
            except (OSError, KeyError, TypeError, ValueError):
                skipped += 1
    except OSError:
        warnings.append('暂时无法读取批量记录，请稍后刷新。')
    if skipped:
        warnings.append(f'{skipped} 条记录无法读取，已显示其余记录。')
    records.sort(key=lambda record: record['created'], reverse=True)
    return records, warnings


def result_file(record: dict, translated: bool) -> Path | None:
    """Choose a completed output file, including partial results from failed jobs."""
    names = ('polished.md', 'translated.md') if translated else ('original.md',)
    return next((record['output'] / name for name in names if (record['output'] / name).is_file()), None)


class PdfHistoryWindow:
    def __init__(self, parent, data):
        self.data = Path(data)
        self.records = []
        self.by_key = {}
        self.events = queue.Queue()
        self.loading = False
        self.warnings = []
        self.closed = False
        self.window = tk.Toplevel(parent)
        self.window.title('翻译记录 · 轻工具箱')
        scale = self.window.winfo_fpixels('1i') / 96
        self.window.geometry(f'{round(1000 * scale)}x{round(610 * scale)}')
        self.window.minsize(round(760 * scale), round(470 * scale))
        self.window.transient(parent)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        frame = ttk.Frame(self.window, padding=20)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(frame)
        toolbar.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        ttk.Label(toolbar, text='查找文件').pack(side='left')
        self.search = tk.StringVar()
        search_entry = ttk.Entry(toolbar, textvariable=self.search)
        search_entry.pack(side='left', fill='x', expand=True, padx=10)
        self.refresh_button = ttk.Button(toolbar, text='刷新记录', command=self.refresh)
        self.refresh_button.pack(side='left')
        self.search.trace_add('write', lambda *_: self.render())

        table = ttk.Frame(frame)
        table.grid(row=1, column=0, sticky='nsew')
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        columns = ('name', 'operation', 'created', 'status', 'target')
        self.tree = ttk.Treeview(table, columns=columns, show='headings', selectmode='browse')
        for column, label, width in (
            ('name', '文件 / 文件夹', 360), ('operation', '类型', 90),
            ('created', '提交时间', 170), ('status', '状态', 100), ('target', '目标语言', 90),
        ):
            self.tree.heading(column, text=label)
            self.tree.column(column, width=round(width * scale), minwidth=round(65 * scale), stretch=column == 'name')
        self.tree.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=scrollbar.set)
        horizontal = ttk.Scrollbar(table, orient='horizontal', command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky='ew')
        self.tree.configure(xscrollcommand=horizontal.set)
        self.tree.bind('<<TreeviewSelect>>', self.select)
        self.tree.bind('<Double-1>', self.open_default)

        self.summary = tk.StringVar(value='正在读取本机记录…')
        ttk.Label(frame, textvariable=self.summary, wraplength=round(900 * scale)).grid(
            row=2, column=0, sticky='w', pady=(10, 6)
        )
        self.details = tk.Text(frame, height=4, wrap='word', relief='flat',
                               font=('Microsoft YaHei UI', 10), state='disabled')
        self.details.grid(row=3, column=0, sticky='ew', pady=(0, 10))
        actions = ttk.Frame(frame)
        actions.grid(row=4, column=0, sticky='w')
        self.translation_button = ttk.Button(actions, text='打开译文', command=lambda: self.open_file(True))
        self.translation_button.pack(side='left')
        self.original_button = ttk.Button(actions, text='打开原稿', command=lambda: self.open_file(False))
        self.original_button.pack(side='left', padx=10)
        self.folder_button = ttk.Button(actions, text='打开结果目录', command=self.open_folder)
        self.folder_button.pack(side='left')
        self.select()
        self.after_id = self.window.after(150, self.poll)
        self.refresh()
        search_entry.focus_set()

    def refresh(self):
        if self.loading:
            return
        self.loading = True
        self.refresh_button.configure(state='disabled')
        self.summary.set('正在读取本机记录…')

        def read():
            self.events.put(load_history(self.data))

        threading.Thread(target=read, daemon=True).start()

    def poll(self):
        try:
            self.records, self.warnings = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.by_key = {record['key']: record for record in self.records}
            self.loading = False
            self.refresh_button.configure(state='normal')
            self.render()
        self.after_id = self.window.after(150, self.poll)

    def render(self):
        previous = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        query = self.search.get().strip().casefold()
        for record in self.records:
            if query and query not in record['search']:
                continue
            created = time.strftime('%Y-%m-%d %H:%M', time.localtime(record['created']))
            self.tree.insert('', 'end', iid=record['key'], values=(
                record['name'], record['operation'], created,
                STATUS_LABELS.get(record['status'], record['status']),
                record['options'].get('target_language', '') if '翻译' in record['operation'] else '',
            ))
        shown = self.tree.get_children()
        selection = previous[0] if previous and previous[0] in shown else (shown[0] if shown else None)
        if selection:
            self.tree.selection_set(selection)
            self.tree.see(selection)
        message = f'显示 {len(shown)} / {len(self.records)} 条记录'
        if not self.records:
            message = '尚无本机转换或翻译记录。'
        self.summary.set(message + ('  ' + ' '.join(self.warnings) if self.warnings else ''))
        self.select()

    def selected(self):
        selection = self.tree.selection()
        return self.by_key.get(selection[0]) if selection else None

    def select(self, _event=None):
        record = self.selected()
        for button in (self.translation_button, self.original_button, self.folder_button):
            button.configure(state='disabled')
        text = ''
        if record:
            options = record['options']
            provider = PROVIDER_LABELS.get(options.get('translation_provider', 'google_free_gtx'), '')
            text = f"{record['name']} · {STATUS_LABELS.get(record['status'], record['status'])}"
            if record['total'] is not None:
                text += f" · {record['total']} 个 PDF"
            if '翻译' in record['operation']:
                text += f"\n{provider}  {options.get('magpie_model', '')}"
            text += f"\n结果目录：{record['output']}"
            if record['error']:
                text += f"\n失败信息：{record['error']}"
            if record['kind'] == 'job':
                self.translation_button.configure(state='normal' if result_file(record, True) else 'disabled')
                self.original_button.configure(state='normal' if result_file(record, False) else 'disabled')
            self.folder_button.configure(state='normal' if record['output'].is_dir() else 'disabled')
        self.details.configure(state='normal')
        self.details.delete('1.0', 'end')
        self.details.insert('1.0', text)
        self.details.configure(state='disabled')

    def open_path(self, path):
        if path is None or not path.exists():
            messagebox.showinfo('文件尚不可用', '结果尚未生成，或文件已被移动、删除。请刷新记录。', parent=self.window)
            return
        try:
            os.startfile(str(path))
        except OSError:
            messagebox.showerror('无法打开', '无法打开文件，请从结果目录查看，或检查默认打开程序。', parent=self.window)

    def open_file(self, translated):
        record = self.selected()
        if record and record['kind'] == 'job':
            self.open_path(result_file(record, translated))

    def open_folder(self):
        record = self.selected()
        if record:
            self.open_path(record['output'])

    def open_default(self, _event=None):
        record = self.selected()
        if record:
            if record['kind'] == 'batch':
                self.open_folder()
            else:
                self.open_path(result_file(record, True) or result_file(record, False) or record['output'])

    def close(self):
        self.closed = True
        self.window.after_cancel(self.after_id)
        self.window.destroy()
