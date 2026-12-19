"""Short-lived mouse timing correlation for the acceptance CLI.

Only movement timestamps reach the correlator. A temporal match can include
physical, virtual, or emulated mouse input and cannot identify the operator.
"""

from __future__ import annotations

from collections import deque
import ctypes as ct
import sys
import threading
from typing import Callable


_HISTORY_MS = 250
_MAX_RECENT_REPORTS = 4096
_MAX_PENDING_CHANGES = 128
_LISTENER_SLOT = threading.Lock()

_GENERIC_DESKTOP = 0x01
_MOUSE = 0x02
_RIDEV_REMOVE = 0x01
_RIDEV_PAGEONLY = 0x20
_RIDEV_INPUTSINK = 0x100
_WM_INPUT = 0x00FF
_HWND_MESSAGE = -3
_PM_REMOVE = 0x01
_QS_RAWINPUT = 0x0400
_MWMO_INPUTAVAILABLE = 0x04
_WAIT_TIMEOUT = 258
_RID_INPUT = 0x10000003
_RID_HEADER = 0x10000005
_RIM_TYPEMOUSE = 0
_MOUSE_MOVE_ABSOLUTE = 0x01
_UINT_MAX = 0xFFFFFFFF
_ERROR_INSUFFICIENT_BUFFER = 122


class _RawInputDevice(ct.Structure):
    _fields_ = [
        ("usage_page", ct.c_uint16),
        ("usage", ct.c_uint16),
        ("flags", ct.c_uint32),
        ("window", ct.c_void_p),
    ]


class _RawInputHeader(ct.Structure):
    _fields_ = [
        ("kind", ct.c_uint32),
        ("size", ct.c_uint32),
        ("_unused_device", ct.c_void_p),
        ("_unused_wparam", ct.c_size_t),
    ]


class _RawMouse(ct.Structure):
    _fields_ = [
        ("flags", ct.c_uint16),
        ("_unused_buttons", ct.c_uint32 * 2),
        ("x_delta", ct.c_int32),
        ("y_delta", ct.c_int32),
        ("_unused_extra", ct.c_uint32),
    ]


class _MouseInput(ct.Structure):
    _fields_ = [("header", _RawInputHeader), ("mouse", _RawMouse)]


class _Message(ct.Structure):
    _fields_ = [
        ("window", ct.c_void_p),
        ("message", ct.c_uint32),
        ("wparam", ct.c_size_t),
        ("lparam", ct.c_ssize_t),
        ("time", ct.c_uint32),
        ("_unused_point_and_reserved", ct.c_uint32 * 3),
    ]


def _bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _motion_packet(get_data, handle: int) -> bool:
    header = _RawInputHeader()
    header_size = ct.sizeof(header)
    size = ct.c_uint32(header_size)
    if get_data(handle, _RID_HEADER, ct.byref(header), ct.byref(size), header_size) != header_size:
        raise OSError("Could not read raw input header")
    if header.kind != _RIM_TYPEMOUSE:
        return False

    packet = _MouseInput()
    size.value = ct.sizeof(packet)
    if header.size != size.value:
        raise OSError("Unexpected raw mouse packet size")
    if get_data(handle, _RID_INPUT, ct.byref(packet), ct.byref(size), header_size) != ct.sizeof(packet):
        raise OSError("Could not read raw mouse packet")
    # A zero device handle is valid for precision touchpads. Absolute reports
    # supply a position, so they cannot establish movement without a baseline.
    return not (packet.mouse.flags & _MOUSE_MOVE_ABSOLUTE) and bool(
        packet.mouse.x_delta or packet.mouse.y_delta
    )


