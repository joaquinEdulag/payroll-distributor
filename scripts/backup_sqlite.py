"""Executed via stdin inside the existing container; gzip tar is stdout.
Use SQLite backup API (WAL-safe), not raw copying a live database.
"""
import os
import sqlite3
import sys
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path

root = Path(os.environ.get('DATA_DIR', '/data'))
with tempfile.TemporaryDirectory(dir=root/'tmp') as tmp:
    files=[]
    for name in ('jobs.sqlite3','catalog.sqlite3'):
        source=root/name
        if not source.is_file():
            if name=='jobs.sqlite3':
                raise RuntimeError('jobs.sqlite3 ausente')
            continue
        dest=Path(tmp)/name
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise RuntimeError('SQLite quick_check fallo')
        files.append(dest)
    with tarfile.open(fileobj=sys.stdout.buffer,mode='w|gz') as archive:
        for path in files:
            archive.add(path,arcname=path.name)
