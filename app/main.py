import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from .auth import Auth
from .api import attach
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.datastructures import UploadFile
from starlette.concurrency import run_in_threadpool

from .config import Settings, MIB
from .graph import Graph, GraphError
from .jobs import Store, Worker, QueueFull
from .parser import Parser

bearer = HTTPBearer(auto_error=False)
UPLOAD_SCHEMA = {'requestBody': {'required':True,'content':{'multipart/form-data':{'schema':{'type':'object','required':['file'],'properties':{'file':{'type':'string','format':'binary'}}}}}}}


def create_app(settings=None, *, start_worker=True):
    @asynccontextmanager
    async def lifespan(app):
        os.umask(0o077)
        logging.getLogger('httpx').setLevel(logging.WARNING)
        logging.getLogger('httpcore').setLevel(logging.WARNING)
        logging.getLogger('pypdf').setLevel(logging.CRITICAL)
        s = settings or Settings.from_env()
        Parser(s)
        app.state.settings = s
        app.state.store = Store(s)
        app.state.auth = Auth(s)
        app.state.upload_lock = asyncio.Lock()
        worker = Worker(app.state.store)
        app.state.worker = worker
        if start_worker:
            worker.start()
        try:
            yield
        finally:
            if start_worker:
                await run_in_threadpool(worker.stop)

    app = FastAPI(title='Distribuidor de recibos de nomina',version='2.0.0',lifespan=lifespan)

    def require_key(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        request.state.actor=request.app.state.auth.authenticate(request,credentials)
        return request.state.actor

    def require_write(request:Request, actor=Depends(require_key)):
        if not actor.can_write:
            raise HTTPException(403,'Rol de solo consulta')
        return actor

    @app.get('/auth/mode')
    def auth_mode(request:Request):
        return {'mode':request.app.state.settings.auth_mode}

    @app.get('/auth/login')
    def login(request:Request):
        return request.app.state.auth.login()

    @app.get('/auth/callback')
    def callback(request:Request):
        return request.app.state.auth.callback(request)

    @app.get('/auth/me',dependencies=[Depends(require_key)])
    def me(request:Request):
        a=request.state.actor
        return {'id':a.id,'name':a.name,'role':a.role,'can_write':a.can_write}

    @app.post('/auth/logout',dependencies=[Depends(require_key)])
    def logout(request:Request):
        return request.app.state.auth.logout(request)

    @app.middleware('http')
    async def protect_response(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        if request.app.state.settings.auth_mode=='entra':
            response.headers['Strict-Transport-Security']='max-age=31536000'
        return response

    @app.get('/',response_class=HTMLResponse,include_in_schema=False)
    def index():
        return HTMLResponse(Path(__file__).with_name('index.html').read_text(encoding='utf-8'),headers={'Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})

    @app.get('/api/v1/health')
    def health(request: Request):
        return {'status':'ok','worker_alive':request.app.state.worker.thread.is_alive()}

    @app.get('/api/v1/health/sharepoint',dependencies=[Depends(require_key)])
    def health_sharepoint(request: Request):
        try:
            with Graph(request.app.state.settings) as g:
                g.connect()
                return {'status':'ok','site_id':g.site_id,'drive_id':g.drive_id,'dry_run':request.app.state.settings.dry_run,'check':'read_only'}
        except GraphError as e:
            return JSONResponse({'status':'error','reason':e.code,'upstream_status':e.status},status_code=503)

    async def receive(request, preview):
        s,store = request.app.state.settings,request.app.state.store
        preview = preview or s.dry_run
        if request.app.state.upload_lock.locked():
            raise HTTPException(429,'Otra carga esta siendo recibida')
        async with request.app.state.upload_lock:
            if await run_in_threadpool(store.pending) >= s.max_pending:
                raise HTTPException(429,'Cola llena')
            if request.headers.get('transfer-encoding'):
                raise HTTPException(411,'Se requiere Content-Length sin chunked')
            try:
                length = int(request.headers['content-length'])
            except (KeyError,ValueError):
                raise HTTPException(411,'Se requiere Content-Length') from None
            if length <= 0 or length > s.max_zip + MIB:
                raise HTTPException(413,'Limite de carga excedido')
            if not request.headers.get('content-type','').lower().startswith('multipart/form-data;'):
                raise HTTPException(415,'Enviar multipart/form-data con campo file')
            job_id = str(uuid.uuid4())
            tmp = store.spool/(job_id+'.part')
            try:
                async with request.form(max_files=1,max_fields=0,max_part_size=MIB) as form:
                    item = form.get('file')
                    if not isinstance(item,UploadFile):
                        raise HTTPException(422,'Campo file requerido')
                    name = PurePosixPath((item.filename or '').replace('\\','/')).name
                    if not name.lower().endswith('.zip') or len(name)>200 or any(ord(c)<32 for c in name):
                        raise HTTPException(422,'Nombre ZIP invalido')
                    size = 0
                    with tmp.open('xb') as output:
                        while chunk := await item.read(MIB):
                            size += len(chunk)
                            if size > s.max_zip:
                                raise HTTPException(413,'ZIP demasiado grande')
                            await run_in_threadpool(output.write,chunk)
                        await run_in_threadpool(output.flush)
                        await run_in_threadpool(os.fsync,output.fileno())
                    if size == 0:
                        raise HTTPException(422,'ZIP vacio')
                    try:
                        await run_in_threadpool(store.enqueue,job_id,name,preview,tmp,request.state.actor.id,request.state.actor.name)
                    except QueueFull:
                        raise HTTPException(429,'Cola llena') from None
            finally:
                tmp.unlink(missing_ok=True)
            return {'id':job_id,'status':'queued','preview':preview,'status_url':f'/api/v1/jobs/{job_id}','report_url':f'/api/v1/jobs/{job_id}/report'}

    @app.post('/api/v1/payroll/preview',status_code=202,dependencies=[Depends(require_write)],openapi_extra=UPLOAD_SCHEMA)
    async def preview(request:Request):
        return await receive(request,True)

    @app.post('/api/v1/payroll/upload',status_code=202,dependencies=[Depends(require_write)],openapi_extra=UPLOAD_SCHEMA)
    async def upload(request:Request):
        return await receive(request,False)

    @app.get('/api/v1/jobs/{job_id}',dependencies=[Depends(require_key)])
    def job_status(job_id:uuid.UUID,request:Request):
        job = request.app.state.store.get(str(job_id))
        if job is None:
            raise HTTPException(404,'Trabajo no encontrado')
        return job

    @app.get('/api/v1/jobs/{job_id}/report',dependencies=[Depends(require_key)])
    def job_report(job_id:uuid.UUID,request:Request):
        job = request.app.state.store.get(str(job_id),True)
        if job is None:
            raise HTTPException(404,'Trabajo no encontrado')
        if job['status'] in ('queued','running'):
            raise HTTPException(409,'Trabajo aun en proceso')
        return job

    attach(app,require_key,require_write)
    app.mount('/static', StaticFiles(directory=Path(__file__).with_name('static')), name='static')
    return app


app = create_app()
