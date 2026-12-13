"""Read, verify and store workspace artifacts under their owning run."""
import hashlib
import os
from pathlib import Path
import re
import stat
import uuid

from flowcraft.artifacts.formats import FILE_FORMATS, format_from_path
from flowcraft.artifacts.tables import read_table
from flowcraft.execution.file_policy import Conflict, Denied, fingerprint
from flowcraft.execution.failures import tagged
from flowcraft.workspace.paths import path_metadata


_IDENTIFIER = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,47}')


def describe_file(policy, path, *, bound=False):
    path = policy.bound(path) if bound else policy.scoped(path)
    if not path.is_file():
        raise tagged(Conflict('Artifact is missing or exceeds its size limit'),
                     'INPUT_FORMAT' if path.exists() else 'INPUT_MISSING')
    if path.stat().st_size > policy.max_bytes:
        raise tagged(Conflict('Artifact is missing or exceeds its size limit'),'INPUT_TOO_LARGE')
    return {'path':str(path),'sha256':fingerprint(path),'size':path.stat().st_size}


def table_artifact_metadata(policy, reference):
    """Read the verified bytes of a file reference to snapshot its table preview."""
    format = format_from_path(reference['path'])
    table = read_table(read_verified_artifact(policy, reference), format)
    return {'format': format, 'preview': table.preview(length=4)}


def _managed_directory(policy, run_id, node_id, *, create=False):
    if str(uuid.UUID(run_id)) != run_id or not _IDENTIFIER.fullmatch(node_id):
        raise Conflict('Managed owner identity is invalid')
    directory = policy.root
    for part in ('.flowcraft-artifacts', run_id, 'outputs', node_id):
        directory /= part
        if create:
            directory.mkdir(exist_ok=True)
        if not stat.S_ISDIR(path_metadata(directory, visible=False, reject_reparse=True).st_mode):
            raise Denied('Managed output directory requires an owned regular directory')
        policy.bound(directory)
    return directory


def _managed_path(policy, run_id, node_id, output_name, format, *, create=False):
    if not _IDENTIFIER.fullmatch(output_name) or format not in FILE_FORMATS:
        raise Conflict('Managed output name or format is invalid')
    directory = _managed_directory(policy, run_id, node_id, create=create)
    return directory / f'{output_name}.{format}'


def managed_output_path(policy, run_id, node_id, output_name, result):
    """Check an exact producer-bound path before making it available to a downstream tool."""
    path = _managed_path(policy, run_id, node_id, output_name, result['format'])
    if Path(result['path']) != path or policy.bound(path) != path:
        raise Conflict('Managed output has a different run, node, or name')
    info = path_metadata(path, visible=False, reject_reparse=True)
    size = result['size']
    if (not stat.S_ISREG(info.st_mode) or type(size) is not int or size != info.st_size
            or not 0 <= size <= policy.max_bytes):
        raise Conflict('Managed output size or type has changed')
    return path


def read_verified_artifact(policy, reference):
    path = policy.bound(reference['path'])
    info = path_metadata(path, visible=False, reject_reparse=True)
    size = reference['size']
    if (not stat.S_ISREG(info.st_mode) or type(size) is not int or size != info.st_size
            or not 0 <= size <= policy.max_bytes):
        raise Conflict('Verified artifact size or type has changed')
    with path.open('rb') as stream:
        raw = stream.read(size + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != reference['sha256']:
        raise Conflict('Verified artifact bytes have changed')
    return raw


def read_archived_artifact(policy, run_id, reference):
    path = Path(reference['path'])
    archive = policy.root / '.flowcraft-artifacts' / run_id / 'deliverables'
    if str(uuid.UUID(run_id)) != run_id or path.parent != archive:
        raise Conflict('Archived output is outside its source run')
    for directory in (archive.parent.parent, archive.parent, archive):
        if not stat.S_ISDIR(path_metadata(directory, visible=False, reject_reparse=True).st_mode):
            raise Conflict('Archived output directory changed')
    return read_verified_artifact(policy, reference)


def verify_managed_output(policy, run_id, node_id, output_name, result):
    path = managed_output_path(policy, run_id, node_id, output_name, result)
    read_verified_artifact(policy, result)
    return path


def store_managed_output(policy, run_id, node_id, name, content, format, *, sha256=None, preview=None):
    path = _managed_path(policy, run_id, node_id, name, format, create=True)
    if sha256 is None:
        sha256 = hashlib.sha256(content).hexdigest()
    result = {'path': str(path), 'sha256': sha256, 'size': len(content), 'format': format}
    if preview is not None:
        result['preview'] = preview
    stage = path.with_name(f'.output-{uuid.uuid4().hex}.tmp')
    if not path.exists():
        try:
            with stage.open('xb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            _managed_directory(policy, run_id, node_id)
            if os.name == 'nt':
                stage.rename(path)
            else:
                os.link(stage, path)
            return result
        except FileExistsError:
            pass
        finally:
            if stage.parent.resolve() == stage.parent:
                stage.unlink(missing_ok=True)
    verify_managed_output(policy, run_id, node_id, name, result)
    return result
