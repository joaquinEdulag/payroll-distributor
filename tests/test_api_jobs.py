import uuid
from fastapi.testclient import TestClient
from app.main import create_app
from app.jobs import Store, Worker


def test_auth_and_queue(settings,pdf,make_zip):
    settings.dry_run=True
    headers={'Authorization':'Bearer '+settings.api_key}
    archive=make_zip([('RE_8100_Semanal_2026_10_296_A.pdf',pdf)])
    with TestClient(create_app(settings,start_worker=False)) as client:
        assert client.get('/api/v1/health').status_code==200
        assert client.post('/api/v1/payroll/upload').status_code==401
        assert client.post('/api/v1/payroll/upload',headers=headers,files={'file':('fake.txt',b'123')}).status_code==422
        r=client.post('/api/v1/payroll/upload',headers=headers,files={'file':('nomina.zip',archive.read_bytes(),'application/zip')})
        assert r.status_code==202,r.text
        data=r.json(); assert data['preview'] is True
        assert client.get(data['status_url']).status_code==401
        assert client.get(data['status_url'],headers=headers).json()['status']=='queued'
        assert client.get(data['report_url'],headers=headers).status_code==409


def test_queue_restart(settings,graph,pdf,make_zip):
    store=Store(settings); uid=str(uuid.uuid4()); p=make_zip([('RE_8100_Semanal_2026_10_296_A.pdf',pdf)])
    store.enqueue(uid,'test.zip',False,p)
    assert store.claim()['id']==uid
    assert store.get(uid)['status']=='running'
    store.recover(); job=store.claim()
    Worker(store,graph_factory=lambda s:graph).process(job)
    result=store.get(uid,True)
    assert result['status']=='completed' and result['attempts']==2 and result['report']['summary']=={'uploaded':1}
    assert not (store.spool/(uid+'.zip')).exists()


def test_uncertain_period_prevents_retry(settings,graph,pdf,make_zip):
    from app.processor import Processor
    from app.graph import GraphError
    store=Store(settings)
    path=make_zip([('RE_8100_Semanal_2026_10_296_A.pdf',pdf)])
    original=graph.upload
    def fail(*args): raise GraphError('timeout')
    graph.upload=fail
    first=Processor(settings,graph,False,store,'job1').process(path)
    assert first['summary']=={'error':1}
    assert store.uncertain(('8100','296',2026,10))
    graph.upload=original
    second=Processor(settings,graph,False,store,'job2').process(path)
    assert second['files'][0]['reason']=='periodo_pendiente_verificacion' and not graph.uploads
    store.clear_period(('8100','296',2026,10))
    third=Processor(settings,graph,False,store,'job3').process(path)
    assert third['summary']=={'uploaded':1} and not store.list_uncertain()
