"""Finish the Windows package layout using only artifacts built in .build."""
from pathlib import Path
import shutil
import json

ROOT=Path(__file__).resolve().parents[1]
PKG=ROOT/'packages/windows-x64'
for entry in json.loads((ROOT/'catalog.json').read_text(encoding='utf-8')):
    (PKG/entry['id']).mkdir(parents=True,exist_ok=True)
for folder,name in [('03-lan-share','局域网共享'),('04-clipboard','剪贴板历史'),('05-pdf-translation','PDF转换与翻译'),('07-taskbar-monitor','任务栏监控与天气')]:
    shutil.copy2(ROOT/'.build/dist/tool-runtime.exe',PKG/folder/(name+'.exe'))
pdf=PKG/'05-pdf-translation'
for path in (ROOT/'source/05-pdf-translation/pdf_service').iterdir():
    if path.is_file():
        (pdf/'pdf_service').mkdir(exist_ok=True)
        shutil.copy2(path,pdf/'pdf_service'/path.name)
shutil.copy2(ROOT/'.build/video-dist/VLC视频服务.exe',PKG/'01-vlc-video/VLC视频服务.exe')
caption=ROOT/'.build/caption-dist/实时字幕翻译'
assert (caption/'实时字幕翻译.exe').is_file()
shutil.copytree(caption,PKG/'06-live-caption',dirs_exist_ok=True)
print('All 10 package folders assembled.')
