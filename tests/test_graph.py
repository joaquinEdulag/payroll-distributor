import json
import httpx
import pytest
from app.graph import Graph,GraphError


def test_graph_auth_paging_and_conflict_fail(settings):
    requests=[]
    def mock(req):
        requests.append(req)
        if req.url.host=='login.microsoftonline.com':
            assert b'client_credentials' in req.content
            return httpx.Response(200,json={'access_token':'token','expires_in':3600})
        if req.url.host=='upload.example.net':
            assert 'authorization' not in req.headers
            assert req.headers['content-range']=='bytes 0-2/3'
            return httpx.Response(201,json={'id':'uploaded','name':'test.pdf','size':3})
        assert req.headers['authorization']=='Bearer token'
        if req.url.path.endswith('/createUploadSession'):
            assert json.loads(req.content)['item']['@microsoft.graph.conflictBehavior']=='fail'
            return httpx.Response(200,json={'uploadUrl':'https://upload.example.net/session'})
        if 'page=2' in str(req.url): return httpx.Response(200,json={'value':[{'id':'b'}]})
        return httpx.Response(200,json={'value':[{'id':'a'}],'@odata.nextLink':'https://graph.microsoft.com/v1.0/test?page=2'})
    with Graph(settings,httpx.Client(transport=httpx.MockTransport(mock))) as g:
        g.drive_id='drive'
        assert g.pages('/test')==[{'id':'a'},{'id':'b'}]
        assert g.upload('parent','test.pdf',b'abc')=='uploaded'
    assert sum(r.url.host=='login.microsoftonline.com' for r in requests)==1


def test_untrusted_next_link(settings):
    with Graph(settings,httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,json={'access_token':'token','expires_in':3600})))) as g:
        with pytest.raises(GraphError,match='url_graph_no_permitida'):
            g.call('GET','https://evil.example/v1.0/path')


def test_certificate_assertion(settings,tmp_path):
    import base64
    from datetime import datetime,timedelta,timezone
    from urllib.parse import parse_qs
    import jwt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'test')]); t=datetime.now(timezone.utc)
    cert=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(t-timedelta(days=1)).not_valid_after(t+timedelta(days=1)).sign(key,hashes.SHA256())
    cp=tmp_path/'cert.pem'; kp=tmp_path/'key.pem'; cp.write_bytes(cert.public_bytes(serialization.Encoding.PEM)); kp.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    settings.client_secret=''; settings.cert_path=str(cp); settings.key_path=str(kp)
    def mock(req):
        data=parse_qs(req.content.decode()); assertion=data['client_assertion'][0]
        claims=jwt.decode(assertion,key.public_key(),algorithms=['PS256'],audience=str(req.url),issuer=settings.client_id)
        assert claims['sub']==settings.client_id
        assert jwt.get_unverified_header(assertion)['x5t#S256']==base64.urlsafe_b64encode(cert.fingerprint(hashes.SHA256())).decode().rstrip('=')
        return httpx.Response(200,json={'access_token':'ok','expires_in':3600})
    with Graph(settings,httpx.Client(transport=httpx.MockTransport(mock))) as g:
        assert g.access_token()=='ok'


def test_connect_site_and_library(settings):
    def mock(req):
        path=req.url.path
        if req.url.host=='login.microsoftonline.com': return httpx.Response(200,json={'access_token':'ok','expires_in':3600})
        if path.endswith('/sites/example.sharepoint.com:/sites/RRHH'): return httpx.Response(200,json={'id':'site'})
        if path.endswith('/sites/site/drives'): return httpx.Response(200,json={'value':[{'id':'drive','name':'Documentos'}]})
        if path.endswith('/drives/drive/root'): return httpx.Response(200,json={'id':'libraryroot'})
        if path.endswith('/items/libraryroot/children'): return httpx.Response(200,json={'value':[{'id':'payrollroot','name':'Recibos de Nominas','folder':{}}]})
        return httpx.Response(404,json={})
    with Graph(settings,httpx.Client(transport=httpx.MockTransport(mock))) as g:
        assert g.connect()=='payrollroot' and g.site_id=='site' and g.drive_id=='drive'


def test_private_download_redirect(settings):
    requests=[]
    def mock(req):
        requests.append(req)
        if req.url.host=='login.microsoftonline.com':
            return httpx.Response(200,json={'access_token':'token','expires_in':3600})
        if req.url.host=='graph.microsoft.com':
            assert req.headers['authorization']=='Bearer token'
            return httpx.Response(302,headers={'Location':'https://example.sharepoint.com/private-download'})
        assert req.url.host=='example.sharepoint.com' and 'authorization' not in req.headers
        return httpx.Response(200,content=b'%PDF-1.7\n')
    with Graph(settings,httpx.Client(transport=httpx.MockTransport(mock))) as g:
        g.drive_id='drive'
        assert g.download('id')==b'%PDF-1.7\n'
        settings.max_pdf=4
        with pytest.raises(GraphError,match='descarga_supera_limite'):g.download('id')


def test_download_redirect_untrusted_host(settings):
    def mock(req):
        if req.url.host=='login.microsoftonline.com':
            return httpx.Response(200,json={'access_token':'token','expires_in':3600})
        return httpx.Response(302,headers={'Location':'https://example.evil.test/private-download'})
    with Graph(settings,httpx.Client(transport=httpx.MockTransport(mock))) as g:
        g.drive_id='drive'
        with pytest.raises(GraphError,match='descarga_url_no_permitida'):g.download('id')
