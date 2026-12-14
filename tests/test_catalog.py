import io
import sqlite3
import uuid
from datetime import datetime, timezone, timedelta

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.catalog import Catalog, CatalogError
from app.jobs import Store, Worker
from app.main import create_app
from app.processor import Processor
from app.sync import synchronize
from app.graph import GraphError

F='RE_8100_Semanal_2026_10_296_FCA.pdf'
C='RE8100S2026-10-296-330.pdf'


def job(store,kind='sync'):
    uid=str(uuid.uuid4())
    store.enqueue_sync(uid,'operator-1','Operadora Demo')
    return store.claim()


def run_sync(settings,graph,store):
    j=job(store)
    Worker(store,graph_factory=lambda s:graph).process(j)
    return store.get(j['id'],True)


def archive_folder(graph,employee='296',year='2026'):
    c=graph.children('root')[0]
    e=graph.create_folder(c['id'],employee+' - Nombre antiguo')
    return graph.create_folder(e['id'],year)['id']


def test_import_catalog_preview_and_signature_persistence(settings,graph,pdf,make_zip):
    store=Store(settings);catalog=store.catalog
    source=make_zip([(F,pdf)])
    assert Processor(settings,graph,True,catalog=catalog).process(source)['summary']=={'would_upload':1}
    assert not catalog.receipt_list()
    assert Processor(settings,graph,False,catalog=catalog).process(source)['summary']=={'uploaded':1}
    receipt=catalog.receipt_list()[0]
    assert receipt['signature']=='pending' and receipt['web_url'] and receipt['folder_url']
    assert catalog.set_signature(receipt['id'],'signed','operator1','Operadora','', 'pending')['signed_by']=='operator1'
    # Repeated ZIP / synchronization cannot overwrite document or confirmation.
    assert Processor(settings,graph,False,catalog=catalog).process(source)['summary']=={'duplicate_sharepoint':1}
    assert run_sync(settings,graph,store)['status']=='completed'
    saved=Catalog(settings).receipt(receipt['id'])
    assert saved['signature']=='signed' and len(graph.uploads)==1
    assert len(catalog.query('SELECT * FROM signature_history'))==1
    with pytest.raises(CatalogError):catalog.set_signature(receipt['id'],'pending','a','A','','signed')
    with pytest.raises(CatalogError):catalog.set_signature(receipt['id'],'unverified','a','A','motivo','pending')
    catalog.set_signature(receipt['id'],'pending','operator2','Otro','Correccion','signed')
    assert len(catalog.query('SELECT * FROM signature_history'))==2
    assert catalog.receipt(receipt['id'])['signed_at'] is None


def test_historical_sync_unknown_employee_multiple_documents_and_removed(settings,graph,pdf):
    store=Store(settings);c=store.catalog
    parent=archive_folder(graph,employee='999')
    f=F.replace('296','999'); second=C.replace('296','999')
    graph.upload(parent,f,pdf);graph.upload(parent,second,pdf)
    graph.upload(parent,'manual.pdf',pdf)
    result=run_sync(settings,graph,store)
    assert result['status']=='completed_with_errors'
    assert result['summary']['multiple_periods']==1
    docs=c.receipt_list(employee='999',company='8100')
    assert len(docs)==2 and all(x['signature']=='unverified' and x['period_count']==2 for x in docs)
    assert c.directory(search='999')[0]['employment']=='unknown'
    assert {i['reason'] for i in c.issues()}=={'nomenclatura_desconocida','multiples_comprobantes'}
    ids={x['id'] for x in docs}; issue_count=len(c.issues())
    assert run_sync(settings,graph,store)['status']=='completed_with_errors'
    assert {x['id'] for x in c.receipt_list()}==ids and len(c.issues())==issue_count
    graph.tree[parent]=[x for x in graph.tree[parent] if x['name']!=f]
    run_sync(settings,graph,store)
    assert len(c.receipt_list())==1
    assert len(c.receipt_list(include_missing=True))==2
    assert len(graph.uploads)==3


def test_sync_failure_keeps_catalog(settings,graph,pdf):
    store=Store(settings);parent=archive_folder(graph);graph.upload(parent,F,pdf)
    run_sync(settings,graph,store)
    old=store.catalog.receipt_list()[0]
    graph.tree[parent]=[]
    original=graph.children
    pent=original('root')[1]['id']
    def fail(p):
        if p==pent:raise GraphError('failure')
        return original(p)
    graph.children=fail
    assert run_sync(settings,graph,store)['status']=='failed'
    assert store.catalog.receipt(old['id'])['available']==1


def test_roster_and_dashboard_are_company_scoped(settings,graph,pdf):
    store=Store(settings);c=store.catalog
    assert c.dashboard('8100',2026,10)['missing'] is None
    assert c.set_roster('8100',2026,10,['295','296'],'a','A')['confirmed']
    c.set_roster('1137',2026,10,['001'],'a','A');c.set_roster('5106',2026,10,['001'],'a','A')
    assert c.dashboard()['missing']==4
    with pytest.raises(CatalogError):c.set_roster('8100',2026,10,['001'],'a','A')
    parent=archive_folder(graph);graph.upload(parent,F,pdf);run_sync(settings,graph,store)
    d=c.dashboard('8100',2026,10)
    assert d['missing']==1 and d['unverified']==1 and d['completion']==0
    c.set_signature(c.receipt_list()[0]['id'],'signed','a','A','','unverified')
    assert c.dashboard('8100',2026,10)['completion']==100
    c.set_roster('8100',2026,10,['296'],'a','A')
    assert c.dashboard('8100',2026,10)['missing']==0
    c.set_roster('8100',2026,10,[],'a','A')
    assert c.roster('8100',2026,10)['confirmed'] and c.dashboard('8100',2026,10)['missing']==0


