import io
import json
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfWriter
from app.config import Settings, DEFAULT_COMPANIES


@pytest.fixture
def settings(tmp_path):
    return Settings('a'*64,'00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000002','secret','','','https://example.sharepoint.com/sites/RRHH','','','Documentos',('Recibos de Nominas',),DEFAULT_COMPANIES,{'8100':{'296':{'nombre':'Persona Demo'},'295':{'nombre':'Otra Persona'}},'1137':{'001':{'nombre':'Persona P'}},'5106':{'001':{'nombre':'Persona T'}}},json.loads((Path(__file__).parents[1]/'config/patterns.json').read_text()),tmp_path/'data',dry_run=False)


@pytest.fixture
def pdf():
    b=io.BytesIO(); w=PdfWriter(); w.add_blank_page(width=100,height=100); w.write(b); return b.getvalue()


@pytest.fixture
def make_zip(tmp_path):
    def make(entries):
        path=tmp_path/'test.zip'
        with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
            for name,data in entries:
                z.writestr(name,data)
        return path
    return make


class FakeGraph:
    def __init__(self):
        self.tree={'root':[]}; self.uploads=[]; self.folders=[]; self.drive_id='drive-test'
        for name in ('edu','pent','teq'):
            self.create_folder('root',name)
        self.folders=[]
    def connect(self): return 'root'
    def children(self,parent): return list(self.tree[parent])
    def create_folder(self,parent,name):
        new={'id':str(len(self.tree)),'name':name,'folder':{},'webUrl':'https://example.sharepoint.com/folders/'+str(len(self.tree))}
        self.tree[new['id']]=[]; self.tree[parent].append(new); self.folders.append(name); return new
    def upload(self,parent,name,data):
        assert name not in [x['name'] for x in self.tree[parent]]
        new={'id':'f'+str(len(self.uploads)), 'name':name,'file':{},'webUrl':'https://example.sharepoint.com/files/f'+str(len(self.uploads))}
        self.tree[parent].append(new); self.uploads.append((parent,name,data)); return new['id']
    def item(self,item_id): return next(x for group in self.tree.values() for x in group if x['id']==item_id)
    def __enter__(self): return self
    def __exit__(self,*args): pass


@pytest.fixture
def graph(): return FakeGraph()
