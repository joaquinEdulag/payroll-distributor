import pytest
from app.archive import ArchiveError
from app.graph import GraphError
from app.parser import Parser,ParseError
from app.processor import Processor

F='RE_8100_Semanal_2026_10_296_FCA.pdf'
C='RE8100S2026-10-296-330.pdf'

@pytest.mark.parametrize('name,identity',[ (F,('8100','296',2026,10)),('RE8100S2026-49-295-330.pdf',('8100','295',2026,49)),('RE_1137_Semanal_2025_1_001_763.pdf',('1137','001',2025,1)),('RE_5106_Semanal_2026_24_001_565.pdf',('5106','001',2026,24)),('re-8100-semanal-2026-01-296-a.PDF',('8100','296',2026,1))])
def test_parser(settings,name,identity):
    assert Parser(settings).parse(name).identity==identity

@pytest.mark.parametrize('name',['RE8100S2026-0-296-330.pdf','RE8100S2026-54-296-330.pdf','RE8100S2026-10-96-330.pdf','foo.pdf','RE8100S2026-10-296-330.pdf.exe'])
def test_invalid(settings,name):
    with pytest.raises(ParseError): Parser(settings).parse(name)


def test_recursion_and_duplicate_formats(settings,graph,pdf,make_zip):
    path=make_zip([('folder/nested/'+C,pdf),('different/'+F,pdf),('RE_1137_Semanal_2025_1_001_763.pdf',pdf),('RE_5106_Semanal_2026_24_001_565.pdf',pdf),('notes.txt',b'x')])
    r=Processor(settings,graph,False).process(path)
    assert r['summary']=={'duplicate_zip':1,'uploaded':3,'ignored':1}
    assert F in [x[1] for x in graph.uploads] and C not in [x[1] for x in graph.uploads]
    assert Processor(settings,graph,False).process(path)['summary']=={'duplicate_zip':1,'duplicate_sharepoint':3,'ignored':1}
    assert len(graph.uploads)==3


def test_preview(settings,graph,pdf,make_zip):
    r=Processor(settings,graph,True).process(make_zip([(F,pdf),('RE_8100_Semanal_2026_11_296_A.pdf',pdf)]))
    assert r['summary']=={'would_upload':2} and r['folders_planned']==2
    assert not graph.uploads and not graph.folders


def test_existing_renamed_folder(settings,graph,pdf,make_zip):
    c=graph.children('root')[0] # edu
    e=graph.create_folder(c['id'],'296 - Nombre anterior')
    y=graph.create_folder(e['id'],'2026')
    graph.upload(y['id'],C,pdf)
    r=Processor(settings,graph,False).process(make_zip([(F,pdf),('RE_8100_Semanal_2026_11_296_A.pdf',pdf)]))
    assert r['summary']=={'duplicate_sharepoint':1,'uploaded':1}
    assert 'Nombre anterior' in r['files'][1]['destination']


def test_unknown_and_invalid_pdf(settings,graph,pdf,make_zip):
    r=Processor(settings,graph,False).process(make_zip([(F,b'bad'),(C,pdf),('RE_8100_Semanal_2026_10_999_A.pdf',pdf),('RE_9999_Semanal_2026_10_296_A.pdf',pdf)]))
    assert r['summary']=={'rejected':3,'uploaded':1}
    assert graph.uploads[0][1]==C


def test_ambiguous_folder(settings,graph,pdf,make_zip):
    c=graph.children('root')[0]; graph.create_folder(c['id'],'296 - A'); graph.create_folder(c['id'],'296 - B')
    r=Processor(settings,graph,False).process(make_zip([(F,pdf)]))
    assert r['files'][0]['reason']=='carpeta_ambigua_o_no_es_carpeta' and not graph.uploads


def test_unknown_existing_pdf_fails_closed(settings,graph,pdf,make_zip):
    c=graph.children('root')[0]; e=graph.create_folder(c['id'],'296 - A'); y=graph.create_folder(e['id'],'2026'); graph.upload(y['id'],'manual.pdf',pdf)
    r=Processor(settings,graph,False).process(make_zip([(F,pdf)]))
    assert r['files'][0]['reason']=='pdf_existente_no_reconocido' and len(graph.uploads)==1


def test_zip_slip(settings,graph,pdf,make_zip):
    with pytest.raises(ArchiveError,match='ruta_insegura'):
        Processor(settings,graph,False).process(make_zip([('../'+F,pdf)]))
    assert not graph.uploads


def test_expanded_limit(settings,graph,pdf,make_zip):
    settings.max_expanded=10
    with pytest.raises(ArchiveError,match='limite_descompresion'):
        Processor(settings,graph,False).process(make_zip([(F,pdf)]))


def test_canonical(settings,graph,pdf,make_zip):
    settings.preserve_name=False
    path=make_zip([(C,pdf)])
    assert Processor(settings,graph,False).process(path)['summary']=={'uploaded':1}
    assert graph.uploads[0][1]=='RE_8100_Semanal_2026_10_296_PAYROLL.pdf'
    assert Processor(settings,graph,False).process(path)['summary']=={'duplicate_sharepoint':1}


def test_uncertain_commit(settings,graph,pdf,make_zip):
    old=graph.upload
    def commit(parent,name,data):
        old(parent,name,data); raise GraphError('timeout')
    graph.upload=commit
    r=Processor(settings,graph,False).process(make_zip([(F,pdf)]))
    assert r['summary']=={'duplicate_sharepoint':1}
    assert len(graph.uploads)==1
