"""Owned Win32 controls for synthetic background-input experiments.

This target runs only on the private Desktop assigned by its parent. It never
creates/switches desktops or injects input. Its bounded state file is an oracle
for messages actually received by these controls, not a model tool result.
"""
from __future__ import annotations

import argparse
from collections import Counter
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import time
import uuid

from flowcraft.paths import PROJECT_ROOT
from flowcraft.computer.private_desktop import DesktopAPI, enable_physical_dpi, validate_desktop_name
from flowcraft.diagnostics.controls_fixture import (
    CB_ADDSTRING, CB_GETCURSEL, CB_GETDROPPEDSTATE, CB_SETCURSEL,
    CHOICES, COMBO_ID, CONTROLS_MODE, MODAL_TITLE, OPEN_MODAL_LABEL, WM_OPEN_MODAL, WM_RELAYOUT,
)


TEXT_LIMIT = 256
EVENT_LIMIT = 256
VK_LIMIT = 64
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
EVENT_NAMES = {WM_KEYDOWN: "WM_KEYDOWN", WM_KEYUP: "WM_KEYUP", WM_CHAR: "WM_CHAR",
               WM_LBUTTONDOWN: "WM_LBUTTONDOWN", WM_LBUTTONUP: "WM_LBUTTONUP"}
CONTROL_IDS = {"edit": 101, "button": 102, "canvas": 103, "checkbox": 104}
LAYOUT = {"edit": (26, 78, 546, 112), "button": (602, 108, 226, 48),
          "canvas": (26, 258, 802, 242), "checkbox": (602, 160, 226, 36)}


def checked_directory(value: str | Path) -> Path:
    """Accept exactly one generated fixture directory, with no reparse aliases."""
    path = Path(value)
    base = PROJECT_ROOT / ".runtime/background-cu"
    if (not path.is_absolute() or path.name != "fixture" or path.parent.parent != base
            or str(uuid.UUID(path.parent.name)) != path.parent.name):
        raise ValueError("Fixture directory must be a generated FlowCraft background run")
    if path.resolve() != path or not path.is_dir():
        raise ValueError("Fixture directory must exist without symbolic-link aliases")
    for parent in (path, path.parent, base):
        if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
            raise ValueError("Fixture directory cannot be a reparse alias")
    return path


def assert_private_desktop(name: str, api=None) -> str:
    name = validate_desktop_name(name)
    api = api or DesktopAPI()
    if api.thread_name() != name or api.input_name() == name:
        raise RuntimeError("Fixture must remain on its assigned non-input Desktop")
    return name


