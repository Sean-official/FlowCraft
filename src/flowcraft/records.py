"""JSON persistence and timestamps shared by local evidence writers."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import time


def replace_record_file(temporary, path):
    """Retry the prepared atomic rename if a Windows reader briefly holds the old record."""
    for attempt in range(6):
        try:
            temporary.replace(path)
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) not in {5, 32, 33} or attempt == 5:
                raise
            time.sleep(.025)


def atomic_json(path: Path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def utc():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def json_digest(value):
    return sha256(canonical(value).encode('utf-8')).hexdigest()


def durable_json(path,value):
    import os
    temporary=path.with_suffix('.tmp')
    with temporary.open('w',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False);stream.flush();os.fsync(stream.fileno())
    replace_record_file(temporary, path)
