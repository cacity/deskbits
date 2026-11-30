from __future__ import annotations
from contextlib import asynccontextmanager
import hmac
import importlib.metadata
from pathlib import Path
import shutil
import tempfile
from typing import Annotated,Literal

from fastapi import Depends,FastAPI,File,Form,HTTPException,UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPBearer,HTTPAuthorizationCredentials
from pydantic import BaseModel,Field,model_validator

from .config import DATA,initialize,deepseek_key
from .engine import Engine,JobStore
from .batch import BatchManager
from .magpie_gateway import catalog

MAX_UPLOAD=100*1024*1024


class Options(BaseModel):
    translate:bool=False
    polish:bool=False
    source_language:str=Field('auto',pattern=r'^[a-zA-Z-]{2,20}$')
    target_language:str=Field('zh-CN',pattern=r'^[a-zA-Z-]{2,20}$')
    method:Literal['auto','txt','ocr']='auto'
    ocr_language:Literal['ch','en','chinese_cht','japan','korean','latin']='ch'
    formula:bool=True
    translation_provider:Literal['google_free_gtx','magpie']='google_free_gtx'
    magpie_model:str=Field('',max_length=200)

    @model_validator(mode='after')
    def polish_implies_translate(self):
        if self.polish:self.translate=True
        if self.translate and self.translation_provider=='magpie' and (
            not self.magpie_model.startswith('workbuddy-ai/') or 'deepseek' not in self.magpie_model.lower()):
            raise ValueError('Enter the WorkBuddy international DeepSeek model ID (workbuddy-ai/...)')
        return self


class PathRequest(Options):
    path:str


class FolderRequest(Options):
    folder:str
    recursive:bool=False


