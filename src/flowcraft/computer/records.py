"""Read bounded background worker records."""

import json
import time

from flowcraft.execution.file_policy import Conflict


def read_record(path):
    """Retry only the read during a short Windows atomic-replace sharing race."""
    deadline = time.monotonic() + .3
    while True:
        try:
            if path.stat().st_size > 128 * 1024:
                raise Conflict('Background worker record exceeds its bound')
            return json.loads(path.read_text(encoding='utf-8'))
        except (PermissionError, FileNotFoundError, json.JSONDecodeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(.005)
