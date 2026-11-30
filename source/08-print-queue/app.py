"""Standalone desktop print-job manager; Windows queues are read off the UI thread."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk

from spooler import WindowsSpooler, display_time, error_text

TITLE = '打印任务管理'
ALL = '全部打印机'


class PrintQueueApp:
    def __init__(self, root, backend=None):
        self.root = root
        self.backend = backend or WindowsSpooler()
        self.events = queue.Queue()
        self.jobs = {}
        self.printer_count = 0
        self.errors = []
        self.busy = False
        self.closed = False
        self.refresh_pending = False
        self.next_refresh = time.monotonic() + 4
        self.sort_field = None
        self.sort_reverse = False
        self.build()
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.after_id = root.after(100, self.poll)
        self.refresh()

    def build(self):
        root = self.root
        root.title(TITLE)
        icon = (Path(getattr(sys, '_MEIPASS', Path(__file__).parent)) / 'assets/print_queue.ico')
        if icon.is_file():
            root.iconbitmap(str(icon))
        width, height = 1220, 660
        root.geometry(f'{width}x{height}+{max(0, (root.winfo_screenwidth()-width)//2)}+{max(0, (root.winfo_screenheight()-height)//2)}')
        root.minsize(820, 440)
        root.configure(background='#F3F5F8')
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont'):
            tkfont.nametofont(name).configure(family='Microsoft YaHei UI', size=10)
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('TFrame', background='#F3F5F8')
        style.configure('TLabel', background='#F3F5F8', foreground='#233044')
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 19, 'bold'))
        style.configure('Muted.TLabel', foreground='#637186')
        style.configure('TButton', padding=(14, 7))
        style.configure('TButton', background='#FFFFFF', foreground='#233044')
        style.configure('TCombobox', fieldbackground='white', padding=5)
        style.configure('Accent.TButton', foreground='white', background='#2165D6')
        style.map('Accent.TButton', background=[('disabled', '#BAC7DB'), ('active', '#1753BA')],
                  foreground=[('disabled', '#EDF1F8')])
        style.configure('Treeview', rowheight=34, background='white', fieldbackground='white', foreground='#233044')
        style.configure('Treeview.Heading', background='#EAF0F8', foreground='#35455B', padding=(8, 9), font=('Microsoft YaHei UI', 10, 'bold'))
        style.map('Treeview', background=[('selected', '#DCEAFF')], foreground=[('selected', '#173B72')])
        frame = ttk.Frame(root, padding=20)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(4, weight=1)
        ttk.Label(frame, text='打印任务管理', style='Title.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(frame, text='查看队列 · 选择任务 · 取消打印', style='Muted.TLabel').grid(row=1, column=0, sticky='w', pady=(4, 16))
        toolbar = ttk.Frame(frame)
        toolbar.grid(row=2, column=0, sticky='ew', pady=(0, 10))
        toolbar.columnconfigure(1, weight=1)
        ttk.Label(toolbar, text='打印机').grid(row=0, column=0, padx=(0, 10))
        self.printer = tk.StringVar(value=ALL)
        self.printer_combo = ttk.Combobox(toolbar, textvariable=self.printer, values=[ALL], state='readonly', width=42)
        self.printer_combo.grid(row=0, column=1, sticky='ew', padx=(0, 12))
        self.printer_combo.bind('<<ComboboxSelected>>', lambda _: self.refresh())
        self.refresh_button = ttk.Button(toolbar, text='刷新', command=self.refresh)
        self.refresh_button.grid(row=0, column=2, padx=(0, 8))
        self.cancel_button = ttk.Button(toolbar, text='取消选中任务', style='Accent.TButton', command=self.cancel_selected, state='disabled')
        self.cancel_button.grid(row=0, column=3)
        self.summary = tk.StringVar(value='正在读取打印机…')
        ttk.Label(frame, textvariable=self.summary, style='Muted.TLabel').grid(row=3, column=0, sticky='w', pady=(0, 8))
        area = ttk.Frame(frame)
        area.grid(row=4, column=0, sticky='nsew')
        area.columnconfigure(0, weight=1)
        area.rowconfigure(0, weight=1)
        columns = [('document', '文档名称', 260), ('printer', '打印机', 220), ('status', '状态', 165),
                   ('owner', '提交者', 100), ('pages', '已打 / 总页数', 105), ('submitted', '提交时间', 135), ('job_id', '任务ID', 70)]
        self.tree = ttk.Treeview(area, columns=[item[0] for item in columns], show='headings', selectmode='extended')
        for key, label, width in columns:
            self.tree.heading(key, text=label, command=lambda field=key: self.sort_by(field))
            self.tree.column(key, width=width, minwidth=65, stretch=key in ('document', 'printer'))
        self.tree.grid(row=0, column=0, sticky='nsew')
        vertical = ttk.Scrollbar(area, orient='vertical', command=self.tree.yview)
        vertical.grid(row=0, column=1, sticky='ns')
        horizontal = ttk.Scrollbar(area, orient='horizontal', command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky='ew')
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.empty = ttk.Label(area, text='正在读取打印任务…', style='Muted.TLabel', padding=15)
        self.empty.place(relx=.5, rely=.5, anchor='center')
        self.tree.bind('<<TreeviewSelect>>', lambda _: self.update_selection())
        self.tree.bind('<Control-a>', self.select_all)
        self.tree.bind('<Delete>', lambda _: self.cancel_selected())
        root.bind('<F5>', lambda _: self.refresh())
        footer = ttk.Frame(frame)
        footer.grid(row=5, column=0, sticky='ew', pady=(12, 0))
        footer.columnconfigure(0, weight=1)
        self.status = tk.StringVar(value='就绪')
        ttk.Label(footer, textvariable=self.status, wraplength=780).grid(row=0, column=0, sticky='w')
        self.auto = tk.BooleanVar(value=True)
        ttk.Checkbutton(footer, text='自动刷新（4秒）', variable=self.auto).grid(row=0, column=1, padx=(10, 0))
        self.error_button = ttk.Button(footer, text='查看详情', command=self.show_errors)
        ttk.Label(frame, text='支持 Ctrl / Shift 多选；Ctrl+A 全选；Delete 取消。已输出到打印机的页面可能仍会继续打印。',
                  style='Muted.TLabel', wraplength=980).grid(row=6, column=0, sticky='w', pady=(10, 0))

    def current_printer(self):
        return None if self.printer.get() == ALL else self.printer.get()

    def run_worker(self, operation, work, context=None):
        self.busy = True
        self.refresh_button.configure(state='disabled')
        self.update_selection()
        def execute():
            try:
                result, error = work(), None
            except Exception as exception:
                result, error = None, error_text(exception)
            self.events.put((operation, context, result, error))
        threading.Thread(target=execute, daemon=True).start()

    def refresh(self):
        if self.closed:
            return
        if self.busy:
            self.refresh_pending = True
            return
        target = self.current_printer()
        self.status.set('正在读取打印队列…')
        self.run_worker('refresh', lambda: self.backend.snapshot(target), target)

    def apply_snapshot(self, snapshot):
        self.printer_count = len(snapshot.printers)
        self.printer_combo.configure(values=[ALL, *snapshot.printers])
        self.errors = snapshot.errors
        self.error_button.grid_remove()
        if self.errors:
            self.error_button.grid(row=1, column=1, sticky='e', pady=(6, 0))
        selected = set(self.tree.selection())
        top = self.tree.yview()[0]
        self.jobs = {json.dumps(job.key, ensure_ascii=False): job for job in snapshot.jobs}
        self.render(selected, top)
        self.update_selection()
        self.status.set(('部分队列读取失败，请查看详情。' if self.errors else '更新于 ' + datetime.now().strftime('%H:%M:%S')))
        if not self.jobs:
            text = '部分打印队列读取失败，请查看详情' if self.errors else ('尚未安装打印机' if not snapshot.printers else '当前没有打印任务')
            self.empty.configure(text=text)
            self.empty.place(relx=.5, rely=.5, anchor='center')
        else:
            self.empty.place_forget()

    def render(self, selected=None, top=0):
        selected = set(self.tree.selection()) if selected is None else selected
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        jobs = list(self.jobs.items())
        if self.sort_field:
            jobs.sort(key=lambda item: (str(getattr(item[1], self.sort_field)).casefold()
                                       if self.sort_field not in ('pages', 'job_id') else getattr(item[1], self.sort_field)), reverse=self.sort_reverse)
        for iid, job in jobs:
            self.tree.insert('', 'end', iid=iid, values=(job.document, job.printer, job.status, job.owner,
                             f'{job.printed} / {job.pages if job.pages else "—"}', display_time(job.submitted), job.job_id))
        retained = selected.intersection(self.jobs)
        if retained:
            self.tree.selection_set(tuple(retained))
        self.tree.yview_moveto(top)
        self.update_selection()

    def sort_by(self, field):
        self.sort_reverse = not self.sort_reverse if self.sort_field == field else False
        self.sort_field = field
        self.render()

    def update_selection(self):
        count = len(self.tree.selection())
        self.summary.set(f'已安装 {self.printer_count} 台打印机  ·  当前列表 {len(self.jobs)} 个任务  ·  已选 {count} 个')
        self.cancel_button.configure(text=f'取消选中任务（{count}）' if count else '取消选中任务', state='normal' if count and not self.busy else 'disabled')

    def select_all(self, event=None):
        self.tree.selection_set(self.tree.get_children())
        return 'break'

    def cancel_selected(self):
        if self.busy:
            return
        selected = [self.jobs[iid] for iid in self.tree.selection() if iid in self.jobs]
        if not selected:
            return
        preview = '\n'.join(f'• {job.document[:70]}（{job.printer}，ID {job.job_id}）' for job in selected[:6])
        if len(selected) > 6:
            preview += f'\n…另有 {len(selected) - 6} 个任务'
        if not messagebox.askyesno('取消打印任务', f'确定取消选中的 {len(selected)} 个任务？\n\n{preview}', parent=self.root, default='no'):
            return
        self.status.set(f'正在取消 {len(selected)} 个任务…')
        self.printer_combo.configure(state='disabled')
        self.run_worker('cancel', lambda: self.backend.cancel(selected))

    def show_errors(self):
        messagebox.showinfo('队列读取详情', '\n\n'.join(self.errors), parent=self.root)

    def poll(self):
        try:
            operation, context, result, error = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.busy = False
            self.refresh_button.configure(state='normal')
            self.printer_combo.configure(state='readonly')
            if error:
                self.status.set('操作失败，当前列表可能已过时，请查看详情并刷新。')
                self.errors = [error]
                self.error_button.grid(row=1, column=1, sticky='e', pady=(6, 0))
                self.empty.configure(text='无法读取队列，请检查打印服务后刷新')
                if not self.jobs:
                    self.empty.place(relx=.5, rely=.5, anchor='center')
            elif operation == 'refresh' and context == self.current_printer():
                self.apply_snapshot(result)
            elif operation == 'cancel':
                requested = sum(item.outcome == 'requested' for item in result)
                gone = sum(item.outcome == 'gone' for item in result)
                failed = [item for item in result if item.outcome in ('error', 'changed')]
                lines = [f'已提交取消请求：{requested} 个', f'已结束或已离开队列：{gone} 个']
                if failed:
                    lines.append('\n未能取消：\n' + '\n'.join(f'{item.job.document}（{item.job.printer}，ID {item.job.job_id}）：{item.message}' for item in failed))
                    messagebox.showwarning('取消结果', '\n'.join(lines), parent=self.root)
                else:
                    messagebox.showinfo('取消结果', '\n'.join(lines) + '\n\n列表将刷新；显示“正在删除”的任务请等待 Windows 处理。', parent=self.root)
                self.refresh_pending = True
            self.update_selection()
            self.next_refresh = time.monotonic() + 4
            if self.refresh_pending:
                self.refresh_pending = False
                self.refresh()
        if not self.busy and self.auto.get() and time.monotonic() >= self.next_refresh:
            self.refresh()
        self.after_id = self.root.after(100, self.poll)

    def close(self):
        self.closed = True
        self.root.after_cancel(self.after_id)
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument('--diagnose', type=Path, help='只读检查打印队列，输出数量和错误，不导出文档名称')
    args = parser.parse_args()
    if args.diagnose:
        try:
            snapshot = WindowsSpooler().snapshot()
            data = {'status': 'partial' if snapshot.errors else 'passed', 'printer_count': len(snapshot.printers),
                    'job_count': len(snapshot.jobs), 'errors': snapshot.errors}
        except Exception as error:
            data = {'status': 'failed', 'error': error_text(error)}
        args.diagnose.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        return
    if sys.platform == 'win32':
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    PrintQueueApp(root)
    root.mainloop()


if __name__ == '__main__':
    main()
