"""Retain release evidence without keeping verified workers on the active registry."""
import json
import math
from pathlib import Path
import uuid

import psutil

from flowcraft.paths import PROJECT_ROOT


def _record(path, limit=65536):
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise ValueError('Worker evidence must be an owned regular file')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Worker evidence exceeds its size bound')
    value = json.loads(raw.decode('utf-8'))
    if not isinstance(value, dict):
        raise ValueError('Worker evidence must be a JSON object')
    return value


def _release_evidence(info, runs_root):
    if info['module'] == 'flowcraft.isolated_notepad':
        session = str(uuid.UUID(info['session_id']))
        if session != info['session_id']:
            return False
        directory = PROJECT_ROOT / '.runtime' / 'desktop' / session
        request = _record(directory / 'private-request.json')
        receipt_path = directory / 'private-lifecycle.json'
        if _record(directory / 'private-cleanup.json').get('closed') is not True:
            return False
    elif info['module'] == 'flowcraft.office_adapter':
        directory = Path(info['cache_directory'])
        if directory.parent.parent.name != '.flowcraft-artifacts' or not directory.is_absolute():
            return False
        request = _record(directory / 'office-request.json')
        receipt_path = directory / 'office-lifecycle.json'
    else:
        return False
    from flowcraft.computer.private_desktop import validate_desktop_name
    validate_desktop_name(request['desktop'])
    run = Path(request['run_directory'])
    if (run.parent != runs_root.resolve() or str(uuid.UUID(run.name)) != run.name
            or request['owner'] != {'pid': info['owner_pid'], 'created': info['owner_created']}):
        return False
    manifest = _record(run / 'manifest.json', limit=4 * 1024 * 1024)
    if manifest['run_id'] != run.name:
        return False
    workspace = Path(manifest['workspace'])
    receipt = _record(receipt_path)
    if (receipt.get('window_closed') is not True or receipt.get('desktop_released') is not True
            or receipt.get('errors') != [] or receipt_path.stat().st_mtime < info['created']):
        return False
    if info['module'] == 'flowcraft.office_adapter':
        return (directory.parent == workspace / '.flowcraft-artifacts' / run.name
                and Path(request['source']).parent == directory and Path(request['output']).parent == directory
                and receipt.get('office_process_exited') is True and receipt.get('resource_state') == 'released')
    return Path(request['root']) == workspace


def verified_worker_release(path, runs_root):
    """Read only. Require a bound resource-release receipt and an exited worker identity."""
    try:
        info = _record(path.absolute())
        if (any(type(info[k]) is not int or info[k] <= 0 for k in ('pid', 'owner_pid'))
                or any(type(info[k]) not in (int, float) or not math.isfinite(info[k]) or info[k] <= 0
                       for k in ('created', 'owner_created')) or not _release_evidence(info, runs_root)):
            return False
        try:
            return psutil.Process(info['pid']).create_time() != info['created']
        except psutil.NoSuchProcess:
            return True
    except (KeyError, TypeError, ValueError, OSError, OverflowError, RuntimeError, psutil.Error):
        return False


def archive_released_worker(path, runs_root):
    """Called under the exclusive executor lock. Unproven or live entries stay active."""
    if not verified_worker_release(path, runs_root):
        return False
    try:
        archived = path.parent / 'released'
        if archived.resolve() != archived.absolute():
            return False
        archived.mkdir(exist_ok=True)
        path.rename(archived / f'{path.stem}-{uuid.uuid4().hex}.json')
        return True
    except (OSError, RuntimeError):
        return False
