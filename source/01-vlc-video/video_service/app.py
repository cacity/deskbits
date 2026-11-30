"""Choose a local library and expose a VLC-compatible network playlist."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from network_addresses import lan_addresses
from video_service.server import VideoServer, scan_videos, valid_host

CONFIG = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'DeskBits/video-service.json'


def load_settings(path=CONFIG):
    settings = {'folder': '', 'port': 8878, 'token': secrets.token_urlsafe(24)}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(value.get('folder'), str):
            settings['folder'] = value['folder']
        if type(value.get('port')) is int and 1024 <= value['port'] <= 65535:
            settings['port'] = value['port']
        token = value.get('token')
        if isinstance(token, str) and 20 <= len(token) <= 80 and all(c.isascii() and (c.isalnum() or c in '_-') for c in token):
            settings['token'] = token
    except (OSError, ValueError, AttributeError):
        pass
    return settings


def save_settings(value, path=CONFIG):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + secrets.token_hex(4) + '.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def find_vlc():
    candidates = [shutil.which('vlc')]
    if sys.platform == 'win32':
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for flags in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, r'SOFTWARE\VideoLAN\VLC', 0, winreg.KEY_READ | flags) as key:
                        candidates.append(winreg.QueryValueEx(key, '')[0])
                except OSError:
                    pass
    for variable in ('ProgramFiles', 'ProgramFiles(x86)'):
        if os.environ.get(variable):
            candidates.append(str(Path(os.environ[variable]) / 'VideoLAN/VLC/vlc.exe'))
    return next((str(path) for path in candidates if path and Path(path).is_file()), None)


def size_text(size):
    return f'{size/1024**3:.2f} GB' if size >= 1024**3 else f'{size/1024**2:.1f} MB'


class VideoApp:
    def __init__(self, root, settings_path=CONFIG):
        self.root = root
        self.settings_path = settings_path
        self.settings = load_settings(settings_path)
        self.events = queue.Queue()
        self.server = None
        self.server_thread = None
        self.videos = []
        self.busy = False
        self.closed = False
        self.build()
        self.after_id = root.after(120, self.poll)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def build(self):
        root = self.root
        root.title('VLC 视频服务')
        root.geometry('1120x800')
        root.minsize(900, 680)
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont'):
            tkfont.nametofont(name).configure(family='Microsoft YaHei UI', size=10)
        icon = Path(getattr(sys, '_MEIPASS', Path(__file__).parent)) / 'assets/video.ico'
        if icon.is_file():
            root.iconbitmap(str(icon))
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('TFrame', background='#F3F6FA')
        style.configure('TLabel', background='#F3F6FA', foreground='#243449')
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 19, 'bold'))
        style.configure('Muted.TLabel', foreground='#62738A')
        style.configure('TButton', padding=(12, 7))
        style.configure('Accent.TButton', background='#2468CE', foreground='white')
        style.map('Accent.TButton', background=[('disabled', '#A8B7CD'), ('active', '#1855AC')])
        style.configure('Treeview', rowheight=32, fieldbackground='white')
        style.configure('Treeview.Heading', padding=(7, 8), background='#E5EDF8')
        frame = ttk.Frame(root, padding=20)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(5, weight=1)
        ttk.Label(frame, text='VLC 视频服务', style='Title.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(frame, text='选择视频文件夹，让同一局域网的 VLC 直接点播', style='Muted.TLabel').grid(row=1, column=0, sticky='w', pady=(4, 14))
        source = ttk.Frame(frame)
        source.grid(row=2, column=0, sticky='ew')
        source.columnconfigure(1, weight=1)
        ttk.Label(source, text='视频文件夹').grid(row=0, column=0, padx=(0, 10))
        self.folder = tk.StringVar(value=self.settings['folder'])
        self.folder_entry = ttk.Entry(source, textvariable=self.folder)
        self.folder_entry.grid(row=0, column=1, sticky='ew', padx=(0, 8))
        self.choose_button = ttk.Button(source, text='选择文件夹', command=self.choose_folder)
        self.choose_button.grid(row=0, column=2)
        network = ttk.Frame(frame)
        network.grid(row=3, column=0, sticky='ew', pady=(10, 12))
        ttk.Label(network, text='本机局域网 IP').grid(row=0, column=0, padx=(0, 8))
        self.host = tk.StringVar(value=lan_addresses()[0])
        self.host_combo = ttk.Combobox(network, textvariable=self.host, values=lan_addresses(), width=17)
        self.host_combo.grid(row=0, column=1, padx=(0, 15))
        ttk.Label(network, text='端口').grid(row=0, column=2, padx=(0, 6))
        self.port = tk.StringVar(value=str(self.settings['port']))
        self.port_entry = ttk.Spinbox(network, from_=1024, to=65535, textvariable=self.port, width=7)
        self.port_entry.grid(row=0, column=3, padx=(0, 15))
        self.start_button = ttk.Button(network, text='启动视频服务', style='Accent.TButton', command=self.start)
        self.start_button.grid(row=0, column=4, padx=(0, 8))
        self.stop_button = ttk.Button(network, text='停止', command=self.stop, state='disabled')
        self.stop_button.grid(row=0, column=5, padx=(0, 8))
        self.scan_button = ttk.Button(network, text='刷新视频列表', command=self.refresh, state='disabled')
        self.scan_button.grid(row=0, column=6)
        links = ttk.LabelFrame(frame, text='在 VLC 中打开这个播放列表', padding=10)
        links.grid(row=4, column=0, sticky='ew', pady=(0, 12))
        links.columnconfigure(0, weight=1)
        self.link = tk.StringVar(value='启动服务后生成播放列表地址')
        ttk.Entry(links, textvariable=self.link, state='readonly').grid(row=0, column=0, columnspan=3, sticky='ew', pady=(0, 8))
        self.copy_list_button = ttk.Button(links, text='复制播放列表地址', command=lambda: self.copy(self.link.get()), state='disabled')
        self.copy_list_button.grid(row=1, column=0, sticky='w')
        self.open_list_button = ttk.Button(links, text='在本机 VLC 打开列表', command=lambda: self.open_vlc(self.link.get()), state='disabled')
        self.open_list_button.grid(row=1, column=1, sticky='w', padx=8)
        self.export_button = ttk.Button(links, text='保存 M3U 播放列表', command=self.export_playlist, state='disabled')
        self.export_button.grid(row=1, column=2, sticky='e')
        library = ttk.Frame(frame)
        library.grid(row=5, column=0, sticky='nsew')
        library.columnconfigure(0, weight=1)
        library.rowconfigure(1, weight=1)
        search_row = ttk.Frame(library)
        search_row.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        search_row.columnconfigure(1, weight=1)
        ttk.Label(search_row, text='搜索视频').grid(row=0, column=0, padx=(0, 8))
        self.search = tk.StringVar()
        ttk.Entry(search_row, textvariable=self.search).grid(row=0, column=1, sticky='ew')
        self.summary = tk.StringVar(value='尚未启动')
        ttk.Label(search_row, textvariable=self.summary).grid(row=0, column=2, padx=(10, 0))
        self.tree = ttk.Treeview(library, columns=('name', 'size', 'time'), show='headings', selectmode='browse')
        for key, title, width in [('name', '视频名称 / 子文件夹', 650), ('size', '大小', 100), ('time', '修改时间', 150)]:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=80, stretch=key == 'name')
        self.tree.grid(row=1, column=0, sticky='nsew')
        vertical = ttk.Scrollbar(library, command=self.tree.yview)
        vertical.grid(row=1, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=vertical.set)
        self.tree.bind('<<TreeviewSelect>>', lambda _: self.update_buttons())
        self.tree.bind('<Double-1>', lambda _: self.play_selected())
        self.search.trace_add('write', lambda *_: self.render())
        actions = ttk.Frame(frame)
        actions.grid(row=6, column=0, sticky='ew', pady=(10, 8))
        self.copy_video_button = ttk.Button(actions, text='复制选中视频地址', command=self.copy_selected, state='disabled')
        self.copy_video_button.pack(side='left')
        self.play_button = ttk.Button(actions, text='用本机 VLC 播放选中视频', command=self.play_selected, state='disabled')
        self.play_button.pack(side='left', padx=8)
        self.status = tk.StringVar(value='请选择视频文件夹，然后启动服务。')
        ttk.Label(frame, textvariable=self.status, wraplength=960).grid(row=7, column=0, sticky='w', pady=(0, 6))
        ttk.Label(frame, text='另一台设备：VLC → 打开网络串流 → 粘贴播放列表地址。电脑保持开机、服务保持运行。\n支持中文文件名、子文件夹和拖动进度；新增视频后点击刷新，再让 VLC 重新打开列表。',
                  style='Muted.TLabel', wraplength=960).grid(row=8, column=0, sticky='w')

    def choose_folder(self):
        value = filedialog.askdirectory(title='选择要提供给 VLC 的视频文件夹', initialdir=self.folder.get() or None, parent=self.root)
        if value:
            self.folder.set(value)

    def update_buttons(self):
        active = self.server is not None
        for widget in (self.folder_entry, self.choose_button, self.port_entry, self.host_combo):
            widget.configure(state='disabled' if active or self.busy else 'normal')
        self.start_button.configure(state='disabled' if active or self.busy else 'normal')
        self.stop_button.configure(state='normal' if active and not self.busy else 'disabled')
        self.scan_button.configure(state='normal' if active and not self.busy else 'disabled')
        for widget in (self.copy_list_button, self.open_list_button, self.export_button):
            widget.configure(state='normal' if active and not self.busy else 'disabled')
        for widget in (self.copy_video_button, self.play_button):
            widget.configure(state='normal' if active and not self.busy and self.tree.selection() else 'disabled')

    def worker(self, operation, callback):
        self.busy = True
        self.update_buttons()
        def run():
            try:
                result, error = callback(), None
            except Exception as exception:
                result, error = None, str(exception)
            self.events.put((operation, result, error))
        threading.Thread(target=run, daemon=True).start()

    def start(self):
        if self.busy or self.server:
            return
        try:
            if not self.folder.get().strip():
                raise ValueError('请先选择视频文件夹。')
            folder = Path(self.folder.get()).resolve(strict=True)
            if not folder.is_dir():
                raise ValueError('视频路径必须是文件夹。')
            port = int(self.port.get())
            if not 1024 <= port <= 65535:
                raise ValueError('端口请输入1024到65535之间的整数。')
            host = valid_host(self.host.get())
            settings = {'folder': str(folder), 'port': port, 'token': self.settings['token']}
        except (OSError, ValueError) as error:
            messagebox.showerror('无法启动', str(error), parent=self.root)
            return
        self.status.set('正在扫描视频文件夹…')
        def work():
            videos, errors = scan_videos(folder)
            save_settings(settings, self.settings_path)
            server = VideoServer(('0.0.0.0', port), folder, settings['token'], host, videos)
            if self.closed:
                server.server_close()
                return None
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .2}, daemon=True)
            thread.start()
            return server, thread, videos, errors
        self.worker('start', work)

    def stop(self):
        if not self.server or self.busy:
            return
        server = self.server
        self.status.set('正在停止视频服务…')
        def work():
            server.shutdown()
            server.server_close()
        self.worker('stop', work)

    def refresh(self):
        if not self.server or self.busy:
            return
        server = self.server
        self.status.set('正在刷新视频列表…')
        def work():
            videos, errors = scan_videos(server.folder)
            server.replace_videos(videos)
            return videos, errors
        self.worker('scan', work)

    def render(self):
        selected = self.tree.selection()
        selected_relative = self.tree.item(selected[0], 'values')[0] if selected else None
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        text = self.search.get().casefold()
        count = 0
        for index, video in enumerate(self.videos):
            if text not in video.relative.casefold():
                continue
            self.tree.insert('', 'end', iid=str(index), values=(video.relative, size_text(video.size), datetime.fromtimestamp(video.modified).strftime('%m-%d %H:%M')))
            if video.relative == selected_relative:
                self.tree.selection_set(str(index))
            count += 1
        self.summary.set(f'{count} / {len(self.videos)} 个视频')
        self.update_buttons()

    def copy(self, value):
        if not self.server:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self.status.set('地址已复制。请在 VLC 的“打开网络串流”中粘贴。')

    def selected_url(self):
        selected = self.tree.selection()
        return self.server.media_url(self.videos[int(selected[0])].relative) if selected and self.server else None

    def copy_selected(self):
        url = self.selected_url()
        if url:
            self.copy(url)

    def play_selected(self):
        url = self.selected_url()
        if url:
            self.open_vlc(url)

    def open_vlc(self, url):
        if not self.server:
            return
        vlc = find_vlc()
        if not vlc:
            vlc = filedialog.askopenfilename(title='选择本机 vlc.exe', filetypes=[('VLC 程序', 'vlc.exe')], parent=self.root)
        if not vlc:
            return
        try:
            subprocess.Popen([vlc, url], close_fds=True)
            self.status.set('已交给本机 VLC 打开；在 VLC 播放列表中选择视频。')
        except OSError as error:
            messagebox.showerror('无法打开 VLC', str(error), parent=self.root)

    def export_playlist(self):
        if not self.server:
            return
        name = filedialog.asksaveasfilename(title='保存 VLC 播放列表', initialfile='视频播放列表.m3u', defaultextension='.m3u', filetypes=[('M3U 播放列表', '*.m3u')], parent=self.root)
        if name:
            try:
                Path(name).write_bytes(self.server.playlist(self.server.origin()))
                self.status.set('播放列表已保存；视频文件仍由本机服务提供。')
            except OSError as error:
                messagebox.showerror('保存失败', str(error), parent=self.root)

    def poll(self):
        try:
            operation, result, error = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.busy = False
            if error:
                self.status.set('操作失败：' + error)
                messagebox.showerror('操作失败', error + '\n\n如果端口被占用，请换一个端口重试。', parent=self.root)
            elif operation == 'start' and result:
                self.server, self.server_thread, self.videos, errors = result
                self.link.set(self.server.playlist_url())
                self.status.set('服务已启动。' + ('仅127.0.0.1可用，请检查局域网网卡后重启服务。' if self.server.advertised_host == '127.0.0.1' else '同一局域网设备可通过上方地址访问。') + ('；'.join(errors)))
                self.render()
            elif operation == 'stop':
                self.server = None
                self.link.set('服务已停止；启动后原地址继续可用')
                self.status.set('视频服务已停止。')
            elif operation == 'scan':
                self.videos, errors = result
                self.render()
                self.status.set('列表已刷新。请在 VLC 重新打开播放列表以加载新增视频。' + '；'.join(errors))
            self.update_buttons()
        self.after_id = self.root.after(120, self.poll)

    def close(self):
        self.closed = True
        self.root.after_cancel(self.after_id)
        if self.server:
            self.server.stopping.set()
            threading.Thread(target=lambda: (self.server.shutdown(), self.server.server_close()), daemon=True).start()
        # A service may have finished starting just before the close event.
        while not self.events.empty():
            operation, result, error = self.events.get_nowait()
            if operation == 'start' and result:
                result[0].stopping.set()
                threading.Thread(target=lambda server=result[0]: (server.shutdown(), server.server_close()), daemon=True).start()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description='VLC 视频服务')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--folder', type=Path)
    parser.add_argument('--host', default=None, help='发布到播放列表中的本机局域网IP')
    parser.add_argument('--port', type=int, default=8878)
    parser.add_argument('--ready-file', type=Path, help='命令行服务启动后将播放列表地址写入此JSON文件')
    args = parser.parse_args()
    if args.headless:
        if not args.folder:
            parser.error('--headless 需要 --folder')
        server = VideoServer(('0.0.0.0', args.port), args.folder, load_settings()['token'], args.host or lan_addresses()[0])
        if args.ready_file:
            args.ready_file.write_text(json.dumps({'playlist_url': server.playlist_url(),
                                                  'port': server.server_port, 'video_count': len(server.videos)}, ensure_ascii=False), encoding='utf-8')
        print(server.playlist_url(), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return
    if sys.platform == 'win32':
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    VideoApp(root)
    root.mainloop()


if __name__ == '__main__':
    main()
