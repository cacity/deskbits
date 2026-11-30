"""Windows desktop controls for DeskBits."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import queue
import shutil
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from share_server import ShareServer, hash_password, lan_addresses, new_token


APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DeskBits"
CONFIG_FILE = CONFIG_DIR / "settings.json"
DEFAULT_FOLDER = APP_DIR / "共享文件"


def load_settings():
    default = {"folder": str(DEFAULT_FOLDER), "port": 8765, "token": new_token(), "token_length": 6, "password_hash": "", "allow_upload":True}
    try:
        stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            default.update({key: stored[key] for key in default if key in stored})
    except (OSError, ValueError):
        pass
    if type(default["token_length"]) is not int or not 4 <= default["token_length"] <= 32:
        default["token_length"] = 6
    return default


def save_settings(settings):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    temp = CONFIG_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(CONFIG_FILE)


class ShareApp:
    def __init__(self, root, enable_clipboard=True, enable_metrics=True, mode='all'):
        self.root = root
        self.settings = load_settings()
        self.server = None
        self.server_thread = None
        self.events = queue.Queue()
        self.addresses = lan_addresses()
        self.clipboard_panel = None
        self.pdf_panel = None
        root.title("任务栏监控与天气 · DeskBits")
        scale = root.winfo_fpixels("1i") / 96
        root.geometry(f"{round(840 * scale)}x{round(690 * scale)}")
        root.minsize(round(760 * scale), round(660 * scale))
        root.configure(bg="#f2f5f1")
        root.protocol("WM_DELETE_WINDOW", self.close)
        icon = Path(getattr(sys, "_MEIPASS", APP_DIR)) / "assets" / "lightshare.ico"
        if icon.is_file():
            root.iconbitmap(str(icon))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TFrame", background="#f2f5f1")
        style.configure("TLabel", background="#f2f5f1", foreground="#1b3031", font=("Microsoft YaHei UI", 10))
        style.configure("Muted.TLabel", foreground="#687b7c", font=("Microsoft YaHei UI", 9))
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 24, "bold"))
        style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(12, 8))
        style.configure("Primary.TButton", background="#16756b", foreground="white", borderwidth=0)
        style.map("Primary.TButton", background=[("active", "#105f57"), ("disabled", "#c3d1c9")])
        style.configure("TCheckbutton", background="#f2f5f1", font=("Microsoft YaHei UI", 10))
        style.configure("TEntry", padding=7, font=("Microsoft YaHei UI", 10))
        style.configure("TCombobox", padding=7, font=("Microsoft YaHei UI", 10))
        style.configure("TNotebook.Tab", font=("Microsoft YaHei UI", 11), padding=(18, 10))
        style.configure("Treeview", font=("Microsoft YaHei UI", 10), rowheight=round(34*scale))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9), padding=(4,8))
        if enable_metrics:
            from taskbar_status import start_background_monitor
            start_background_monitor()
        notebook = ttk.Notebook(root)
        notebook.pack(fill='both', expand=True)
        share_tab = ttk.Frame(notebook)
        clip_tab = ttk.Frame(notebook)
        if mode in ('all','share'): notebook.add(share_tab, text='局域网共享')
        if mode in ('all','clipboard'): notebook.add(clip_tab, text='剪贴板历史')
        pdf_tab=ttk.Frame(notebook)
        if mode in ('all','pdf'): notebook.add(pdf_tab,text='PDF 转换与翻译')
        from pdf_tool import PdfPanel
        if mode in ('all','pdf'): self.pdf_panel=PdfPanel(pdf_tab,root,APP_DIR)
        frame = ttk.Frame(share_tab, padding=28)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        ttk.Label(frame, text="轻共享", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(frame, text="复制同一个链接，大家都能上传、下载文件。", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(2, 20))

        ttk.Label(frame, text="1   选择共享文件夹").grid(row=2, column=0, sticky="w")
        folder_row = ttk.Frame(frame)
        folder_row.grid(row=3, column=0, sticky="ew", pady=(8, 3))
        folder_row.columnconfigure(0, weight=1)
        self.folder_var = tk.StringVar(value=self.settings["folder"])
        self.folder_entry = ttk.Entry(folder_row, textvariable=self.folder_var)
        self.folder_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.choose_button = ttk.Button(folder_row, text="选择文件夹", command=self.choose_folder)
        self.choose_button.grid(row=0, column=1)
        tools = ttk.Frame(frame)
        tools.grid(row=4, column=0, sticky="w", pady=(3, 12))
        ttk.Button(tools, text="添加 Word / 文件", command=self.add_files).pack(side="left", padx=(0, 8))
        ttk.Button(tools, text="打开文件夹", command=self.open_folder).pack(side="left")
        self.upload_enabled=tk.BooleanVar(value=self.settings['allow_upload'] is True)
        self.upload_check=ttk.Checkbutton(tools,text='允许访客上传',variable=self.upload_enabled)
        self.upload_check.pack(side='left',padx=(16,0))
        ttk.Label(frame, text="此文件夹及子文件夹中的文件均可下载；请只放需要分享的文件。", style="Muted.TLabel").grid(row=5, column=0, sticky="w")

        ttk.Separator(frame).grid(row=6, column=0, sticky="ew", pady=17)
        security = ttk.Frame(frame)
        security.grid(row=7, column=0, sticky="ew")
        ttk.Label(security, text="2   访问设置").pack(side="left")
        ttk.Label(security, text="端口", style="Muted.TLabel").pack(side="left", padx=(28, 7))
        self.port_var = tk.StringVar(value=str(self.settings["port"]))
        self.port_entry = ttk.Entry(security, textvariable=self.port_var, width=7)
        self.port_entry.pack(side="left")
        ttk.Label(security, text="路径位数", style="Muted.TLabel").pack(side="left", padx=(24, 7))
        self.token_length_var = tk.StringVar(value=str(self.settings["token_length"]))
        self.token_length_box = ttk.Spinbox(security, from_=4, to=32, textvariable=self.token_length_var, width=5)
        self.token_length_box.pack(side="left")
        password_row = ttk.Frame(frame)
        password_row.grid(row=8, column=0, sticky="ew", pady=(10, 4))
        self.password_enabled = tk.BooleanVar(value=bool(self.settings["password_hash"]))
        self.password_check = ttk.Checkbutton(password_row, text="再加访问密码", variable=self.password_enabled, command=self.password_state)
        self.password_check.pack(side="left", padx=(0, 12))
        self.password_var = tk.StringVar()
        self.password_entry = ttk.Entry(password_row, textvariable=self.password_var, show="●", width=28)
        self.password_entry.pack(side="left")
        self.password_note = ttk.Label(frame, style="Muted.TLabel")
        self.password_note.grid(row=9, column=0, sticky="w")
        self.password_state()

        ttk.Separator(frame).grid(row=10, column=0, sticky="ew", pady=17)
        action_row = ttk.Frame(frame)
        action_row.grid(row=11, column=0, sticky="ew")
        self.start_button = ttk.Button(action_row, text="开始共享", style="Primary.TButton", command=self.toggle)
        self.start_button.pack(side="left", padx=(0, 12))
        self.status_var = tk.StringVar(value="● 未开启")
        ttk.Label(action_row, textvariable=self.status_var).pack(side="left")
        self.url_var = tk.StringVar(value="开启共享后，这里显示完整下载地址")
        self.url_box = ttk.Combobox(frame, textvariable=self.url_var, state="readonly")
        self.url_box.grid(row=12, column=0, sticky="ew", pady=(14, 9))
        link_row = ttk.Frame(frame)
        link_row.grid(row=13, column=0, sticky="w")
        self.copy_button = ttk.Button(link_row, text="复制分享链接", command=self.copy_url, state="disabled")
        self.copy_button.pack(side="left", padx=(0, 8))
        self.preview_button = ttk.Button(link_row, text="浏览器预览", command=self.preview, state="disabled")
        self.preview_button.pack(side="left", padx=(0, 8))
        ttk.Button(link_row, text="换一个随机地址", command=self.rotate_token).pack(side="left")
        ttk.Label(frame, text="路径可设 4–32 位；改位数后开始共享或点“换一个随机地址”生效。", style="Muted.TLabel").grid(row=14, column=0, sticky="w", pady=(10, 4))
        self.event_var = tk.StringVar(value="同一 Wi-Fi / 有线局域网可访问。首次启动若提示防火墙，请允许专用网络访问。")
        ttk.Label(frame, textvariable=self.event_var, style="Muted.TLabel", wraplength=690).grid(row=15, column=0, sticky="w", pady=(5, 0))
        root.after(250, self.poll_events)
        if enable_clipboard:
            try:
                from clipboard_history import ClipboardPanel
                self.clipboard_panel = ClipboardPanel(clip_tab, root, CONFIG_DIR)
            except Exception:
                ttk.Label(clip_tab, text='剪贴板历史暂时无法启动，请检查本地数据目录是否可写。').pack(padx=24, pady=24)
            notebook.select(clip_tab)

    def password_state(self):
        self.password_entry.configure(state="normal" if self.password_enabled.get() else "disabled")
        note = "已保存密码；留空继续使用，输入新密码可替换。" if self.settings["password_hash"] else "勾选后设置密码；不勾选时，持有完整随机链接的人可下载。"
        self.password_note.configure(text=note)

    def choose_folder(self):
        folder = filedialog.askdirectory(title="选择要共享的文件夹", initialdir=self.folder_var.get() or str(APP_DIR))
        if folder:
            self.folder_var.set(folder)

    def current_folder(self):
        folder = Path(self.folder_var.get()).expanduser()
        if not folder.is_absolute():
            raise ValueError("请选择一个完整的文件夹路径。")
        folder.mkdir(parents=True, exist_ok=True)
        return folder.resolve()

    def open_folder(self):
        try:
            os.startfile(str(self.current_folder()))
        except (OSError, ValueError) as error:
            messagebox.showerror("无法打开文件夹", str(error))

    def add_files(self):
        names = filedialog.askopenfilenames(title="选择要分享的文件", filetypes=[("所有文件", "*.*"), ("Word 文档", "*.docx *.doc")])
        if not names:
            return
        try:
            folder = self.current_folder()
            count = 0
            for name in names:
                source = Path(name)
                destination = folder / source.name
                if source.resolve() == destination.resolve():
                    continue
                if destination.exists() and not messagebox.askyesno("同名文件", f"是否覆盖共享文件夹中的 {source.name}？"):
                    continue
                shutil.copy2(source, destination)
                count += 1
            self.event_var.set(f"已添加 {count} 个文件。接收方刷新网页即可看到。")
        except (OSError, ValueError) as error:
            messagebox.showerror("添加失败", str(error))

    def toggle(self):
        if self.server:
            self.stop()
        else:
            self.start()

    def get_token_length(self):
        try:
            length = int(self.token_length_var.get())
        except ValueError:
            raise ValueError("随机路径位数请输入 4 到 32 之间的整数。") from None
        if not 4 <= length <= 32:
            raise ValueError("随机路径位数请输入 4 到 32 之间的整数。")
        return length

    def start(self):
        try:
            token_length = self.get_token_length()
            token = self.settings["token"]
            if len(token) != token_length:
                token = new_token(token_length)
            port = int(self.port_var.get())
            if not 1024 <= port <= 65535:
                raise ValueError("端口需在 1024 到 65535 之间。")
            folder = self.current_folder()
            password_hash = ""
            if self.password_enabled.get():
                password = self.password_var.get()
                if len(password) > 256:
                    raise ValueError("密码请控制在 256 字以内。")
                password_hash = hash_password(password) if password else self.settings["password_hash"]
                if not password_hash:
                    raise ValueError("请先填写访问密码，或取消勾选“再加访问密码”。")
            server = ShareServer(("0.0.0.0", port), folder, token, password_hash, self.events.put,allow_upload=self.upload_enabled.get())
            updated = {"folder": str(folder), "port": port, "token": token, "token_length": token_length, "password_hash": password_hash,"allow_upload":self.upload_enabled.get()}
            try:
                save_settings(updated)
            except OSError:
                server.server_close()
                raise
            self.settings = updated
            self.server = server
            self.server_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            self.server_thread.start()
            self.password_var.set("")
            self.set_running(True)
            if self.addresses == ["127.0.0.1"]:
                self.event_var.set("未检测到可用的有线 / Wi-Fi 地址，目前仅可本机预览。请连接局域网后停止并重新开始共享。")
            else:
                self.event_var.set("共享已开启，已排除常见代理与虚拟网卡。把完整链接发给同一局域网的同事即可。")
        except (OSError, ValueError) as error:
            messagebox.showerror("无法开始共享", f"{error}\n\n若端口已占用，请换一个端口，例如 8766。")

    def set_running(self, running):
        self.start_button.configure(text="停止共享" if running else "开始共享")
        self.status_var.set("● 正在共享" if running else "● 已停止")
        for widget in (self.folder_entry, self.choose_button, self.port_entry, self.password_check,self.upload_check):
            widget.configure(state="disabled" if running else "normal")
        self.password_entry.configure(state="disabled" if running or not self.password_enabled.get() else "normal")
        for widget in (self.copy_button, self.preview_button):
            widget.configure(state="normal" if running else "disabled")
        if running:
            self.addresses = lan_addresses()
            urls = [f"http://{address}:{self.settings['port']}{self.server.base}" for address in self.addresses]
            self.url_box.configure(values=urls)
            self.url_var.set(urls[0])
        else:
            self.url_box.configure(values=[])
            self.url_var.set("共享已停止，原链接暂时无法访问")
        self.password_state()
        if running:
            self.password_entry.configure(state="disabled")

    def stop(self):
        if self.server:
            server, self.server = self.server, None
            server.shutdown()
            server.server_close()
            if self.server_thread:
                self.server_thread.join(timeout=2)
            self.set_running(False)
            self.event_var.set("已停止接收新的访问请求。正在传输的文件可能继续完成。")

    def rotate_token(self):
        try:
            length = self.get_token_length()
        except ValueError as error:
            messagebox.showerror("位数无效", str(error))
            return
        if not messagebox.askyesno("更换分享地址", "更换后原链接立即失效，已登录状态也会清除。继续吗？"):
            return
        token = new_token(length)
        while token == self.settings["token"]:
            token = new_token(length)
        updated = {**self.settings, "token": token, "token_length": length}
        try:
            save_settings(updated)
        except OSError as error:
            messagebox.showerror("保存失败", str(error))
            return
        running = self.server is not None
        if running:
            self.stop()
        self.settings = updated
        if running:
            self.start()
        else:
            self.event_var.set("随机地址已更换，开始共享后可复制新链接。")

    def copy_url(self):
        if self.server:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.url_var.get())
            self.event_var.set("链接已复制。请发送完整地址，包含末尾的随机路径。")

    def preview(self):
        if self.server:
            webbrowser.open(f"http://127.0.0.1:{self.settings['port']}{self.server.base}")

    def poll_events(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self.event_var.set(event)
        if self.server:
            self.status_var.set(f"● 正在共享 · 下载 {self.server.downloads} 次 · 收到上传 {self.server.uploads} 个")
        self.root.after(250, self.poll_events)

    def close(self):
        if self.pdf_panel:
            self.pdf_panel.close()
        if self.clipboard_panel:
            self.clipboard_panel.close()
        self.stop()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="轻共享：局域网文件上传与下载")
    parser.add_argument("--headless", action="store_true", help="无窗口模式")
    parser.add_argument("--taskbar-only", action="store_true", help="只运行任务栏硬件监控")
    parser.add_argument("--monitor-settings", action="store_true", help="打开任务栏监控设置")
    parser.add_argument("--diagnose-weather", type=Path, help="检查当前城市天气并写入结果")
    parser.add_argument("--toolbox", action="store_true", help="打开工具箱主窗口")
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--password", action="store_true", help="在终端安全输入访问密码")
    parser.add_argument("--no-upload",action='store_true',help='关闭网页上传，仅提供下载')
    parser.add_argument("--path-length", type=int, default=6, choices=range(4, 33), metavar="4-32", help="随机路径位数，默认 6")
    parser.add_argument("--diagnose-network", type=Path, help="将检测到的局域网地址写入诊断文件")
    parser.add_argument("--diagnose-system", type=Path, help="将当前硬件指标写入诊断文件")
    parser.add_argument("--diagnose-taskbar", type=Path, help="检查任务栏硬件显示并写入诊断结果")
    parser.add_argument("--diagnose-clipboard", type=Path, help="用合成内容核验剪贴板并写入结果")
    args = parser.parse_args()
    if args.diagnose_weather:
        from taskbar_preferences import load_preferences
        from taskbar_weather import fetch_weather, weather_text
        try:
            preferences = load_preferences()
            snapshot = fetch_weather(preferences)
            result = {'status': 'passed', 'weather': snapshot, 'display': weather_text(snapshot, preferences)}
        except (OSError, ValueError, TypeError, KeyError) as error:
            result = {'status': 'failed', 'error': str(error)}
        args.diagnose_weather.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        return
    monitor_alias = getattr(sys, 'frozen', False) and Path(sys.executable).stem == '任务栏监控'
    if args.monitor_settings or args.taskbar_only or (monitor_alias and not args.toolbox):
        from taskbar_status import run_background_monitor
        run_background_monitor(show_settings=args.monitor_settings or (monitor_alias and not args.taskbar_only))
        return
    if args.diagnose_taskbar:
        from taskbar_status import diagnose_taskbar
        diagnose_taskbar(args.diagnose_taskbar)
        return
    if args.diagnose_system:
        import time
        from system_status import HardwareSampler
        sampler = HardwareSampler()
        try:
            time.sleep(.5)
            args.diagnose_system.write_text(json.dumps(sampler.sample(), ensure_ascii=False), encoding='utf-8')
        finally:
            sampler.close()
        return
    if args.diagnose_clipboard:
        from clipboard_smoke import run
        try:
            result = run()
        except Exception as error:
            import traceback
            result = {"status": "failed", "error_type": type(error).__name__, "traceback": traceback.format_exc()}
        args.diagnose_clipboard.write_text(json.dumps(result), encoding='utf-8')
        return
    if args.diagnose_network:
        args.diagnose_network.write_text(json.dumps({"addresses": lan_addresses()}, ensure_ascii=False), encoding="utf-8")
        return
    if args.headless:
        args.folder.mkdir(parents=True, exist_ok=True)
        password_hash = hash_password(getpass.getpass("访问密码：")) if args.password else ""
        server = ShareServer(("0.0.0.0", args.port), args.folder, new_token(args.path_length), password_hash,allow_upload=not args.no_upload)
        for address in lan_addresses():
            print(f"http://{address}:{server.server_port}{server.base}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    else:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        root = tk.Tk()
        ShareApp(root)
        root.mainloop()


if __name__ == "__main__":
    main()
