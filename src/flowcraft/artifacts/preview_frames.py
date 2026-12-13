"""Bounded, run-owned PNG frames. No arbitrary file path is exposed by the API."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import uuid

from flowcraft.records import atomic_json

MAX_BYTES = 4 * 1024 * 1024
PNG = b'\x89PNG\r\n\x1a\n'


def _safe(path):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part, 'is_junction', lambda:False)():
            raise ValueError('Preview paths cannot be links')
    return path


def _uuid(value):
    if not isinstance(value,str) or str(uuid.UUID(value)) != value:
        raise ValueError('Invalid frame identity')
    return value


def _png(raw):
    if not 33 <= len(raw) <= MAX_BYTES or raw[:8] != PNG or raw[12:16] != b'IHDR':
        raise ValueError('Invalid or oversized PNG')
    width,height = struct.unpack('>II',raw[16:24])
    if not 1 <= width <= 8000 or not 1 <= height <= 8000 or width*height > 32_000_000:
        raise ValueError('Preview dimensions exceed the bound')
    return width,height


def _metadata(value):
    required = {'status','frame_id','node','stage','application','captured_utc','width','height','image_sha256','execution'}
    if not isinstance(value,dict) or not required.issubset(value) or set(value)-required-{'kind'}:
        raise ValueError('Invalid preview metadata')
    _uuid(value['frame_id'])
    if value['status'] != 'ready' or value['execution'] not in {'isolated','browser','office'}:
        raise ValueError('Invalid preview state')
    if 'kind' in value and value['kind'] not in {'application','artifact'}:
        raise ValueError('Invalid preview kind')
    if any(not isinstance(value[k],str) or not 1 <= len(value[k]) <= 160 for k in ('node','stage','application','captured_utc')):
        raise ValueError('Invalid preview labels')
    if (not isinstance(value['image_sha256'],str) or len(value['image_sha256']) != 64
            or any(c not in '0123456789abcdef' for c in value['image_sha256'])):
        raise ValueError('Invalid preview fingerprint')
    if (type(value['width']) is not int or type(value['height']) is not int
            or not 1 <= value['width'] <= 8000 or not 1 <= value['height'] <= 8000
            or value['width']*value['height'] > 32_000_000):
        raise ValueError('Invalid preview dimensions')
    return value


def publish_frame(run_dir, source_png, *, node, stage, application='Windows 记事本',execution='isolated',kind=None):
    root = _safe(run_dir)
    directory = _safe(root/'previews')
    directory.mkdir(parents=True,exist_ok=True)
    source = _safe(source_png)
    if source.stat().st_size > MAX_BYTES:
        raise ValueError('Preview exceeds the byte bound')
    raw = source.read_bytes()
    width,height = _png(raw)
    frame_id = str(uuid.uuid4())
    metadata = _metadata({'status':'ready','frame_id':frame_id,'node':node,'stage':stage,
        'application':application,'captured_utc':datetime.now(timezone.utc).isoformat(),
        'width':width,'height':height,'image_sha256':hashlib.sha256(raw).hexdigest(),'execution':execution,
        **({'kind':kind} if kind is not None else {})})
    with (directory/(frame_id+'.png')).open('xb') as output:
        output.write(raw)
    with (directory/(frame_id+'.json')).open('x',encoding='utf-8') as output:
        json.dump(metadata,output,ensure_ascii=False)
    atomic_json(_safe(root/'preview.json'),metadata)
    return metadata


def read_frame(run_dir, frame_id):
    root = _safe(run_dir)
    directory = _safe(root/'previews')
    frame_id = _uuid(frame_id)
    manifest = _safe(directory/(frame_id+'.json'))
    if manifest.stat().st_size > 4096:
        raise ValueError('Preview metadata exceeds its bound')
    metadata = _metadata(json.loads(manifest.read_text(encoding='utf-8')))
    if metadata['frame_id'] != frame_id:
        raise ValueError('Frame and manifest identities differ')
    image = _safe(directory/(frame_id+'.png'))
    if image.stat().st_size > MAX_BYTES:
        raise ValueError('Preview exceeds the byte bound')
    raw = image.read_bytes()
    dimensions = _png(raw)
    if dimensions != (metadata['width'],metadata['height']) or hashlib.sha256(raw).hexdigest() != metadata['image_sha256']:
        raise ValueError('Preview fingerprint or dimensions changed')
    return raw


def _latest_metadata(root):
    path = _safe(root/'preview.json')
    if not path.exists():
        return None
    if path.stat().st_size > 4096:
        raise ValueError('Preview metadata exceeds its bound')
    metadata = _metadata(json.loads(path.read_text(encoding='utf-8')))
    manifest = _safe(root/'previews'/(metadata['frame_id']+'.json'))
    if manifest.exists() and manifest.stat().st_size > 4096:
        raise ValueError('Preview metadata exceeds its bound')
    if not manifest.is_file() or json.loads(manifest.read_text(encoding='utf-8')) != metadata:
        raise ValueError('Latest preview is not owned by this run')
    return metadata


def preview_update(run_dir, known_cursor=None):
    """Return verified metadata for a new frame, or just its unchanged polling cursor."""
    root = _safe(run_dir)
    metadata = _latest_metadata(root)
    if metadata is None:
        return None, None
    image = _safe(root/'previews'/(metadata['frame_id']+'.png'))
    info = image.stat()
    if info.st_size > MAX_BYTES:
        raise ValueError('Preview exceeds the byte bound')
    # The cursor describes the previous observation. A request for image bytes
    # always checks their actual digest, including after an unchanged poll.
    identity = [root.name, metadata, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    cursor = hashlib.sha256(json.dumps(identity, sort_keys=True).encode('utf-8')).hexdigest()
    if cursor == known_cursor:
        return None, cursor
    read_frame(root,metadata['frame_id'])
    return metadata, cursor


def latest_preview(run_dir):
    root = _safe(run_dir)
    metadata = _latest_metadata(root)
    if metadata is not None:
        read_frame(root,metadata['frame_id'])
    return metadata
