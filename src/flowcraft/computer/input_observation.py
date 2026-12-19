"""Passive, sampled observation of Windows foreground input state.

This module never activates a window, injects input, or reads document text.
Polling can detect observed changes; unchanged samples cannot exclude a change
that begins and ends between samples. Window handles are opaque identities, and
no window titles, typed keys, or application content are collected.
"""

from __future__ import annotations

from contextlib import ExitStack
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import sys
import threading
import time
from typing import Callable


@dataclass(frozen=True)
class InputSnapshot:
    foreground_hwnd: int
    focus_hwnd: int
    cursor_position: tuple[int, int]


def read_input_snapshot() -> InputSnapshot:
    """Read foreground window, foreground thread focus, and cursor position.

    GetGUIThreadInfo(0) refers to the current foreground thread, avoiding the
    observer thread's own focus. A foreground switch during these separate API
    calls is reported as a sampling error instead of a consistent snapshot.
    """
    if sys.platform != "win32":
        raise OSError("Windows input observation requires Windows")

    from ctypes import wintypes

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        ]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
    user32.GetGUIThreadInfo.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    foreground = int(user32.GetForegroundWindow() or 0)
    gui = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if not user32.GetGUIThreadInfo(0, ctypes.byref(gui)):
        raise ctypes.WinError(ctypes.get_last_error())
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise ctypes.WinError(ctypes.get_last_error())
    if foreground != int(user32.GetForegroundWindow() or 0):
        raise OSError("Foreground changed during input snapshot")
    return InputSnapshot(
        foreground_hwnd=foreground,
        focus_hwnd=int(gui.hwndFocus or 0),
        cursor_position=(point.x, point.y),
    )


