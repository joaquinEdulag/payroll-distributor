"""Single-tenant Entra OIDC for human operators; shared key is dev-only.
The Graph application identity is never used as an operator identity.
"""
import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

SESSION='__Host-payroll-session'
FLOW='__Host-payroll-flow'
ROLES={'Payroll.Systems':'systems','Payroll.HR':'hr','Payroll.Read':'read'}


@dataclass(frozen=True)
class Actor:
    id: str
    name: str
    role: str

    @property
    def can_write(self):
        return self.role in ('systems','hr','development')


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Auth:
    def __init__(self,s):
        self.s=s
        self.db=s.data_dir/'auth.sqlite3'
        self.issuer=f'https://login.microsoftonline.com/{s.tenant}/v2.0'
        self.authority=f'https://login.microsoftonline.com/{s.tenant}/oauth2/v2.0'
        self.keys=jwt.PyJWKClient(f'https://login.microsoftonline.com/{s.tenant}/discovery/v2.0/keys',timeout=10)
        if s.auth_mode=='entra':
            with closing(self.connect()) as c,c:
                c.executescript('''CREATE TABLE IF NOT EXISTS flows(state TEXT PRIMARY KEY,nonce TEXT NOT NULL,verifier TEXT NOT NULL,expires INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,actor TEXT NOT NULL,name TEXT NOT NULL,role TEXT NOT NULL,expires INTEGER NOT NULL);''')

    def connect(self):
        return sqlite3.connect(self.db,timeout=10)

    def cleanup(self,c):
        for table in ('flows','sessions'):
            c.execute(f'DELETE FROM {table} WHERE expires<=?',(int(time.time()),))

    def authenticate(self,request,credentials=None):
        if self.s.auth_mode=='key':
            if credentials and hmac.compare_digest(credentials.credentials.encode(),self.s.api_key.encode()):
                return Actor('shared-api-key','Clave compartida (pruebas)','development')
            raise HTTPException(401,'Autenticacion requerida',headers={'WWW-Authenticate':'Bearer'})
        token=request.cookies.get(SESSION,'')
        if not token or len(token)>256:
            raise HTTPException(401,'Inicia sesion con Microsoft')
        with closing(self.connect()) as c:
            row=c.execute('SELECT actor,name,role FROM sessions WHERE token=? AND expires>?',(digest(token),int(time.time()))).fetchone()
        if not row or row[2] not in ROLES.values():
            raise HTTPException(401,'Sesion vencida; inicia sesion')
        if request.method not in ('GET','HEAD','OPTIONS'):
            if request.headers.get('X-Payroll-Request')!='1' or request.headers.get('Origin',self.s.public_url)!=self.s.public_url:
                raise HTTPException(403,'Peticion de origen no autorizado')
        return Actor(*row)

    def login(self):
        if self.s.auth_mode!='entra':
            raise HTTPException(404,'Entra no habilitado')
        state,nonce,verifier=(secrets.token_urlsafe(48) for _ in range(3))
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        with closing(self.connect()) as c,c:
            self.cleanup(c)
            c.execute('INSERT INTO flows VALUES(?,?,?,?)',(digest(state),nonce,verifier,int(time.time())+600))
        params={'client_id':self.s.ui_client_id,'response_type':'code','response_mode':'query',
                'redirect_uri':self.s.public_url+'/auth/callback','scope':'openid profile',
                'state':state,'nonce':nonce,'code_challenge':challenge,'code_challenge_method':'S256'}
        r=RedirectResponse(self.authority+'/authorize?'+urlencode(params),status_code=303)
        r.set_cookie(FLOW,state,max_age=600,secure=True,httponly=True,samesite='lax',path='/')
        return r

    def exchange(self,code,verifier,nonce):
        with httpx.Client(timeout=20,follow_redirects=False,trust_env=False) as h:
            r=h.post(self.authority+'/token',data={'grant_type':'authorization_code','client_id':self.s.ui_client_id,
                'client_secret':self.s.ui_client_secret,'redirect_uri':self.s.public_url+'/auth/callback','code':code,'code_verifier':verifier})
            r.raise_for_status()
            raw=r.json()['id_token']
        key=self.keys.get_signing_key_from_jwt(raw).key
        claims=jwt.decode(raw,key,algorithms=['RS256'],audience=self.s.ui_client_id,issuer=self.issuer,
                          options={'require':['exp','iat','iss','aud','nonce','tid','oid','sub']},leeway=30)
        if claims['tid']!=self.s.tenant or not hmac.compare_digest(claims['nonce'],nonce):
            raise ValueError('claims')
        oid=str(UUID(claims['oid']))
        roles=claims.get('roles',[])
        if not isinstance(roles,list):
            raise ValueError('roles')
        role=next((role for claim,role in ROLES.items() if claim in roles),None)
        if not role:
            raise PermissionError('role')
        name=str(claims.get('name') or claims.get('preferred_username') or oid)[:200]
        return Actor(f'{self.s.tenant}:{oid}',name,role),min(int(claims['exp']),int(time.time())+self.s.session_hours*3600)

    def callback(self,request):
        if self.s.auth_mode!='entra':
            raise HTTPException(404,'Entra no habilitado')
        state=request.query_params.get('state',''); cookie=request.cookies.get(FLOW,''); code=request.query_params.get('code','')
        if not state or not cookie or not code or len(state)>256 or not hmac.compare_digest(state,cookie):
            raise HTTPException(400,'Inicio de sesion no valido; vuelve a iniciar')
        with closing(self.connect()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            flow=c.execute('SELECT nonce,verifier FROM flows WHERE state=? AND expires>?',(digest(state),int(time.time()))).fetchone()
            c.execute('DELETE FROM flows WHERE state=?',(digest(state),))
        if not flow:
            raise HTTPException(400,'Inicio de sesion vencido')
        try:
            actor,expires=self.exchange(code,flow[1],flow[0])
        except PermissionError:
            raise HTTPException(403,'No tienes un rol autorizado de Payroll') from None
        except Exception:
            raise HTTPException(401,'No fue posible validar la sesion Microsoft') from None
        token=secrets.token_urlsafe(48)
        with closing(self.connect()) as c,c:
            self.cleanup(c)
            old=request.cookies.get(SESSION,'')
            if old:
                c.execute('DELETE FROM sessions WHERE token=?',(digest(old),))
            c.execute('INSERT INTO sessions VALUES(?,?,?,?,?)',(digest(token),actor.id,actor.name,actor.role,expires))
        response=RedirectResponse('/',status_code=303)
        response.delete_cookie(FLOW,path='/',secure=True,httponly=True,samesite='lax')
        response.set_cookie(SESSION,token,max_age=max(0,expires-int(time.time())),secure=True,httponly=True,samesite='lax',path='/')
        return response

    def logout(self,request):
        from fastapi.responses import JSONResponse
        if self.s.auth_mode=='entra':
            with closing(self.connect()) as c,c:
                c.execute('DELETE FROM sessions WHERE token=?',(digest(request.cookies.get(SESSION,'')),))
        r=JSONResponse({'status':'ok'})
        r.delete_cookie(SESSION,path='/',secure=True,httponly=True,samesite='lax')
        return r
