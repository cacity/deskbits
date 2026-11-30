"""A background hardware monitor aligned with the Windows taskbar."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
import subprocess
import sys
import time
import winreg

import pywintypes
import win32api
import win32con
import win32event
import win32gui
import winerror

from taskbar_preferences import effective_colors, fixed_taskbar_position, left_offset, validate_preferences

SETTINGS_MESSAGE = win32con.WM_APP + 73


def left_taskbar_space(taskbar, occupied, width, margin=8):
    """Find the leftmost gap without moving or covering existing taskbar controls."""
    left, top, right, bottom = taskbar
    cursor = left + margin
    intervals = sorted((max(left, x1) - margin, min(right, x2) + margin)
                       for x1, y1, x2, y2 in occupied
                       if x2 > x1 and y2 > top and y1 < bottom and x1 < right and x2 > left)
    for start, end in intervals:
        if start - cursor >= width:
            return cursor - left, 2, width, bottom - top - 4
        cursor = max(cursor, end)
    if right - margin - cursor >= width:
        return cursor - left, 2, width, bottom - top - 4
    return None


def light_taskbar():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            'Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize') as key:
            return bool(winreg.QueryValueEx(key, 'SystemUsesLightTheme')[0])
    except OSError:
        return True


def widgets_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            'Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced') as key:
            return bool(winreg.QueryValueEx(key, 'TaskbarDa')[0])
    except OSError:
        return False


def taskbar_exposed(taskbar, monitor, foreground=None, foreground_class=None):
    left, top, right, bottom = taskbar
    visible_height = min(bottom, monitor[3]) - max(top, monitor[1])
    if visible_height < (bottom - top) / 2:
        return False
    if foreground_class in ('Progman', 'WorkerW'):
        return True
    return not (foreground and foreground[0] <= left and foreground[1] <= top
                and foreground[2] >= right and foreground[3] >= bottom)


def window_dpi(hwnd):
    import ctypes
    from ctypes import wintypes
    function = ctypes.windll.user32.GetDpiForWindow
    function.argtypes = [wintypes.HWND]
    function.restype = wintypes.UINT
    return function(hwnd) or 96


def display_info(taskbar):
    info = win32api.GetMonitorInfo(win32api.MonitorFromWindow(taskbar, win32con.MONITOR_DEFAULTTONEAREST))
    bounds = info['Monitor']
    primary = bool(info['Flags'] & 1)
    return {'device': info['Device'], 'host': taskbar, 'dpi': window_dpi(taskbar),
            'width': bounds[2] - bounds[0], 'bounds': bounds,
            'taskbar_height': win32gui.GetWindowRect(taskbar)[3] - win32gui.GetWindowRect(taskbar)[1],
            'label': f"{'主屏' if primary else '副屏'} {bounds[2] - bounds[0]} × {bounds[3] - bounds[1]}"}


@lru_cache(maxsize=128)
def font_charset(family):
    # Tk lists legacy names such as "Times New Roman Baltic". GDI needs the
    # family's charset too, or silently substitutes an unrelated font.
    matches = []
    dc = win32gui.GetDC(0)
    try:
        def collect(font, metrics, kind, data):
            matches.append(font.lfCharSet)
            return 0
        win32gui.EnumFontFamilies(dc, family, collect, None)
    finally:
        win32gui.ReleaseDC(0, dc)
    return matches[0] if matches else win32con.DEFAULT_CHARSET


def fitted_monitor_font(dc, settings, frame_height, row_count, dpi):
    row_height = max(1, frame_height // max(1, row_count))
    pixels = min(round(settings['font_size'] * dpi / 72), max(6, row_height))
    while True:
        description = win32gui.LOGFONT()
        description.lfHeight = -pixels
        description.lfWeight = 700 if settings['bold'] else 500
        description.lfFaceName = settings['font_family']
        description.lfCharSet = font_charset(settings['font_family'])
        font = win32gui.CreateFontIndirect(description)
        previous = win32gui.SelectObject(dc, font)
        try:
            text_height = win32gui.GetTextExtentPoint32(dc, 'Ag国')[1]
        finally:
            win32gui.SelectObject(dc, previous)
        if text_height <= max(6, row_height - 2) or pixels <= 6:
            return font, pixels
        win32gui.DeleteObject(font)
        pixels -= 1


def color_value(value):
    return win32api.RGB(int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16))


class TaskbarStatusView:
    def __init__(self, root, on_open=None, on_exit=None, taskbar=None, claim_mutex=True,
                 preferences=None, on_settings=None):
        self.root = root
        self.on_open = on_open
        self.on_exit = on_exit
        self.on_settings = on_settings
        self.preferences = validate_preferences(preferences or {})
        self.requested_taskbar = taskbar
        self.hwnd = None
        self.host = None
        self.font = None
        self.brush = None
        self.appearance = None
        self.next_layout = 0
        self.menu_open = False
        self.pending_actions = []
        self.occupied_regions = []
        self.layout_state = 'pending'
        from system_status import taskbar_lines
        self.lines = taskbar_lines({}, self.preferences)
        self.foreground_color = win32api.RGB(28, 42, 43)
        self.font_pixels = 15
        self.closed = False
        self.registered = False
        self.instance = win32api.GetModuleHandle(None)
        self.class_name = f'DeskBitsTaskbarStatus-{os.getpid()}-{id(self)}'
        self.mutex = None
        self.is_owner = True
        if claim_mutex:
            win32api.SetLastError(0)
            self.mutex = win32event.CreateMutex(None, False, 'Local\\DeskBitsTaskbarHardwareStatus-v2')
            self.is_owner = win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS
        if not self.is_owner:
            self.mutex.Close()
            self.mutex = None
            return
        window_class = win32gui.WNDCLASS()
        window_class.hInstance = self.instance
        window_class.lpszClassName = self.class_name
        window_class.lpfnWndProc = self.handle_message
        window_class.style = win32con.CS_DBLCLKS
        window_class.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        try:
            win32gui.RegisterClass(window_class)
            self.registered = True
            self.refresh_layout()
        except Exception:
            self.close()
            raise

    def handle_message(self, hwnd, message, wparam, lparam):
        if message == SETTINGS_MESSAGE:
            if self.on_settings:
                self.pending_actions.append('settings')
            return 0
        if message == win32con.WM_PAINT:
            self.paint(hwnd)
            return 0
        if message == win32con.WM_ERASEBKGND:
            return 1
        if message == win32con.WM_MOUSEACTIVATE:
            return win32con.MA_NOACTIVATE
        if message == win32con.WM_LBUTTONDBLCLK:
            self.pending_actions.append('main')
            return 0
        if message == win32con.WM_CONTEXTMENU:
            self.context_menu(hwnd)
            return 0
        if message == win32con.WM_DESTROY:
            self.hwnd = None
            return 0
        return win32gui.DefWindowProc(hwnd, message, wparam, lparam)

    def show_main(self):
        if getattr(self, 'on_open', None):
            self.on_open()
            return
        self.root.deiconify()
        self.root.lift()

    def context_menu(self, hwnd):
        menu = win32gui.CreatePopupMenu()
        self.menu_open = True
        try:
            if getattr(self, 'on_settings', None):
                win32gui.AppendMenu(menu, win32con.MF_STRING, 3, '监控设置…')
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1, '打开轻工具箱')
            if self.on_exit:
                win32gui.AppendMenu(menu, win32con.MF_STRING, 2, '退出硬件监控')
            x, y = win32gui.GetCursorPos()
            try:
                win32gui.SetForegroundWindow(hwnd)
            except pywintypes.error:
                pass
            command = win32gui.TrackPopupMenu(menu, win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY,
                                            x, y, 0, hwnd, None)
            win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
            if command == 1:
                self.pending_actions.append('main')
            elif command == 2 and self.on_exit:
                self.pending_actions.append('exit')
            elif command == 3 and self.on_settings:
                self.pending_actions.append('settings')
        finally:
            self.menu_open = False
            win32gui.DestroyMenu(menu)

    def dispatch_actions(self):
        # Tk calls inside a native WndProc can re-enter Tcl while mainloop has
        # released Python's GIL. Dispatch from Tk's own polling callback instead.
        pending, self.pending_actions = self.pending_actions, []
        for action in pending:
            if action == 'settings' and self.on_settings:
                self.on_settings(self.host)
            elif action == 'main':
                self.show_main()
            elif action == 'exit' and self.on_exit:
                self.on_exit()

    def paint(self, hwnd):
        dc, paint = win32gui.BeginPaint(hwnd)
        try:
            bounds = win32gui.GetClientRect(hwnd)
            if self.brush:
                win32gui.FillRect(dc, bounds, self.brush)
            if self.font:
                old_font = win32gui.SelectObject(dc, self.font)
                try:
                    win32gui.SetBkMode(dc, win32con.TRANSPARENT)
                    win32gui.SetTextColor(dc, self.foreground_color)
                    flags = win32con.DT_LEFT | win32con.DT_SINGLELINE | win32con.DT_VCENTER | win32con.DT_NOPREFIX
                    for index, line in enumerate(self.lines):
                        top = bounds[3] * index // len(self.lines)
                        bottom = bounds[3] * (index + 1) // len(self.lines)
                        win32gui.DrawText(dc, line, -1, (6, top, bounds[2] - 6, bottom), flags)
                finally:
                    win32gui.SelectObject(dc, old_font)
        finally:
            win32gui.EndPaint(hwnd, paint)

    def refresh_layout(self):
        if self.closed or not self.is_owner or self.menu_open or time.monotonic() < self.next_layout:
            return
        self.next_layout = time.monotonic() + 1
        taskbar = self.requested_taskbar or win32gui.FindWindow('Shell_TrayWnd', None)
        if not taskbar or not win32gui.IsWindow(taskbar):
            return
        try:
            bounds = win32gui.GetWindowRect(taskbar)
            height = bounds[3] - bounds[1]
            if height <= 8 or height > bounds[2] - bounds[0]:
                return
            if not self.hwnd or not win32gui.IsWindow(self.hwnd):
                self.host = taskbar
                self.hwnd = win32gui.CreateWindowEx(
                    win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_TOPMOST,
                    self.class_name, '轻工具箱 · 任务栏硬件状态',
                    win32con.WS_POPUP,
                    0, 0, 1, 1, taskbar, 0, self.instance, None,
                )
            from system_status import taskbar_measurement_lines
            dpi = window_dpi(taskbar)
            foreground_color, background_color = effective_colors(self.preferences, light_taskbar())
            appearance = (height, dpi, len(self.lines), self.preferences['font_family'],
                          self.preferences['font_size'], self.preferences['bold'], foreground_color, background_color)
            if appearance != self.appearance:
                dc = win32gui.GetDC(self.hwnd)
                try:
                    new_font, pixels = fitted_monitor_font(dc, self.preferences, height - 4, len(self.lines), dpi)
                finally:
                    win32gui.ReleaseDC(self.hwnd, dc)
                new_brush = win32gui.CreateSolidBrush(color_value(background_color))
                if self.font:
                    win32gui.DeleteObject(self.font)
                if self.brush:
                    win32gui.DeleteObject(self.brush)
                self.font = new_font
                self.font_pixels = pixels
                self.brush = new_brush
                self.foreground_color = color_value(foreground_color)
                self.appearance = appearance
            dc = win32gui.GetDC(self.hwnd)
            try:
                old_font = win32gui.SelectObject(dc, self.font)
                try:
                    templates = taskbar_measurement_lines(self.preferences)
                    width = max(win32gui.GetTextExtentPoint32(dc, line)[0] for line in (*templates, *self.lines)) + 12
                finally:
                    win32gui.SelectObject(dc, old_font)
            finally:
                win32gui.ReleaseDC(self.hwnd, dc)
            offset = left_offset(self.preferences, display_info(taskbar)['device'], dpi)
            self.occupied_regions = []
            if self.preferences['auto_avoid']:
                from taskbar_occupancy import taskbar_occupied_regions
                self.occupied_regions = taskbar_occupied_regions(taskbar, bounds)
                if widgets_enabled():
                    self.occupied_regions.append((bounds[0], bounds[1], bounds[0] + round(height * 3.75), bounds[3]))
                if offset:
                    self.occupied_regions.append((bounds[0], bounds[1], bounds[0] + offset, bounds[3]))
                position = left_taskbar_space(bounds, self.occupied_regions, width)
            else:
                position = fixed_taskbar_position(bounds, width, offset)
            if position is None:
                self.layout_state = 'yielded'
                win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
                return
            monitor = win32api.GetMonitorInfo(win32api.MonitorFromWindow(taskbar, win32con.MONITOR_DEFAULTTONEAREST))['Monitor']
            foreground = win32gui.GetForegroundWindow()
            foreground_rect = None
            foreground_class = None
            if foreground and foreground != taskbar and foreground != self.hwnd:
                foreground_rect = win32gui.GetWindowRect(foreground)
                foreground_class = win32gui.GetClassName(foreground)
            if not win32gui.IsWindowVisible(taskbar) or not taskbar_exposed(bounds, monitor, foreground_rect, foreground_class):
                self.layout_state = 'taskbar_hidden'
                win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
                return
            x, y, width, height = position
            win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST, bounds[0] + x, bounds[1] + y, width, height,
                                 win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
            self.layout_state = 'visible' if self.preferences['auto_avoid'] else 'fixed'
        except pywintypes.error:
            # Explorer may disappear while restarting. Retry against its new handle.
            return

    def update(self, lines):
        self.lines = lines
        self.refresh_layout()
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.InvalidateRect(self.hwnd, None, False)

    def set_preferences(self, preferences):
        self.preferences = preferences
        self.next_layout = 0

    def preferred_width(self, preferences):
        from system_status import taskbar_measurement_lines
        bounds = win32gui.GetWindowRect(self.host)
        lines = taskbar_measurement_lines(preferences)
        dc = win32gui.GetDC(self.hwnd)
        font = None
        try:
            font, _ = fitted_monitor_font(dc, preferences, bounds[3] - bounds[1] - 4,
                                         len(lines), window_dpi(self.host))
            previous = win32gui.SelectObject(dc, font)
            try:
                return max(win32gui.GetTextExtentPoint32(dc, line)[0] for line in lines) + 12
            finally:
                win32gui.SelectObject(dc, previous)
        finally:
            if font:
                win32gui.DeleteObject(font)
            win32gui.ReleaseDC(self.hwnd, dc)

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.DestroyWindow(self.hwnd)
        if self.registered:
            win32gui.UnregisterClass(self.class_name, self.instance)
        for handle in (self.font, self.brush):
            if handle:
                win32gui.DeleteObject(handle)
        if self.mutex:
            self.mutex.Close()


def secondary_taskbars():
    result = []
    def inspect(hwnd, _):
        if win32gui.GetClassName(hwnd) == 'Shell_SecondaryTrayWnd':
            result.append(hwnd)
    win32gui.EnumWindows(inspect, None)
    return result


def enable_monitor_dpi():
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    setter = getattr(ctypes.windll.user32, 'SetThreadDpiAwarenessContext', None)
    if setter:
        setter.argtypes = [ctypes.c_void_p]
        setter.restype = ctypes.c_void_p
        setter(ctypes.c_void_p(-4))


def diagnose_taskbar(destination):
    """Exercise the actual taskbar attachment without opening user documents."""
    import json
    from pathlib import Path
    import tkinter as tk
    from system_status import HardwareStatus

    enable_monitor_dpi()
    root = tk.Tk()
    root.withdraw()
    root.update()
    status = None
    try:
        status = HardwareStatus(root)
        if not status.view.is_owner:
            raise RuntimeError('A taskbar monitor is already running')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            root.update()
            if status.view.hwnd and 'CPU --' not in status.view.lines[0]:
                break
            time.sleep(.03)
        view = status.view
        if not view.hwnd:
            raise RuntimeError('Taskbar status window was not created')
        owner_is_taskbar = win32gui.GetWindow(view.hwnd, win32con.GW_OWNER) == view.host
        if not owner_is_taskbar:
            raise RuntimeError('Hardware status is not owned by the taskbar')
        rect = win32gui.GetWindowRect(view.hwnd)
        center = ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)
        monitor_reports = []
        for item in status.views():
            if not item.hwnd:
                continue
            item_rect = win32gui.GetWindowRect(item.hwnd)
            item_center = ((item_rect[0] + item_rect[2]) // 2, (item_rect[1] + item_rect[3]) // 2)
            monitor_reports.append({
                'rect': item_rect, 'taskbar_rect': win32gui.GetWindowRect(item.host),
                'visible': bool(win32gui.IsWindowVisible(item.hwnd)),
                'at_screen_position': win32gui.WindowFromPoint(item_center) == item.hwnd,
                'layout_state': item.layout_state,
                'occupied_regions': item.occupied_regions,
            })
        receipt = {
            'status': 'passed', 'owner_is_taskbar': owner_is_taskbar,
            'topmost': bool(win32gui.GetWindowLong(view.hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST),
            'at_screen_position': win32gui.WindowFromPoint(center) == view.hwnd,
            'taskbar_rect': win32gui.GetWindowRect(view.host),
            'widget_rect': rect,
            'visible_with_main_window_hidden': root.state() == 'withdrawn',
            'lines': view.lines,
            'monitor_count': len(status.views()),
            'monitor_rects': [win32gui.GetWindowRect(item.hwnd) for item in status.views() if item.hwnd],
            'monitors': monitor_reports,
            'all_monitors_visible': all(item['visible'] and item['at_screen_position'] for item in monitor_reports),
        }
        Path(destination).write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    finally:
        if status:
            status.close()
            if status.thread:
                status.thread.join(timeout=3)
        root.destroy()


BACKGROUND_MUTEX = 'Local\\DeskBitsTaskbarBackgroundService'


def request_monitor_settings():
    candidates = []
    def inspect(hwnd, _):
        if win32gui.GetClassName(hwnd).startswith('DeskBitsTaskbarStatus-'):
            candidates.append(hwnd)
    win32gui.EnumWindows(inspect, None)
    if not candidates:
        return False
    foreground = win32gui.GetForegroundWindow()
    active_monitor = win32api.MonitorFromWindow(foreground, win32con.MONITOR_DEFAULTTOPRIMARY)
    target = next((hwnd for hwnd in candidates
                   if win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTOPRIMARY) == active_monitor), candidates[0])
    win32gui.PostMessage(target, SETTINGS_MESSAGE, 0, 0)
    return True


def monitor_command():
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--taskbar-only']
    return [sys.executable, str(Path(__file__).with_name('app.py')), '--taskbar-only']


def start_background_monitor():
    try:
        handle = win32event.OpenMutex(win32con.SYNCHRONIZE, False, BACKGROUND_MUTEX)
    except pywintypes.error as error:
        if error.winerror != winerror.ERROR_FILE_NOT_FOUND:
            raise
    else:
        handle.Close()
        return
    subprocess.Popen(monitor_command(), creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)


def open_toolbox():
    existing = win32gui.FindWindow(None, '轻工具箱 · 文件共享与剪贴板')
    if existing:
        win32gui.ShowWindow(existing, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(existing)
        except pywintypes.error:
            pass
        return
    if getattr(sys, 'frozen', False):
        primary = Path(sys.executable).with_name('轻工具箱.exe')
        command = [str(primary if primary.is_file() else sys.executable), '--toolbox']
    else:
        command = [sys.executable, str(Path(__file__).with_name('app.py')), '--toolbox']
    subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)


def run_background_monitor(show_settings=False):
    import tkinter as tk
    from system_status import HardwareStatus

    win32api.SetLastError(0)
    guard = win32event.CreateMutex(None, False, BACKGROUND_MUTEX)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        guard.Close()
        if show_settings:
            request_monitor_settings()
        return
    enable_monitor_dpi()
    root = tk.Tk()
    root.withdraw()
    status = None
    try:
        status = HardwareStatus(root, on_open=open_toolbox, on_exit=root.quit)
        root.protocol('WM_DELETE_WINDOW', root.quit)
        if show_settings:
            root.after(400, request_monitor_settings)
        root.mainloop()
    finally:
        if status:
            status.close()
            if status.thread:
                status.thread.join(timeout=3)
        root.destroy()
        guard.Close()
