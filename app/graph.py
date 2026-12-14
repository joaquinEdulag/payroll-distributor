import base64
import time
import uuid
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

GRAPH = 'https://graph.microsoft.com/v1.0'


class GraphError(RuntimeError):
    def __init__(self, code, status=0):
        super().__init__(code)
        self.code, self.status = code, status


def enc(value):
    return quote(str(value), safe='')


def wait_for(response, attempt):
    raw = response.headers.get('Retry-After', '') if response is not None else ''
    try:
        delay = float(raw)
    except ValueError:
        try:
            delay = parsedate_to_datetime(raw).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            delay = 2 ** attempt
    # Never retry earlier than the server requested. Long waits become a job error.
    if delay > 300:
        raise GraphError('graph_retry_after_excesivo', 429)
    time.sleep(max(0, delay))


class Graph:
    def __init__(self, s, client=None):
        self.s = s
        self.http = client or httpx.Client(timeout=httpx.Timeout(s.timeout), follow_redirects=False, trust_env=False)
        self.token = None
        self.expires = 0
        self.site_id = None
        self.drive_id = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def access_token(self):
        if self.token and self.expires > time.time() + 60:
            return self.token
        url = f'https://login.microsoftonline.com/{self.s.tenant}/oauth2/v2.0/token'
        payload = {'client_id': self.s.client_id, 'scope': 'https://graph.microsoft.com/.default', 'grant_type': 'client_credentials'}
        if self.s.client_secret:
            payload['client_secret'] = self.s.client_secret
        else:
            try:
                cert = x509.load_pem_x509_certificate(Path(self.s.cert_path).read_bytes())
                key = serialization.load_pem_private_key(Path(self.s.key_path).read_bytes(), password=None)
                if cert.public_key().public_numbers() != key.public_key().public_numbers():
                    raise ValueError('key mismatch')
                now = int(time.time())
                thumb = base64.urlsafe_b64encode(cert.fingerprint(hashes.SHA256())).decode().rstrip('=')
                claims = {'aud': url, 'iss': self.s.client_id, 'sub': self.s.client_id, 'iat': now, 'nbf': now-30, 'exp': now+300, 'jti': str(uuid.uuid4())}
                payload['client_assertion'] = jwt.encode(claims, key, algorithm='PS256', headers={'x5t#S256': thumb})
                payload['client_assertion_type'] = 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer'
            except Exception:
                raise GraphError('certificado_o_clave_invalida', 401) from None
        r = self._request('POST', url, data=payload)
        if r.status_code != 200:
            raise GraphError('autenticacion_entra_fallida', r.status_code)
        try:
            body = r.json()
            self.token, self.expires = body['access_token'], time.time() + int(body['expires_in'])
        except (ValueError, KeyError, TypeError):
            raise GraphError('respuesta_entra_invalida') from None
        return self.token

    def _request(self, method, url, *, retry_network=True, retry_server=True, **kwargs):
        for attempt in range(self.s.retries + 1):
            try:
                r = self.http.request(method, url, **kwargs)
            except httpx.RequestError:
                if not retry_network or attempt == self.s.retries:
                    raise GraphError('conexion_graph_resultado_incierto' if method != 'GET' else 'conexion_graph_fallida') from None
                wait_for(None, attempt)
                continue
            if r.status_code == 429 or (retry_server and r.status_code in (500, 502, 503, 504)):
                if attempt < self.s.retries:
                    wait_for(r, attempt)
                    continue
            return r
        raise GraphError('reintentos_agotados')

    def call(self, method, path, *, expected=(200,), **kwargs):
        url = path if path.startswith('https://') else GRAPH + path
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.netloc != 'graph.microsoft.com' or not parsed.path.startswith('/v1.0/'):
            raise GraphError('url_graph_no_permitida')
        for auth_attempt in range(2):
            r = self._request(method, url, headers={'Authorization': 'Bearer ' + self.access_token()}, **kwargs)
            if r.status_code == 401 and auth_attempt == 0:
                self.token = None
                continue
            break
        if r.status_code not in expected:
            raise GraphError(f'graph_http_{r.status_code}', r.status_code)
        try:
            return r.json()
        except ValueError:
            raise GraphError('respuesta_graph_invalida') from None

    def pages(self, path):
        items, seen = [], set()
        while path:
            if path in seen or len(seen) >= 10000:
                raise GraphError('paginacion_graph_invalida')
            seen.add(path)
            page = self.call('GET', path)
            if not isinstance(page.get('value'), list):
                raise GraphError('respuesta_graph_invalida')
            items.extend(page['value'])
            path = page.get('@odata.nextLink')
        return items

    def connect(self):
        if self.s.site_id:
            site = self.call('GET', '/sites/' + enc(self.s.site_id))
        else:
            u = urlsplit(self.s.site_url)
            path = quote(unquote(u.path).rstrip('/'), safe='/')
            site = self.call('GET', f'/sites/{u.hostname}:{path}' if path else f'/sites/{u.hostname}')
        self.site_id = site['id']
        drives = self.pages(f'/sites/{enc(self.site_id)}/drives')
        if self.s.drive_id:
            matches = [d for d in drives if d['id'] == self.s.drive_id]
        else:
            matches = [d for d in drives if d['name'].casefold() == self.s.library.casefold()]
        if len(matches) != 1:
            raise GraphError('biblioteca_no_encontrada_o_ambigua')
        self.drive_id = matches[0]['id']
        root = self.call('GET', f'/drives/{enc(self.drive_id)}/root')
        root_id = root['id']
        for part in self.s.root_path:
            matches = [x for x in self.children(root_id) if x['name'].casefold() == part.casefold()]
            if len(matches) != 1 or 'folder' not in matches[0]:
                raise GraphError('carpeta_raiz_no_encontrada_o_ambigua')
            root_id = matches[0]['id']
        return root_id

    def children(self, parent):
        return self.pages(f'/drives/{enc(self.drive_id)}/items/{enc(parent)}/children?$select=id,name,folder,file,size,webUrl,createdDateTime,lastModifiedDateTime')

    def item(self, item_id):
        return self.call('GET', f'/drives/{enc(self.drive_id)}/items/{enc(item_id)}?$select=id,name,folder,file,size,webUrl,createdDateTime,lastModifiedDateTime,parentReference')

    def download(self, item_id):
        # Graph normally redirects to a short-lived private URL. Never return
        # that URL or the app token to the caller. Limit size and redirect hosts.
        path=f'{GRAPH}/drives/{enc(self.drive_id)}/items/{enc(item_id)}/content'
        headers={'Authorization':'Bearer '+self.access_token()}
        for _ in range(3):
            try:
                with self.http.stream('GET',path,headers=headers) as r:
                    if r.status_code in (301,302,303,307,308):
                        target=r.headers.get('location',''); u=urlsplit(target)
                        if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.sharepoint.com') or u.username or u.password or u.port:
                            raise GraphError('descarga_url_no_permitida')
                        path,headers=target,{}
                        continue
                    if r.status_code!=200:
                        raise GraphError(f'descarga_http_{r.status_code}',r.status_code)
                    data=bytearray()
                    for chunk in r.iter_bytes():
                        data.extend(chunk)
                        if len(data)>self.s.max_pdf:
                            raise GraphError('descarga_supera_limite')
                    if not data.startswith(b'%PDF-'):
                        raise GraphError('descarga_no_es_pdf')
                    return bytes(data)
            except httpx.RequestError:
                raise GraphError('descarga_no_disponible') from None
        raise GraphError('descarga_redirecciones_excesivas')

    def create_folder(self, parent, name):
        path = f'/drives/{enc(self.drive_id)}/items/{enc(parent)}/children'
        try:
            item = self.call('POST', path, expected=(201,), json={'name': name, 'folder': {}, '@microsoft.graph.conflictBehavior':'fail'})
            if 'folder' not in item or item['name'].casefold() != name.casefold():
                raise GraphError('carpeta_creada_no_coincide')
            return item
        except GraphError as e:
            if e.status != 409 and e.code != 'conexion_graph_resultado_incierto':
                raise
            matches = [x for x in self.children(parent) if x['name'].casefold() == name.casefold()]
            if len(matches) != 1 or 'folder' not in matches[0]:
                raise
            return matches[0]

    def upload(self, parent, filename, data):
        # One final fragment (<60 MiB), explicit conflict fail, never a replacing PUT.
        path = f'/drives/{enc(self.drive_id)}/items/{enc(parent)}:/{enc(filename)}:/createUploadSession'
        session = self.call('POST', path, expected=(200,201), json={'item': {'@microsoft.graph.conflictBehavior':'fail','name':filename}})
        url = session.get('uploadUrl','')
        if urlsplit(url).scheme != 'https' or not urlsplit(url).hostname:
            raise GraphError('upload_url_invalida')
        r = self._request('PUT', url, retry_network=False, retry_server=False, content=data,
                          headers={'Content-Length':str(len(data)), 'Content-Range':f'bytes 0-{len(data)-1}/{len(data)}'})
        if r.status_code != 201:
            # 200 can indicate replacement. It is not accepted as a successful new file.
            raise GraphError(f'carga_no_confirmada_http_{r.status_code}', r.status_code)
        try:
            body = r.json()
            if body.get('name','').casefold() != filename.casefold() or body.get('size') != len(data):
                raise ValueError('metadata mismatch')
            return body['id']
        except (ValueError, KeyError, TypeError):
            raise GraphError('carga_no_confirmada_metadatos') from None
