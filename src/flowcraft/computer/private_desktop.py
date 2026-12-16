"""Experimental Win32 desktop primitives; no input injection or desktop switching.

An alternate Desktop isolates window/input routing, not files, accounts or
process privileges. Nothing in this module is registered as a workflow tool.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import importlib
import importlib.util
import re
import sys
import threading


def native_runtime_available() -> bool:
    """Probe driver imports only. Do not initialize UI Automation or open a desktop."""
    if sys.platform != 'win32':
        return False
    try:
        # Merely finding a .pyd is insufficient when its dependent DLL is missing.
        for module in ('win32api', 'win32process', 'win32event', 'win32gui', 'win32job', 'win32con', 'psutil'):
            importlib.import_module(module)
        return all(importlib.util.find_spec(name) is not None for name in ('pythoncom', 'comtypes'))
    except (ImportError, OSError, ValueError):
        return False


class NativeProcessHandle:
    """Exact process handle plus PID/creation identity; never a launch policy."""
    def __init__(self, handle, pid, created):
        self.handle, self.pid, self.created = handle, pid, created
        self.check_identity()

    def check_identity(self):
        import win32process
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        query = kernel.GetProcessTimes
        query.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        query.restype = wintypes.BOOL
        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
        if not query(int(self.handle), ctypes.byref(created), ctypes.byref(exited), ctypes.byref(system), ctypes.byref(user)):
            raise ctypes.WinError(ctypes.get_last_error())
        # pywin32's datetime conversion truncates FILETIME to milliseconds;
        # compare the original 100 ns value against psutil's creation time.
        actual = ((created.dwHighDateTime << 32) | created.dwLowDateTime) / 10_000_000 - 11_644_473_600
        if win32process.GetProcessId(self.handle) != self.pid or abs(actual - self.created) > .00001:
            raise RuntimeError('Native process handle identity mismatch')

    @classmethod
    def open(cls, pid, created, *, observe_only=False):
        import win32api
        handle = win32api.OpenProcess(0x00100000 | 0x1000 | (0 if observe_only else 0x0001), False, pid)
        try: return cls(handle, pid, created)
        except Exception:
            handle.Close()
            raise

    def poll(self):
        import win32event, win32process
        self.check_identity()
        return win32process.GetExitCodeProcess(self.handle) if win32event.WaitForSingleObject(self.handle, 0) == 0 else None

    def wait(self, seconds):
        import win32event
        self.check_identity()
        return win32event.WaitForSingleObject(self.handle, int(seconds * 1000)) == 0

    def close(self): self.handle.Close()


class OwnedProcessJob:
    """Track descendants from process creation, without termination limits."""

    def __init__(self):
        import win32job

        self.handle = win32job.CreateJobObject(None, '')

    def active_count(self):
        import win32job

        return win32job.QueryInformationJobObject(
            self.handle, win32job.JobObjectBasicAccountingInformation,
        )['ActiveProcesses']

    def active_pids(self):
        import win32job

        return win32job.QueryInformationJobObject(self.handle, win32job.JobObjectBasicProcessIdList)

    def contains(self, process):
        import win32job
        return win32job.IsProcessInJob(process.handle, self.handle)

    def close(self):
        self.handle.Close()


def _create_in_job(args, desktop, env, cwd, job):
    import pywintypes
    import subprocess

    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ('size', wintypes.DWORD), ('reserved', wintypes.LPWSTR), ('desktop', wintypes.LPWSTR),
            ('title', wintypes.LPWSTR),
            *[(name, wintypes.DWORD) for name in ('x', 'y', 'width', 'height', 'columns', 'lines', 'fill', 'flags')],
            ('show_window', wintypes.WORD), ('reserved_length', wintypes.WORD),
            ('reserved_bytes', ctypes.c_void_p),
            *[(name, wintypes.HANDLE) for name in ('stdin', 'stdout', 'stderr')],
        ]

    class ExtendedStartupInfo(ctypes.Structure):
        _fields_ = [('info', StartupInfo), ('attributes', ctypes.c_void_p)]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [('process', wintypes.HANDLE), ('thread', wintypes.HANDLE),
                    ('pid', wintypes.DWORD), ('thread_id', wintypes.DWORD)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    init = kernel.InitializeProcThreadAttributeList
    init.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    init.restype = wintypes.BOOL
    update = kernel.UpdateProcThreadAttribute
    update.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                       ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    update.restype = wintypes.BOOL
    delete = kernel.DeleteProcThreadAttributeList
    delete.argtypes, delete.restype = [ctypes.c_void_p], None
    create = kernel.CreateProcessW
    create.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                       wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                       ctypes.POINTER(ExtendedStartupInfo), ctypes.POINTER(ProcessInformation)]
    create.restype = wintypes.BOOL

    size = ctypes.c_size_t()
    init(None, 1, 0, ctypes.byref(size))
    if not size.value:
        raise ctypes.WinError(ctypes.get_last_error())
    attributes = ctypes.create_string_buffer(size.value)
    if not init(attributes, 1, 0, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        handles = (wintypes.HANDLE * 1)(int(job.handle))
        job_list_attribute = 0x0002000D
        if not update(attributes, 0, job_list_attribute, handles, ctypes.sizeof(handles), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        startup = ExtendedStartupInfo()
        startup.info.size = ctypes.sizeof(startup)
        startup.info.desktop = desktop
        startup.attributes = ctypes.cast(attributes, ctypes.c_void_p)
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
        # create_unicode_buffer contributes the final NUL after the environment block.
        environment = None if env is None else ctypes.create_unicode_buffer(
            ''.join(f'{key}={env[key]}\0' for key in sorted(env, key=str.upper)),
        )
        unicode_environment = 0x00000400
        extended_startupinfo = 0x00080000
        flags = subprocess.CREATE_NO_WINDOW | unicode_environment | extended_startupinfo
        result = ProcessInformation()
        if not create(args[0], command, None, None, False, flags, environment, cwd,
                      ctypes.byref(startup), ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        return pywintypes.HANDLE(result.process), pywintypes.HANDLE(result.thread), result.pid
    finally:
        delete(attributes)


class PrivateDesktopProcess(NativeProcessHandle):
    """Host-only CreateProcess on an explicit private Desktop, without input activation."""
    def __init__(self, args, desktop, *, env=None, cwd=None, job=None):
        import psutil, subprocess, win32process
        from flowcraft.paths import PROJECT_ROOT
        target_desktop = 'WinSta0\\' + validate_desktop_name(desktop)
        args = [str(arg) for arg in args]
        cwd = str(cwd or PROJECT_ROOT)
        if job is None:
            startup = win32process.STARTUPINFO()
            startup.lpDesktop = target_desktop
            handle, thread, pid, _ = win32process.CreateProcess(None, subprocess.list2cmdline(args),
                None, None, False, subprocess.CREATE_NO_WINDOW, env, cwd, startup)
        else:
            handle, thread, pid = _create_in_job(args, target_desktop, env, cwd, job)
        thread.Close()
        try: super().__init__(handle, pid, psutil.Process(pid).create_time())
        except Exception:
            handle.Close()
            raise


def validate_desktop_name(name: str) -> str:
    if not re.fullmatch(r"FlowCraft-[0-9a-f]{32}", name):
        raise ValueError("Only a unique FlowCraft experimental desktop is accepted")
    return name


class ForeignThreadDesktopDenied(PermissionError):
    """GetThreadDesktop denied access to a thread other than the caller."""


def window_thread_matches_desktop(api, hwnd, thread, pid, desktop):
    """Read a thread's desktop or prove it through an enumerated same-thread root."""
    try:
        return api.thread_name(thread) == desktop
    except ForeignThreadDesktopDenied:
        pass

    import win32gui
    import win32process

    validate_desktop_name(desktop)
    handle = api.thread_handle()
    if api.object_name(handle) != desktop or api.input_name() == desktop:
        return False

    if not win32gui.IsWindow(hwnd):
        return False
    root = win32gui.GetAncestor(hwnd, 2)  # GA_ROOT
    if not root:
        return False

    def matches():
        return (win32gui.IsWindow(root) and win32gui.IsWindow(hwnd)
                and win32gui.GetAncestor(hwnd, 2) == root
                and win32gui.GetAncestor(root, 2) == root
                and tuple(win32process.GetWindowThreadProcessId(hwnd)) == (thread, pid)
                and tuple(win32process.GetWindowThreadProcessId(root)) == (thread, pid))

    return (matches() and root in api.windows(handle) and matches()
            and api.thread_handle() == handle and api.input_name() != desktop)


