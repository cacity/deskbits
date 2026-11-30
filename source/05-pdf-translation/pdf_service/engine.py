from __future__ import annotations
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
import zipfile
import pymupdf

from .config import DATA,mineru_env,mineru_python
from .translate import Providers,translate_markdown,ProviderError


def parser_activity(path):
    """Extract only model progress, never document text or local paths."""
    with path.open('rb') as stream:
        stream.seek(max(0,path.stat().st_size-32768));text=stream.read().decode('utf-8',errors='replace')
    matches=list(re.finditer(r'([A-Za-z -]+(?:Predict|pages)):\s*\d+%[^\r\n]*?\|\s*(\d+)/(\d+)',text))
    if matches:
        name,done,total=matches[-1].groups()
        return f'{name.strip()}：{done}/{total}'
    return '正在加载解析模型，首次加载可能较慢'


class JobStore:
    def __init__(self,data=DATA):
        self.data=Path(data);self.data.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock()
        self.db=sqlite3.connect(self.data/'jobs.sqlite3',check_same_thread=False)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY,fingerprint TEXT,status TEXT,stage TEXT,created REAL,updated REAL,details TEXT)')
        with self.db:
            self.db.execute("UPDATE jobs SET status='interrupted',stage='interrupted' WHERE status IN ('running','queued')")

    def get(self,job_id):
        with self.lock:
            row=self.db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
            if not row:return None
            result=dict(row);result.update(json.loads(result.pop('details')))
            return result

    def list(self):
        with self.lock:
            return [self.get(row[0]) for row in self.db.execute('SELECT id FROM jobs ORDER BY created DESC LIMIT 100')]

    def update(self,job_id,**values):
        with self.lock,self.db:
            current=self.get(job_id)
            if not current:return
            current.update(values)
            details={key:value for key,value in current.items() if key not in ('id','fingerprint','status','stage','created','updated')}
            self.db.execute('UPDATE jobs SET status=?,stage=?,updated=?,details=? WHERE id=?',
                (current['status'],current['stage'],time.time(),json.dumps(details,ensure_ascii=False),job_id))

    def submit(self,source:Path,options:dict,original_name:str):
        raw_hash=hashlib.sha256(source.read_bytes()).hexdigest()
        fingerprint=hashlib.sha256((raw_hash+json.dumps(options,sort_keys=True)).encode()).hexdigest()
        with self.lock,self.db:
            old=self.db.execute("SELECT id FROM jobs WHERE fingerprint=? ORDER BY created DESC LIMIT 1",(fingerprint,)).fetchone()
            if old:return self.get(old[0]),True
            job_id=uuid.uuid4().hex
            directory=self.data/'jobs'/job_id
            directory.mkdir(parents=True)
            shutil.copyfile(source,directory/'input.pdf')
            parser_reused=None
            for row in self.db.execute("SELECT id FROM jobs WHERE json_extract(details,'$.input_sha256')=? ORDER BY created DESC",(raw_hash,)).fetchall():
                previous=self.data/'jobs'/row[0]/'output'
                if (previous/'original.md').is_file() and (previous/'original.md').stat().st_size:
                    shutil.copytree(previous,directory/'output',ignore=shutil.ignore_patterns('translated.md','polished.md','manifest.json','*.partial.md'))
                    parser_reused=row[0];break
            now=time.time()
            details={'options':options,'filename':Path(original_name).name,'input_sha256':raw_hash,'pages':None,
                     'error':None,'artifacts':[],'progress':0,'parser_reused_from':parser_reused}
            self.db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?)',(job_id,fingerprint,'queued','queued',now,now,json.dumps(details,ensure_ascii=False)))
            return self.get(job_id),False


