"""Admitted subprocess file operations with fixed executables and typed inputs."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from flowcraft.artifacts.zip_members import bounded_archive, member_manifest
from flowcraft.execution.file_policy import Conflict
from flowcraft.execution.process_environment import helper_environment


def inspect_archive(raw, directory, *, limit, check):
    """Verify a ZIP with the installed Python command and independently read each member."""
    with bounded_archive(raw, limit) as archive:
        with TemporaryDirectory(prefix='archive-check-', dir=directory) as work:
            staged = Path(work) / 'input.zip'
            staged.write_bytes(raw)
            program = Path(getattr(sys, '_base_executable', sys.executable)).resolve(strict=True)
            with subprocess.Popen([str(program), '-I', '-m', 'zipfile', '-t', str(staged)], cwd=work,
                                  env=helper_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0) as process:
                try:
                    while True:
                        check()
                        try:
                            if process.wait(timeout=.2) != 0:
                                raise Conflict('Local ZIP command rejected the input')
                            break
                        except subprocess.TimeoutExpired:
                            continue
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
        return member_manifest(archive, check)
