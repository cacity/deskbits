"""Read small application icons from Windows Shell; no executable code is loaded."""
import ctypes as ct
import io
from functools import lru_cache
from PIL import Image,ImageDraw


@lru_cache(maxsize=128)
def shell_icon(path, generic=False):
    class Info(ct.Structure):
        _fields_=[('icon',ct.c_void_p),('index',ct.c_int),('attributes',ct.c_uint32),
                  ('display',ct.c_wchar*260),('type',ct.c_wchar*80)]
    class Header(ct.Structure):
        _fields_=[('size',ct.c_uint32),('width',ct.c_int32),('height',ct.c_int32),
                  ('planes',ct.c_uint16),('bits',ct.c_uint16),('compression',ct.c_uint32),
                  ('image_size',ct.c_uint32),('x',ct.c_int32),('y',ct.c_int32),('used',ct.c_uint32),('important',ct.c_uint32)]
    class BitmapInfo(ct.Structure):
        _fields_=[('header',Header),('colors',ct.c_uint32*3)]
    shell,user,gdi=ct.WinDLL('shell32'),ct.WinDLL('user32'),ct.WinDLL('gdi32')
    shell.SHGetFileInfoW.argtypes=[ct.c_wchar_p,ct.c_uint32,ct.POINTER(Info),ct.c_uint32,ct.c_uint32]
    shell.SHGetFileInfoW.restype=ct.c_size_t
    gdi.CreateCompatibleDC.argtypes=[ct.c_void_p];gdi.CreateCompatibleDC.restype=ct.c_void_p
    gdi.CreateDIBSection.argtypes=[ct.c_void_p,ct.POINTER(BitmapInfo),ct.c_uint32,ct.POINTER(ct.c_void_p),ct.c_void_p,ct.c_uint32]
    gdi.CreateDIBSection.restype=ct.c_void_p
    gdi.SelectObject.argtypes=[ct.c_void_p,ct.c_void_p];gdi.SelectObject.restype=ct.c_void_p
    gdi.DeleteObject.argtypes=[ct.c_void_p];gdi.DeleteDC.argtypes=[ct.c_void_p]
    user.DrawIconEx.argtypes=[ct.c_void_p,ct.c_int,ct.c_int,ct.c_void_p,ct.c_int,ct.c_int,ct.c_uint32,ct.c_void_p,ct.c_uint32]
    user.DestroyIcon.argtypes=[ct.c_void_p]
    info=Info()
    if not shell.SHGetFileInfoW(str(path),128,ct.byref(info),ct.sizeof(info),0x101|(0x10 if generic else 0)) or not info.icon:
        return b''
    dc=bitmap=previous=None
    try:
        dc=gdi.CreateCompatibleDC(None)
        bits=ct.c_void_p()
        bi=BitmapInfo(Header(ct.sizeof(Header),32,-32,1,32,0,4096,0,0,0,0))
        bitmap=gdi.CreateDIBSection(dc,ct.byref(bi),0,ct.byref(bits),None,0)
        if not dc or not bitmap or not bits.value:return b''
        previous=gdi.SelectObject(dc,bitmap)
        ct.memset(bits,0,4096)
        if not user.DrawIconEx(dc,0,0,info.icon,32,32,0,None,3):return b''
        image=Image.frombytes('RGBA',(32,32),ct.string_at(bits,4096),'raw','BGRA')
        if image.getchannel('A').getextrema()==(0,0):
            image.putalpha(255)
        output=io.BytesIO();image.save(output,format='PNG');return output.getvalue()
    finally:
        if previous:gdi.SelectObject(dc,previous)
        if bitmap:gdi.DeleteObject(bitmap)
        if dc:gdi.DeleteDC(dc)
        user.DestroyIcon(info.icon)


def fallback_icon():
    image=Image.new('RGBA',(32,32))
    draw=ImageDraw.Draw(image)
    draw.rounded_rectangle((3,3,29,29),radius=6,fill='#72958e')
    draw.rectangle((10,9,22,23),fill='white')
    output=io.BytesIO();image.save(output,format='PNG');return output.getvalue()


@lru_cache(maxsize=64)
def known_icon(source):
    executables={'Word':'WINWORD.EXE','Excel':'EXCEL.EXE','PowerPoint':'POWERPNT.EXE',
                 '记事本':'notepad.exe','VS Code':'Code.exe','Edge':'msedge.exe'}
    extensions={'Word':'.docx','Excel':'.xlsx','PowerPoint':'.pptx','记事本':'.txt',
                'VS Code':'.py','WPS 文字':'.doc','Edge':'.html'}
    try:
        import winreg
        if source in executables:
            for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
                for view in (winreg.KEY_WOW64_64KEY,winreg.KEY_WOW64_32KEY):
                    try:
                        with winreg.OpenKey(hive,'Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\'+executables[source],0,winreg.KEY_READ|view) as key:
                            path=winreg.QueryValue(key,None).strip('"')
                            icon=shell_icon(path)
                            if icon:return icon
                    except OSError:
                        continue
        if source in extensions:
            return shell_icon('example'+extensions[source],True) or fallback_icon()
    except OSError:
        pass
    return fallback_icon()