class Engine:
    def __init__(self,store):
        self.store=store;self.queue=queue.Queue();self.stopped=threading.Event();self.process=None
        self.thread=threading.Thread(target=self.work,daemon=True)

    def start(self):self.thread.start()
    def enqueue(self,job_id):self.queue.put(job_id)
    def close(self):
        self.stopped.set()
        if self.process and self.process.poll() is None:self.process.terminate()
        self.thread.join(timeout=5)

    def retry(self,job_id):
        with self.store.lock:
            job=self.store.get(job_id)
            if job['status'] not in ('failed','interrupted'):raise ValueError('Only failed or interrupted jobs may be retried')
            self.store.update(job_id,status='queued',stage='queued',error=None)
            self.enqueue(job_id)

    def work(self):
        while not self.stopped.is_set():
            try:job_id=self.queue.get(timeout=.2)
            except queue.Empty:continue
            try:self.run(job_id)
            except ProviderError as error:
                self.store.update(job_id,status='failed',error=str(error),artifacts=self.artifacts(job_id))
            except Exception:
                self.store.update(job_id,status='failed',error='Processing failed; see local job log or retry',artifacts=self.artifacts(job_id))
            finally:self.queue.task_done()

    def directory(self,job_id):return self.store.data/'jobs'/job_id

    def artifacts(self,job_id):
        output=self.directory(job_id)/'output'
        if not output.exists():return []
        return [{'name':p.relative_to(output).as_posix(),'bytes':p.stat().st_size} for p in sorted(output.rglob('*')) if p.is_file() and not p.name.endswith('.partial.md')]

    def run(self,job_id):
        job=self.store.get(job_id);options=job['options'];directory=self.directory(job_id)
        output=directory/'output';output.mkdir(exist_ok=True)
        original=output/'original.md'
        with pymupdf.open(directory/'input.pdf') as pdf:
            if pdf.needs_pass:raise ProviderError('Encrypted PDF requires decryption before submission')
            pages=len(pdf)
            if not 1<=pages<=1000:raise ProviderError('PDF must contain 1–1000 pages')
        self.store.update(job_id,status='running',stage='parsing',pages=pages,progress=0,error=None,
            started_at=time.time(),message='正在准备 PDF 解析',processed=0,total=0)
        if not original.exists():
            parsed=directory/'mineru'
            parsed.mkdir(exist_ok=True)
            args=[mineru_python(),'-m','mineru.cli.client','-p',str(directory/'input.pdf'),'-o',str(parsed),
                  '-b','pipeline','-d',os.getenv('PDF_SERVICE_DEVICE','cpu'),'-m',options['method'],
                  '-l',options['ocr_language'],'-f',str(options['formula']).lower(),'-t','true','--source','local']
            with (directory/'mineru.log').open('w',encoding='utf-8') as log:
                self.process=subprocess.Popen(args,stdout=log,stderr=log,env=mineru_env(),
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
                deadline=time.monotonic()+int(os.getenv('PDF_SERVICE_PARSE_TIMEOUT','3600'))
                try:
                    while self.process.poll() is None:
                        if time.monotonic()>deadline:
                            self.process.kill();self.process.wait();raise ProviderError('MinerU parsing timed out')
                        self.store.update(job_id,message=parser_activity(directory/'mineru.log'))
                        self.stopped.wait(1)
                        if self.stopped.is_set():raise ProviderError('Processing interrupted')
                    code=self.process.returncode
                finally:self.process=None
            candidates=list(parsed.rglob('input.md'))
            # MinerU 2.6 may log a failure but return exit code 0: require actual artifacts.
            if code or len(candidates)!=1:raise ProviderError('MinerU did not produce Markdown; inspect mineru.log')
            source=candidates[0]
            if not source.read_text(encoding='utf-8').strip():raise ProviderError('MinerU returned empty Markdown')
            for path in source.parent.rglob('*'):
                if path.is_file() and path.suffix.lower() not in ('.pdf',):
                    relative=path.relative_to(source.parent)
                    destination=output/relative
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(path,destination)
            shutil.copyfile(source,original)
            (output/'input.md').unlink(missing_ok=True)
        if options['translate']:
            for polish in ([False,True] if options['polish'] else [False]):
                self.store.update(job_id,stage='polishing' if polish else 'translating',progress=0,
                    processed=0,total=0,message='正在准备润色' if polish else '正在准备翻译',artifacts=self.artifacts(job_id))
                provider=Providers(directory/'translation_cache',options['source_language'],options['target_language'],polish,
                    translation_provider=options.get('translation_provider','google_free_gtx'),model=options.get('magpie_model',''))
                provider.on_status=lambda message:self.store.update(job_id,message=message)
                try:
                    def progress(done,total):
                        self.store.update(job_id,progress=round(done/max(total,1)*100),processed=done,total=total)
                    translated=translate_markdown(original.read_text(encoding='utf-8'),provider.prose,progress)
                    target=output/('polished.md' if polish else 'translated.md')
                    temporary=target.with_suffix('.partial.md');temporary.write_text(translated,encoding='utf-8');temporary.replace(target)
                    self.store.update(job_id,**({'polishing_calls':provider.calls} if polish else {'translation_calls':provider.calls}))
                finally:
                    self.store.update(job_id,**({'polishing_calls':provider.calls} if polish else {'translation_calls':provider.calls}))
                    provider.close()
        manifest={'parser':'mineru','version':importlib.metadata.version('mineru'),'backend':'pipeline','device':os.getenv('PDF_SERVICE_DEVICE','cpu'),
                  'input_sha256':job['input_sha256'],'pages':pages,'options':options,
                  'translation_provider':options.get('translation_provider','google_free_gtx') if options['translate'] else None,
                  'translation_model':options.get('magpie_model') if options.get('translation_provider')=='magpie' else None,
                  'polishing_provider':('magpie' if options.get('translation_provider')=='magpie' else 'deepseek-flash') if options['polish'] else None,
                  'artifacts':self.artifacts(job_id)}
        (output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        bundle=directory/'result.zip'
        with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as z:
            for p in output.rglob('*'):
                if p.is_file():z.write(p,p.relative_to(output).as_posix())
        self.store.update(job_id,status='completed',stage='completed',progress=100,message='文档处理完成',artifacts=self.artifacts(job_id),output_dir=str(output))
