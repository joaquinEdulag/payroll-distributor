"""Persistent documentary catalogue. SharePoint is the source of the files;
SQLite stores references, explicit RH confirmations and an append-only audit.
No document is selected by period when more than one reference exists.
"""
import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit


def now():
    return datetime.now(timezone.utc).isoformat()


def fold(value):
    return "".join(c for c in unicodedata.normalize("NFD", str(value).casefold()) if not unicodedata.combining(c))


def sharepoint_url(value):
    """Accept only tenant SharePoint HTTPS links, never Graph download URLs."""
    try:
        u = urlsplit(value or '')
        if (u.scheme == 'https' and u.hostname and u.hostname.endswith('.sharepoint.com')
                and not u.username and not u.password and u.port is None):
            return value
    except ValueError:
        pass
    return None


class CatalogError(ValueError):
    pass


SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
 company TEXT NOT NULL, employee TEXT NOT NULL, name TEXT NOT NULL,
 employment TEXT NOT NULL DEFAULT 'unknown' CHECK(employment IN ('active','inactive','unknown')),
 source TEXT NOT NULL, folder_id TEXT, folder_url TEXT,
 PRIMARY KEY(company,employee));
CREATE TABLE IF NOT EXISTS receipts (
 id INTEGER PRIMARY KEY, company TEXT NOT NULL, employee TEXT NOT NULL,
 year INTEGER NOT NULL, week INTEGER NOT NULL, filename TEXT NOT NULL,
 drive_id TEXT NOT NULL, item_id TEXT NOT NULL, web_url TEXT, folder_url TEXT,
 available INTEGER NOT NULL DEFAULT 1, signature TEXT NOT NULL CHECK(signature IN ('pending','signed','unverified')),
 archived_at TEXT NOT NULL, indexed_at TEXT NOT NULL, last_seen TEXT NOT NULL,
 signed_at TEXT, signed_by TEXT, signed_name TEXT, modified_at TEXT,
 UNIQUE(drive_id,item_id), FOREIGN KEY(company,employee) REFERENCES employees(company,employee));
CREATE INDEX IF NOT EXISTS receipt_period ON receipts(company,year,week,employee,available);
CREATE TABLE IF NOT EXISTS periods (
 company TEXT NOT NULL, year INTEGER NOT NULL, week INTEGER NOT NULL,
 confirmed_at TEXT NOT NULL, confirmed_by TEXT NOT NULL,
 PRIMARY KEY(company,year,week));
CREATE TABLE IF NOT EXISTS expected_employees (
 company TEXT NOT NULL, year INTEGER NOT NULL, week INTEGER NOT NULL, employee TEXT NOT NULL,
 PRIMARY KEY(company,year,week,employee),
 FOREIGN KEY(company,year,week) REFERENCES periods(company,year,week),
 FOREIGN KEY(company,employee) REFERENCES employees(company,employee));
