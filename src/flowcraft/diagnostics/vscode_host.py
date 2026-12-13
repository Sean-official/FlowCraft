"""Owned VS Code launch configuration for the first business-workflow slice.

Reuses the already verified profile/renderer ownership and normal-close code.
There is no navigation or action script here; business goals come from the plan.
"""
from contextlib import contextmanager
import hashlib
import time

from flowcraft.execution.file_policy import Conflict
from flowcraft.computer.window_messages import WindowBinding
from flowcraft.records import durable_json
from flowcraft.computer.click_evidence import SAVE_LABELS, _save_menu_visible
from flowcraft.computer.hosts.session_host import OwnedBackgroundWindow
from flowcraft.computer.protocol import VerificationEvidence
from flowcraft.computer.private_desktop import DesktopAPI, PrivateDesktopProcess


@contextmanager
def open_vscode_host(directory, desktop, check):
    import psutil, win32gui, win32process
    from flowcraft.diagnostics import vscode_probe as app

    app_dir = app.BASE / directory.name
    args, env, document = app.prepare(app_dir, 'native-char', False)
    protected = [{'pid': p.pid, 'created': p.create_time()} for p in psutil.process_iter(['name'])
                 if (p.info['name'] or '').lower() == 'code.exe']
    request = {'args': args, 'desktop': desktop, 'protected': protected, 'document': str(document),
               'owner': {'pid': psutil.Process().pid, 'created': psutil.Process().create_time()}}
    durable_json(app_dir / 'request.json', request)
    process = PrivateDesktopProcess(args, desktop, env=env)
    durable_json(app_dir / 'launched-process.json', {'pid': process.pid, 'created': process.created})
    api = DesktopAPI()
    identity = None
    cleanup = None

    def alive(info):
        try: return psutil.Process(info['pid']).create_time() == info['created']
        except psutil.NoSuchProcess: return False

    def close():
        nonlocal cleanup
        if cleanup is not None: return cleanup
        family = app.owned_code_processes(app_dir, request)
        try: closed = app.close_owned(app_dir)
        except Exception:
            if identity is None: raise
            until = time.monotonic() + 6
            # Normal WM_CLOSE can destroy the title/handle before the PID exits.
            # Only wait/read here: never resend a UI action to resolve the race.
            while alive(identity) and win32gui.IsWindow(identity['hwnd']) and time.monotonic() < until:
                time.sleep(.05)
            if alive(identity) and win32gui.IsWindow(identity['hwnd']): raise
            closed = True
        until = time.monotonic() + 6
        while any(alive(p) for p in family) and time.monotonic() < until: time.sleep(.05)
        released = not any(alive(p) for p in family) and not app.owned_code_processes(app_dir, request)
        cleanup = {'confirmed': bool(closed and released), 'processes_released': released,
                   'protected_process_count': len(protected),
                   'owned_processes': family, 'protected_processes_retained': all(alive(p) for p in protected)}
        cleanup['confirmed'] = cleanup['confirmed'] and cleanup['protected_processes_retained']
        durable_json(directory / 'application-cleanup.json', cleanup)
        process.close()
        return cleanup

    try:
        until = time.monotonic() + 40
        while time.monotonic() < until:
            check()
            windows = [h for h in api.windows(api.thread_handle())
                       if directory.name in win32gui.GetWindowText(h)]
            if len(windows) > 1: raise Conflict('Owned application main window is ambiguous')
            if windows:
                pid = win32process.GetWindowThreadProcessId(windows[0])[1]
                identity = {'hwnd': windows[0], 'pid': pid, 'created': psutil.Process(pid).create_time(), 'desktop': desktop}
                app.code_identity(app_dir, identity)
                durable_json(app_dir / 'target.json', identity)
                break
            time.sleep(.08)
        if identity is None: raise Conflict('Owned application did not become ready')

        def policy(action, observation, prepared):
            target = prepared.target
            if target is None: return 'approve'
            editor = target.role in {'edit', 'document'} and document.name in target.label
            if editor and action.action in {'click', 'type_text', 'press_key'}: return 'allow'
            if action.action == 'click' and target.role in {'button', 'menuitem'} and target.label in SAVE_LABELS | {'File'}:
                return 'allow'
            return 'approve'

        def metadata():
            return {'file_sha256': hashlib.sha256(document.read_bytes()).hexdigest()}

        def clicked(before, target, after):
            if target.label == 'File' and not _save_menu_visible(before) and _save_menu_visible(after):
                return VerificationEvidence.SAVE_MENU_OPENED
            if target.label in SAVE_LABELS and before.private['host_metadata'] != after.private['host_metadata']:
                return VerificationEvidence.DOCUMENT_SAVED
            return False

        host = OwnedBackgroundWindow(WindowBinding(**identity), hashlib.sha256(str(document).encode()).hexdigest(),
            lambda: app.code_identity(app_dir, identity), close, policy=policy, click_verifier=clicked,
            native_factory=lambda binding, *, check: app.CodeWindow(binding, app_dir, check=check),
            metadata=metadata, resources={'document.txt': document}, synthetic=True)
        durable_json(directory / 'resources.json', {name: str(path) for name, path in host.resources.items()})
        # Read-only readiness: stable editor identity/value/selection before the first decision.
        from flowcraft.computer.native_driver import GenericNativeBackend
        backend = GenericNativeBackend(host.context)
        previous = None
        until = time.monotonic() + 10
        while time.monotonic() < until:
            capture = backend.capture()
            current = [(c.id, c.signature) for c in capture.controls if 'type_text.insert' in c.capabilities]
            if current and current == previous: break
            previous = current
            time.sleep(.25)
        yield host
    finally:
        close()
