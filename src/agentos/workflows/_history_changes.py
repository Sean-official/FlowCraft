"""Nonblocking notifications for the local Windows run directory."""
import ctypes
import os
from pathlib import PureWindowsPath
from weakref import finalize


class WindowsHistoryChanges:
    def __init__(self, root):
        import pywintypes
        import ntsecuritycon
        import win32con
        import win32event
        import win32file

        self.files = win32file
        self.events = win32event
        self.handle = win32file.CreateFile(
            str(root), ntsecuritycon.FILE_LIST_DIRECTORY,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE,
            None, win32con.OPEN_EXISTING, win32con.FILE_FLAG_BACKUP_SEMANTICS | win32con.FILE_FLAG_OVERLAPPED, None,
        )
        self.overlapped = pywintypes.OVERLAPPED()
        self.overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
        self.buffer = win32file.AllocateReadBuffer(64 * 1024)
        self.flags = (win32con.FILE_NOTIFY_CHANGE_FILE_NAME | win32con.FILE_NOTIFY_CHANGE_DIR_NAME
                      | win32con.FILE_NOTIFY_CHANGE_LAST_WRITE | win32con.FILE_NOTIFY_CHANGE_SIZE)
        try:
            self._arm()
        except win32file.error:
            self.handle.Close()
            self.overlapped.hEvent.Close()
            raise
        self.close = finalize(self, self._release, self.handle, self.overlapped, self.buffer, win32file)

    @staticmethod
    def _release(handle, overlapped, buffer, files):
        # Keep the OVERLAPPED and its buffer alive until the kernel has finished
        # with them, including when a different HTTP thread last armed the read.
        try:
            cancel = ctypes.windll.kernel32.CancelIoEx
            cancel.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            cancel.restype = ctypes.c_int
            cancel(int(handle), None)
            try:
                files.GetOverlappedResult(handle, overlapped, True)
            except files.error:
                pass
        finally:
            handle.Close()
            overlapped.hEvent.Close()

    def _arm(self):
        self.events.ResetEvent(self.overlapped.hEvent)
        self.files.ReadDirectoryChangesW(self.handle, self.buffer, True, self.flags, self.overlapped, None)

    def changes(self, verified):
        """Return affected run folders. None signals a lost batch and requires a rescan."""
        try:
            return self._read_changes(verified)
        except self.files.error as error:
            raise OSError('Run directory notification unavailable') from error

    def _read_changes(self, verified):
        folders = set()
        for _ in range(32):
            state = self.events.WaitForSingleObject(self.overlapped.hEvent, 0)
            if state == self.events.WAIT_TIMEOUT:
                return folders
            if state != self.events.WAIT_OBJECT_0:
                raise OSError('Run directory notification unavailable')
            size = self.files.GetOverlappedResult(self.handle, self.overlapped, False)
            batch = self.files.FILE_NOTIFY_INFORMATION(self.buffer, size) if size else ()
            self._arm()
            if not size:
                return None
            for action, name in batch:
                parts = PureWindowsPath(name).parts
                if len(parts) == 1 and action != 3:  # Directory creation, removal, or rename.
                    folders.add(os.path.normcase(parts[0]))
                elif len(parts) == 2:
                    folder, filename = (os.path.normcase(part) for part in parts)
                    if filename == 'manifest.json' or (filename == 'report.json' and folder not in verified):
                        folders.add(folder)
        # A burst must not leave earlier appends hidden behind unconsumed events.
        return None
