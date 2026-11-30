"""CLI and Python client for the local PDF API; never prints the API token."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import shutil
import time
import zipfile
import io
import httpx

BASE='http://127.0.0.1:18876'


def token_path():
    return Path(os.getenv('PDF_SERVICE_DATA',str(Path(os.getenv('LOCALAPPDATA',Path.home()))/'DeskBits/pdf_service')))/'api-token.txt'


class Client:
    def __init__(self):
        self.http=httpx.Client(base_url=BASE,headers={'Authorization':'Bearer '+token_path().read_text(encoding='utf-8').strip()},timeout=60,trust_env=False)

    def submit(self,path,translate=False,polish=False,**options):
        response=self.http.post('/v1/jobs/from-path',json={'path':str(Path(path).resolve()),'translate':translate,'polish':polish,**options})
        response.raise_for_status();return response.json()

    def status(self,job_id):
        response=self.http.get('/v1/jobs/'+job_id);response.raise_for_status();return response.json()

    def submit_folder(self,folder,translate=False,polish=False,recursive=False,**options):
        response=self.http.post('/v1/batches/from-folder',json={'folder':str(Path(folder).resolve()),'translate':translate,'polish':polish,'recursive':recursive,**options})
        response.raise_for_status();return response.json()

    def batch_status(self,batch_id):
        response=self.http.get('/v1/batches/'+batch_id);response.raise_for_status();return response.json()

    def wait_batch(self,batch_id,timeout=86400,progress=None):
        deadline=time.monotonic()+timeout
        previous=None
        while time.monotonic()<deadline:
            batch=self.batch_status(batch_id)
            state=(batch['status'],json.dumps(batch['counts'],sort_keys=True))
            if progress and state!=previous:progress(batch)
            previous=state
            if batch['status'] in ('completed','completed_with_errors','interrupted'):return batch
            time.sleep(1)
        raise TimeoutError('Batch is still running; query its batch ID later')

    def download_batch(self,batch_id,output):
        batch=self.batch_status(batch_id)
        directory=Path(output).resolve();directory.mkdir(parents=True,exist_ok=True)
        report={key:batch[key] for key in ('id','status','total','counts','folder','recursive','options')}
        report['files']=[]
        for item in batch['files']:
            entry=dict(item)
            if item['status']=='completed':
                relative=Path(item['relative_path'])
                destination=directory/relative.parent/(relative.stem+'_'+item['job_id'][:8])
                if not destination.resolve().is_relative_to(directory):raise ValueError('Invalid result path')
                try:
                    self.download(item['job_id'],destination)
                    entry['download_dir']=str(destination)
                except Exception:
                    entry['download_error']='Failed to download this result; retry download later'
            report['files'].append(entry)
        (directory/'batch-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        return report

    def wait(self,job_id,timeout=7200,progress=None):
        deadline=time.monotonic()+timeout
        previous=None
        while time.monotonic()<deadline:
            job=self.status(job_id)
            state=(job['status'],job['stage'],job['progress'])
            if progress and state!=previous:progress(job)
            previous=state
            if job['status'] in ('completed','failed','interrupted'):return job
            time.sleep(1)
        raise TimeoutError('Local PDF job is still running; query status later with the same job ID')

    def download(self,job_id,output):
        response=self.http.get(f'/v1/jobs/{job_id}/bundle');response.raise_for_status()
        directory=Path(output).resolve();directory.mkdir(parents=True,exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            for info in z.infolist():
                target=(directory/info.filename).resolve()
                if not target.is_relative_to(directory):raise ValueError('Invalid archive member')
                if info.is_dir():target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with z.open(info) as source,target.open('wb') as dest:shutil.copyfileobj(source,dest)
        return directory

    def close(self):self.http.close()


def main():
    parser=argparse.ArgumentParser(description='Submit a PDF to the local MinerU API and retrieve Markdown')
    parser.add_argument('pdf',type=Path)
    parser.add_argument('--translate',action='store_true')
    parser.add_argument('--polish',action='store_true')
    parser.add_argument('--source-language',default='auto')
    parser.add_argument('--target-language',default='zh-CN')
    parser.add_argument('--ocr-language',default='ch')
    parser.add_argument('--translation-provider',choices=['google_free_gtx','magpie'],default='google_free_gtx')
    parser.add_argument('--magpie-model',default='',help='Exact workbuddy-ai/DeepSeek model ID')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--timeout',type=int,default=7200)
    parser.add_argument('--recursive',action='store_true',help='Include PDFs in subfolders when input is a folder')
    args=parser.parse_args()
    client=Client()
    try:
        if args.pdf.is_dir():
            batch=client.submit_folder(args.pdf,args.translate,args.polish,args.recursive,source_language=args.source_language,target_language=args.target_language,ocr_language=args.ocr_language,translation_provider=args.translation_provider,magpie_model=args.magpie_model)
            print(json.dumps({'batch_id':batch['id'],'total':batch['total']}),flush=True)
            batch=client.wait_batch(batch['id'],args.timeout,lambda value:print(json.dumps({'status':value['status'],'counts':value['counts'],'progress':value['progress']}),flush=True))
            report=client.download_batch(batch['id'],args.output)
            print(json.dumps({'status':batch['status'],'batch_id':batch['id'],'output_dir':str(args.output.resolve()),'counts':batch['counts']},ensure_ascii=False))
            return 0 if batch['status']=='completed' and not any('download_error' in x for x in report['files']) else 1
        job=client.submit(args.pdf,args.translate,args.polish,source_language=args.source_language,target_language=args.target_language,ocr_language=args.ocr_language,translation_provider=args.translation_provider,magpie_model=args.magpie_model)
        print(json.dumps({'job_id':job['id'],'reused':job['reused']}),flush=True)
        job=client.wait(job['id'],args.timeout,lambda value:print(json.dumps({'status':value['status'],'stage':value['stage'],'progress':value['progress']}),flush=True))
        if job['status']!='completed':
            print(json.dumps(job,ensure_ascii=False));return 1
        directory=client.download(job['id'],args.output)
        print(json.dumps({'status':'completed','job_id':job['id'],'output_dir':str(directory)},ensure_ascii=False));return 0
    finally:client.close()


if __name__=='__main__':raise SystemExit(main())
