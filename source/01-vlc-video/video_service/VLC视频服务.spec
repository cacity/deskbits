# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
base = Path(SPECPATH)
a = Analysis(
    [str(base / 'app.py')], pathex=[str(base.parent)], binaries=[],
    datas=[(str(base / 'assets/video.ico'), 'assets')], hiddenimports=[],
    hookspath=[], runtime_hooks=[],
    excludes=['numpy', 'matplotlib', 'scipy', 'pytest', 'IPython', 'PIL', 'vlc'],
    noarchive=False, optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='VLC视频服务',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=True,
          console=False, disable_windowed_traceback=False, icon=str(base / 'assets/video.ico'))
