import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

MIB = 1024 * 1024
DEFAULT_COMPANIES = {'1137': {'name': 'Pentagono', 'folder': 'pent'}, '5106': {'name': 'Tequilera', 'folder': 'teq'}, '8100': {'name': 'Edulag', 'folder': 'edu'}}


def segment(s: str) -> str:
    if not isinstance(s, str) or not s or s != s.strip() or len(s) > 200 or s.endswith('.') or s in ('.', '..') or re.search(r'["*:<>?/\\|\x00-\x1f\x7f]', s) or s.casefold() in ('forms', 'desktop.ini', '.lock') or s.casefold().startswith('~$') or '_vti_' in s.casefold():
        raise ValueError('Nombre de carpeta/archivo no permitido')
    return s


def env_bool(key, default):
    v = os.getenv(key, str(default)).lower()
    if v not in ('true', 'false', '1', '0'):
        raise ValueError(f'{key}: usar true/false')
    return v in ('true', '1')


def env_int(key, default, lo, hi):
    n = int(os.getenv(key, str(default)))
    if not lo <= n <= hi:
        raise ValueError(f'{key}: fuera de rango ({lo}..{hi})')
    return n


def load_json(inline, path):
    raw = os.getenv(inline, '').strip()
    return json.loads(raw) if raw else json.loads(Path(path).read_text(encoding='utf-8-sig'))