class FixtureState:
    """Pure bounded oracle; native procedures call this after receiving messages."""
    def __init__(self):
        self.text = ""
        self.button_clicks = 0
        self.checkbox_checked = False
        self.canvas_text = ""
        self.canvas_clicks = 0
        self.canvas_cursor = 0
        self.canvas_position = [4, 4]
        self.edit_change_notifications = 0
        self.wm_input_count = 0
        self.events = []
        self.event_counts = Counter()
        self.key_down_vks = []
        self.key_up_vks = []
        self.revision = 0
        self.closed = False
        self.error_type = None
        self._pending_high = None
        self._canvas_pressed = False

    def record(self, control: str, message: int, wparam: int, lparam: int = 0) -> bool:
        if control not in CONTROL_IDS or message not in EVENT_NAMES:
            return False
        event = {"control": control, "kind": EVENT_NAMES[message]}
        if message in (WM_KEYDOWN, WM_KEYUP):
            vk = int(wparam) & 0xFFFF
            event["vk"] = vk
            values = self.key_down_vks if message == WM_KEYDOWN else self.key_up_vks
            values.append(vk)
            del values[:-VK_LIMIT]
        elif message == WM_CHAR:
            event["codepoint"] = int(wparam) & 0xFFFF
        else:
            event["x"] = ctypes.c_short(int(lparam) & 0xFFFF).value
            event["y"] = ctypes.c_short((int(lparam) >> 16) & 0xFFFF).value
        self.events.append(event)
        del self.events[:-EVENT_LIMIT]
        key = control + "." + event["kind"]
        self.event_counts[key] = min(1_000_000, self.event_counts[key] + 1)
        self.revision += 1
        return True

    def set_edit_text(self, text: str):
        self.text = text[:TEXT_LIMIT]

    def button_clicked(self):
        self.button_clicks = min(1_000_000, self.button_clicks + 1)
        self.revision += 1

    def canvas_press(self):
        self._canvas_pressed = True

    def canvas_release(self):
        if self._canvas_pressed:
            self.canvas_clicks = min(1_000_000, self.canvas_clicks + 1)
            self.revision += 1
        self._canvas_pressed = False

    def raw_input_received(self):
        # Counts only; never retrieve a HID payload or user key data.
        self.wm_input_count = min(1_000_000, self.wm_input_count + 1)

    def _insert_canvas(self, text):
        if len(self.canvas_text) >= TEXT_LIMIT:
            return
        self.canvas_text = (self.canvas_text[:self.canvas_cursor] + text
                            + self.canvas_text[self.canvas_cursor:])[:TEXT_LIMIT]
        self.canvas_cursor = min(self.canvas_cursor + len(text), len(self.canvas_text))

    def canvas_char(self, codeunit: int):
        """Combine actual UTF-16 WM_CHAR pairs; retain received units in events."""
        codeunit = int(codeunit) & 0xFFFF
        if 0xD800 <= codeunit <= 0xDBFF:
            self._pending_high = codeunit
            return
        if 0xDC00 <= codeunit <= 0xDFFF:
            if self._pending_high is not None:
                point = 0x10000 + ((self._pending_high - 0xD800) << 10) + codeunit - 0xDC00
                self._pending_high = None
                self._insert_canvas(chr(point))
            return
        self._pending_high = None
        if codeunit == 8:
            if self.canvas_cursor:
                self.canvas_text = (self.canvas_text[:self.canvas_cursor - 1]
                                    + self.canvas_text[self.canvas_cursor:])
                self.canvas_cursor -= 1
        elif codeunit == 13:
            self._insert_canvas("\n")
        elif codeunit == 9 or codeunit >= 32:
            self._insert_canvas(chr(codeunit))

    def canvas_key(self, vk: int):
        if vk == 0x25:  # Left
            self.canvas_cursor = max(0, self.canvas_cursor - 1)
            self.canvas_position[0] = max(0, self.canvas_position[0] - 1)
        elif vk == 0x27:  # Right
            self.canvas_cursor = min(len(self.canvas_text), self.canvas_cursor + 1)
            self.canvas_position[0] = min(20, self.canvas_position[0] + 1)
        elif vk == 0x26:  # Up
            self.canvas_position[1] = max(0, self.canvas_position[1] - 1)
        elif vk == 0x28:  # Down
            self.canvas_position[1] = min(20, self.canvas_position[1] + 1)
        elif vk == 0x24:  # Home
            self.canvas_cursor = 0
        elif vk == 0x23:  # End
            self.canvas_cursor = len(self.canvas_text)
        elif vk == 0x2E and self.canvas_cursor < len(self.canvas_text):
            self.canvas_text = (self.canvas_text[:self.canvas_cursor]
                                + self.canvas_text[self.canvas_cursor + 1:])

    def snapshot(self):
        return {"schema": 1, "text": self.text, "button_clicks": self.button_clicks,
                "checkbox_checked": self.checkbox_checked,
                "canvas_text": self.canvas_text, "canvas_clicks": self.canvas_clicks,
                "canvas_cursor": self.canvas_cursor, "canvas_position": list(self.canvas_position),
                "edit_change_notifications": self.edit_change_notifications,
                "wm_input_count": self.wm_input_count,
                "events": [dict(event) for event in self.events],
                "event_counts": dict(self.event_counts), "last_event": dict(self.events[-1]) if self.events else None,
                "key_down_vks": list(self.key_down_vks), "key_up_vks": list(self.key_up_vks),
                "revision": self.revision, "closed": self.closed, "error_type": self.error_type}


def _atomic_json(path: Path, value):
    # Surrogate units may transiently occur in the native Edit between a pair of
    # WM_CHAR messages. Escaped JSON keeps those states valid UTF-8 on disk.
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=True, indent=2), encoding="utf-8")
    # Windows readers may briefly deny replacement while holding the previous
    # state file. Retry only this log commit, never the received GUI action or
    # creation of its next state. A sustained failure still aborts visibly.
    deadline = time.monotonic() + .3
    while True:
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.005)


