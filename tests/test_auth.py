import time
from urllib.parse import parse_qs,urlsplit

from fastapi.testclient import TestClient

from app.auth import Actor,Auth,SESSION
from app.main import create_app


def entra(settings):
    settings.auth_mode='entra';settings.ui_client_id='00000000-0000-0000-0000-000000000003'
    settings.ui_client_secret='ui-secret';settings.public_url='https://payroll.example.test'


def login(client):
    r=client.get('/auth/login',follow_redirects=False)
    assert r.status_code==303 and 'Secure' in r.headers['set-cookie'] and 'HttpOnly' in r.headers['set-cookie']
    state=parse_qs(urlsplit(r.headers['location']).query)['state'][0]
    return client.get('/auth/callback',params={'state':state,'code':'fake-code'},follow_redirects=False),state


def test_entra_key_disabled_roles_and_csrf(settings,monkeypatch):
    entra(settings)
    monkeypatch.setattr(Auth,'exchange',lambda self,code,verifier,nonce:(Actor('tenant:oid','Alice','read'),int(time.time())+600))
    with TestClient(create_app(settings,start_worker=False),base_url=settings.public_url) as c:
        assert c.get('/api/v1/employees',headers={'Authorization':'Bearer '+settings.api_key}).status_code==401
        response,state=login(c);assert response.status_code==303 and SESSION in response.headers['set-cookie']
        assert c.get('/auth/me').json()['role']=='read'
        assert c.get('/api/v1/dashboard').status_code==200
        assert c.post('/api/v1/sync',headers={'X-Payroll-Request':'1'}).status_code==403
        assert c.post('/auth/logout').status_code==403
        assert c.post('/auth/logout',headers={'X-Payroll-Request':'1','Origin':'https://evil.example'}).status_code==403
        assert c.get('/auth/callback',params={'state':state,'code':'fake-code'},follow_redirects=False).status_code==400
        assert c.post('/auth/logout',headers={'X-Payroll-Request':'1'}).status_code==200
        assert c.get('/auth/me').status_code==401


def test_entra_hr_can_write_with_csrf_header(settings,monkeypatch):
    entra(settings)
    monkeypatch.setattr(Auth,'exchange',lambda *_:(Actor('tenant:oid','RH','hr'),int(time.time())+600))
    with TestClient(create_app(settings,start_worker=False),base_url=settings.public_url) as c:
        assert login(c)[0].status_code==303
        assert c.post('/api/v1/sync').status_code==403
        assert c.post('/api/v1/sync',headers={'X-Payroll-Request':'1','Origin':settings.public_url}).status_code==202
        assert c.get('/api/v1/jobs').json()[0]['actor']=='tenant:oid'


def test_entra_role_required(settings,monkeypatch):
    entra(settings)
    def denied(*_):raise PermissionError('role')
    monkeypatch.setattr(Auth,'exchange',denied)
    with TestClient(create_app(settings,start_worker=False),base_url=settings.public_url) as c:
        assert login(c)[0].status_code==403
        assert c.get('/auth/me').status_code==401


def test_entra_id_token_validation(settings,monkeypatch):
    import jwt,httpx,pytest
    from cryptography.hazmat.primitives.asymmetric import rsa
    from types import SimpleNamespace
    entra(settings);settings.data_dir.mkdir();auth=Auth(settings)
    signing_key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    now=int(time.time());oid='00000000-0000-0000-0000-000000000010'
    claims={'iss':auth.issuer,'aud':settings.ui_client_id,'tid':settings.tenant,'oid':oid,'sub':'subject','iat':now,'exp':now+300,'nonce':'test-nonce','roles':['Payroll.HR'],'name':'Operadora'}
    token=[jwt.encode(claims,signing_key,algorithm='RS256',headers={'kid':'demo'})]
    real=httpx.Client
    monkeypatch.setattr('app.auth.httpx.Client',lambda **kwargs:real(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'id_token':token[0]}))))
    monkeypatch.setattr(auth.keys,'get_signing_key_from_jwt',lambda _:SimpleNamespace(key=signing_key.public_key()))
    actor,exp=auth.exchange('code','verifier','test-nonce');assert actor.role=='hr' and actor.id.endswith(oid) and exp==now+300
    with pytest.raises(ValueError):auth.exchange('code','verifier','other-nonce')
    token[0]=jwt.encode({**claims,'aud':'wrong'},signing_key,algorithm='RS256')
    with pytest.raises(jwt.InvalidAudienceError):auth.exchange('code','verifier','test-nonce')
    token[0]=jwt.encode({**claims,'roles':[]},signing_key,algorithm='RS256')
    with pytest.raises(PermissionError):auth.exchange('code','verifier','test-nonce')
