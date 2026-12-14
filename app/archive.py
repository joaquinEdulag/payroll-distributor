import io
import stat
import zipfile
from pathlib import PurePosixPath
from pypdf import PdfReader


class ArchiveError(ValueError):
    pass


def inspect_zip(z, s):
    entries = z.infolist()
    if len(entries) > s.max_files:
        raise ArchiveError('demasiadas_entradas_zip')
    total = 0
    for item in entries:
        name = item.filename.replace('\\', '/')
        if not name or name.startswith('/') or ':' in name or '..' in PurePosixPath(name).parts or any(ord(c) < 32 for c in name):
            raise ArchiveError('ruta_insegura_zip')
        mode = (item.external_attr >> 16) & 0o170000
        if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ArchiveError('enlace_o_archivo_especial_zip')
        if item.flag_bits & 1:
            raise ArchiveError('zip_cifrado_no_admitido')
        total += item.file_size
        if total > s.max_expanded:
            raise ArchiveError('limite_descompresion')
        if item.file_size > max(1, item.compress_size) * s.max_ratio:
            raise ArchiveError('ratio_compresion_excesivo')
    return [item for item in entries if not item.is_dir()]


def read_pdf(z, item, s):
    if not 0 < item.file_size <= s.max_pdf:
        raise ArchiveError('tamano_pdf_invalido')
    try:
        with z.open(item) as f:
            data = f.read(s.max_pdf + 1)
        if len(data) != item.file_size or len(data) > s.max_pdf or not data.startswith(b'%PDF-'):
            raise ArchiveError('pdf_invalido')
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted or len(reader.pages) == 0:
            raise ArchiveError('pdf_cifrado_o_sin_paginas')
    except ArchiveError:
        raise
    except Exception:
        raise ArchiveError('pdf_corrupto_o_no_legible') from None
    return data