class _NativeFixture:
    def __init__(self, directory: Path, desktop: str):
        if sys.platform != "win32":
            raise OSError("The native fixture requires Windows")
        self.directory, self.desktop = directory, desktop
        self.model = FixtureState()
        self.hwnd = 0
        self.children = {}
        self.controls_mode = False
        self.original_procs = {}
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.result_type = ctypes.c_ssize_t
        self.proc_type = ctypes.WINFUNCTYPE(self.result_type, wintypes.HWND, wintypes.UINT,
                                           wintypes.WPARAM, wintypes.LPARAM)
        self.main_callback = self.proc_type(self._safe_main)
        self.canvas_callback = self.proc_type(self._safe_canvas)
        self.native_callback = self.proc_type(self._safe_native)
        self._bind()
        self.instance = self.kernel.GetModuleHandleW(None)
        self.class_name = "FlowCraftBackgroundFixture-" + directory.parent.name
        self.canvas_class = self.class_name + "-Canvas"
        self.font = self.gdi.CreateFontW(-20, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
        if not self.font:
            raise ctypes.WinError(ctypes.get_last_error())
        self.raw_input_registration = {"attempted": False, "registered": False,
                                       "counts_only": True, "payload_read": False}

    def _bind(self):
        def bind(lib, name, arguments, result):
            function = getattr(lib, name)
            function.argtypes, function.restype = arguments, result
        bind(self.kernel, "GetModuleHandleW", [wintypes.LPCWSTR], wintypes.HMODULE)
        bind(self.user, "RegisterClassExW", [ctypes.c_void_p], wintypes.WORD)
        bind(self.user, "UnregisterClassW", [wintypes.LPCWSTR, wintypes.HINSTANCE], wintypes.BOOL)
        bind(self.user, "CreateWindowExW", [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
             wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
             wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p], wintypes.HWND)
        bind(self.user, "DefWindowProcW", [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], self.result_type)
        bind(self.user, "CallWindowProcW", [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
             wintypes.WPARAM, wintypes.LPARAM], self.result_type)
        bind(self.user, "SetWindowLongPtrW", [wintypes.HWND, ctypes.c_int, self.result_type], self.result_type)
        bind(self.user, "MoveWindow", [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, wintypes.BOOL], wintypes.BOOL)
        bind(self.user, "SendMessageW", [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], self.result_type)
        bind(self.user, "PostMessageW", [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL)
        bind(self.user, "MessageBoxW", [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT], ctypes.c_int)
        for name in ("ShowWindow",):
            bind(self.user, name, [wintypes.HWND, ctypes.c_int], wintypes.BOOL)
        for name in ("UpdateWindow", "DestroyWindow", "IsWindow"):
            bind(self.user, name, [wintypes.HWND], wintypes.BOOL)
        bind(self.user, "PostQuitMessage", [ctypes.c_int], None)
        bind(self.user, "SetFocus", [wintypes.HWND], wintypes.HWND)
        bind(self.user, "GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int)
        bind(self.user, "GetWindowRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL)
        bind(self.user, "GetClientRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL)
        bind(self.user, "InvalidateRect", [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL], wintypes.BOOL)
        bind(self.user, "DrawTextW", [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
             ctypes.POINTER(wintypes.RECT), wintypes.UINT], ctypes.c_int)
        bind(self.user, "FillRect", [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH], ctypes.c_int)
        bind(self.user, "GetMessageW", [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT], wintypes.BOOL)
        bind(self.user, "TranslateMessage", [ctypes.POINTER(wintypes.MSG)], wintypes.BOOL)
        bind(self.user, "DispatchMessageW", [ctypes.POINTER(wintypes.MSG)], self.result_type)
        bind(self.gdi, "CreateSolidBrush", [wintypes.DWORD], wintypes.HBRUSH)
        bind(self.gdi, "DeleteObject", [wintypes.HGDIOBJ], wintypes.BOOL)
        bind(self.gdi, "SelectObject", [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ)
        bind(self.gdi, "SetBkMode", [wintypes.HDC, ctypes.c_int], ctypes.c_int)
        bind(self.gdi, "SetTextColor", [wintypes.HDC, wintypes.DWORD], wintypes.DWORD)
        bind(self.gdi, "CreateFontW", [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR], wintypes.HFONT)

    def _persist(self):
        _atomic_json(self.directory / "state.json", self.model.snapshot())

    def _error(self, error):
        self.model.error_type = type(error).__name__
        try:
            self._persist()
        except Exception:
            pass
        if self.hwnd:
            self.user.PostMessageW(self.hwnd, 0x0010, 0, 0)

    def _safe_main(self, hwnd, message, wparam, lparam):
        try:
            return self._main(hwnd, message, wparam, lparam)
        except Exception as error:
            self._error(error)
            return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def _safe_canvas(self, hwnd, message, wparam, lparam):
        try:
            return self._canvas(hwnd, message, wparam, lparam)
        except Exception as error:
            self._error(error)
            return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def _safe_native(self, hwnd, message, wparam, lparam):
        original = self.original_procs.get(int(hwnd))
        if not original:
            return self.user.DefWindowProcW(hwnd, message, wparam, lparam)
        try:
            name = next(name for name in ("edit", "button", "checkbox") if int(hwnd) == self.children.get(name))
            recorded = self.model.record(name, message, wparam, lparam)
            result = self.user.CallWindowProcW(original, hwnd, message, wparam, lparam)
            sync_text = name == "edit" and (recorded or message in (0x000C, 0x00C2))
            if sync_text:
                self._read_edit()
            if recorded or sync_text:
                self._persist()
                self.user.InvalidateRect(self.hwnd, None, False)
            return result
        except Exception as error:
            self._error(error)
            return 0

    def _read_edit(self):
        if self.children.get("edit"):
            buffer = ctypes.create_unicode_buffer(TEXT_LIMIT + 1)
            self.user.GetWindowTextW(self.children["edit"], buffer, len(buffer))
            self.model.set_edit_text(buffer.value)

    def _read_checkbox(self):
        if self.children.get("checkbox"):
            self.model.checkbox_checked = self.user.SendMessageW(self.children["checkbox"], 0x00F0, 0, 0) == 1  # BM_GETCHECK

    def _main(self, hwnd, message, wparam, lparam):
        if self.controls_mode and message == WM_RELAYOUT and not wparam and not lparam:
            assert_private_desktop(self.desktop)
            x, y, width, height = LAYOUT['button']
            return int(self.user.MoveWindow(self.children['button'], x - 18, y, width, height, True))
        if self.controls_mode and message == WM_OPEN_MODAL and not wparam and not lparam:
            self._controls_dialog()
            return 0
        if message == 0x00FF:  # WM_INPUT: keep an independent count, read no payload.
            self.model.raw_input_received()
            self._persist()
            return self.user.DefWindowProcW(hwnd, message, wparam, lparam)
        if message == 0x0111:  # WM_COMMAND
            control_id, notification = int(wparam) & 0xFFFF, (int(wparam) >> 16) & 0xFFFF
            if control_id == CONTROL_IDS["button"] and notification == 0 and int(lparam) == self.children.get("button"):
                self.model.button_clicked()
                self._persist()
                self.user.InvalidateRect(hwnd, None, False)
                if self.controls_mode and not self.user.PostMessageW(hwnd, WM_OPEN_MODAL, 0, 0):
                    raise ctypes.WinError(ctypes.get_last_error())
            elif (control_id == CONTROL_IDS["checkbox"] and notification == 0
                  and int(lparam) == self.children.get("checkbox")):
                self._read_checkbox()
                self._persist()
            elif (control_id == CONTROL_IDS["edit"] and notification == 0x0300
                  and int(lparam) == self.children.get("edit")):
                self.model.edit_change_notifications += 1
                self._read_edit()
                self._persist()
                self.user.InvalidateRect(hwnd, None, False)
            return 0
        if message == 0x000F:
            self._paint_message(hwnd, canvas=False)
            return 0
        if message == 0x0318:  # WM_PRINTCLIENT; default WM_PRINT also draws child controls.
            self._draw(hwnd, wparam, canvas=False)
            return 0
        if message == 0x0010:
            self._read_edit()
            self._read_checkbox()
            self.user.DestroyWindow(hwnd)
            return 0
        if message == 0x0002:
            self.model.closed = True
            self._persist()
            self.user.PostQuitMessage(0)
            return 0
        return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def _canvas(self, hwnd, message, wparam, lparam):
        recorded = self.model.record("canvas", message, wparam, lparam)
        if message == WM_LBUTTONDOWN:
            # This HWND is on the already-verified non-input Desktop. Focus is
            # local to the fixture's own thread; no foreground API is called.
            self.user.SetFocus(hwnd)
            self.model.canvas_press()
        elif message == WM_LBUTTONUP:
            self.model.canvas_release()
        elif message == WM_CHAR:
            self.model.canvas_char(wparam)
        elif message == WM_KEYDOWN:
            self.model.canvas_key(int(wparam))
        if recorded:
            self._persist()
            self.user.InvalidateRect(hwnd, None, False)
            return 0
        if message == 0x000F:
            self._paint_message(hwnd, canvas=True)
            return 0
        if message in (0x0317, 0x0318):
            self._draw(hwnd, wparam, canvas=True)
            return 0
        if message == 0x003D:  # No custom UIA/MSAA value, invoke or text provider.
            return 0
        return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def _paint_message(self, hwnd, *, canvas):
        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL), ("rcPaint", wintypes.RECT),
                        ("fRestore", wintypes.BOOL), ("fIncUpdate", wintypes.BOOL), ("rgbReserved", ctypes.c_byte * 32)]
        self.user.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        self.user.BeginPaint.restype = wintypes.HDC
        self.user.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        self.user.EndPaint.restype = wintypes.BOOL
        paint = PAINTSTRUCT()
        dc = self.user.BeginPaint(hwnd, ctypes.byref(paint))
        try:
            self._draw(hwnd, dc, canvas=canvas)
        finally:
            self.user.EndPaint(hwnd, ctypes.byref(paint))

    def _draw(self, hwnd, dc, *, canvas):
        rect = wintypes.RECT()
        self.user.GetClientRect(hwnd, ctypes.byref(rect))
        brush = self.gdi.CreateSolidBrush(0x00F8F5EF if canvas else 0x00FFF9F4)
        self.user.FillRect(dc, ctypes.byref(rect), brush)
        self.gdi.DeleteObject(brush)
        old_font = self.gdi.SelectObject(dc, self.font)
        self.gdi.SetBkMode(dc, 1)
        self.gdi.SetTextColor(dc, 0x003D3021)
        def text(value, bounds):
            target = wintypes.RECT(*bounds)
            self.user.DrawTextW(dc, value, -1, ctypes.byref(target), 0x0010 | 0x0800)
        if canvas:
            text("Custom canvas — no UIA value/invoke provider", (16, 12, rect.right - 12, 42))
            text(f"Clicks: {self.model.canvas_clicks}    Caret: {self.model.canvas_cursor}    Direction marker: {self.model.canvas_position}",
                 (16, 47, rect.right - 12, 78))
            text(self.model.canvas_text or "Click here, then send synthetic characters and arrow keys.",
                 (16, 88, rect.right - 12, rect.bottom - 14))
        else:
            text("FlowCraft synthetic background input fixture", (26, 18, 830, 50))
            text("Native Edit", (26, 50, 500, 76))
            text("Native Button", (602, 74, 830, 102))
            text(f"Button clicks: {self.model.button_clicks}    Edit changes: {self.model.edit_change_notifications}    Events: {self.model.revision}",
                 (26, 208, 830, 242))
            text("Owned private Desktop only. State is an independent bounded message oracle.", (26, 530, 830, 592))
        self.gdi.SelectObject(dc, old_font)

    def _register(self, name, callback):
        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", self.proc_type),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                        ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]
        declaration = WNDCLASSEXW()
        declaration.cbSize = ctypes.sizeof(declaration)
        declaration.style = 0x0003
        declaration.lpfnWndProc = callback
        declaration.hInstance, declaration.hbrBackground = self.instance, 6
        declaration.lpszClassName = name
        if not self.user.RegisterClassExW(ctypes.byref(declaration)):
            raise ctypes.WinError(ctypes.get_last_error())

    def _raw_input(self, *, remove=False):
        class RAWINPUTDEVICE(ctypes.Structure):
            _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                        ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]
        devices = (RAWINPUTDEVICE * 2)()
        for item, usage in zip(devices, (2, 6)):  # Mouse and keyboard, this process/window only.
            item.usUsagePage, item.usUsage = 1, usage
            item.dwFlags = 0x0001 if remove else 0x0100  # REMOVE / INPUTSINK; never NOLEGACY.
            item.hwndTarget = None if remove else self.hwnd
        function = self.user.RegisterRawInputDevices
        function.argtypes, function.restype = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT], wintypes.BOOL
        ok = bool(function(devices, len(devices), ctypes.sizeof(RAWINPUTDEVICE)))
        if not remove:
            self.raw_input_registration.update(attempted=True, registered=ok, flags="RIDEV_INPUTSINK",
                                               error_code=0 if ok else ctypes.get_last_error())

    def _file_dialog(self, mode):
        """A genuine Windows picker. Never open or write the returned filename."""
        import win32gui
        import win32con
        assert_private_desktop(self.desktop)
        opening = mode == 'open'
        show = win32gui.GetOpenFileNameW if opening else win32gui.GetSaveFileNameW
        expected = self.directory / ('sample.txt' if opening else 'result.txt')
        flags = (win32con.OFN_NOCHANGEDIR | win32con.OFN_EXPLORER | win32con.OFN_PATHMUSTEXIST
                 | 0x02000000 | (win32con.OFN_FILEMUSTEXIST if opening else win32con.OFN_OVERWRITEPROMPT))
        try:
            selected, *_ = show(hwndOwner=self.hwnd, InitialDir=str(self.directory),
                                Title='Open' if opening else 'Save As', Flags=flags)
        except win32gui.error as error:
            if error.winerror != 0:
                raise
            selected = None
        _atomic_json(self.directory / 'selection.json', {'matched': selected == str(expected)})

    def _create_combo(self):
        combo = self.user.CreateWindowExW(0, 'ComboBox', '', 0x50210003, 602, 202, 226, 130,
                                          self.hwnd, COMBO_ID, self.instance, None)
        if not combo:
            raise ctypes.WinError(ctypes.get_last_error())
        self.user.SendMessageW(combo, 0x0030, self.font, 1)
        for choice in CHOICES:
            text = ctypes.create_unicode_buffer(choice)
            if self.user.SendMessageW(combo, CB_ADDSTRING, 0, ctypes.addressof(text)) < 0:
                raise RuntimeError('Fixture could not create its native choices')
        if self.user.SendMessageW(combo, CB_SETCURSEL, 0, 0) != 0:
            raise RuntimeError('Fixture could not set its initial choice')
        return int(combo)

    def _controls_dialog(self):
        assert_private_desktop(self.desktop)
        combo = self.children['combo']
        choice = self.user.SendMessageW(combo, CB_GETCURSEL, 0, 0)
        self._read_checkbox()
        checked = self.model.checkbox_checked
        collapsed = self.user.SendMessageW(combo, CB_GETDROPPEDSTATE, 0, 0) == 0
        summary = f'Choice: {CHOICES[choice] if 0 <= choice < len(CHOICES) else "Unavailable"}\nEnabled: {checked}'
        reply = self.user.MessageBoxW(self.hwnd, summary, MODAL_TITLE, 0x0001)
        if not reply:
            raise ctypes.WinError(ctypes.get_last_error())
        _atomic_json(self.directory / 'controls-result.json', {
            'selected_index': choice, 'checkbox_checked': checked,
            'dropdown_closed': collapsed, 'confirmed': reply == 1,
        })

    def run(self, file_dialog=None):
        import psutil
        self.controls_mode = file_dialog == CONTROLS_MODE
        self._register(self.class_name, self.main_callback)
        self._register(self.canvas_class, self.canvas_callback)
        try:
            self.hwnd = int(self.user.CreateWindowExW(0, self.class_name, "FlowCraft Background Fixture " + self.directory.parent.name,
                            0x00CA0000, 64, 64, 880, 660, None, None, self.instance, None) or 0)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            for name, (x, y, width, height) in LAYOUT.items():
                class_name = {"edit": "Edit", "button": "Button", "canvas": self.canvas_class, "checkbox": "Button"}[name]
                style = 0x50010000
                if name == "edit": style |= 0x00800000 | 0x0004 | 0x0040 | 0x0100
                if name == "checkbox": style |= 0x0003  # BS_AUTOCHECKBOX; native UIA TogglePattern.
                caption = "Increment button" if name == "button" else "Enable option" if name == "checkbox" else ""
                if self.controls_mode and name == 'button':
                    caption = OPEN_MODAL_LABEL
                child = int(self.user.CreateWindowExW(0, class_name, caption, style, x, y, width, height,
                            self.hwnd, CONTROL_IDS[name], self.instance, None) or 0)
                if not child:
                    raise ctypes.WinError(ctypes.get_last_error())
                self.children[name] = child
                self.user.SendMessageW(child, 0x0030, self.font, 1)  # WM_SETFONT, only own controls.
                if name in ("edit", "button", "checkbox"):
                    pointer = ctypes.cast(self.native_callback, ctypes.c_void_p).value
                    ctypes.set_last_error(0)
                    original = self.user.SetWindowLongPtrW(child, -4, pointer)
                    if not original and ctypes.get_last_error():
                        raise ctypes.WinError(ctypes.get_last_error())
                    self.original_procs[child] = original
                if name == "edit":
                    self.user.SendMessageW(child, 0x00C5, TEXT_LIMIT, 0)  # EM_SETLIMITTEXT
            if self.controls_mode:
                self.children['combo'] = self._create_combo()
            self.user.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE; Desktop itself stays inactive.
            self.user.UpdateWindow(self.hwnd)
            self._raw_input()
            self._persist()
            windows = {}
            for name in LAYOUT:
                child = self.children[name]
                rect = wintypes.RECT()
                self.user.GetWindowRect(child, ctypes.byref(rect))
                x, y, width, height = LAYOUT[name]
                windows[name] = {"hwnd": child, "control_id": CONTROL_IDS[name],
                                 "client_rect": [x, y, x + width, y + height],
                                 "screen_rect": [rect.left, rect.top, rect.right, rect.bottom],
                                 "class_name": {"edit": "Edit", "button": "Button", "canvas": self.canvas_class, "checkbox": "Button"}[name],
                                 "custom_uia_provider": False}
            owner = psutil.Process(os.getpid())
            _atomic_json(self.directory / "ready.json", {"schema": 1, "pid": owner.pid, "created": owner.create_time(),
                "desktop": self.desktop, "hwnd": self.hwnd, "edit_hwnd": self.children["edit"],
                "button_hwnd": self.children["button"], "canvas_hwnd": self.children["canvas"],
                "checkbox_hwnd": self.children["checkbox"],
                "controls": windows, "layout": {name: list(box) for name, box in LAYOUT.items()},
                "text_limit": TEXT_LIMIT, "event_limit": EVENT_LIMIT, "canvas_uia_patterns": [],
                "raw_input_registration": dict(self.raw_input_registration),
                **({'combo_hwnd': self.children['combo']} if self.controls_mode else {})})
            if file_dialog and not self.controls_mode:
                self._file_dialog(file_dialog)
            message = wintypes.MSG()
            while True:
                status = self.user.GetMessageW(ctypes.byref(message), None, 0, 0)
                if status == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                if not status:
                    break
                self.user.TranslateMessage(ctypes.byref(message))
                self.user.DispatchMessageW(ctypes.byref(message))
            return 0 if self.model.error_type is None else 1
        finally:
            if self.raw_input_registration.get("registered"):
                self._raw_input(remove=True)
            if self.hwnd and self.user.IsWindow(self.hwnd):
                self.user.DestroyWindow(self.hwnd)
            if self.font:
                self.gdi.DeleteObject(self.font)
            self.user.UnregisterClassW(self.canvas_class, self.instance)
            self.user.UnregisterClassW(self.class_name, self.instance)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--desktop", required=True)
    parser.add_argument("--file-dialog", choices=("open", "save", CONTROLS_MODE))
    args = parser.parse_args(argv)
    desktop = assert_private_desktop(args.desktop)
    directory = checked_directory(args.directory)
    enable_physical_dpi()
    return _NativeFixture(directory, desktop).run(args.file_dialog)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # No application/user text or environment is printed on failures.
        print(type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
