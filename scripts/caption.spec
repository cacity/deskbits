# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs
base=Path(SPECPATH).parent/'source/06-live-caption'
a=Analysis([str(base/'run.py')],pathex=[str(base)],
           binaries=collect_dynamic_libs('ctranslate2'),datas=collect_data_files('faster_whisper'),
           hiddenimports=['scipy.signal','sentencepiece','pyaudiowpatch'],hookspath=[],runtime_hooks=[],
           excludes=['torch','tensorflow','transformers','torchvision','pandas','matplotlib','PyQt6','PyQt5','PySide2','pytest','IPython','sphinx','notebook','jupyter'],noarchive=False,optimize=0)
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name='实时字幕翻译',debug=False,strip=False,upx=True,console=False)
coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=True,name='实时字幕翻译')
