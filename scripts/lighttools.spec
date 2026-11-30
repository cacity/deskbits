# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
base=Path(SPECPATH).parent/'source/03-lan-share'
a=Analysis([str(base/'run.py')],pathex=[str(base)],binaries=[],datas=[(str(base/'assets/lightshare.ico'),'assets')],hiddenimports=[],hookspath=[],runtime_hooks=[],excludes=['numpy','matplotlib','scipy','pytest','IPython'],noarchive=False,optimize=0)
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,a.binaries,a.datas,[],name='tool-runtime',debug=False,strip=False,upx=True,console=False,icon=str(base/'assets/lightshare.ico'))
