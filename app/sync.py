"""Read-only SharePoint scan of the documented company/employee/year layout."""
import re
from collections import Counter, defaultdict

from .parser import Parser, ParseError
from .graph import GraphError


def synchronize(s,g,catalog,job,progress=lambda *_:None):
    parser=Parser(s)
    root=g.connect()
    root_children=g.children(root)
    employees,documents,issues,scanned=[],[],[],[]
    def issue(reason,company=None,employee=None,year=None,week=None,detail=None):
        issues.append(('sync',reason,company,employee,year,week,detail or {}))
    count=0
    def children(parent):
        nonlocal count
        items=g.children(parent)
        count+=len(items)
        if count> s.max_sync_items:
            raise GraphError('limite_elementos_sincronizacion')
        progress(count,0)
        return items
    for company,meta in s.companies.items():
        matches=[x for x in root_children if x['name'].casefold()==meta['folder'].casefold()]
        if len(matches)!=1 or 'folder' not in matches[0]:
            issue('carpeta_empresa_ausente_o_ambigua',company,detail={'folder':meta['folder']})
            continue  # do not mark previously indexed references in this company unavailable
        scanned.append(company)
        grouped=defaultdict(list)
        for f in children(matches[0]['id']):
            m=re.fullmatch(r'([0-9]+) - (.+)',f['name'])
            if 'folder' not in f or not m:
                issue('carpeta_empleado_no_reconocida',company,detail={'name':f['name'],'id':f['id']})
                continue
            grouped[m[1]].append((f,m[2]))
        for employee,folders in grouped.items():
            if len(folders)!=1:
                issue('carpetas_empleado_ambiguas',company,employee,detail={'folders':[f['id'] for f,_ in folders]})
            for f,name in folders:
                employees.append((company,employee,name,f if len(folders)==1 else None))
                for y in children(f['id']):
                    if 'folder' not in y or not re.fullmatch(r'[0-9]{4}',y['name']) or not s.min_year<=int(y['name'])<=s.max_year:
                        issue('carpeta_anio_no_reconocida',company,employee,detail={'name':y['name'],'id':y['id']})
                        continue
                    year=int(y['name'])
                    for item in children(y['id']):
                        if 'folder' in item:
                            issue('subcarpeta_inesperada',company,employee,year,detail={'name':item['name'],'id':item['id']})
                            continue
                        if not item['name'].lower().endswith('.pdf'):
                            continue
                        try:
                            p=parser.parse(item['name'])
                        except ParseError as exc:
                            issue(str(exc),company,employee,year,detail={'filename':item['name'],'item_id':item['id']});continue
                        if 'file' not in item or (p.company,p.employee,p.year)!=(company,employee,year):
                            issue('pdf_en_carpeta_incorrecta',company,employee,year,detail={'filename':item['name'],'item_id':item['id']});continue
                        documents.append((p,g.drive_id,item,y))
    if not scanned:
        raise GraphError('ninguna_empresa_accesible')
    multiple=sum(n>1 for n in Counter(p.identity for p,*_ in documents).values())
    summary={'employees':len({(c,e) for c,e,*_ in employees}),'documents':len(documents),'issues':len(issues),
             'multiple_periods':multiple,'companies_scanned':len(scanned),'companies_expected':len(s.companies)}
    catalog.apply_sync(job_id=job['id'],actor=job['actor'],actor_name=job['actor_name'],employees=employees,documents=documents,
                       issues=issues,scanned_companies=scanned,summary=summary)
    progress(count,count)
    return {'summary':summary,'files':[],'preview':False}
