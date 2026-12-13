"""Bounded ZIP and Office package checks for artifact readers."""
import io
from pathlib import Path, PurePosixPath
import zipfile
import xml.etree.ElementTree as ET

from flowcraft.execution.file_policy import Denied


MAX_DOCUMENT=4*1024*1024
S='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
R='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
P='http://schemas.openxmlformats.org/package/2006/relationships'
W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def open_office_package(path):
    if isinstance(path, bytes):
        if len(path)>MAX_DOCUMENT:raise Denied('Office input exceeds the byte bound')
        archive=zipfile.ZipFile(io.BytesIO(path))
    else:
        path=Path(path)
        if not path.is_file() or path.stat().st_size>MAX_DOCUMENT:raise Denied('Office input exceeds the byte bound')
        archive=zipfile.ZipFile(path)
    try:
        infos=archive.infolist()
        if (len(infos)>128 or sum(i.file_size for i in infos)>16*1024*1024
                or len({i.filename.lower() for i in infos})!=len(infos)):
            raise Denied('Office package exceeds the member bound')
        for item in infos:
            name=item.filename.lower().replace('\\','/')
            if (name.startswith('/') or ':' in name or '..' in PurePosixPath(name).parts or item.flag_bits&1
                    or any(value in name for value in ('vbaproject','externallink','embeddings/','activex/',
                                                       'connections.xml','querytables/','macrosheets/'))):
                raise Denied('Active or external Office content is not supported')
            if name.endswith('.rels'):
                for relation in ET.fromstring(archive.read(item.filename)):
                    if relation.attrib.get('TargetMode','').lower()=='external':
                        raise Denied('External Office relationships are not supported')
                    if relation.attrib.get('Type','').rsplit('/',1)[-1].lower() in {'connections','querytable','xlmacrosheet','xlintlmacrosheet'}:
                        raise Denied('Active spreadsheet relationships are not supported')
            if name=='[content_types].xml':
                types=ET.fromstring(archive.read(item.filename))
                if any(any(value in entry.attrib.get('ContentType','').lower()
                           for value in ('macroenabled','macrosheet','connections','querytable','vbaproject','oleobject','activex')) for entry in types):
                    raise Denied('Active Office content types are not supported')
    except Exception:
        archive.close();raise
    return archive
