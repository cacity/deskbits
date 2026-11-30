"""Identify the process that owns copied data, without guessing from focus/content."""
import ctypes as ct
from pathlib import PureWindowsPath


def app_name(executable):
    name = PureWindowsPath(executable).name
    if name.casefold() in ('applicationframehost.exe','runtimebroker.exe','rdpclip.exe','dllhost.exe'):
        return ''
    known = {'code.exe':'VS Code', 'code - insiders.exe':'VS Code Insiders',
             'notepad.exe':'记事本', 'notepad++.exe':'Notepad++', 'winword.exe':'Word',
             'excel.exe':'Excel', 'powerpnt.exe':'PowerPoint', 'wps.exe':'WPS 文字',
             'msedge.exe':'Edge', 'chrome.exe':'Chrome', 'firefox.exe':'Firefox',
             'weixin.exe':'微信', 'wechat.exe':'微信', 'explorer.exe':'资源管理器',
             'snippingtool.exe':'截图工具', 'mspaint.exe':'画图',
             '轻工具箱.exe':'轻工具箱', '轻共享.exe':'轻工具箱'}
    return known.get(name.casefold(), name.removesuffix('.exe').removesuffix('.EXE')) if name else ''


class ClipboardSource:
    def __init__(self):
        self.user = ct.WinDLL('user32', use_last_error=True)
        self.kernel = ct.WinDLL('kernel32', use_last_error=True)
        self.user.GetClipboardOwner.argtypes = []
        self.user.GetClipboardOwner.restype = ct.c_void_p
        self.user.GetWindowThreadProcessId.argtypes = [ct.c_void_p,ct.POINTER(ct.c_uint32)]
        self.user.GetWindowThreadProcessId.restype = ct.c_uint32
        self.kernel.OpenProcess.argtypes = [ct.c_uint32,ct.c_int,ct.c_uint32]
        self.kernel.OpenProcess.restype = ct.c_void_p
        self.kernel.QueryFullProcessImageNameW.argtypes = [ct.c_void_p,ct.c_uint32,ct.c_wchar_p,ct.POINTER(ct.c_uint32)]
        self.kernel.QueryFullProcessImageNameW.restype = ct.c_int
        self.kernel.CloseHandle.argtypes = [ct.c_void_p]

    def current(self):
        self.last_icon = b''
        owner = self.user.GetClipboardOwner()
        if not owner:
            return ''
        pid = ct.c_uint32()
        if not self.user.GetWindowThreadProcessId(owner,ct.byref(pid)) or not pid.value:
            return ''
        process = self.kernel.OpenProcess(0x1000,False,pid.value)
        if not process:
            return ''
        try:
            size = ct.c_uint32(32768)
            buffer = ct.create_unicode_buffer(size.value)
            if not self.kernel.QueryFullProcessImageNameW(process,0,buffer,ct.byref(size)):
                return ''
            name = app_name(buffer.value)
            if name:
                try:
                    from app_icons import shell_icon
                    self.last_icon = shell_icon(buffer.value)
                except OSError:
                    pass
            return name
        finally:
            self.kernel.CloseHandle(process)
