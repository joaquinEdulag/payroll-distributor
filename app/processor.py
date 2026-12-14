import collections
import hashlib
import zipfile
from dataclasses import asdict
from pathlib import PurePosixPath

from .archive import ArchiveError, inspect_zip, read_pdf
from .config import segment
from .graph import GraphError
from .parser import ParseError, Parser


class Conflict(ValueError):
    pass


class Processor:
    def __init__(self, s, graph, preview, guard=None, job_id=None, catalog=None):
        self.s, self.g, self.preview = s, graph, preview
        self.guard, self.job_id, self.catalog = guard, job_id, catalog
        self.employee_folder = self.year_folder = None
        self.parser = Parser(s)
        self.cache = {}
        self.root = None
        self.created = 0
        self.planned = set()

    def children(self, parent):
        if parent is None:
            return []
        if parent not in self.cache:
            self.cache[parent] = self.g.children(parent)
        return self.cache[parent]

    def folder(self, parent, name, path, *, employee=None, allow_create=True):
        children = self.children(parent)
        if employee is None:
            matches = [x for x in children if x['name'].casefold() == name.casefold()]
        else:
            matches = [x for x in children if x['name'].startswith(employee + ' - ')]
        if len(matches) > 1 or (matches and 'folder' not in matches[0]):
            raise Conflict('carpeta_ambigua_o_no_es_carpeta')
        if matches:
            item = matches[0]
            return item['id'], item['name']
        if not allow_create:
            raise Conflict('carpeta_empresa_no_existe')
        if self.preview:
            self.planned.add('/'.join((*path, name)))
            return None, name
        item = self.g.create_folder(parent, name)
        self.cache[parent] = [x for x in children if x['id'] != item['id']] + [item]
        self.created += 1
        return item['id'], item['name']

    def target(self, p):
        path = list(self.s.root_path)
        company = self.s.companies[p.company]['folder']
        c, name = self.folder(self.root, company, path, allow_create=self.s.create_company)
        path.append(name)
        employee = segment(f'{p.employee} - {self.s.employees[p.company][p.employee]["nombre"]}')
        e, name = self.folder(c, employee, path, employee=p.employee)
        path.append(name)
        self.employee_folder = next((x for x in self.children(c) if x['id']==e),None)
        y, name = self.folder(e, str(p.year), path)
        path.append(name)
        self.year_folder = next((x for x in self.children(e) if x['id']==y),None)
        return y, path

    def existing(self, parent, p):
        periods = set()
        self.existing_items = []
        for item in self.children(parent):
            name = item['name']
            if 'folder' in item:
                if self.s.strict_existing:
                    raise Conflict('subcarpeta_inesperada_en_anio')
                continue
            if not name.lower().endswith('.pdf'):
                continue
            try:
                other = self.parser.parse(name)
            except ParseError:
                if self.s.strict_existing:
                    raise Conflict('pdf_existente_no_reconocido') from None
                continue
            if (other.company, other.employee, other.year) != (p.company, p.employee, p.year):
                raise Conflict('pdf_existente_en_carpeta_incorrecta')
            periods.add(other.identity)
            if other.identity == p.identity:
                self.existing_items.append((other,item))
        return periods

    def record_existing(self, p, filename, row):
        if not self.catalog or self.preview:
            return
        for other,item in self.existing_items:
            self.catalog.record_document(other,self.g.drive_id,item,self.employee_folder,self.year_folder)
        if len(self.existing_items)>1 or any(item['name'].casefold()!=filename.casefold() for _,item in self.existing_items):
            row['review_reason']='periodo_existente_revisar_comprobante'
            self.catalog.issue('import','periodo_existente_revisar_comprobante',*p.identity,
                               {'incoming':filename,'existing':sorted(x['name'] for _,x in self.existing_items)})

    def process(self, archive, progress=lambda n, total: None):
        rows = []
        candidates = collections.defaultdict(list)
        try:
            z = zipfile.ZipFile(archive)
        except (zipfile.BadZipFile, OSError):
            raise ArchiveError('zip_invalido') from None
        with z:
            entries = inspect_zip(z, self.s)
            for i, item in enumerate(entries):
                base = PurePosixPath(item.filename.replace('\\','/')).name
                row = {'entry':i, 'file':base, 'status':'pending'}
                rows.append(row)
                if not base.lower().endswith('.pdf'):
                    row.update(status='ignored', reason='no_pdf')
                    continue
                try:
                    p = self.parser.parse(base)
                    segment(base)
                    row.update(company=p.company, employee=p.employee, year=p.year, week=p.week, format=p.format)
                    if p.company not in self.s.companies:
                        raise Conflict('empresa_desconocida')
                    if p.employee not in self.s.employees.get(p.company, {}):
                        raise Conflict('empleado_desconocido')
                    # Validate every candidate before choosing a preferred format.
                    data = read_pdf(z, item, self.s)
                    row["sha256"] = hashlib.sha256(data).hexdigest()
                    candidates[p.identity].append((p, item, row))
                except (ParseError, ArchiveError, Conflict, ValueError) as e:
                    row.update(status='rejected', reason=str(e))
            done = sum(r['status'] != 'pending' for r in rows)
            progress(done, len(rows))
            if candidates:
                self.root = self.g.connect()
            for identity, group in candidates.items():
                group.sort(key=lambda g: (g[0].priority,g[0].filename.casefold(),g[2]['entry']))
                p, item, row = group[0]
                # Identical bytes can be alternate names; different PDFs for one
                # period may be extraordinary/substitute receipts, never select one.
                if len({r['sha256'] for _,_,r in group})>1:
                    for _,_,r in group:
                        r.update(status='review',reason='comprobantes_distintos_mismo_periodo')
                    if self.catalog and not self.preview:
                        self.catalog.issue('import','comprobantes_distintos_mismo_periodo',*identity,
                                           {'files':sorted((r['file'],r['sha256']) for _,_,r in group)})
                    done+=len(group); progress(done,len(rows)); continue
                try:
                    parent, path = self.target(p)
                    filename = p.filename if self.s.preserve_name else p.canonical
                    if self.parser.parse(filename).identity != p.identity:
                        raise Conflict('nombre_canonico_no_reconocido')
                    row['destination'] = '/'.join((*path,filename))
                    if p.identity in self.existing(parent,p):
                        row.update(status='duplicate_sharepoint',reason='periodo_existente')
                        self.record_existing(p,filename,row)
                        if self.guard and not self.preview:
                            self.guard.clear_period(p.identity)
                    elif self.guard and self.guard.uncertain(p.identity):
                        raise Conflict('periodo_pendiente_verificacion')
                    elif self.preview:
                        row.update(status='would_upload')
                    else:
                        data = read_pdf(z,item,self.s)
                        if self.guard:
                            self.guard.reserve_period(p.identity,self.job_id)
                        try:
                            uploaded_id = self.g.upload(parent,filename,data)
                        except GraphError:
                            # A timeout can occur after commit. Re-read, never replace.
                            self.cache.pop(parent,None)
                            if p.identity in self.existing(parent,p):
                                row.update(status='duplicate_sharepoint', reason='periodo_encontrado_tras_error_carga')
                                self.record_existing(p,filename,row)
                                if self.guard:
                                    self.guard.clear_period(p.identity)
                            else:
                                raise
                        else:
                            uploaded = {'id':uploaded_id,'name':filename,'file':{}}
                            self.cache[parent] = self.children(parent) + [uploaded]
                            row.update(status='uploaded',item_id=uploaded_id)
                            if self.catalog:
                                try:
                                    metadata=self.g.item(uploaded_id)
                                    if metadata.get('id')!=uploaded_id or metadata.get('name')!=filename or 'file' not in metadata:
                                        raise GraphError('metadatos_documento_no_coinciden')
                                    uploaded.update(metadata)
                                except GraphError:
                                    # Upload already confirmed. Persist the ID even if
                                    # metadata is temporarily unavailable; sync fills it.
                                    row['metadata_warning']='sincronizar_metadatos'
                                self.catalog.record_document(p,self.g.drive_id,uploaded,self.employee_folder,self.year_folder,uploaded=True)
                            if self.guard:
                                self.guard.clear_period(p.identity)
                except (Conflict, ParseError, ArchiveError) as e:
                    row.update(status='rejected',reason=str(e))
                    if self.catalog and not self.preview:
                        self.catalog.issue('import',str(e),*p.identity,{'filename':p.filename})
                except GraphError as e:
                    row.update(status='error',reason=e.code)
                    if e.status in (401,403):
                        for pending in rows:
                            if pending['status'] == 'pending':
                                pending.update(status='error', reason='acceso_graph_denegado_proceso_detenido')
                        break
                for _,_,other in group[1:]:
                    other.update(status='duplicate_zip',reason='mismo_periodo_en_zip', selected_file=p.filename, selected_status=row['status'])
                done += len(group)
                progress(done,len(rows))
        progress(len(rows),len(rows))
        return {'preview':self.preview,'summary':dict(collections.Counter(r['status'] for r in rows)), 'files':rows, 'folders_created':self.created,'folders_planned':len(self.planned)}