class _RawMouseWindow:
    """Own a mouse-only raw input registration on the message-pump thread."""

    def __init__(self) -> None:
        user32 = ct.WinDLL("user32", use_last_error=True)
        kernel32 = ct.WinDLL("kernel32", use_last_error=True)
        uint, ptr = ct.c_uint32, ct.c_void_p
        puint, device = ct.POINTER(uint), ct.POINTER(_RawInputDevice)
        self._create = _bind(
            user32, "CreateWindowExW", ptr, uint, ct.c_wchar_p, ct.c_wchar_p, uint,
            ct.c_int, ct.c_int, ct.c_int, ct.c_int, ptr, ptr, ptr, ptr,
        )
        self._destroy = _bind(user32, "DestroyWindow", ct.c_int, ptr)
        self._registered_devices = _bind(user32, "GetRegisteredRawInputDevices", uint, device, puint, uint)
        self._register = _bind(user32, "RegisterRawInputDevices", ct.c_int, device, uint, uint)
        self._peek = _bind(user32, "PeekMessageW", ct.c_int, ct.POINTER(_Message), ptr, uint, uint, uint)
        self._wait = _bind(user32, "MsgWaitForMultipleObjectsEx", uint, uint, ptr, uint, uint, uint)
        self._read = _bind(user32, "GetRawInputData", uint, ptr, uint, ptr, puint, uint)
        self._default = _bind(user32, "DefWindowProcW", ct.c_ssize_t, ptr, uint, ct.c_size_t, ct.c_ssize_t)
        # The supported Windows Python versions use this same clock for
        # time.monotonic(). MSG.time contains its low 32 bits.
        self._clock = _bind(kernel32, "GetTickCount64", ct.c_uint64)
        self._window: int | None = None
        self._registered = False
        self.registration_displaced = False

    def _registrations(self) -> list[_RawInputDevice]:
        count = ct.c_uint32()
        size = ct.sizeof(_RawInputDevice)
        result = self._registered_devices(None, ct.byref(count), size)
        if result == _UINT_MAX and ct.get_last_error() != _ERROR_INSUFFICIENT_BUFFER:
            raise OSError("Could not query raw input registrations")
        if count.value == 0:
            return []
        devices = (_RawInputDevice * count.value)()
        read = self._registered_devices(devices, ct.byref(count), size)
        if read > len(devices):
            raise OSError("Could not read raw input registrations")
        return devices[:read]

    def open(self) -> None:
        # A pre-registered system class avoids a Python window procedure.
        self._window = self._create(0, "STATIC", None, 0, 0, 0, 0, 0, _HWND_MESSAGE, None, None, None)
        if not self._window:
            raise OSError("Could not create the raw input window")
        if any(
            item.usage_page == _GENERIC_DESKTOP
            and (item.usage == _MOUSE or item.usage == 0 and item.flags & _RIDEV_PAGEONLY)
            for item in self._registrations()
        ):
            raise OSError("Mouse raw input is already registered in this process")
        request = _RawInputDevice(_GENERIC_DESKTOP, _MOUSE, _RIDEV_INPUTSINK, self._window)
        if not self._register(ct.byref(request), 1, ct.sizeof(request)):
            raise OSError("Could not register for raw mouse input")
        self._registered = True

    def _owns_registration(self) -> bool:
        return any(
            item.usage_page == _GENERIC_DESKTOP and item.usage == _MOUSE and item.window == self._window
            for item in self._registrations()
        )

    def close(self) -> bool:
        removed = True
        try:
            if self._registered:
                if self._owns_registration():
                    request = _RawInputDevice(_GENERIC_DESKTOP, _MOUSE, _RIDEV_REMOVE, None)
                    removed = bool(self._register(ct.byref(request), 1, ct.sizeof(request)))
                    removed = removed and not self._owns_registration()
                else:
                    self.registration_displaced = True
        except OSError:
            removed = False
        finally:
            destroyed = not self._window or bool(self._destroy(self._window))
        return removed and destroyed

    def pump(
        self,
        stop: threading.Event,
        movement: Callable[[int, int], None],
        expire: Callable[[int], None],
    ) -> None:
        message = _Message()
        while not stop.is_set():
            if not self._receive(message, movement):
                result = self._wait(0, None, 20, _QS_RAWINPUT, _MWMO_INPUTAVAILABLE)
                if result == _WAIT_TIMEOUT:
                    expire(self._clock())
                elif result != 0:
                    raise OSError("Raw input message wait failed")
        # Include input already queued at the final cursor sample. Bound this
        # pass so continuous movement cannot prevent shutdown.
        for _ in range(_MAX_RECENT_REPORTS):
            if not self._receive(message, movement):
                break

    def _receive(self, message: _Message, movement: Callable[[int, int], None]) -> bool:
        if not self._peek(ct.byref(message), self._window, _WM_INPUT, _WM_INPUT, _PM_REMOVE):
            return False
        if message.message != _WM_INPUT:
            raise OSError("Raw input message queue closed")
        try:
            if _motion_packet(self._read, message.lparam):
                now_ms = self._clock()
                age_ms = (now_ms - message.time) & _UINT_MAX
                if age_ms <= _HISTORY_MS:
                    movement(now_ms - age_ms, now_ms)
        finally:
            self._default(self._window, message.message, message.wparam, message.lparam)
        return True


