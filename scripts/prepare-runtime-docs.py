"""Populate release instructions and notices from versioned project sources."""
from pathlib import Path
import shutil
import json
import sys
import importlib.metadata as metadata

ROOT=Path(__file__).resolve().parents[1]
PKG=ROOT/'packages/windows-x64'
notes={
 '01-vlc-video':'选择视频文件夹，启动服务，将播放列表地址交给VLC。VLC需另行安装。',
 '02-flip-clock':'运行DesktopFlipClock.exe。S秒数、D日期、P置顶、F11全屏，右键设置。日程和外部热点默认关闭。',
 '03-lan-share':'选择要分享的文件夹，设置访问密码（可选），启动后复制链接。不要分享个人隐私目录。',
 '04-clipboard':'打开后记录新复制内容。可搜索、恢复、暂停；本地记录不加密，敏感操作前请暂停。',
 '05-pdf-translation':'前端已打包。首次需先安装Python3.12，双击安装解析环境.cmd安装MinerU及官方模型。API端口18876。可选Google或自行配置Magpie；润色需自行配置DEEPSEEK_API_KEY。本包不含PDF解析模型。',
 '06-live-caption':'完整保留_internal和models文件夹。本地识别及英中翻译模型已随包提供，无需安装Python。默认不采集，开始后读取所选播放设备的全部声音。本地模式离线；DeepSeek为可选服务。',
 '07-taskbar-monitor':'运行后显示指标并打开设置。可选CPU/GPU/内存/天气，设置城市、字体和固定位置。没有温度传感器来源时显示--。右键指标退出。',
 '08-print-queue':'选中打印任务后取消；支持多选和刷新。其他用户的任务可能需要管理员权限。已输出的页面无法召回。',
 '09-disklens':'运行DiskLens.exe，选择磁盘或文件夹扫描。支持树图、大文件列表和快照；不删除文件。快照可能包含真实路径。',
 '10-secure-link':'命令行工具secure-link.exe，请先阅读使用说明.md。两台电脑需先配对；本包不含预设密钥、证书或配对配置。',
}
licenses=ROOT/'third-party-licenses/runtime'
for distribution in metadata.distributions():
    name=distribution.metadata.get('Name','unknown')
    for item in distribution.files or []:
        if '.dist-info' not in str(item):continue
        if not any('LICENSE' in part.upper() or 'COPYING' in part.upper() or part.upper()=='NOTICE' for part in item.parts):continue
        path=Path(distribution.locate_file(item))
        if path.is_file():
            out=licenses/name/Path(*item.parts[1:]);out.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,out)
python_license=Path(sys.base_prefix)/'LICENSE.txt'
if python_license.is_file():
    (licenses/'Python').mkdir(parents=True,exist_ok=True);shutil.copy2(python_license,licenses/'Python/LICENSE.txt')
for entry in json.loads((ROOT/'catalog.json').read_text(encoding='utf-8')):
    folder=PKG/entry['id'];folder.mkdir(parents=True,exist_ok=True)
    (folder/'使用说明.txt').write_text(entry['name']+' · DeskBits\n\n'+notes[entry['id']]+'\n\nWindows 10/11 x64。请完整复制工具文件夹。第三方组件见随附许可。\n',encoding='utf-8-sig')
    for name in ('LICENSE','THIRD_PARTY_NOTICES.md'):shutil.copy2(ROOT/name,folder/name)
    shutil.copytree(ROOT/'third-party-licenses',folder/'third-party-licenses',dirs_exist_ok=True)
shutil.copy2(ROOT/'source/10-secure-link/使用说明.md',PKG/'10-secure-link/使用说明.md')
for name in ('README.md','catalog.json'):shutil.copy2(ROOT/name,PKG/name)
command='@echo off\r\ncd /d "%~dp0"\r\npowershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0pdf_service\\setup.ps1"\r\npause\r\n'
(PKG/'05-pdf-translation/安装解析环境.cmd').write_text(command,encoding='utf-8')
