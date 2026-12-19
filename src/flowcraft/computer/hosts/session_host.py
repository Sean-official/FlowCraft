"""Connect a trusted host's own private window to the shared desktop action API."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import time
from typing import Callable

from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.computer.window_messages import NativeWindow, WindowBinding
from flowcraft.computer.accessible_menu import has_menu_role as _has_menu_role
from flowcraft.computer.diagnostic_stages import failure_point
from flowcraft.computer.session import ComputerSession
from flowcraft.computer.thread_dispatch import ThreadBoundBackend
from flowcraft.computer.native_driver import GenericNativeBackend, NativeContext, OwnedWindowTransition
from flowcraft.records import json_digest as digest
from flowcraft.computer.private_desktop import DesktopAPI, validate_desktop_name, window_thread_matches_desktop


def _private_thread(api, desktop):
    validate_desktop_name(desktop)
    if api.thread_name() != desktop or api.input_name() == desktop:
        raise Denied("A background session requires its own non-input Desktop")


def _active_popup(hwnd, api):
    """Read this GUI thread's active window without changing input state."""
    import ctypes
    from ctypes import wintypes
    import win32process

    class Info(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('flags', wintypes.DWORD),
                    *[(name, wintypes.HWND) for name in ('active', 'focus', 'capture', 'menu', 'move', 'caret')],
                    ('rect', wintypes.RECT)]
    thread, _ = win32process.GetWindowThreadProcessId(hwnd)
    info = Info(); info.size = ctypes.sizeof(info)
    query = api.user.GetGUIThreadInfo
    query.argtypes, query.restype = [wintypes.DWORD, ctypes.POINTER(Info)], wintypes.BOOL
    if not query(thread, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(info.active or 0) or None


def _owned_menu(parent, root, api, *, pixels_only=False):
    """Identify an owned popup by menu class or, in semantic mode, its accessible role."""
    import win32gui
    import win32process

    thread, pid = win32process.GetWindowThreadProcessId(parent)
    menus = []
    for hwnd in api.windows(api.thread_handle()):
        if (not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindow(hwnd, 4) != parent
                or not win32gui.IsWindowEnabled(hwnd)
                or tuple(win32process.GetWindowThreadProcessId(hwnd)) != (thread, pid)
                or pid != root.pid or not window_thread_matches_desktop(api, hwnd, thread, pid, root.desktop)
                or not win32gui.GetWindowLong(hwnd, -16) & 0x80000000):  # WS_POPUP
            continue
        name = win32gui.GetClassName(hwnd)
        if name != '#32768' and not name.startswith('WindowsForms10.'):
            continue
        # No hit-test on the desktop. Ask only this same-thread owned popup for
        # its client accessibility role. Tooltips and modeless panels stay out.
        if pixels_only and name != '#32768':
            continue
        if not pixels_only and not _has_menu_role(hwnd):
            continue
        if win32gui.GetWindow(hwnd, 4) != parent or tuple(win32process.GetWindowThreadProcessId(hwnd)) != (thread, pid):
            raise OwnedWindowTransition('Menu changed while confirming its owner')
        menus.append(hwnd)
    if len(menus) > 1:
        raise OwnedWindowTransition('There is no unique active submenu')
    return menus[0] if menus else None


def active_owned_binding(
    root: WindowBinding, api: DesktopAPI, *, owned_roots: tuple[WindowBinding, ...] = (),
    ignore_independent_windows: bool = False, pixels_only: bool = False,
) -> WindowBinding:
    """Follow only a unique chain of visible, same-process owned modal windows."""
    import win32gui
    import win32process

    _private_thread(api, root.desktop)
    anchors = {root.hwnd}
    for auxiliary in owned_roots:
        if (not isinstance(auxiliary, WindowBinding)
                or any(getattr(auxiliary, key) != getattr(root, key) for key in ('pid', 'created', 'desktop'))):
            raise Denied("Auxiliary root differs from the registered process or Desktop")
        NativeWindow(auxiliary).check()
        anchors.add(auxiliary.hwnd)
    active = root.hwnd
    popup = _active_popup(active, api)
    if popup and popup != root.hwnd and win32gui.IsWindowVisible(popup) and win32gui.IsWindowEnabled(popup):
        current = popup
        for _ in range(8):
            if current in anchors:
                active = popup
                break
            thread, pid = win32process.GetWindowThreadProcessId(current)
            if pid != root.pid or not window_thread_matches_desktop(api, current, thread, pid, root.desktop):
                raise Denied("Active popup is outside the owned process or Desktop")
            current = win32gui.GetWindow(current, 4)
            if not current:
                if ignore_independent_windows and win32gui.IsWindowEnabled(root.hwnd):
                    break  # The usable task root stays the only authorized scope.
                raise Denied("Active popup is outside the registered owner chain")
        else:
            raise Conflict("Active popup owner chain exceeds its bound")
    visited = set()
    while not win32gui.IsWindowEnabled(active):
        if active in visited or len(visited) >= 8:
            raise Conflict("Owned modal window chain cannot be resolved")
        visited.add(active)
        children = []
        for hwnd in api.windows(api.thread_handle()):
            if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindow(hwnd, 4) != active:
                continue
            thread, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == root.pid and window_thread_matches_desktop(api, hwnd, thread, pid, root.desktop):
                children.append(hwnd)
        if len(children) != 1:
            raise OwnedWindowTransition("No unique owned modal window is available")
        active = children[0]
    if ignore_independent_windows:
        for _ in range(8):
            menu = _owned_menu(active, root, api, pixels_only=pixels_only)
            if not menu:
                break
            active = menu
        else:
            raise OwnedWindowTransition('Owned submenu chain exceeds its bound')
    return root if active == root.hwnd else replace(root, hwnd=active)


def settled_owned_binding(select, check, *, timeout=1.5):
    """An owner may become disabled a moment before its dialog is visible."""
    deadline = time.monotonic() + timeout
    while True:
        check()
        try:
            return select()
        except OwnedWindowTransition:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.05)