CREATE TABLE IF NOT EXISTS signature_history (
 id INTEGER PRIMARY KEY, receipt_id INTEGER NOT NULL REFERENCES receipts(id),
 previous TEXT NOT NULL, current TEXT NOT NULL, actor TEXT NOT NULL, actor_name TEXT NOT NULL,
 changed_at TEXT NOT NULL, note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
 id INTEGER PRIMARY KEY, event_key TEXT UNIQUE, event TEXT NOT NULL,
 actor TEXT NOT NULL, actor_name TEXT NOT NULL, created_at TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS review_issues (
 id TEXT PRIMARY KEY, source TEXT NOT NULL, reason TEXT NOT NULL, company TEXT,
 employee TEXT, year INTEGER, week INTEGER, detail TEXT NOT NULL,
 created_at TEXT NOT NULL, last_seen TEXT NOT NULL, resolved_at TEXT, resolved_by TEXT, resolution TEXT);
CREATE TABLE IF NOT EXISTS sync_runs (
 id TEXT PRIMARY KEY, finished_at TEXT NOT NULL, summary TEXT NOT NULL);
"""


class Catalog:
    def __init__(self, s):
        self.s = s
        s.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = s.data_dir / 'catalog.sqlite3'
        with closing(self.connect()) as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript(SCHEMA)
        with self.write() as c:
            # Absence from the current config is not evidence of termination.
            configured={(company,employee) for company,group in s.employees.items() for employee in group}
            for r in c.execute("SELECT company,employee FROM employees WHERE source='config'").fetchall():
                if tuple(r) not in configured:
                    c.execute("UPDATE employees SET source='retained',employment='unknown' WHERE company=? AND employee=?",tuple(r))
            for company, group in s.employees.items():
                for employee, record in group.items():
                    employment = str(record.get('estatus_laboral', record.get('estado', record.get('status', '')))).strip().casefold()
                    state = {'activo':'active','activa':'active','active':'active','baja':'inactive','inactivo':'inactive','inactive':'inactive'}.get(employment, 'unknown')
                    self._employee(c, company, employee, record['nombre'], state, 'config')

    def connect(self):
        c = sqlite3.connect(self.db, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        c.create_function('fold',1,fold,deterministic=True)
        return c

    @contextmanager
    def write(self):
        with closing(self.connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            yield c

    def query(self, sql, args=()):
        with closing(self.connect()) as c:
            return [dict(r) for r in c.execute(sql, args)]

    def _employee(self, c, company, employee, name, employment='unknown', source='sharepoint', folder=None):
        c.execute('''INSERT INTO employees(company,employee,name,employment,source,folder_id,folder_url)
          VALUES(?,?,?,?,?,?,?) ON CONFLICT(company,employee) DO UPDATE SET
          name=CASE WHEN excluded.source='config' OR employees.source!='config' THEN excluded.name ELSE employees.name END,
          employment=CASE WHEN excluded.source='config' THEN excluded.employment ELSE employees.employment END,
          source=CASE WHEN excluded.source='config' THEN 'config' ELSE employees.source END,
          folder_id=COALESCE(excluded.folder_id,employees.folder_id),folder_url=COALESCE(excluded.folder_url,employees.folder_url)''',
          (company,employee,name,employment,source,folder.get('id') if folder else None,sharepoint_url(folder.get('webUrl')) if folder else None))

    def _receipt(self, c, p, drive, item, folder, signature):
        if not drive or not item.get('id'):
            raise CatalogError('Referencia documental incompleta')
        old = c.execute('SELECT company,employee,year,week FROM receipts WHERE drive_id=? AND item_id=?',(drive,item['id'])).fetchone()
        if old and tuple(old) != p.identity:
            self._issue(c, 'catalog', 'documento_cambio_identidad', p.company,p.employee,p.year,p.week,
                        {'drive_id':drive,'item_id':item['id'],'filename':item['name'],'identity_previous':list(old)})
            # Never transfer a prior confirmation to a different employee/period.
            c.execute('UPDATE receipts SET available=0 WHERE drive_id=? AND item_id=?',(drive,item['id']))
            return False
        stamp = now()
        c.execute('''INSERT INTO receipts(company,employee,year,week,filename,drive_id,item_id,web_url,folder_url,
          signature,archived_at,indexed_at,last_seen,modified_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(drive_id,item_id) DO UPDATE SET filename=excluded.filename,
          web_url=COALESCE(excluded.web_url,receipts.web_url),folder_url=COALESCE(excluded.folder_url,receipts.folder_url),
          available=1,last_seen=excluded.last_seen,modified_at=COALESCE(excluded.modified_at,receipts.modified_at)''',
          (*p.identity,item['name'],drive,item['id'],sharepoint_url(item.get('webUrl')),sharepoint_url(folder.get('webUrl')) if folder else None,
           signature,item.get('createdDateTime') or stamp,stamp,stamp,item.get('lastModifiedDateTime')))
        return True

    def record_document(self, p, drive, item, employee_folder=None, year_folder=None, *, uploaded=False):
        with self.write() as c:
            record = self.s.employees.get(p.company,{}).get(p.employee,{})
            name = record.get('nombre') or p.employee
            # Existing configured employees keep their authoritative names/status.
            self._employee(c,p.company,p.employee,name,folder=employee_folder)
            return self._receipt(c,p,drive,item,year_folder,'pending' if uploaded else 'unverified')

    def _issue(self,c,source,reason,company=None,employee=None,year=None,week=None,detail=None):
        detail = json.dumps(detail or {},ensure_ascii=False,sort_keys=True)
        key = hashlib.sha256(json.dumps([source,reason,company,employee,year,week,detail]).encode()).hexdigest()
        stamp=now()
        c.execute('''INSERT INTO review_issues(id,source,reason,company,employee,year,week,detail,created_at,last_seen)
            VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen''',
            (key,source,reason,company,employee,year,week,detail,stamp,stamp))
        return key

    def issue(self, *args, **kwargs):
        with self.write() as c:
            return self._issue(c,*args,**kwargs)

    def _audit(self,c,event,actor,actor_name,detail,event_key=None):
        c.execute('INSERT OR IGNORE INTO audit(event_key,event,actor,actor_name,created_at,detail) VALUES(?,?,?,?,?,?)',
                  (event_key,event,actor,actor_name,now(),json.dumps(detail,ensure_ascii=False)))

    def audit(self,event,actor,actor_name,detail,event_key=None):
        with self.write() as c:
            self._audit(c,event,actor,actor_name,detail,event_key)

    def apply_sync(self, *, job_id, actor, actor_name, employees, documents, issues, scanned_companies, summary):
        # One transaction: a failed/partial traversal never invalidates the catalogue.
        with self.write() as c:
            for company in scanned_companies:
                c.execute('UPDATE receipts SET available=0 WHERE company=?',(company,))
                c.execute('UPDATE employees SET folder_id=NULL,folder_url=NULL WHERE company=?',(company,))
            for company,employee,name,folder in employees:
                self._employee(c,company,employee,name,folder=folder)
            for p,drive,item,folder in documents:
                self._receipt(c,p,drive,item,folder,'unverified')
            for issue in issues:
                self._issue(c,*issue)
            for row in c.execute('''SELECT company,employee,year,week,COUNT(*) n FROM receipts WHERE available=1
                     GROUP BY company,employee,year,week HAVING COUNT(*)>1''').fetchall():
                refs = [r[0] for r in c.execute('SELECT item_id FROM receipts WHERE company=? AND employee=? AND year=? AND week=? AND available=1 ORDER BY item_id',tuple(row)[:4])]
                self._issue(c,'sync','multiples_comprobantes',*tuple(row)[:4],{'item_ids':refs})
            c.execute('INSERT OR REPLACE INTO sync_runs VALUES(?,?,?)',(job_id,now(),json.dumps(summary)))
            self._audit(c,'sync_applied',actor,actor_name,summary,'sync:'+job_id)

    def resolve_issue(self, issue_id, actor, actor_name, note):
        with self.write() as c:
            row=c.execute('SELECT * FROM review_issues WHERE id=?',(issue_id,)).fetchone()
            if not row:
                raise CatalogError('Incidencia no encontrada')
            if row['resolved_at']:
                raise CatalogError('Incidencia ya cerrada')
            c.execute('UPDATE review_issues SET resolved_at=?,resolved_by=?,resolution=? WHERE id=?',(now(),actor,note,issue_id))
            self._audit(c,'review_resolved',actor,actor_name,{'id':issue_id,'note':note})

    def filter(self, company=None, year=None, week=None, employee=None, alias='r'):
        clauses, args = [], []
        for col,val in [('company',company),('year',year),('week',week),('employee',employee)]:
            if val is not None and val != '':
                clauses.append(f'{alias}.{col}=?'); args.append(val)
        return ' AND '.join(clauses) or '1=1', args

    def directory(self, company=None, employment=None, search='', limit=100, offset=0):
        conditions, args = ['1=1'], []
        if company:
            conditions.append('e.company=?');args.append(company)
        if employment:
            conditions.append('e.employment=?');args.append(employment)
        if search:
            conditions.append("(instr(fold(e.name),fold(?))>0 OR instr(e.employee,?)>0)");args.extend([search,search])
        where=' AND '.join(conditions)
        return self.query(f'''SELECT e.*,COUNT(r.id) total,
            COALESCE(SUM(r.signature='signed'),0) signed,COALESCE(SUM(r.signature='pending'),0) pending,
            COALESCE(SUM(r.signature='unverified'),0) unverified
            FROM employees e LEFT JOIN receipts r ON r.company=e.company AND r.employee=e.employee AND r.available=1
            WHERE {where} GROUP BY e.company,e.employee ORDER BY e.company,e.name,e.employee LIMIT ? OFFSET ?''',(*args,limit,offset))

    def receipt_list(self, company=None, year=None, week=None, employee=None, status=None, limit=200, offset=0, include_missing=False):
        where,args=self.filter(company,year,week,employee)
        if status:
            where+=' AND r.signature=?';args.append(status)
        if not include_missing:
            where+=' AND r.available=1'
        return self.query(f'''SELECT r.*,e.name employee_name,e.employment,
          (SELECT COUNT(*) FROM receipts x WHERE x.company=r.company AND x.employee=r.employee AND x.year=r.year AND x.week=r.week AND x.available=1) period_count
          FROM receipts r JOIN employees e USING(company,employee) WHERE {where}
          ORDER BY r.year DESC,r.week DESC,e.name,r.filename,r.id LIMIT ? OFFSET ?''',(*args,limit,offset))

    def receipt(self, receipt_id):
        rows=self.query('SELECT * FROM receipts WHERE id=?',(receipt_id,))
        return rows[0] if rows else None

    def set_signature(self, receipt_id, state, actor, actor_name, note, expected_state):
        with self.write() as c:
            r=c.execute('SELECT * FROM receipts WHERE id=?',(receipt_id,)).fetchone()
            if not r or not r['available']:
                raise CatalogError('Documento no disponible; sincroniza y revisa')
            if r['signature'] != expected_state:
                raise CatalogError('El estado cambio; actualiza la vista')
            if state == r['signature']:
                return dict(r)
            if state != 'signed' and not note.strip():
                raise CatalogError('Indica el motivo de la correccion')
            stamp=now()
            c.execute('UPDATE receipts SET signature=?,signed_at=?,signed_by=?,signed_name=? WHERE id=?',
                      (state,stamp if state=='signed' else None,actor if state=='signed' else None,actor_name if state=='signed' else None,receipt_id))
            c.execute('INSERT INTO signature_history(receipt_id,previous,current,actor,actor_name,changed_at,note) VALUES(?,?,?,?,?,?,?)',
                      (receipt_id,r['signature'],state,actor,actor_name,stamp,note))
            self._audit(c,'signature_changed',actor,actor_name,{'receipt_id':receipt_id,'previous':r['signature'],'current':state,'note':note})
            return dict(c.execute('SELECT * FROM receipts WHERE id=?',(receipt_id,)).fetchone())

    def set_roster(self, company, year, week, employees, actor, actor_name):
        ids=sorted(set(employees))
        with self.write() as c:
            known={r[0] for r in c.execute('SELECT employee FROM employees WHERE company=?',(company,))}
            unknown=set(ids)-known
            if unknown:
                raise CatalogError('Empleados no encontrados: '+', '.join(sorted(unknown)[:20]))
            before=[r[0] for r in c.execute('SELECT employee FROM expected_employees WHERE company=? AND year=? AND week=? ORDER BY employee',(company,year,week))]
            c.execute('INSERT INTO periods VALUES(?,?,?,?,?) ON CONFLICT(company,year,week) DO UPDATE SET confirmed_at=excluded.confirmed_at,confirmed_by=excluded.confirmed_by',(company,year,week,now(),actor))
            c.execute('DELETE FROM expected_employees WHERE company=? AND year=? AND week=?',(company,year,week))
            c.executemany('INSERT INTO expected_employees VALUES(?,?,?,?)',[(company,year,week,e) for e in ids])
            self._audit(c,'roster_confirmed',actor,actor_name,{'company':company,'year':year,'week':week,'before':before,'after':ids})
        return self.roster(company,year,week)

    def roster(self,company,year,week):
        p=self.query('SELECT * FROM periods WHERE company=? AND year=? AND week=?',(company,year,week))
        ids=self.query('SELECT employee FROM expected_employees WHERE company=? AND year=? AND week=? ORDER BY employee',(company,year,week))
        return {'confirmed':bool(p),'period':p[0] if p else None,'employees':[x['employee'] for x in ids]}

    def missing(self,company=None,year=None,week=None,limit=200,offset=0):
        where,args=self.filter(company,year,week,alias='x')
        return self.query(f'''SELECT x.*,e.name employee_name,
          EXISTS(SELECT 1 FROM review_issues i WHERE i.resolved_at IS NULL AND i.company=x.company
            AND (i.employee IS NULL OR i.employee=x.employee) AND (i.year IS NULL OR i.year=x.year)
            AND (i.week IS NULL OR i.week=x.week)) needs_review
          FROM expected_employees x JOIN employees e USING(company,employee) WHERE {where}
          AND NOT EXISTS(SELECT 1 FROM receipts r WHERE r.company=x.company AND r.employee=x.employee
            AND r.year=x.year AND r.week=x.week AND r.available=1)
          ORDER BY x.year DESC,x.week DESC,e.name LIMIT ? OFFSET ?''',(*args,limit,offset))

    def dashboard(self,company=None,year=None,week=None):
        where,args=self.filter(company,year,week)
        counts=self.query(f'''SELECT COUNT(*) total,COALESCE(SUM(signature='signed'),0) signed,
          COALESCE(SUM(signature='pending'),0) pending,COALESCE(SUM(signature='unverified'),0) unverified
          FROM receipts r WHERE {where} AND available=1''',args)[0]
        ew,ea=self.filter(company,year,week,alias='x')
        roster=self.query(f'SELECT COUNT(*) n FROM periods x WHERE {ew}',ea)[0]['n']
        missing=self.query(f'''SELECT COUNT(*) n FROM expected_employees x WHERE {ew}
            AND NOT EXISTS(SELECT 1 FROM receipts r WHERE r.company=x.company AND r.employee=x.employee AND r.year=x.year AND r.week=x.week AND r.available=1)''',ea)[0]['n']
        multi=self.query(f'''SELECT COUNT(*) n FROM (SELECT 1 FROM receipts r WHERE {where} AND available=1
             GROUP BY company,employee,year,week HAVING COUNT(*)>1)''',args)[0]['n']
        # Include unclassified issues whose unknown period could overlap the filter.
        ic=['resolved_at IS NULL']; ia=[]
        for col,val in [('company',company),('year',year),('week',week)]:
            if val is not None and val!='':
                ic.append(f'({col}=? OR {col} IS NULL)');ia.append(val)
        reviews=self.query('SELECT COUNT(*) n FROM review_issues WHERE '+' AND '.join(ic),ia)[0]['n']
        sync=self.query('SELECT finished_at,summary FROM sync_runs ORDER BY finished_at DESC LIMIT 1')
        return {**counts,'missing':missing if roster else None,'confirmed_rosters':roster,'multiple_periods':multi,'open_reviews':reviews,
                'completion':round(100*counts['signed']/counts['total'],1) if counts['total'] else None,
                'last_sync':sync[0]['finished_at'] if sync else None,'last_sync_summary':json.loads(sync[0]['summary']) if sync else None}

    def issues(self,open_only=True,limit=100,offset=0):
        where='WHERE resolved_at IS NULL' if open_only else ''
        rows=self.query(f'SELECT * FROM review_issues {where} ORDER BY last_seen DESC,id LIMIT ? OFFSET ?',(limit,offset))
        for r in rows:r['detail']=json.loads(r['detail'])
        return rows

    def events(self,limit=100,offset=0):
        rows=self.query('SELECT * FROM audit ORDER BY id DESC LIMIT ? OFFSET ?',(limit,offset))
        for r in rows:r['detail']=json.loads(r['detail'])
        return rows