class DesktopAPI:
    def __init__(self):
        if sys.platform != "win32":
            raise OSError("Win32 desktops require Windows")
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateDesktopW": ([wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p], wintypes.HANDLE),
            "OpenInputDesktop": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            "OpenDesktopW": ([wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            "GetThreadDesktop": ([wintypes.DWORD], wintypes.HANDLE),
            "GetUserObjectInformationW": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                           wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
            "CloseDesktop": ([wintypes.HANDLE], wintypes.BOOL),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.user, name)
            function.argtypes, function.restype = args, result
        self.kernel.GetCurrentThreadId.argtypes = []
        self.kernel.GetCurrentThreadId.restype = wintypes.DWORD

    def object_name(self, handle):
        needed = wintypes.DWORD()
        self.user.GetUserObjectInformationW(handle, 2, None, 0, ctypes.byref(needed))
        if not needed.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_unicode_buffer(needed.value // ctypes.sizeof(ctypes.c_wchar) + 1)
        if not self.user.GetUserObjectInformationW(handle, 2, buffer, ctypes.sizeof(buffer), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value

    def input_name(self):
        handle = self.user.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS only
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return self.object_name(handle)
        finally:
            self.close(handle)

    def thread_name(self, thread_id=None):
        # GetThreadDesktop returns a borrowed handle: never CloseDesktop it.
        current = self.kernel.GetCurrentThreadId()
        target = thread_id or current
        ctypes.set_last_error(0)
        handle = self.user.GetThreadDesktop(target)
        if not handle:
            error = ctypes.get_last_error()
            failure = ctypes.WinError(error)
            if target != current and error == 5:
                raise ForeignThreadDesktopDenied(failure.errno, failure.strerror, None, error) from failure
            raise failure
        return self.object_name(handle)

    def create(self, name):
        validate_desktop_name(name)
        outcome = []
        abandoned = threading.Event()
        lock = threading.Lock()

        def create_on_fresh_thread():
            # Avoid assigning a thread that already owns UI windows/hooks.
            handle = self.user.CreateDesktopW(name, None, None, 0, 0x00C7, None)
            error = ctypes.get_last_error()
            with lock:
                if abandoned.is_set() and handle:
                    self.user.CloseDesktop(handle)
                else:
                    outcome.append((handle, error))

        thread = threading.Thread(target=create_on_fresh_thread, daemon=True)
        thread.start()
        thread.join(timeout=3)
        with lock:
            if thread.is_alive():
                abandoned.set()
                if outcome and outcome[0][0]:
                    self.close(outcome[0][0])
                raise TimeoutError("Desktop creation did not finish")
            if not outcome:
                raise RuntimeError("Desktop creation failed")
        handle, error = outcome[0]
        if not handle:
            raise ctypes.WinError(error)
        return handle

    def close(self, handle):
        if not self.user.CloseDesktop(handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def open(self, name):
        handle=self.user.OpenDesktopW(validate_desktop_name(name),0,False,0x00C7)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def windows(self, handle):
        if not handle:
            raise ValueError("An explicit desktop handle is required")
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found = []

        @callback_type
        def visit(hwnd, _):
            found.append(int(hwnd))
            return True

        function = self.user.EnumDesktopWindows
        function.argtypes = [wintypes.HANDLE, callback_type, wintypes.LPARAM]
        function.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        if not function(handle, visit, 0) and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        return found

    def thread_handle(self):
        handle = self.user.GetThreadDesktop(self.kernel.GetCurrentThreadId())
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def names(self):
        """Enumerate names on this process's window station; no ownership grant."""
        function = self.user.GetProcessWindowStation
        function.argtypes, function.restype = [], wintypes.HANDLE
        station = function()  # Borrowed handle: never close it.
        if not station:
            raise ctypes.WinError(ctypes.get_last_error())
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.LPWSTR, wintypes.LPARAM)
        found = []

        @callback_type
        def visit(name, _):
            found.append(name)
            return True

        function = self.user.EnumDesktopsW
        function.argtypes, function.restype = [wintypes.HANDLE, callback_type, wintypes.LPARAM], wintypes.BOOL
        ctypes.set_last_error(0)
        if not function(station, visit, 0) and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        return found


def enable_physical_dpi():
    function = ctypes.WinDLL("user32", use_last_error=True).SetProcessDpiAwarenessContext
    function.argtypes, function.restype = [ctypes.c_void_p], wintypes.BOOL
    if not function(ctypes.c_void_p(-4)):
        raise ctypes.WinError(ctypes.get_last_error())