class PointerMotion:
    """Summarize overlaps between mouse reports and adjacent cursor samples."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._worker: threading.Thread | None = None
        self._entered = False
        self._available = False
        self._release_confirmed: bool | None = None
        self._recent: deque[int] = deque(maxlen=_MAX_RECENT_REPORTS)
        self._pending: deque[tuple[int, int]] = deque(maxlen=_MAX_PENDING_CHANGES)
        self._changes = 0
        self._correlated = 0

    def __enter__(self) -> PointerMotion:
        if self._entered:
            raise RuntimeError("PointerMotion is single-use")
        self._entered = True
        if sys.platform != "win32":
            return self
        worker = threading.Thread(target=self._run, name="flowcraft-pointer-motion", daemon=False)
        self._worker = worker
        try:
            worker.start()
        except RuntimeError:
            return self
        except BaseException:
            self._shutdown()
            raise
        try:
            if not self._ready.wait(timeout=2.0):
                self._shutdown()
                with self._lock:
                    self._available = False
        except BaseException:
            self._shutdown()
            raise
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self._shutdown()

    def _shutdown(self) -> None:
        self._stop.set()
        if self._worker is not None and self._worker.ident is not None:
            self._worker.join()
        with self._lock:
            self._recent.clear()
            self._pending.clear()

    def _run(self) -> None:
        if not _LISTENER_SLOT.acquire(blocking=False):
            self._ready.set()
            return
        window = None
        try:
            window = _RawMouseWindow()
            window.open()
            with self._lock:
                self._available = True
            self._ready.set()
            window.pump(self._stop, self._device_moved, self._expire)
        except Exception:
            with self._lock:
                self._available = False
        finally:
            try:
                if window is not None:
                    released = window.close()
                    with self._lock:
                        self._release_confirmed = released
                        self._available = self._available and released and not window.registration_displaced
            except Exception:
                with self._lock:
                    self._release_confirmed = False
                    self._available = False
            finally:
                _LISTENER_SLOT.release()
                self._ready.set()

    def _discard_stale(self, cutoff: int) -> None:
        while self._recent and self._recent[0] < cutoff:
            self._recent.popleft()
        while self._pending and self._pending[0][1] < cutoff:
            self._pending.popleft()

    def _expire(self, now_ms: int) -> None:
        with self._lock:
            self._discard_stale(now_ms - _HISTORY_MS)

    def _device_moved(self, at_ms: int, received_ms: int) -> None:
        with self._lock:
            self._discard_stale(received_ms - _HISTORY_MS)
            for start, end in self._pending:
                if start < at_ms <= end:
                    self._pending.remove((start, end))
                    self._correlated += 1
                    return
            self._recent.append(at_ms)

    def cursor_changed(self, at: float, *, previous_sample_at: float) -> None:
        at_ms = round(at * 1000)
        previous_ms = round(previous_sample_at * 1000)
        with self._lock:
            self._changes += 1
            if not self._available:
                return
            start_ms = max(previous_ms, at_ms - _HISTORY_MS)
            self._discard_stale(at_ms - _HISTORY_MS)
            # System timestamps can coincide in a single timer tick.
            if start_ms == at_ms:
                start_ms -= 1
            if any(start_ms < event <= at_ms for event in self._recent):
                self._correlated += 1
            else:
                self._pending.append((start_ms, at_ms))
            self._recent = deque(
                (event for event in self._recent if event > at_ms), maxlen=_MAX_RECENT_REPORTS
            )

    def report(self) -> dict[str, object]:
        with self._lock:
            if not self._available:
                classification = "unavailable"
                correlated = unmatched = None
            else:
                correlated = self._correlated
                unmatched = self._changes - correlated
                if self._changes == 0:
                    classification = "no_cursor_changes"
                elif unmatched == 0:
                    classification = "device_correlated"
                elif correlated == 0:
                    classification = "unmatched"
                else:
                    classification = "mixed"
            result = {
                "status": "available" if self._available else "unavailable",
                "classification": classification,
                "cursor_changes": self._changes,
                "device_correlated_changes": correlated,
                "unmatched_changes": unmatched,
            }
            if self._release_confirmed is not None:
                result["release_confirmed"] = self._release_confirmed
            return result
