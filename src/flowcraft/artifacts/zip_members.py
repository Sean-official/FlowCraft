"""Read admitted ZIP members as bytes. Archive names never become filesystem paths."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from lzma import LZMAError
import stat
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workspace.paths import workspace_path_parts


def check_member_selection(name):
    if not name or '\\' in name or name.endswith('/') or not name.isprintable():
        raise Denied('Select one regular ZIP member by its complete relative name')
    workspace_path_parts(name)


@contextmanager
def bounded_archive(raw, limit):
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 128 or sum(item.file_size for item in entries) > limit:
                raise Denied('Archive members exceed the admitted bounds')
            seen = set()
            for item in entries:
                name = item.filename.removesuffix('/')
                if (item.orig_filename != item.filename or not name.isprintable() or '\\' in name or ':' in name
                        or any(part in {'', '..', '.'} for part in name.split('/')) or item.flag_bits & 1):
                    raise Denied('Archive contains an invalid or encrypted member')
                if name.casefold() in seen:
                    raise tagged(Conflict('Duplicate ZIP member name'), 'ARCHIVE_MEMBER_AMBIGUOUS', field='source')
                seen.add(name.casefold())
            yield archive
    except (BadZipFile, NotImplementedError) as error:
        raise tagged(Denied('ZIP data could not be read'), 'INPUT_FORMAT', field='source') from error


def _member_bytes(archive, item, check):
    data = bytearray()
    try:
        with archive.open(item) as member:
            while True:
                check()
                chunk = member.read(64 * 1024)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > item.file_size:
                    raise Conflict('Expanded ZIP member exceeds its declared size')
    except (EOFError, LZMAError, OSError, ZlibError) as error:
        raise tagged(Denied('ZIP member data could not be decoded'), 'INPUT_FORMAT', field='source') from error
    if len(data) != item.file_size:
        raise Conflict('Expanded ZIP member does not match its declared size')
    return bytes(data)


def member_manifest(archive, check):
    rows = []
    for item in archive.infolist():
        if not item.is_dir():
            data = _member_bytes(archive, item, check)
            rows.append({'name': item.filename, 'size': len(data), 'sha256': sha256(data).hexdigest()})
    return {'kind': 'zip_archive', 'members': rows}


def extract_member(archive, name, check):
    check_member_selection(name)
    try:
        item = archive.getinfo(name)
    except KeyError:
        raise tagged(Conflict('ZIP member was not found by its exact relative name'),
                     'ARCHIVE_MEMBER_NOT_FOUND', field='member') from None
    mode = stat.S_IFMT(item.external_attr >> 16)
    if item.is_dir() or mode not in (0, stat.S_IFREG) or item.external_attr & (0x10 | 0x400):
        raise tagged(Denied('The selected ZIP member is not a regular file'), 'INPUT_FORMAT', field='member')
    return _member_bytes(archive, item, check)
