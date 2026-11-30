"""Local clipboard storage and a Windows text/bitmap adapter."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import ctypes as ct
import io
import os
from pathlib import Path
import sqlite3
import threading
import time

from PIL import Image
from clipboard_formats import FORMAT_NAMES, plain_fallback, is_markdown, format_label, sidecars

MAX_ITEM = 20 * 1024 * 1024


def open_clipboard(cb,owner=None):
    for attempt in range(20):
        try:
            return cb.OpenClipboard(owner) if owner else cb.OpenClipboard()
        except Exception:
            if attempt == 19:
                raise
            time.sleep(0.025)


@dataclass
class Clip:
    kind: str
    data: bytes
    summary: str
    source: str = ''
    formats: dict[str,bytes] = field(default_factory=dict)
    source_icon: bytes = b''


class HistoryStore:
    def __init__(self, path, max_items=1000, max_bytes=300 * 1024 * 1024):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.archive_dir = path.parent / '历史文件'
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS clips (
          id INTEGER PRIMARY KEY, kind TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
          data BLOB NOT NULL, summary TEXT NOT NULL, created REAL NOT NULL, used REAL NOT NULL,
          size INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.max_items, self.max_bytes = max_items, max_bytes
        try:
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(clips)')}
            if 'archive_path' not in columns:
                self.db.execute("ALTER TABLE clips ADD COLUMN archive_path TEXT NOT NULL DEFAULT ''")
            if 'source' not in columns:
                self.db.execute("ALTER TABLE clips ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            if 'source_icon' not in columns:
                self.db.execute("ALTER TABLE clips ADD COLUMN source_icon BLOB NOT NULL DEFAULT X''")
            self.db.execute('CREATE TABLE IF NOT EXISTS clip_formats (clip_id INTEGER NOT NULL,name TEXT NOT NULL,data BLOB NOT NULL,PRIMARY KEY(clip_id,name))')
            with self.db:
                # Upgrade existing histories without changing their content or timestamps.
                for row in self.db.execute('SELECT * FROM clips').fetchall():
                    self._archive(row)
        except Exception:
            self.db.close()
            raise

    def _file_path(self, relative):
        if Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('历史文件路径无效。')
        if self.archive_dir.is_symlink() or self.archive_dir.is_junction():
            raise ValueError('历史目录不支持符号链接或目录联接。')
        candidate = self.archive_dir / relative
        if not relative or not candidate.resolve().is_relative_to(self.archive_dir.resolve()):
            raise ValueError('历史文件路径无效。')
        current = candidate
        while current != self.archive_dir:
            if current.is_symlink() or current.is_junction():
                raise ValueError('历史目录不支持符号链接或目录联接。')
            current = current.parent
        return candidate

    def _archive(self, row):
        relative = row['archive_path']
        if not relative:
            markdown = row['kind']=='text' and is_markdown(bytes(row['data']).decode('utf-8'),self._formats(row['id']))
            rich = any(name in self._formats(row['id']) for name in FORMAT_NAMES[:3])
            category, suffix = ('Markdown','.md') if markdown else (('富文本','.txt') if rich else (('文字', '.txt') if row['kind'] == 'text' else ('图片', '.png')))
            stamp = time.strftime('%Y-%m-%d/%H%M%S', time.localtime(row['created']))
            relative = f"{category}/{stamp}_{row['id']}_{row['digest'][:12]}{suffix}"
        target = self._file_path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            temp = target.with_suffix(target.suffix + '.tmp')
            try:
                temp.write_bytes(sidecars(target,self._formats(row['id'])).get(target,bytes(row['data'])))
                temp.replace(target)
            finally:
                temp.unlink(missing_ok=True)
        self.db.execute('UPDATE clips SET archive_path=? WHERE id=?', (relative,row['id']))
        for extra,content in sidecars(target,self._formats(row['id'])).items():
            self._file_path(extra.relative_to(self.archive_dir).as_posix())
            if not extra.exists():
                extra.write_bytes(content)
        return target

    def _formats(self,row_id):
        return {row['name']:bytes(row['data']) for row in self.db.execute('SELECT name,data FROM clip_formats WHERE clip_id=?',(row_id,))}

    def archive_file(self, row_id):
        with self.lock, self.db:
            row = self.db.execute('SELECT * FROM clips WHERE id=?', (row_id,)).fetchone()
            return self._archive(row) if row else None

    def _remove_files(self, row_ids):
        for row_id in row_ids:
            row = self.db.execute('SELECT archive_path FROM clips WHERE id=?', (row_id,)).fetchone()
            if row and row['archive_path']:
                target = self._file_path(row['archive_path'])
                for extra in sidecars(target,self._formats(row_id)):
                    self._file_path(extra.relative_to(self.archive_dir).as_posix()).unlink(missing_ok=True)
                target.unlink(missing_ok=True)

    def enabled(self):
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key='enabled'").fetchone()
            return not row or row[0] == '1'

    def set_enabled(self, enabled):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('enabled', ?)", ('1' if enabled else '0',))

    def add(self, clip):
        if clip.kind not in ('text', 'image') or (not clip.data and not clip.formats):
            return None
        formats = {name:bytes(value) for name,value in clip.formats.items() if name in FORMAT_NAMES}
        size = len(clip.data) + sum(len(value) for value in formats.values())
        if size > MAX_ITEM:
            raise ValueError("单条内容超过 20 MB，已跳过。")
        hasher = hashlib.sha256(clip.kind.encode() + b'\0' + clip.data)
        for name,value in sorted(formats.items()):
            hasher.update(name.encode()+b'\0'+len(value).to_bytes(8,'little')+value)
        digest = hasher.hexdigest()
        now = time.time()
        with self.lock, self.db:
            self.db.execute("""INSERT INTO clips (kind,digest,data,summary,created,used,size,source,source_icon)
              VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(digest) DO UPDATE SET used=excluded.used,source=excluded.source,source_icon=excluded.source_icon""",
              (clip.kind,digest,clip.data,clip.summary[:10000],now,now,size,clip.source[:120],clip.source_icon[:262144]))
            row_id = self.db.execute("SELECT id FROM clips WHERE digest=?", (digest,)).fetchone()[0]
            for name,value in formats.items():
                self.db.execute('INSERT OR REPLACE INTO clip_formats VALUES (?,?,?)',(row_id,name,value))
            self._archive(self.db.execute('SELECT * FROM clips WHERE id=?', (row_id,)).fetchone())
            rows = self.db.execute("SELECT id,size FROM clips ORDER BY used DESC,id DESC").fetchall()
            total = 0
            remove = []
            for index, row in enumerate(rows):
                total += row['size']
                if index >= self.max_items or total > self.max_bytes:
                    remove.append((row['id'],))
            self._remove_files([item[0] for item in remove])
            self.db.executemany('DELETE FROM clip_formats WHERE clip_id=?',remove)
            self.db.executemany("DELETE FROM clips WHERE id=?", remove)
            return row_id

    def list(self, query='', kind='all'):
        with self.lock:
            return [dict(row) for row in self.db.execute(
                "SELECT id,kind,summary,created,used,size,source,source_icon FROM clips "
                "WHERE (?='all' OR kind=?) AND (instr(lower(summary),lower(?))>0 OR instr(lower(source),lower(?))>0) ORDER BY used DESC,id DESC LIMIT 1000",
                (kind,kind,query,query))]

    def get(self, row_id):
        with self.lock:
            row = self.db.execute("SELECT kind,data,summary,source,source_icon FROM clips WHERE id=?", (row_id,)).fetchone()
            return Clip(row['kind'],bytes(row['data']),row['summary'],row['source'],self._formats(row_id),bytes(row['source_icon'])) if row else None

    def delete(self, row_id):
        with self.lock, self.db:
            self._remove_files([row_id])
            self.db.execute('DELETE FROM clip_formats WHERE clip_id=?',(row_id,))
            self.db.execute("DELETE FROM clips WHERE id=?", (row_id,))

    def clear(self):
        with self.lock, self.db:
            self._remove_files([row[0] for row in self.db.execute('SELECT id FROM clips')])
            self.db.execute('DELETE FROM clip_formats')
            self.db.execute("DELETE FROM clips")

    def close(self):
        with self.lock:
            self.db.close()


def image_clip(image):
    if image.width * image.height > 25_000_000:
        raise ValueError("图片超过 2500 万像素，已跳过。")
    buffer = io.BytesIO()
    image.convert('RGBA').save(buffer, format='PNG')
    data = buffer.getvalue()
    if len(data) > MAX_ITEM:
        raise ValueError("单张图片超过 20 MB，已跳过。")
    return Clip('image',data,f"图片 {image.width} × {image.height}")


class WindowsClipboard:
    def __init__(self):
        import pywintypes  # Ensure the pywin32 DLL bootstrap is bundled and initialized.
        import win32clipboard as cb
        self.cb = cb
        from clipboard_source import ClipboardSource
        self.source_reader = ClipboardSource()
        self.png = cb.RegisterClipboardFormat('PNG')
        self.exclude = cb.RegisterClipboardFormat('ExcludeClipboardContentFromMonitorProcessing')
        self.include = cb.RegisterClipboardFormat('CanIncludeInClipboardHistory')
        self.own = cb.RegisterClipboardFormat('LightTools.RestoredItem')
        self.rich_ids = {name:cb.RegisterClipboardFormat(name) for name in FORMAT_NAMES}
        # Keep clipboard ownership away from Tk's own delayed-rendering handler.
        self.user32 = ct.WinDLL('user32',use_last_error=True)
        create = self.user32.CreateWindowExW
        create.argtypes = [ct.c_uint32,ct.c_wchar_p,ct.c_wchar_p,ct.c_uint32,
                           ct.c_int,ct.c_int,ct.c_int,ct.c_int,ct.c_void_p,ct.c_void_p,ct.c_void_p,ct.c_void_p]
        create.restype = ct.c_void_p
        self.user32.DestroyWindow.argtypes = [ct.c_void_p]
        self.owner = create(0,'STATIC','LightToolsClipboardOwner',0,0,0,0,0,None,None,None,None)
        if not self.owner:
            raise ct.WinError(ct.get_last_error())

    def close(self):
        if self.owner:
            self.user32.DestroyWindow(self.owner)
            self.owner = None

    def sequence(self):
        return self.cb.GetClipboardSequenceNumber()

    def read(self):
        cb = self.cb
        open_clipboard(cb)
        try:
            if cb.IsClipboardFormatAvailable(self.own) or cb.IsClipboardFormatAvailable(self.exclude):
                return None
            if cb.IsClipboardFormatAvailable(self.include):
                value = cb.GetClipboardData(self.include)
                if isinstance(value, bytes) and int.from_bytes(value[:4], 'little') == 0:
                    return None
            # File copies are not image pixels; don't read files merely copied in Explorer.
            if cb.IsClipboardFormatAvailable(15):
                return None
            try:
                source = self.source_reader.current()
            except OSError:
                source = ''
            icon = getattr(self.source_reader,'last_icon',b'')
            rich = {}
            total = 0
            for name,format_id in self.rich_ids.items():
                if cb.IsClipboardFormatAvailable(format_id):
                    value = cb.GetClipboardData(format_id)
                    value = value.encode('utf-8') if isinstance(value,str) else bytes(value)
                    total += len(value)
                    if total > MAX_ITEM:
                        raise ValueError('富文本内容超过 20 MB，已跳过。')
                    rich[name] = value
            if rich:
                text = cb.GetClipboardData(13) if cb.IsClipboardFormatAvailable(13) else plain_fallback(rich)
                if total + len(text.encode('utf-8')) > MAX_ITEM:
                    raise ValueError('文字与富文本合计超过 20 MB，已跳过。')
                return Clip('text',text.encode('utf-8'),text or '富文本（无纯文字副本）',source,rich,icon)
            for format_id in (self.png,17,8):  # Registered PNG, DIBV5, DIB.
                if cb.IsClipboardFormatAvailable(format_id):
                    raw = cb.GetClipboardData(format_id)
                    if len(raw) > 100 * 1024 * 1024:
                        raise ValueError("剪贴板图片过大，已跳过。")
                    with Image.open(io.BytesIO(raw)) as image:
                        clip = image_clip(image)
                        clip.source = source
                        clip.source_icon = icon
                        return clip
            if cb.IsClipboardFormatAvailable(13):
                text = cb.GetClipboardData(13)
                if text:
                    data = text.encode('utf-8')
                    if len(data) > MAX_ITEM:
                        raise ValueError("文字超过 20 MB，已跳过。")
                    return Clip('text',data,text,source,source_icon=icon)
            return None
        finally:
            cb.CloseClipboard()

    def write(self, clip):
        cb = self.cb
        formats = []
        if clip.kind == 'text':
            if clip.data:
                formats.append((13,clip.data.decode('utf-8')))
        else:
            with Image.open(io.BytesIO(clip.data)) as image:
                buffer = io.BytesIO()
                image.convert('RGB').save(buffer, format='BMP')
            formats.extend([(self.png,clip.data),(8,buffer.getvalue()[14:])])
        formats.extend((self.rich_ids[name],value) for name,value in clip.formats.items() if name in self.rich_ids)
        open_clipboard(cb,self.owner)
        try:
            cb.EmptyClipboard()
            for format_id, data in formats:
                cb.SetClipboardData(format_id,data)
            cb.SetClipboardData(self.own,b'\x01\x00\x00\x00')
        finally:
            cb.CloseClipboard()


class ClipboardMonitor:
    def __init__(self, store, backend, notify):
        self.store, self.backend, self.notify = store, backend, notify
        self.stopped = threading.Event()
        self.capture_lock = threading.RLock()
        self.enabled = store.enabled()
        # Start with future changes; don't archive pre-existing clipboard on launch.
        self.last_sequence = backend.sequence()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self):
        self.thread.start()

    def tick(self):
        with self.capture_lock:
            sequence = self.backend.sequence()
            if not self.enabled:
                self.last_sequence = sequence
                return
            if sequence == self.last_sequence:
                return
            try:
                clip = self.backend.read()
            except ValueError as error:
                self.last_sequence = sequence
                self.notify(('status',str(error)))
                return
            # If clipboard changed during read, retry its newest contents next tick.
            if self.backend.sequence() != sequence:
                return
            if clip:
                self.store.add(clip)
                self.notify(('changed','已自动保存新的剪贴板内容。'))
            self.last_sequence = sequence

    def set_enabled(self, enabled):
        with self.capture_lock:
            self.store.set_enabled(enabled)
            self.enabled = enabled
            self.last_sequence = self.backend.sequence()

    def run(self):
        while not self.stopped.wait(0.4):
            try:
                self.tick()
            except Exception:
                # Clipboard can be temporarily locked by the copying app; retry.
                self.notify(('status','剪贴板暂时忙碌或保存失败，正在重试。'))

    def stop(self):
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(timeout=5)


class ClipboardPanel:
    def __init__(self, parent, root, data_dir):
        import queue
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.root = tk, root
        scale = root.winfo_fpixels('1i')/96
        self.events = queue.Queue()
        self.photo = None
        self.icon_photos = {}
        self.closed = False
        self.store = HistoryStore(Path(data_dir) / 'clipboard' / 'history.sqlite3')
        try:
            self.backend = WindowsClipboard()
        except Exception:
            self.store.close()
            raise
        self.monitor = ClipboardMonitor(self.store,self.backend,self.events.put)
        self.frame = ttk.Frame(parent,padding=20)
        self.frame.pack(fill='both',expand=True)
        ttk.Label(self.frame,text='剪贴板历史',style='Title.TLabel').pack(anchor='w')
        ttk.Label(self.frame,text='自动留住文字和图片，需要时再复制回来。',style='Muted.TLabel').pack(anchor='w',pady=(2,12))
        bar = ttk.Frame(self.frame)
        bar.pack(fill='x')
        self.enabled_var = tk.BooleanVar(value=self.monitor.enabled)
        ttk.Checkbutton(bar,text='自动记录',variable=self.enabled_var,command=self.toggle).pack(side='left')
        self.search_var = tk.StringVar()
        ttk.Label(bar,text='搜索').pack(side='left',padx=(18,6))
        ttk.Entry(bar,textvariable=self.search_var,width=24).pack(side='left',fill='x',expand=True)
        self.kind_var = tk.StringVar(value='全部')
        box = ttk.Combobox(bar,textvariable=self.kind_var,values=['全部','文字','图片'],state='readonly',width=6)
        box.pack(side='left',padx=8)
        box.bind('<<ComboboxSelected>>',lambda _:self.refresh())
        self.search_var.trace_add('write',lambda *_:self.refresh())
        self.panes = ttk.Panedwindow(self.frame,orient='horizontal')
        self.panes.pack(fill='both',expand=True,pady=14)
        left = ttk.Frame(self.panes)
        right = ttk.Frame(self.panes,padding=(14,0,0,0))
        self.panes.add(left,weight=3)
        self.panes.add(right,weight=2)
        self.tree = ttk.Treeview(left,columns=('kind','summary','time'),show='tree headings',selectmode='browse')
        self.tree.heading('#0',text='来源')
        self.tree.column('#0',width=round(130*scale),minwidth=round(100*scale),stretch=False)
        for key,title,width in [('kind','类型',48),('summary','内容',170),('time','最近复制',105)]:
            self.tree.heading(key,text=title)
            self.tree.column(key,width=round(width*scale),minwidth=round(45*scale),stretch=key=='summary')
        scrollbar = ttk.Scrollbar(left,orient='vertical',command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right',fill='y')
        self.tree.pack(fill='both',expand=True)
        self.tree.bind('<<TreeviewSelect>>',lambda _:self.preview())
        self.tree.bind('<Double-1>',lambda _:self.restore())
        ttk.Label(right,text='预览 · 复制来源').pack(anchor='w',pady=(0,8))
        self.source_var = tk.StringVar(value='来源：未选择记录')
        self.source_label = ttk.Label(right,textvariable=self.source_var,compound='left',style='Muted.TLabel',wraplength=round(270*scale))
        self.source_label.pack(anchor='w',pady=(0,8))
        self.image_label = ttk.Label(right,anchor='center')
        self.image_label.pack(fill='x')
        self.text = tk.Text(right,wrap='word',width=22,height=12,font=('Microsoft YaHei UI',10),relief='flat',bg='#ffffff')
        self.text.pack(fill='both',expand=True)
        self.text.configure(state='disabled')
        self.meta_var = tk.StringVar(value='选择一条记录查看预览；双击即可恢复。')
        ttk.Label(right,textvariable=self.meta_var,style='Muted.TLabel',wraplength=round(270*scale)).pack(anchor='w',pady=8)
        buttons = ttk.Frame(self.frame)
        buttons.pack(fill='x')
        ttk.Button(buttons,text='恢复到剪贴板',style='Primary.TButton',command=self.restore).pack(side='left')
        ttk.Button(buttons,text='删除选中',command=self.delete).pack(side='left',padx=8)
        ttk.Button(buttons,text='清空历史',command=self.clear).pack(side='left')
        ttk.Button(buttons,text='打开历史目录',command=self.open_archive).pack(side='left',padx=8)
        self.count_var = tk.StringVar()
        ttk.Label(buttons,textvariable=self.count_var,style='Muted.TLabel').pack(side='right')
        self.status_var = tk.StringVar(value='正在自动记录新复制的内容。' if self.monitor.enabled else '已暂停自动记录。')
        ttk.Label(self.frame,textvariable=self.status_var,style='Muted.TLabel').pack(anchor='w',pady=(12,3))
        ttk.Label(self.frame,text='文字 / Markdown / 富文本 / 图片按日期归档；恢复会保留原有剪贴板格式。',style='Muted.TLabel',wraplength=round(760*scale)).pack(anchor='w')
        self.refresh()
        self.monitor.start()
        self.after_id = root.after(300,self.poll)

    def selected(self):
        values = self.tree.selection()
        return int(values[0]) if values else None

    def toggle(self):
        from tkinter import messagebox
        try:
            self.monitor.set_enabled(self.enabled_var.get())
            self.status_var.set('正在自动记录新复制的内容。' if self.monitor.enabled else '已暂停；暂停期间复制的内容不会保存。')
        except Exception:
            self.enabled_var.set(self.monitor.enabled)
            messagebox.showerror('设置失败','无法保存记录设置，请检查磁盘。')

    def refresh(self):
        selected = self.selected() if hasattr(self,'tree') else None
        kind = {'全部':'all','文字':'text','图片':'image'}[self.kind_var.get()]
        rows = self.store.list(self.search_var.get(),kind)
        self.tree.delete(*self.tree.get_children())
        for row in rows:
            summary = ' '.join(row['summary'].split())[:100]
            self.tree.insert('', 'end',iid=str(row['id']),text=row['source'] or '未知来源',image=self.app_icon(row['source'],bytes(row['source_icon'])),values=('图片' if row['kind']=='image' else '文字',summary,time.strftime('%m-%d %H:%M:%S',time.localtime(row['used']))))
        if selected and self.tree.exists(str(selected)):
            self.tree.selection_set(str(selected))
        else:
            self.preview()
        self.count_var.set(f'{len(rows)} 条记录')

    def app_icon(self,source,raw=b''):
        from PIL import ImageTk
        from app_icons import known_icon
        key = (source,hashlib.sha256(raw).hexdigest())
        if key not in self.icon_photos:
            try:
                with Image.open(io.BytesIO(raw or known_icon(source))) as icon:
                    size = round(18*self.root.winfo_fpixels('1i')/96)
                    icon = icon.convert('RGBA').resize((size,size),Image.Resampling.LANCZOS)
                    self.icon_photos[key] = ImageTk.PhotoImage(icon)
            except (OSError,ValueError):
                from app_icons import fallback_icon
                with Image.open(io.BytesIO(fallback_icon())) as icon:
                    self.icon_photos[key] = ImageTk.PhotoImage(icon)
        return self.icon_photos[key]

    def preview(self):
        clip = self.store.get(self.selected()) if self.selected() else None
        self.source_var.set(clip.source or '未知来源' if clip else '未选择记录')
        self.source_label.configure(image=self.app_icon(clip.source,clip.source_icon) if clip else '')
        self.photo = None
        self.image_label.configure(image='')
        self.text.configure(state='normal')
        self.text.delete('1.0','end')
        if clip:
            if clip.kind == 'text':
                self.text.insert('1.0',(clip.data.decode('utf-8') or clip.summary)[:50000])
                self.meta_var.set(f'{format_label(clip)} · {len(clip.data):,} 字节\n预览显示文字；恢复时同时提供原始格式。')
            else:
                from PIL import ImageTk
                with Image.open(io.BytesIO(clip.data)) as image:
                    image.thumbnail((max(180,self.text.winfo_width()-20),300))
                    self.photo = ImageTk.PhotoImage(image)
                self.image_label.configure(image=self.photo)
                self.meta_var.set(f'{clip.summary} · {len(clip.data)/1024:.1f} KB')
        else:
            self.meta_var.set('选择一条记录查看预览；双击即可恢复。')
        self.text.configure(state='disabled')

    def restore(self):
        from tkinter import messagebox
        row_id = self.selected()
        clip = self.store.get(row_id) if row_id else None
        if not clip:
            return
        try:
            with self.monitor.capture_lock:
                self.backend.write(clip)
                self.monitor.last_sequence = self.backend.sequence()
            self.status_var.set('已恢复到剪贴板，切换到目标软件按 Ctrl+V 粘贴。')
        except Exception:
            messagebox.showerror('恢复失败','剪贴板正被其他软件使用，请稍后再试。')

    def delete(self):
        from tkinter import messagebox
        row_id = self.selected()
        if row_id and messagebox.askyesno('删除记录','删除选中的历史记录及对应的 TXT / PNG 文件？'):
            try:
                with self.monitor.capture_lock:
                    self.store.delete(row_id)
                self.refresh()
            except (OSError, ValueError):
                messagebox.showerror('删除失败','历史文件可能正在被其他程序使用，请关闭该文件后重试。')

    def open_archive(self):
        from tkinter import messagebox
        try:
            os.startfile(str(self.store.archive_dir))
        except OSError:
            messagebox.showerror('无法打开','无法打开历史目录，请检查目录是否可访问。')

    def clear(self):
        from tkinter import messagebox
        if messagebox.askyesno('清空历史','清空全部历史及对应的 TXT / PNG 文件？此操作无法撤销。'):
            try:
                with self.monitor.capture_lock:
                    self.store.clear()
                    self.monitor.last_sequence = self.backend.sequence()
                self.refresh()
                self.status_var.set('历史及对应文件已清空。自动记录开启时，后续复制仍会保存。')
            except (OSError, ValueError):
                messagebox.showerror('清空失败','部分历史文件无法删除，请关闭占用文件的程序后重试。')

    def poll(self):
        import queue
        changed = False
        while True:
            try:
                kind,message = self.events.get_nowait()
                changed |= kind == 'changed'
                self.status_var.set(message)
            except queue.Empty:
                break
        if changed:
            self.refresh()
        self.after_id = self.root.after(300,self.poll)

    def close(self):
        if not self.closed:
            self.closed = True
            self.root.after_cancel(self.after_id)
            self.monitor.stop()
            if not self.monitor.thread.is_alive():
                self.store.close()
                self.backend.close()