@dataclass
class Settings:
    api_key: str
    tenant: str
    client_id: str
    client_secret: str
    cert_path: str
    key_path: str
    site_url: str
    site_id: str
    drive_id: str
    library: str
    root_path: tuple
    companies: dict
    employees: dict
    patterns: list
    data_dir: Path
    max_zip: int = 500 * MIB
    max_expanded: int = 2000 * MIB
    max_pdf: int = 20 * MIB
    max_files: int = 10000
    max_ratio: int = 300
    max_pending: int = 5
    timeout: int = 60
    retries: int = 4
    retention_days: int = 30
    dry_run: bool = True
    preserve_name: bool = True
    create_company: bool = False
    strict_existing: bool = True
    min_year: int = 1900
    max_year: int = 2100
    min_week: int = 1
    max_week: int = 53
    max_sync_items: int = 250000
    auth_mode: str = "key"
    ui_client_id: str = ""
    ui_client_secret: str = ""
    public_url: str = ""
    session_hours: int = 8

    @classmethod
    def from_env(cls):
        api_key = os.getenv('API_KEY', '')
        auth_mode = os.getenv('AUTH_MODE', 'key').lower()
        if auth_mode not in ('key','entra'):
            raise ValueError('AUTH_MODE debe ser key o entra')
        if auth_mode == 'key' and (len(api_key) < 32 or api_key.startswith('CHANGE_ME')):
            raise ValueError('API_KEY: generar un valor aleatorio de al menos 32 caracteres')
        tenant = str(UUID(os.environ['AZURE_TENANT_ID']))
        client = str(UUID(os.environ['AZURE_CLIENT_ID']))
        secret = os.getenv('AZURE_CLIENT_SECRET', '')
        cert, key = os.getenv('AZURE_CERT_PATH', ''), os.getenv('AZURE_KEY_PATH', '')
        if bool(cert) != bool(key) or bool(secret) == bool(cert):
            raise ValueError('Configurar secreto O certificado + clave, no ambos')
        site_url = os.getenv('SHAREPOINT_SITE_URL', '').rstrip('/')
        site_id = os.getenv('SHAREPOINT_SITE_ID', '').strip()
        if not (site_url or site_id):
            raise ValueError('SHAREPOINT_SITE_URL o SHAREPOINT_SITE_ID requerido')
        if site_url:
            u = urlsplit(site_url)
            if u.scheme != 'https' or not u.hostname or not u.hostname.endswith('.sharepoint.com') or u.username or u.password or u.port or u.query or u.fragment or '/Forms/' in u.path or '/_layouts/' in u.path:
                raise ValueError('SHAREPOINT_SITE_URL debe ser la URL base HTTPS del sitio (nube publica)')
        root = tuple(segment(x) for x in os.getenv('SHAREPOINT_ROOT_PATH', 'Recibos de Nominas').split('/'))
        companies = json.loads(os.getenv('COMPANIES_JSON', json.dumps(DEFAULT_COMPANIES)))
        if not isinstance(companies, dict) or not companies:
            raise ValueError('COMPANIES_JSON vacio')
        folders = set()
        for code, company in companies.items():
            if not re.fullmatch(r'[0-9]+', code) or not isinstance(company, dict) or not isinstance(company.get('name'), str) or not company['name'].strip():
                raise ValueError('Empresa invalida')
            folder = segment(company['folder']).casefold()
            if folder in folders:
                raise ValueError('Dos empresas usan la misma carpeta')
            folders.add(folder)
        employees = load_json('EMPLOYEES_JSON', os.getenv('EMPLOYEES_JSON_PATH', 'config/employees.json'))
        if not isinstance(employees, dict):
            raise ValueError('Catalogo debe ser objeto JSON')
        for c, group in employees.items():
            if c not in companies or not isinstance(group, dict):
                raise ValueError('Empresa desconocida en catalogo')
            for e, record in group.items():
                if not re.fullmatch(r'[0-9]+', e) or not isinstance(record, dict) or not isinstance(record.get('nombre'), str):
                    raise ValueError('Empleado invalido en catalogo')
                if not record['nombre'].strip():
                    raise ValueError('Nombre de empleado vacio')
                segment(f'{e} - {record["nombre"]}')
        patterns = load_json('PAYROLL_PATTERNS_JSON', os.getenv('PAYROLL_PATTERNS_PATH', 'config/patterns.json'))
        s = cls(api_key, tenant, client, secret, cert, key, site_url, site_id,
                os.getenv('SHAREPOINT_DRIVE_ID', '').strip(), os.getenv('SHAREPOINT_LIBRARY_NAME', 'Documentos'),
                root, companies, employees, patterns, Path(os.getenv('DATA_DIR', 'data')),
                max_zip=env_int('MAX_ZIP_SIZE_MB',500,1,5000)*MIB,
                max_expanded=env_int('MAX_EXTRACTED_SIZE_MB',2000,1,20000)*MIB,
                max_pdf=env_int('MAX_PDF_SIZE_MB',20,1,50)*MIB,
                max_files=env_int('MAX_FILES_PER_ZIP',10000,1,100000), max_ratio=env_int('MAX_COMPRESSION_RATIO',300,1,10000),
                max_pending=env_int('MAX_PENDING_JOBS',5,1,100), timeout=env_int('REQUEST_TIMEOUT_SECONDS',60,5,600),
                retries=env_int('MAX_RETRIES',4,0,10), retention_days=env_int('REPORT_RETENTION_DAYS',30,1,3650),
                dry_run=env_bool('DRY_RUN',True), preserve_name=env_bool('PRESERVE_ORIGINAL_FILENAME',True),
                create_company=env_bool('CREATE_COMPANY_FOLDER',False), strict_existing=env_bool('STRICT_EXISTING_PDFS',True),
                min_year=env_int('MIN_YEAR',1900,1,9999),max_year=env_int('MAX_YEAR',2100,1,9999),
                min_week=env_int('MIN_WEEK',1,1,53),max_week=env_int('MAX_WEEK',53,1,53),
                max_sync_items=env_int('MAX_SYNC_ITEMS',250000,1,2000000),auth_mode=auth_mode,
                ui_client_id=os.getenv('ENTRA_UI_CLIENT_ID',''),ui_client_secret=os.getenv('ENTRA_UI_CLIENT_SECRET',''),
                public_url=os.getenv('APP_PUBLIC_URL','').rstrip('/'),session_hours=env_int('SESSION_HOURS',8,1,24))
        if auth_mode == 'entra':
            s.ui_client_id=str(UUID(s.ui_client_id))
            u=urlsplit(s.public_url)
            if not s.ui_client_secret or s.ui_client_id==s.client_id or u.scheme!='https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
                raise ValueError('Entra UI: app separada, secreto y APP_PUBLIC_URL HTTPS sin ruta requeridos')
        if s.min_year > s.max_year or s.min_week > s.max_week or s.max_pdf > s.max_expanded:
            raise ValueError('Rangos de configuracion invalidos')
        if not s.drive_id and not s.library.strip():
            raise ValueError('Indicar ID o nombre de biblioteca')
        return s