@dataclass(frozen=True)
class OwnedBackgroundWindow:
    """Host registration. Its stable resource key, policy and cleanup never come from a task."""

    binding: WindowBinding
    resource_key: str
    check_owner: Callable[[], None]
    close: Callable[[], dict]
    policy: Callable | None = None
    click_verifier: Callable | None = None
    verify_result: Callable[[], bool] | None = None
    native_factory: Callable | None = None
    metadata: Callable | None = None
    resources: dict = field(default_factory=dict)
    synthetic: bool = False
    # Trusted host registration only; task/model data cannot authorize siblings.
    owned_roots: tuple[WindowBinding, ...] = ()
    artifact_ready: Callable | None = None
    drag_reorder: bool = False
    ignore_independent_windows: bool = False
    wait_for_artifact: Callable | None = None
    allow_local_visual: bool = False
    local_visual_reader: object | None = None
    screenshot_access: object | None = None
    before_input: Callable | None = None
    terminal_selection: object | None = None

    @classmethod
    def from_process(
        cls,
        process,
        desktop,
        *,
        resource_key,
        close,
        main_hwnd=None,
        policy=None,
        click_verifier=None,
        verify_result=None,
        synthetic=False,
        artifact_ready=None,
        drag_reorder=False,
        check=None,
        timeout=10,
    ):
        """Discover a single top-level window belonging to this newly launched process handle."""
        import psutil
        import win32gui
        import win32process

        api = DesktopAPI()
        _private_thread(api, desktop)
        if not 0 < timeout <= 60:
            raise ValueError("Window discovery requires a bounded timeout")
        pid = process.pid
        created = psutil.Process(pid).create_time()

        def owner():
            if check:
                check()
            if process.poll() is not None or psutil.Process(pid).create_time() != created:
                raise Conflict("The registered process identity has changed")

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            owner()
            windows = [
                hwnd
                for hwnd in api.windows(api.thread_handle())
                if win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            ]
            if main_hwnd is not None:
                # Some frameworks give their visible primary form a hidden owner.
                # A trusted readiness handle still has to occur in this exact
                # process's top-level window enumeration on the private Desktop.
                windows = [hwnd for hwnd in windows if hwnd == main_hwnd]
            else:
                windows = [hwnd for hwnd in windows if not win32gui.GetWindow(hwnd, 4)]
            if len(windows) > 1:
                raise Conflict("The owned process has several possible main windows")
            if windows:
                binding = WindowBinding(windows[0], pid, created, desktop)
                NativeWindow(binding, check=owner).check()
                return cls(binding, resource_key, owner, close, policy, click_verifier, verify_result,
                           synthetic=synthetic, artifact_ready=artifact_ready, drag_reorder=drag_reorder)
            time.sleep(0.05)
        raise Conflict("The owned process did not present a private main window")

    def context(self, check=None):
        api = DesktopAPI()
        root = self.binding

        def check_run():
            if check:
                check()
            self.check_owner()

        factory = self.native_factory or NativeWindow
        main = factory(root, check=check_run)

        def active_binding():
            main.check()
            return active_owned_binding(root, api, owned_roots=self.owned_roots,
                                        ignore_independent_windows=self.ignore_independent_windows,
                                        pixels_only=self.screenshot_access is not None)

        active = active_binding()

        def check_scope():
            with failure_point('window_selection'):
                if active_binding() != active:
                    raise OwnedWindowTransition("The active owned window changed during this operation")

        # Even input to the root must check the active scope before each
        # message in a batch. Keep the owner-only check for readback/reselection.
        native = factory(active, check=check_scope)
        scope = "owned-window-" + digest((active.desktop, active.pid, active.created, active.hwnd))[:16]
        return NativeContext(
            active, native, check_scope, scope, close=self.close, click_verifier=self.click_verifier,
            metadata=self.metadata() if self.metadata else {},
            check_owner=main.check,
            drag_reorder=self.drag_reorder if active == root else False,
            local_visual_reader=self.local_visual_reader,
            **({'screenshot_access': self.screenshot_access} if self.screenshot_access is not None else {}),
        )


def open_background_session(
    host: OwnedBackgroundWindow, directory, *, control=None, check=None, event_callback=None
):
    """Open on the private Desktop's owner thread. The caller owns session.close()."""
    if not isinstance(host.resource_key, str) or not host.resource_key.strip():
        raise ValueError("A stable physical resource key is required")
    backend = ThreadBoundBackend(GenericNativeBackend(lambda: host.context(check)))
    # The initial context includes several identity checks. A dialog may open
    # between any of them, so repeat only this read-only initial observation.
    settled_owned_binding(backend.check, check or host.check_owner, timeout=4)
    return ComputerSession(
        backend,
        directory,
        policy=host.policy,
        control=control,
        event_callback=event_callback,
        resource_key=host.resource_key,
        synthetic=host.synthetic,
        before_input=getattr(host, 'before_input', None),
    )