def test_distinct_zip_receipts_require_review(settings,graph,pdf,make_zip):
    b=io.BytesIO();w=PdfWriter();w.add_blank_page(width=120,height=100);w.write(b)
    c=Catalog(settings);archive=make_zip([(F,pdf),(C,b.getvalue())])
    assert Processor(settings,graph,True,catalog=c).process(archive)['summary']=={'review':2}
    assert not c.issues() and not graph.uploads
    assert Processor(settings,graph,False,catalog=c).process(archive)['summary']=={'review':2}
    assert c.issues()[0]['reason']=='comprobantes_distintos_mismo_periodo' and not graph.uploads
    i=c.issues()[0];c.resolve_issue(i['id'],'a','A','Verificados manualmente')
    assert not c.issues() and c.issues(False)[0]['resolution']


def test_migrate_existing_jobs_and_retain_audit(settings,graph,pdf,make_zip):
    settings.data_dir.mkdir()
    with sqlite3.connect(settings.data_dir/'jobs.sqlite3') as con:
        con.execute('''CREATE TABLE jobs(id TEXT PRIMARY KEY,filename TEXT NOT NULL,preview INTEGER NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT,attempts INTEGER NOT NULL DEFAULT 0,processed INTEGER NOT NULL DEFAULT 0,total INTEGER NOT NULL DEFAULT 0,report TEXT,error TEXT)''')
        con.execute("INSERT INTO jobs(id,filename,preview,status,created_at) VALUES('old','old.zip',1,'completed','2025-01-01')")
    s=Store(settings);assert s.get('old')['kind']=='import'
    uid=str(uuid.uuid4());s.enqueue(uid,'test.zip',False,make_zip([(F,pdf)]),'alice','Alice')
    Worker(s,graph_factory=lambda _:graph).process(s.claim())
    s.execute('UPDATE jobs SET finished_at=? WHERE id=?',((datetime.now(timezone.utc)-timedelta(days=90)).isoformat(),uid))
    s.cleanup()
    assert s.get(uid) is None and s.catalog.receipt_list()
    assert any(e['actor']=='alice' and e['detail']['job_id']==uid for e in s.catalog.events())


def test_catalog_api_validation_and_write_guard(settings,graph,pdf):
    store=Store(settings);parent=archive_folder(graph);graph.upload(parent,F,pdf);run_sync(settings,graph,store)
    rid=store.catalog.receipt_list()[0]['id'];headers={'Authorization':'Bearer '+settings.api_key}
    with TestClient(create_app(settings,start_worker=False)) as client:
        assert client.get('/api/v1/employees').status_code==401
        assert client.get('/api/v1/dashboard',headers=headers).json()['unverified']==1
        assert client.get('/api/v1/receipts?employee=296',headers=headers).status_code==422
        assert client.get('/api/v1/dashboard?week=54',headers=headers).status_code==422
        route=f'/api/v1/receipts/{rid}/signature'
        assert client.patch(route,headers=headers,json={'state':'signed','expected_state':'unverified'}).status_code==422
        r=client.patch(route,headers=headers,json={'state':'signed','expected_state':'unverified','confirm_saved':True})
        assert r.status_code==200 and r.json()['signed_by']=='shared-api-key'
        assert client.patch(route,headers=headers,json={'state':'pending','expected_state':'unverified','note':'motivo'}).status_code==409
        assert client.put('/api/v1/periods/8100/2026/10/roster',headers=headers,json={'employees':['296']}).status_code==200
        assert client.get('/api/v1/missing?company=8100&year=2026&week=10',headers=headers).json()==[]
        assert client.post('/api/v1/sync',headers=headers).status_code==202
        assert client.post('/api/v1/sync',headers=headers).status_code==429
        assert client.get('/api/v1/audit',headers=headers).status_code==200


def test_reclassified_document_never_inherits_signature(settings,graph,pdf):
    s=Store(settings);p=archive_folder(graph);graph.upload(p,F,pdf);run_sync(settings,graph,s)
    r=s.catalog.receipt_list()[0];s.catalog.set_signature(r['id'],'signed','a','A','','unverified')
    graph.tree[p][0]['name']=F.replace('_10_','_11_')
    run_sync(settings,graph,s)
    assert s.catalog.receipt_list()==[]
    assert s.catalog.receipt(r['id'])['signature']=='signed'
    assert any(i['reason']=='documento_cambio_identidad' for i in s.catalog.issues())


def test_download_only_current_indexed_pdf(settings,graph,pdf,monkeypatch):
    s=Store(settings);p=archive_folder(graph);graph.upload(p,F,pdf);run_sync(settings,graph,s)
    r=s.catalog.receipt_list()[0]
    item=graph.tree[p][0];item['parentReference']={'path':'/drives/drive-test/root:/Recibos de Nominas/edu/296 - Nombre antiguo/2026'}
    graph.download=lambda item_id:pdf
    monkeypatch.setattr('app.api.Graph',lambda _:graph)
    headers={'Authorization':'Bearer '+settings.api_key}
    with TestClient(create_app(settings,start_worker=False)) as c:
        path=f"/api/v1/receipts/{r['id']}/download"
        assert c.get(path).status_code==401
        response=c.get(path,headers=headers);assert response.status_code==200 and response.content==pdf
        assert response.headers['content-disposition'].startswith('attachment;')
        item['parentReference']['path']='/drives/drive-test/root:/Otro sitio'
        assert c.get(path,headers=headers).status_code==409
