from .locking import try_lock
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .archive import ArchiveError
from .catalog import Catalog
from .sync import synchronize
from .graph import Graph, GraphError
from .processor import Processor

LOG = logging.getLogger('payroll.jobs')


def now():
    return datetime.now(timezone.utc).isoformat()


class QueueFull(Exception):
    pass


class Store:
    def __init__(self, s):
        self.s = s
        self.dir = s.data_dir
        self.spool = self.dir / 'spool'
        self.spool.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.dir / 'tmp').mkdir(exist_ok=True, mode=0o700)
        self.db = self.dir / 'jobs.sqlite3'
        with closing(self.connect()) as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, preview INTEGER NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT,
                finished_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                processed INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
                report TEXT, error TEXT)''')
            conn.execute('''CREATE TABLE IF NOT EXISTS uncertain_periods (
                period TEXT PRIMARY KEY, job_id TEXT NOT NULL, created_at TEXT NOT NULL)''')
            columns={r['name'] for r in conn.execute('PRAGMA table_info(jobs)')}
            for name,definition in [('kind',"TEXT NOT NULL DEFAULT 'import'"),('actor',"TEXT NOT NULL DEFAULT 'legacy'"),('actor_name',"TEXT NOT NULL DEFAULT 'Operador anterior'")]:
                if name not in columns:
                    conn.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
            conn.commit()
        self.catalog=Catalog(s)

    def connect(self):
        conn = sqlite3.connect(self.db, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def execute(self, sql, args=()):
        with closing(self.connect()) as conn, conn:
            conn.execute(sql,args)

    def pending(self):
        with closing(self.connect()) as conn:
            return conn.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]

    def enqueue(self, job_id, filename, preview, temporary, actor="legacy", actor_name="Operador anterior"):
        destination = self.spool / (job_id + '.zip')
        with closing(self.connect()) as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= self.s.max_pending:
                conn.rollback()
                raise QueueFull
            temporary.replace(destination)
            try:
                conn.execute('INSERT INTO jobs(id,filename,preview,status,created_at,actor,actor_name) VALUES(?,?,?,?,?,?,?)',
                             (job_id,filename,int(preview),'queued',now(),actor,actor_name))
                conn.commit()
            except Exception:
                destination.unlink(missing_ok=True)
                raise

    def enqueue_sync(self,job_id,actor,actor_name):
        with closing(self.connect()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]>=self.s.max_pending:
                raise QueueFull
            if c.execute("SELECT 1 FROM jobs WHERE kind='sync' AND status IN ('queued','running')").fetchone():
                raise QueueFull
            c.execute("INSERT INTO jobs(id,filename,preview,status,created_at,kind,actor,actor_name) VALUES(?,?,0,'queued',?,'sync',?,?)",
                      (job_id,'Sincronizacion SharePoint',now(),actor,actor_name))

    def list_jobs(self,limit=100,offset=0):
        with closing(self.connect()) as c:
            rows=c.execute('SELECT id FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?',(limit,offset)).fetchall()
        return [job for r in rows if (job:=self.get(r['id']))]

    def get(self, job_id, include_report=False):
        with closing(self.connect()) as conn:
            result = conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
        if result is None:
            return None
        data = dict(result)
        data['preview'] = bool(data['preview'])
        report = data.pop('report')
        if report:
            parsed = json.loads(report)
            data['summary'] = parsed.get('summary',{})
            if include_report:
                data['report'] = parsed
        return data

    def claim(self):
        with closing(self.connect()) as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
            if row:
                conn.execute("UPDATE jobs SET status='running',started_at=?,attempts=attempts+1,processed=0,total=0 WHERE id=?", (now(),row['id']))
            conn.commit()
            return dict(row) if row else None

    def recover(self):
        self.execute("UPDATE jobs SET status='queued' WHERE status='running'")

    def progress(self, job_id, done, total):
        self.execute('UPDATE jobs SET processed=?,total=? WHERE id=?',(done,total,job_id))

    def finish(self, job_id, status, report=None, error=None):
        job=self.get(job_id)
        if job:
            self.catalog.audit(job['kind']+'_finished',job['actor'],job['actor_name'],
                               {'job_id':job_id,'filename':job['filename'],'preview':job['preview'],'status':status,
                                'summary':(report or {}).get('summary',{}),'error':error,
                                'issues':[ {k:v for k,v in r.items() if k in ('file','company','employee','year','week','status','reason','metadata_warning','review_reason')} for r in (report or {}).get('files',[]) if r.get('status') in ('rejected','error','review') or r.get('metadata_warning') or r.get('review_reason')]},
                                'finish:'+job_id+':'+str(job['attempts']))
        self.execute('UPDATE jobs SET status=?,finished_at=?,report=?,error=? WHERE id=?',
                     (status,now(),json.dumps(report,ensure_ascii=False) if report is not None else None,error,job_id))
        (self.spool / (job_id+'.zip')).unlink(missing_ok=True)

    @staticmethod
    def period_key(identity):
        return ':'.join(map(str, identity))

    def uncertain(self, identity):
        with closing(self.connect()) as conn:
            return conn.execute('SELECT 1 FROM uncertain_periods WHERE period=?',(self.period_key(identity),)).fetchone() is not None

    def reserve_period(self, identity, job_id):
        self.execute('INSERT INTO uncertain_periods(period,job_id,created_at) VALUES(?,?,?)', (self.period_key(identity),job_id,now()))

    def clear_period(self, identity):
        self.execute('DELETE FROM uncertain_periods WHERE period=?',(self.period_key(identity),))

    def list_uncertain(self):
        with closing(self.connect()) as conn:
            return [dict(row) for row in conn.execute('SELECT * FROM uncertain_periods ORDER BY created_at')]

    def cleanup(self):
        with closing(self.connect()) as conn:
            rows = conn.execute('SELECT id,status FROM jobs').fetchall()
        status = {r['id']:r['status'] for r in rows}
        for f in self.spool.glob('*.zip'):
            state = status.get(f.stem)
            if state in ('completed','completed_with_errors','failed') or (state is None and time.time()-f.stat().st_mtime > 86400):
                f.unlink(missing_ok=True)
        for f in self.spool.glob('*.part'):
            if time.time()-f.stat().st_mtime > 86400:
                f.unlink(missing_ok=True)
        cutoff = datetime.fromtimestamp(time.time()-self.s.retention_days*86400,timezone.utc).isoformat()
        self.execute('DELETE FROM jobs WHERE finished_at < ?',(cutoff,))


class Worker:
    def __init__(self, store, graph_factory=Graph):
        self.store, self.graph_factory = store, graph_factory
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run,name='payroll-worker',daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=10)

    def run(self):
        # One worker per shared local Docker volume, including across restarts.
        with (self.store.dir/'worker.lock').open('a+b') as lock:
            while not self.stop_event.is_set():
                try:
                    try_lock(lock)
                    break
                except BlockingIOError:
                    self.stop_event.wait(1)
            else:
                return
            self.store.recover()
            cleanup_at = 0
            while not self.stop_event.is_set():
                if time.monotonic() >= cleanup_at:
                    self.store.cleanup()
                    cleanup_at = time.monotonic()+3600
                job = self.store.claim()
                if not job:
                    self.stop_event.wait(0.5)
                    continue
                self.process(job)

    def process(self, job):
        job_id = job['id']
        try:
            with self.graph_factory(self.store.s) as graph:
                progress=lambda done,total:self.store.progress(job_id,done,total)
                if job['kind']=='sync':
                    report=synchronize(self.store.s,graph,self.store.catalog,job,progress)
                    status='completed_with_errors' if any(report['summary'].get(k) for k in ('issues','multiple_periods')) else 'completed'
                else:
                    preview = bool(job['preview']) or self.store.s.dry_run
                    report = Processor(self.store.s,graph,preview,guard=self.store,job_id=job_id,catalog=self.store.catalog).process(self.store.spool/(job_id+'.zip'),progress)
                    status = 'completed_with_errors' if any(report['summary'].get(k) for k in ('error','rejected','review')) or any(r.get('review_reason') or r.get('metadata_warning') for r in report['files']) else 'completed'
                report['attempt'] = job['attempts']+1
                self.store.finish(job_id,status,report)
        except (ArchiveError, GraphError) as e:
            self.store.finish(job_id,'failed',error=str(e))
        except Exception as e:
            # Avoid logging confidential filenames, tokens, URLs or document contents.
            LOG.error('Job %s fallo (%s)',job_id,type(e).__name__)
            self.store.finish(job_id,'failed',error='error_interno')