def create_app(data=DATA,start_worker=True,token=None):
    token=token or initialize()
    store=JobStore(data)
    engine=Engine(store)
    batches=None
    @asynccontextmanager
    async def lifespan(_app):
        if start_worker:engine.start();batches.start()
        yield
        if start_worker:batches.close();engine.close()

    app=FastAPI(title='轻工具箱 · PDF Markdown API',version='0.3.0',lifespan=lifespan,
        description='Local MinerU parsing; optional Magpie WorkBuddy international DeepSeek or Google translation. No automatic provider fallback.')
    app.state.store=store;app.state.engine=engine
    bearer=HTTPBearer(auto_error=False)
    def authorized(credentials:HTTPAuthorizationCredentials|None=Depends(bearer)):
        if credentials is None or not hmac.compare_digest(credentials.credentials,token):
            raise HTTPException(401,'A local bearer token is required')

    secured=[Depends(authorized)]
    def require_job(job_id):
        job=store.get(job_id)
        if not job:raise HTTPException(404,'Job not found')
        return job

    def submit(path,options,name):
        if options.polish and options.translation_provider!='magpie' and not deepseek_key():raise HTTPException(503,'DeepSeek credential is not configured')
        if path.stat().st_size>MAX_UPLOAD:raise HTTPException(413,'PDF exceeds 100 MB')
        with path.open('rb') as stream:
            if b'%PDF-' not in stream.read(1024):raise HTTPException(400,'Input is not a PDF')
        if sum(item['status'] in ('queued','running') for item in store.list())>=20:
            raise HTTPException(429,'Queue is full; retry later')
        with store.lock:
            job,reused=store.submit(path,options.model_dump(),name)
            resumed=reused and job['status'] in ('failed','interrupted')
            if resumed:engine.retry(job['id']);job=store.get(job['id'])
            elif not reused:engine.enqueue(job['id'])
        return {**job,'reused':reused,'resumed':resumed,'status_url':f"/v1/jobs/{job['id']}"}

    def batch_submit(path,options,existing_id=None):
        if not path.is_file():raise HTTPException(400,'PDF file is no longer available')
        if existing_id:
            engine.retry(existing_id);return store.get(existing_id)
        return submit(path,Options(**options),path.name)

    batches=BatchManager(store,batch_submit)
    app.state.batches=batches

    @app.get('/health')
    def health():
        return {'status':'ok','service':'lighttools-pdf','version':'0.3.0','mineru_version':importlib.metadata.version('mineru')}

    @app.get('/v1/capabilities',dependencies=secured)
    def capabilities():
        return {'parser':'mineru','backend':'pipeline','translation':'google_free_gtx','polishing':'deepseek-flash',
                'deepseek_configured':bool(deepseek_key()),'max_upload_mb':100,'max_pages':1000,
                'external_services_only_when_requested':True,'folder_batches':True,'max_batch_files':5000,'magpie':catalog(),
                'translation_providers':['magpie','google_free_gtx']}

    @app.post('/v1/batches/from-folder',status_code=202,dependencies=secured)
    def from_folder(body:FolderRequest):
        options=Options(**body.model_dump(exclude={'folder','recursive'}))
        if options.polish and options.translation_provider!='magpie' and not deepseek_key():raise HTTPException(503,'DeepSeek credential is not configured')
        try:return batches.create(body.folder,options.model_dump(),body.recursive)
        except (ValueError,OSError) as error:raise HTTPException(400,str(error)) from None

    @app.get('/v1/batches/{batch_id}',dependencies=secured)
    def batch_status(batch_id:str):
        batch=batches.get(batch_id)
        if not batch:raise HTTPException(404,'Batch not found')
        return batch

    @app.post('/v1/batches/{batch_id}/retry',status_code=202,dependencies=secured)
    def retry_batch(batch_id:str):
        if not batches.get(batch_id):raise HTTPException(404,'Batch not found')
        try:return batches.retry(batch_id)
        except ValueError as error:raise HTTPException(409,str(error)) from None

    @app.post('/v1/jobs',status_code=202,dependencies=secured)
    async def upload(file:UploadFile=File(...),translate:bool=Form(False),polish:bool=Form(False),
        source_language:str=Form('auto'),target_language:str=Form('zh-CN'),method:str=Form('auto'),ocr_language:str=Form('ch'),formula:bool=Form(True),
        translation_provider:str=Form('google_free_gtx'),magpie_model:str=Form('')):
        try:
            options=Options(translate=translate,polish=polish,source_language=source_language,target_language=target_language,method=method,ocr_language=ocr_language,formula=formula,
                translation_provider=translation_provider,magpie_model=magpie_model)
        except ValueError:raise HTTPException(422,'Invalid processing options') from None
        uploads=store.data/'uploads';uploads.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=uploads,suffix='.pdf',delete=False) as stream:
            path=Path(stream.name);size=0
            try:
                while block:=await file.read(1024*1024):
                    size+=len(block)
                    if size>MAX_UPLOAD:raise HTTPException(413,'PDF exceeds 100 MB')
                    stream.write(block)
            except Exception:
                stream.close();path.unlink(missing_ok=True);raise
        try:return submit(path,options,file.filename or 'input.pdf')
        finally:path.unlink(missing_ok=True);await file.close()

    @app.post('/v1/jobs/from-path',status_code=202,dependencies=secured)
    def from_path(body:PathRequest):
        path=Path(body.path).expanduser()
        if not path.is_absolute() or not path.is_file():raise HTTPException(400,'A readable absolute PDF path is required')
        options=Options(**body.model_dump(exclude={'path'}))
        return submit(path,options,path.name)

    @app.get('/v1/jobs',dependencies=secured)
    def jobs():return {'jobs':store.list()}

    @app.get('/v1/jobs/{job_id}',dependencies=secured)
    def job(job_id:str):return require_job(job_id)

    @app.post('/v1/jobs/{job_id}/retry',status_code=202,dependencies=secured)
    def retry(job_id:str):
        require_job(job_id)
        try:engine.retry(job_id)
        except ValueError as error:raise HTTPException(409,str(error)) from None
        return store.get(job_id)

    @app.get('/v1/jobs/{job_id}/bundle',dependencies=secured)
    def bundle(job_id:str):
        job=require_job(job_id)
        if job['status']!='completed':raise HTTPException(409,'Bundle is available only after completion')
        return FileResponse(engine.directory(job_id)/'result.zip',filename='result.zip')

    @app.get('/v1/jobs/{job_id}/files/{name:path}',dependencies=secured)
    def artifact(job_id:str,name:str):
        require_job(job_id)
        root=(engine.directory(job_id)/'output').resolve()
        path=(root/name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.name.endswith('.partial.md'):
            raise HTTPException(404,'Artifact not found')
        return FileResponse(path,filename=path.name)

    return app
