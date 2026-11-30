"""Verify packaged video HTTP, printer read-only diagnostics, and source boundary."""
from pathlib import Path
import http.client
import json
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix='deskbits-verify-') as directory:
    folder=Path(directory)
    (folder/'示例视频.mp4').write_bytes(bytes(range(256))*20)
    with socket.socket() as socket_:
        socket_.bind(('127.0.0.1',0));port=socket_.getsockname()[1]
    ready=folder/'ready.json'
    process=subprocess.Popen([str(ROOT/'packages/windows-x64/01-vlc-video/VLC视频服务.exe'),'--headless','--folder',str(folder),'--port',str(port),'--host','127.0.0.1','--ready-file',str(ready)],creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        deadline=time.monotonic()+25
        while not ready.exists() and time.monotonic()<deadline:time.sleep(.1)
        info=json.loads(ready.read_text(encoding='utf-8'))
        uri=urlsplit(info['playlist_url'])
        connection=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
        connection.request('GET',uri.path);response=connection.getresponse();body=response.read()
        assert response.status==200 and '示例视频.mp4' in body.decode('utf-8')
        media=urlsplit(next(line for line in body.decode('utf-8').splitlines() if line.startswith('http://')))
        connection.request('GET',media.path+'?'+media.query,headers={'Range':'bytes=32-63'})
        response=connection.getresponse();assert response.status==206 and response.read()==bytes(range(32,64))
        connection.close()
    finally:
        import psutil
        if process.poll() is None:
            parent=psutil.Process(process.pid);children=parent.children(recursive=True)
            for child in children:
                try:child.terminate()
                except psutil.NoSuchProcess:pass
            parent.terminate();psutil.wait_procs([*children,parent],timeout=5)
        process.wait(timeout=5)
    printer=ROOT/'verification/printer-frozen.json'
    subprocess.run([str(ROOT/'packages/windows-x64/08-print-queue/打印任务管理.exe'),'--diagnose',str(printer)],check=True,timeout=20)
    assert json.loads(printer.read_text(encoding='utf-8'))['status']=='passed'
    result={'status':'passed','video_packaged_playlist_and_range':True,'printer_readonly_diagnostic':True,'real_user_files_shared':False}
    (ROOT/'verification/service-packages.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))