class InputIsolationMonitor:
    """Observe input state for one bounded experiment without changing it.

    ``reader`` permits deterministic tests without an interactive desktop.
    Errors retain only exception class names, never arbitrary exception text.
    A monitor instance is single-use so successive experiments cannot silently
    share their baseline or counters.
    """

    def __init__(
        self,
        interval_seconds: float = 0.01,
        *,
        reader: Callable[[], InputSnapshot] | None = None,
        correlate_pointer_motion: bool = False,
    ) -> None:
        if not math.isfinite(interval_seconds) or interval_seconds <= 0:
            raise ValueError("interval_seconds must be finite and positive")
        self.interval_seconds = float(interval_seconds)
        self._reader = reader or read_input_snapshot
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._closed = False
        self._started_utc: str | None = None
        self._stopped_utc: str | None = None
        self._started_monotonic: float | None = None
        self._stopped_monotonic: float | None = None
        self._baseline: InputSnapshot | None = None
        self._first_change_ms: dict[str, int] = {}
        self._max_cursor_distance = 0.0
        self._last: InputSnapshot | None = None
        self._last_sample_time: float | None = None
        self._last_sample_valid = False
        self._sample_count = 0
        self._sample_errors = 0
        self._error_types: dict[str, int] = {}
        self._change_counts = {"foreground": 0, "focus": 0, "cursor": 0}
        self._changed = {"foreground": False, "focus": False, "cursor": False}
        self._gap_count = 0
        self._gap_sum = 0.0
        self._max_gap = 0.0
        self._max_reader_seconds = 0.0
        self._worker_failed = False
        self._correlate_pointer_motion = correlate_pointer_motion
        self._resources = ExitStack()
        self._pointer_motion = None
        self._pointer_motion_report: dict[str, object] | None = None

    def __enter__(self) -> InputIsolationMonitor:
        self.start()
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.stop()
        return False

    def start(self) -> None:
        if self._started:
            raise RuntimeError("InputIsolationMonitor is single-use")
        self._started = True
        try:
            if self._correlate_pointer_motion:
                from flowcraft.diagnostics.pointer_motion import PointerMotion

                self._pointer_motion = self._resources.enter_context(PointerMotion())
            self._started_utc = datetime.now(timezone.utc).isoformat()
            self._started_monotonic = time.monotonic()
            if not self._sample():
                self._closed = True
                self._mark_stopped()
                raise RuntimeError("Could not establish input observation baseline")
            self._thread = threading.Thread(
                target=self._run, name="flowcraft-input-observer", daemon=True
            )
            self._thread.start()
        except BaseException:
            self._finish_pointer_motion()
            raise

    def stop(self) -> None:
        if self._closed:
            return
        try:
            self._stop_event.set()
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                if self._thread.is_alive():
                    raise RuntimeError("Input observation reader did not stop")
            if self._started:
                # Include the experiment's final state even when it ends before the next poll.
                if self._baseline is not None and not self._worker_failed:
                    self._sample()
                self._closed = True
                self._mark_stopped()
        finally:
            self._finish_pointer_motion()

    def _finish_pointer_motion(self) -> None:
        with self._lock:
            motion, self._pointer_motion = self._pointer_motion, None
        self._resources.close()
        if motion is not None:
            with self._lock:
                self._pointer_motion_report = motion.report()

    def _mark_stopped(self) -> None:
        with self._lock:
            self._stopped_monotonic = time.monotonic()
            self._stopped_utc = datetime.now(timezone.utc).isoformat()

    def _record_error(self, exc: BaseException) -> None:
        with self._lock:
            self._sample_errors += 1
            self._last_sample_valid = False
            name = type(exc).__name__
            self._error_types[name] = self._error_types.get(name, 0) + 1

    def _sample(self) -> bool:
        started = time.monotonic()
        try:
            snapshot = self._reader()
            if not isinstance(snapshot, InputSnapshot):
                raise TypeError("Input reader must return InputSnapshot")
        except Exception as exc:
            self._record_error(exc)
            return False
        sampled_at = time.monotonic()
        with self._lock:
            self._max_reader_seconds = max(
                self._max_reader_seconds, sampled_at - started
            )
            previous_at = self._last_sample_time
            if previous_at is not None:
                gap = sampled_at - previous_at
                self._gap_count += 1
                self._gap_sum += gap
                self._max_gap = max(self._max_gap, gap)
            self._last_sample_time = sampled_at
            if self._baseline is None:
                self._baseline = snapshot
            self._max_cursor_distance = max(self._max_cursor_distance,
                math.dist(snapshot.cursor_position, self._baseline.cursor_position))
            if self._last is not None:
                for kind, previous, current in (
                    ("foreground", self._last.foreground_hwnd, snapshot.foreground_hwnd),
                    ("focus", self._last.focus_hwnd, snapshot.focus_hwnd),
                    ("cursor", self._last.cursor_position, snapshot.cursor_position),
                ):
                    if current != previous:
                        if kind not in self._first_change_ms and self._started_monotonic is not None:
                            self._first_change_ms[kind] = round((sampled_at - self._started_monotonic) * 1000)
                        self._change_counts[kind] += 1
                        self._changed[kind] = True
                        if kind == "cursor" and self._last_sample_valid and self._pointer_motion is not None:
                            self._pointer_motion.cursor_changed(sampled_at, previous_sample_at=previous_at)
            self._last = snapshot
            self._last_sample_valid = True
            self._sample_count += 1
        return True

    def _run(self) -> None:
        try:
            while not self._stop_event.wait(self.interval_seconds):
                self._sample()
        except BaseException as exc:
            self._record_error(exc)
            with self._lock:
                self._worker_failed = True
        finally:
            self._mark_stopped()

    def report(self) -> dict[str, object]:
        with self._lock:
            end = self._stopped_monotonic or time.monotonic()
            running = self._thread is not None and self._thread.is_alive()
            valid = (
                self._sample_count >= 2
                and self._sample_errors == 0
                and not self._worker_failed
                and not any(self._changed.values())
            )
            report: dict[str, object] = {
                "observation_method": "passive_win32_polling",
                "limitation": "Changes entirely between samples may be missed.",
                "requested_interval_seconds": self.interval_seconds,
                "started_utc": self._started_utc,
                "stopped_utc": self._stopped_utc,
                "elapsed_seconds": (
                    end - self._started_monotonic
                    if self._started_monotonic is not None
                    else 0.0
                ),
                "running": running,
                "worker_failed": self._worker_failed,
                "sample_count": self._sample_count,
                "sample_errors": self._sample_errors,
                "error_types": dict(self._error_types),
                "foreground_changed": self._changed["foreground"],
                "focus_changed": self._changed["focus"],
                "cursor_changed": self._changed["cursor"],
                "observed_change_counts": dict(self._change_counts),
                "first_change_ms": dict(self._first_change_ms),
                "max_cursor_distance_px": round(self._max_cursor_distance, 2),
                "mean_sample_gap_seconds": (
                    self._gap_sum / self._gap_count if self._gap_count else 0.0
                ),
                "max_sample_gap_seconds": self._max_gap,
                "max_reader_seconds": self._max_reader_seconds,
                "no_input_changes_observed": valid,
            }
            if self._pointer_motion_report is not None:
                motion = self._pointer_motion_report
                count = motion.get("device_correlated_changes")
                correlated = count if isinstance(count, int) else 0
                report["pointer_motion"] = motion
                report["isolation_diagnostics"] = {
                    "user_input_may_have_coincided": correlated > 0,
                    "cursor_source_unknown": self._change_counts["cursor"] > correlated,
                    "foreground_changed": self._changed["foreground"],
                    "focus_changed": self._changed["focus"],
                }
            return report
