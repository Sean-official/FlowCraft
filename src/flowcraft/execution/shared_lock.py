"""Shared byte-zero reader lock compatible with the existing exclusive executor lock."""
from contextlib import contextmanager
import os

from flowcraft.execution.file_policy import Conflict


@contextmanager
def shared_executor_byte(file):
    if os.name != 'nt':
        import fcntl
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Conflict('Another FlowCraft workflow owns the executor') from None
        try:
            yield
        finally:
            fcntl.flock(file, fcntl.LOCK_UN)
        return

    import ctypes
    from ctypes import wintypes
    import msvcrt

    class Overlapped(ctypes.Structure):
        _fields_ = [('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
                    ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD), ('hEvent', wintypes.HANDLE)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    handle = msvcrt.get_osfhandle(file.fileno())
    position = Overlapped()
    lock = kernel.LockFileEx
    lock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                     ctypes.POINTER(Overlapped)]
    lock.restype = wintypes.BOOL
    unlock = kernel.UnlockFileEx
    unlock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
    unlock.restype = wintypes.BOOL
    if not lock(handle, 1, 0, 1, 0, ctypes.byref(position)):  # FAIL_IMMEDIATELY, shared
        error = ctypes.get_last_error()
        if error == 33:  # ERROR_LOCK_VIOLATION
            raise Conflict('Another FlowCraft workflow owns the executor')
        raise ctypes.WinError(error)
    try:
        yield
    finally:
        if not unlock(handle, 0, 1, 0, ctypes.byref(position)):
            raise ctypes.WinError(ctypes.get_last_error())
