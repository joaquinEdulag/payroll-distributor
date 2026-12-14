"""Human-facing catalogue API. Existing upload API remains backwards compatible in key mode."""
from typing import Literal
from urllib.parse import quote, unquote
from uuid import uuid4

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .catalog import CatalogError
from .graph import Graph, GraphError
from .jobs import QueueFull


class SignatureChange(BaseModel):
    state: Literal['signed','pending','unverified']
    expected_state: Literal['signed','pending','unverified']
    note: str = Field(default='',max_length=1000)
    confirm_saved: bool = False


class RosterChange(BaseModel):
    employees: list[str] = Field(max_length=20000)


class ReviewChange(BaseModel):
    note: str = Field(min_length=1,max_length=1000)


def attach(app,require_key,require_write):
    def catalog(r):return r.app.state.store.catalog
    def actor(r):return r.state.actor

    def filters(r,company=None,year=None,week=None):
        s=r.app.state.settings
        if company and company not in s.companies:
            raise HTTPException(422,'Empresa desconocida')
        if year is not None and not s.min_year<=year<=s.max_year:
            raise HTTPException(422,'Ejercicio invalido')
        if week is not None and not s.min_week<=week<=s.max_week:
            raise HTTPException(422,'Semana invalida')

    @app.get('/api/v1/meta',dependencies=[Depends(require_key)])
    def meta(request:Request):
        s=request.app.state.settings
        return {'companies':s.companies,'dry_run':s.dry_run,'min_year':s.min_year,'max_year':s.max_year,'min_week':s.min_week,'max_week':s.max_week}

    @app.get('/api/v1/dashboard',dependencies=[Depends(require_key)])
    def dashboard(request:Request,company:str|None=None,year:int|None=None,week:int|None=None):
        filters(request,company,year,week)
        return catalog(request).dashboard(company,year,week)

    @app.get('/api/v1/employees',dependencies=[Depends(require_key)])
    def employees(request:Request,company:str|None=None,employment:Literal['active','inactive','unknown']|None=None,
                  search:str=Query('',max_length=200),limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
        filters(request,company)
        return catalog(request).directory(company,employment,search,limit,offset)

    @app.get('/api/v1/receipts',dependencies=[Depends(require_key)])
    def receipts(request:Request,company:str|None=None,year:int|None=None,week:int|None=None,employee:str|None=None,
                 status:Literal['signed','pending','unverified']|None=None,include_missing:bool=False,
                 limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
        filters(request,company,year,week)
        if employee and not company:
            raise HTTPException(422,'Selecciona empresa junto con empleado')
        return catalog(request).receipt_list(company,year,week,employee,status,limit,offset,include_missing)

    @app.get('/api/v1/receipts/{receipt_id}/history',dependencies=[Depends(require_key)])
    def signature_history(request:Request,receipt_id:int):
        if not catalog(request).receipt(receipt_id):
            raise HTTPException(404,'Documento no encontrado')
        return catalog(request).query('SELECT * FROM signature_history WHERE receipt_id=? ORDER BY id DESC',(receipt_id,))

    @app.patch('/api/v1/receipts/{receipt_id}/signature',dependencies=[Depends(require_write)])
    def signature(request:Request,receipt_id:int,body:SignatureChange):
        if body.state=='signed' and not body.confirm_saved:
            raise HTTPException(422,'Confirma que el PDF correcto fue firmado y guardado en SharePoint')
        a=actor(request)
        try:
            return catalog(request).set_signature(receipt_id,body.state,a.id,a.name,body.note,body.expected_state)
        except CatalogError as e:
            raise HTTPException(409,str(e)) from None

    @app.get('/api/v1/receipts/{receipt_id}/download',dependencies=[Depends(require_key)])
    def download(request:Request,receipt_id:int):
        r=catalog(request).receipt(receipt_id)
        if not r or not r['available']:
            raise HTTPException(404,'Documento no disponible')
        s=request.app.state.settings
        try:
            with Graph(s) as g:
                g.connect()
                if g.drive_id!=r['drive_id']:
                    raise HTTPException(409,'Biblioteca cambio; sincroniza')
                item=g.item(r['item_id'])
                # Do not proxy a stale ID moved outside the configured payroll tree.
                path=unquote(item.get('parentReference',{}).get('path','')).partition('root:')[2].strip('/').split('/')
                prefix=[*s.root_path,s.companies[r['company']]['folder']]
                if ('file' not in item or item['name']!=r['filename'] or len(path)!=len(prefix)+2
                    or [p.casefold() for p in path[:len(prefix)]]!=[p.casefold() for p in prefix]
                    or not path[-2].startswith(r['employee']+' - ') or path[-1]!=str(r['year'])):
                    raise HTTPException(409,'Documento cambio de ubicacion; sincroniza')
                data=g.download(r['item_id'])
        except GraphError as e:
            raise HTTPException(502,'Descarga no disponible: '+e.code) from None
        a=actor(request)
        catalog(request).audit('receipt_downloaded',a.id,a.name,{'receipt_id':receipt_id})
        return Response(data,media_type='application/pdf',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(r['filename'],safe='')})

    @app.get('/api/v1/periods/{company}/{year}/{week}/roster',dependencies=[Depends(require_key)])
    def roster(request:Request,company:str,year:int,week:int):
        filters(request,company,year,week)
        return catalog(request).roster(company,year,week)

    @app.put('/api/v1/periods/{company}/{year}/{week}/roster',dependencies=[Depends(require_write)])
    def save_roster(request:Request,company:str,year:int,week:int,body:RosterChange):
        filters(request,company,year,week)
        a=actor(request)
        try:
            return catalog(request).set_roster(company,year,week,body.employees,a.id,a.name)
        except CatalogError as e:
            raise HTTPException(422,str(e)) from None

    @app.get('/api/v1/missing',dependencies=[Depends(require_key)])
    def missing(request:Request,company:str|None=None,year:int|None=None,week:int|None=None,
                limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
        filters(request,company,year,week)
        return catalog(request).missing(company,year,week,limit,offset)

    @app.post('/api/v1/sync',status_code=202,dependencies=[Depends(require_write)])
    def sync(request:Request):
        uid=str(uuid4());a=actor(request)
        try:
            request.app.state.store.enqueue_sync(uid,a.id,a.name)
        except QueueFull:
            raise HTTPException(429,'Cola llena o sincronizacion ya pendiente') from None
        return {'id':uid,'status':'queued','kind':'sync','status_url':f'/api/v1/jobs/{uid}'}

    @app.get('/api/v1/jobs',dependencies=[Depends(require_key)])
    def jobs(request:Request,limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
        return request.app.state.store.list_jobs(limit,offset)

    @app.get('/api/v1/review',dependencies=[Depends(require_key)])
    def issues(request:Request,open_only:bool=True,limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
        return catalog(request).issues(open_only,limit,offset)

    @app.post('/api/v1/review/{issue_id}/resolve',dependencies=[Depends(require_write)])
    def resolve(request:Request,issue_id:str,body:ReviewChange):
        if not body.note.strip():
            raise HTTPException(422,'Indica la resolucion')
        a=actor(request)
        try:
            catalog(request).resolve_issue(issue_id,a.id,a.name,body.note)
        except CatalogError as e:
            raise HTTPException(409,str(e)) from None
        return {'status':'resolved'}

    @app.get('/api/v1/audit',dependencies=[Depends(require_key)])
    def audit(request:Request,limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
        return catalog(request).events(limit,offset)
