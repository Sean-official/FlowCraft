"""Host-registered read-only commands. The workflow selects an operation, never an executable."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from flowcraft.execution.file_policy import Denied
from flowcraft.execution.process_environment import helper_environment


@dataclass(frozen=True)
class InspectionCommand:
    operation: str
    suffixes: frozenset[str]
    helper_action: str
    verifier: str
    title: str
    description: str
    version: int = 1


INSPECTION_COMMANDS = {entry.operation: entry for entry in (
    InspectionCommand('document.pdf_info', frozenset({'.pdf'}), 'pdf', 'pdf_page_metadata',
                      '查看文档属性', '读取 PDF 的总页数和每页的尺寸。'),
    InspectionCommand('media.probe', frozenset({'.wav', '.wave'}), 'wave', 'wave_stream_metadata',
                      '查看音频属性', '读取 WAV 音频的时长、采样率、声道和帧数。'),
)}


def inspect_bytes(command, raw, directory, check):
    with TemporaryDirectory(prefix='file-probe-', dir=directory) as staging:
        work = Path(staging)
        source, output = work/'input', work/'metadata.json'
        source.write_bytes(raw)
        argv = [sys.executable, '-I', str(Path(__file__).with_name('inspection_worker.py').resolve()),
                command.helper_action, str(source), str(output)]
        check()
        with subprocess.Popen(argv, cwd=work, env=helper_environment(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0) as process:
            try:
                deadline = time.monotonic() + 20
                while process.poll() is None:
                    check()
                    if time.monotonic() >= deadline:
                        raise Denied('Local metadata probe timed out')
                    try:
                        process.wait(timeout=.15)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        if process.returncode != 0 or not output.is_file() or output.stat().st_size > 64 * 1024:
            raise Denied('Local metadata probe could not read this file')
        result = json.loads(output.read_bytes())
        if result.get('format') != command.helper_action or result.get('size') != len(raw):
            raise Denied('Local metadata probe returned inconsistent evidence')
        return {**result, 'tool': command.operation, 'tool_version': command.version}
