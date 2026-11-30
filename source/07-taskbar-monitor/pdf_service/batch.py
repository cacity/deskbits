"""Persistent folder batches feed the existing single-file queue without flooding it."""
from __future__ import annotations
import json
import os
from pathlib import Path
import queue
import shutil
import threading
import time
import uuid


def find_pdfs(folder,recursive=False):
    folder=Path(folder)
    if not folder.is_absolute() or not folder.is_dir():raise ValueError('A readable absolute folder is required')
    result=[]
    def onerror(error):raise error
    for root,dirs,files in os.walk(folder,followlinks=False,onerror=onerror):
        dirs[:]=sorted(name for name in dirs if not (Path(root)/name).is_symlink() and not (Path(root)/name).is_junction()) if recursive else []
        for name in sorted(files,key=str.casefold):
            path=Path(root)/name
            if path.suffix.casefold()=='.pdf' and not path.is_symlink() and not path.is_junction():result.append(path)
            if len(result)>5000:raise ValueError('Folder contains more than 5000 PDFs; split it into smaller batches')
    if not result:raise ValueError('No PDF files were found in the selected folder')
    return result


class BatchManager:
    def __init__(self,store,submit):
        self.store,self.submit=store,submit
        self.root=store.data/'batches';self.root.mkdir(exist_ok=True)
        self.lock=threading.RLock();self.queue=queue.Queue();self.stopped=threading.Event()
        self.thread=threading.Thread(target=self.work,daemon=True)
        for path in self.root.glob('*.json'):
            batch=json.loads(path.read_text(encoding='utf-8'))
            if batch['status'] in ('queued','running'):
                batch['status']='interrupted';self.save(batch)

    def start(self):self.thread.start()
    def close(self):
        self.stopped.set()
        if self.thread.is_alive():self.thread.join(timeout=3)

    def save(self,batch):
        with self.lock:
            batch['updated']=time.time()
            path=self.root/(batch['id']+'.json')
            temp=path.with_suffix('.tmp')
            persisted={key:value for key,value in batch.items() if key not in ('counts','progress','output_dir','current_job')}
            temp.write_text(json.dumps(persisted,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(path)

    def get(self,batch_id):
        if len(batch_id)!=32 or any(c not in '0123456789abcdef' for c in batch_id):return None
        with self.lock:
            path=self.root/(batch_id+'.json')
            if not path.exists():return None
            batch=json.loads(path.read_text(encoding='utf-8'))
        counts={status:sum(item['status']==status for item in batch['files']) for status in ('pending','running','completed','failed')}
        batch['counts']=counts
        batch['progress']=round((counts['completed']+counts['failed'])/batch['total']*100)
        batch['output_dir']=str(self.root/batch_id/'results')
        active=next((item for item in batch['files'] if item['status']=='running' and item.get('job_id')),None)
        batch['current_job']=self.store.get(active['job_id']) if active else None
        return batch

    def create(self,folder,options,recursive=False):
        paths=find_pdfs(folder,recursive)
        folder=Path(folder)
        batch={'id':uuid.uuid4().hex,'status':'queued','created':time.time(),'updated':time.time(),
               'folder':str(folder),'recursive':recursive,'options':options,'total':len(paths),
               'files':[{'relative_path':p.relative_to(folder).as_posix(),'status':'pending','job_id':None,'error':None,'output_dir':None} for p in paths]}
        (self.root/batch['id']/'results').mkdir(parents=True)
        self.save(batch);self.queue.put(batch['id']);return self.get(batch['id'])

    def retry(self,batch_id):
        with self.lock:
            batch=self.get(batch_id)
            if batch['status'] not in ('interrupted','completed_with_errors'):raise ValueError('Only interrupted or partially failed batches can be retried')
            for item in batch['files']:
                if item['status']!='completed':item['status']='pending';item['error']=None
            batch['status']='queued';self.save(batch);self.queue.put(batch_id)
            return self.get(batch_id)

    def work(self):
        while not self.stopped.is_set():
            try:batch_id=self.queue.get(timeout=.2)
            except queue.Empty:continue
            try:self.run(batch_id)
            except Exception:
                batch=self.get(batch_id)
                batch['status']='interrupted';self.save(batch)
            finally:self.queue.task_done()

    def run(self,batch_id):
        batch=self.get(batch_id);batch['status']='running';self.save(batch)
        for item in batch['files']:
            if self.stopped.is_set():
                batch['status']='interrupted';self.save(batch);return
            if item['status']=='completed':continue
            path=Path(batch['folder'])/item['relative_path']
            try:
                item['status']='running';self.save(batch)
                job=None
                if item.get('job_id'):
                    previous=self.store.get(item['job_id'])
                    if previous and previous['status'] in ('failed','interrupted'):
                        # submit callback can retry the existing task and retain parser/cache work.
                        job=self.submit(path,batch['options'],item['job_id'])
                if job is None:
                    while not self.stopped.is_set():
                        try:job=self.submit(path,batch['options']);break
                        except Exception as error:
                            if getattr(error,'status_code',None)!=429:raise
                            self.stopped.wait(1)
                if self.stopped.is_set():
                    batch['status']='interrupted';self.save(batch);return
                item['job_id']=job['id'];self.save(batch)
                while job['status'] in ('queued','running') and not self.stopped.wait(.4):
                    job=self.store.get(job['id'])
                if self.stopped.is_set():
                    batch['status']='interrupted';self.save(batch);return
                item['status']='completed' if job['status']=='completed' else 'failed'
                item['error']=job.get('error') or (None if item['status']=='completed' else 'Job interrupted')
                item['output_dir']=job.get('output_dir')
                if item['status']=='completed':
                    relative=Path(item['relative_path'])
                    result_root=self.root/batch_id/'results'
                    destination=result_root/relative.parent/(relative.stem+'_'+job['id'][:8])
                    if not destination.resolve().is_relative_to(result_root.resolve()):raise ValueError('Invalid result path')
                    shutil.copytree(self.store.data/'jobs'/job['id']/'output',destination,dirs_exist_ok=True)
                    item['batch_output_dir']=str(destination)
            except Exception as error:
                item['status']='failed'
                item['error']=str(getattr(error,'detail','Failed to submit or process PDF'))[:500]
            self.save(batch)
            self.write_report(batch_id)
        batch['status']='completed_with_errors' if any(item['status']=='failed' for item in batch['files']) else 'completed'
        self.save(batch)
        self.write_report(batch_id)

    def write_report(self,batch_id):
        batch=self.get(batch_id)
        target=self.root/batch_id/'results/batch-report.json'
        temporary=target.with_suffix('.tmp')
        temporary.write_text(json.dumps(batch,ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(target)
