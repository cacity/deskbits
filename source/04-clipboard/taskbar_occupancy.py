"""Read visible taskbar-control and overlay bounds without inspecting their text."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os

import pywintypes
import win32con
import win32gui
import win32process


TASK_BUTTON_CLASSES = {'ReBarWindow32', 'MSTaskSwWClass', 'MSTaskListWClass', 'Start', 'StartButton'}
CANVAS_CLASSES = {'Windows.UI.Composition.DesktopWindowContentBridge', 'Windows.UI.Input.InputSite.WindowClass'}
SHELL_CLASSES = {'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'Progman', 'WorkerW'}

_dwm = ctypes.WinDLL('dwmapi')
_attribute = _dwm.DwmGetWindowAttribute
_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
_attribute.restype = wintypes.LONG


def overlaps(first, second):
    return (first[0] < second[2] and second[0] < first[2]
            and first[1] < second[3] and second[1] < first[3])


def visible_window_rect(hwnd):
    if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
        return None
    cloaked = wintypes.DWORD()
    if not _attribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) and cloaked.value:
        return None
    if win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_LAYERED:
        try:
            _, alpha, flags = win32gui.GetLayeredWindowAttributes(hwnd)
            if flags & win32con.LWA_ALPHA and alpha == 0:
                return None
        except pywintypes.error:
            pass
    frame = wintypes.RECT()
    if not _attribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) and frame.right > frame.left and frame.bottom > frame.top:
        return frame.left, frame.top, frame.right, frame.bottom
    return win32gui.GetWindowRect(hwnd)


def taskbar_control_regions(taskbar, bounds):
    regions = []
    def inspect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            name = win32gui.GetClassName(hwnd)
            if name in CANVAS_CLASSES or name.startswith('DeskBitsTaskbarStatus-'):
                return
            rect = win32gui.GetWindowRect(hwnd)
            if rect[2] <= rect[0] or rect[3] <= rect[1] or not overlaps(rect, bounds):
                return
            # WorkerW is either a full taskbar container or a narrow button host.
            if name == 'WorkerW' and rect[2] - rect[0] >= .9 * (bounds[2] - bounds[0]):
                return
            if name in TASK_BUTTON_CLASSES:
                # Modern Explorer exposes the start of its button strip through
                # legacy HWNDs. Its remaining buttons can live in one XAML canvas.
                rect = rect[0], bounds[1], bounds[2], bounds[3]
            regions.append(rect)
        except pywintypes.error:
            pass
    win32gui.EnumChildWindows(taskbar, inspect, None)
    return regions


def overlay_regions(taskbar, bounds):
    """Include overlays below this monitor too, so its own topmost window cannot mask them."""
    regions = []
    seen = set()
    hwnd = win32gui.GetWindow(taskbar, win32con.GW_HWNDPREV)
    while hwnd and hwnd not in seen:
        seen.add(hwnd)
        try:
            previous = win32gui.GetWindow(hwnd, win32con.GW_HWNDPREV)
        except pywintypes.error:
            break
        try:
            name = win32gui.GetClassName(hwnd)
            own_process = win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
            if not own_process and name not in SHELL_CLASSES and not name.startswith('DeskBitsTaskbarStatus-'):
                rect = visible_window_rect(hwnd)
                if rect and overlaps(rect, bounds):
                    regions.append(rect)
        except pywintypes.error:
            pass
        hwnd = previous
    return regions


def taskbar_occupied_regions(taskbar, bounds):
    return taskbar_control_regions(taskbar, bounds) + overlay_regions(taskbar, bounds)
