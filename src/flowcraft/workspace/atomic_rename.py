"""Atomically move one file or directory without replacing the destination."""
import os
from pathlib import Path
import sys


def rename_without_replacing(source: Path, destination: Path) -> None:
    if os.name == 'nt':
        source.rename(destination)
        return
    import ctypes
    import errno
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        at_fdcwd, rename_noreplace = -100, 1
        result = libc.renameat2(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), rename_noreplace)
    else:
        raise OSError(errno.ENOTSUP, 'Atomic rename without replacement is unavailable')
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
