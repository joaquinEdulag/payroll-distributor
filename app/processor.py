import collections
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
    def __init__(self, s, graph, preview, guard=None, job_id=None):
        self.s, self.g, self.preview = s, graph, preview
        self.guard, self.job_id = guard, job_id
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
        y, name = self.folder(e, str(p.year), path)
        path.append(name)
        return y, path

    def existing(self, parent, p):
        periods = set()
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
        return periods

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
                    read_pdf(z, item, self.s)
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
                try:
                    parent, path = self.target(p)
                    filename = p.filename if self.s.preserve_name else p.canonical
                    if self.parser.parse(filename).identity != p.identity:
                        raise Conflict('nombre_canonico_no_reconocido')
                    row['destination'] = '/'.join((*path,filename))
                    if p.identity in self.existing(parent,p):
                        row.update(status='duplicate_sharepoint',reason='periodo_existente')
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
                                if self.guard:
                                    self.guard.clear_period(p.identity)
                            else:
                                raise
                        else:
                            self.cache[parent] = self.children(parent) + [{'id':uploaded_id,'name':filename,'file':{}}]
                            row.update(status='uploaded')
                            if self.guard:
                                self.guard.clear_period(p.identity)
                except (Conflict, ParseError, ArchiveError) as e:
                    row.update(status='rejected',reason=str(e))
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
