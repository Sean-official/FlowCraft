"""Direct, operator-authorized text application host; no application action scripts."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import time

from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.computer.application_binding import ApplicationBinding, require_idle, verify_binding
from flowcraft.computer.window_messages import NativeWindow, WindowBinding
from flowcraft.records import durable_json
from flowcraft.execution.process_environment import helper_environment
from flowcraft.computer.session import safe, write_new
from flowcraft.computer.hosts.session_host import OwnedBackgroundWindow
from flowcraft.computer.protocol import VerificationEvidence
from flowcraft.desktop.workflow import DesktopJob
from flowcraft.records import utc
from flowcraft.execution.failures import tagged
from flowcraft.computer.private_desktop import DesktopAPI, PrivateDesktopProcess


SAVE = frozenset({'Save', 'Save File', 'Save Ctrl+S', 'Save File (Ctrl+S)', '保存', '保存(S)', '保存(&S)'})
FILE = frozenset({'File', '文件', '文件(F)', '文件(&F)'})


def admitted_application(directory):
    def read(name): return json.loads(safe(directory / name).read_text(encoding='utf-8'))
    binding = ApplicationBinding.model_validate(read('application-binding.json'))
    approval = read('launch-approval.json')
    plan = DesktopJob.model_validate(read('desktop-job.json')).plan
    if (approval.get('application_digest') != binding.digest or approval.get('version') != plan.version
            or approval.get('approved') is not True):
        raise Denied('应用启动授权与当前执行版本不匹配')
    return binding


def document_policy(root):
    """Narrow, application-independent document grant. Other commands stop for review."""
    def policy(action, observation, prepared):
        target = prepared.target
        if target is None: return 'deny'
        main = observation.capture.binding['hwnd'] == root.hwnd
        editor = target.role in {'edit', 'document'}
        writable = [c.id for c in observation.capture.controls if any(cap.startswith('type_text.') for cap in c.capabilities)]
        if main and editor and writable == [target.id] and action.action in {'click', 'type_text', 'press_key'}: return 'allow'
        if main and action.action == 'click' and target.role in {'button', 'menuitem'} and target.label in SAVE | FILE:
            return 'allow'
        return 'approve'
    return policy


@contextmanager
def open_application_host(directory, desktop, check):
    import psutil, win32gui, win32process

    binding = admitted_application(directory)
    executable = verify_binding(binding)
    require_idle(executable)
    check()
    work = safe(directory / 'application'); work.mkdir()
    document = work / ('FlowCraft-' + directory.name + '.txt'); document.write_bytes(b'')
    env = helper_environment()
    for key, relative in {'USERPROFILE':'profile', 'HOME':'profile', 'APPDATA':'profile/Roaming',
                          'LOCALAPPDATA':'profile/Local', 'TEMP':'temp', 'TMP':'temp'}.items():
        location = work / relative; location.mkdir(parents=True, exist_ok=True); env[key] = str(location)
    # This limits accidental profile reuse; it is not an account/filesystem sandbox.
    api = DesktopAPI()
    write_new(directory / 'application-launch-intent.json', {'application_digest': binding.digest,
              'desktop': desktop, 'document': str(document), 'at': utc()})
    process = PrivateDesktopProcess([str(executable), str(document)], desktop, env=env, cwd=work)
    identity = {'pid': process.pid, 'created': process.created, 'executable': str(executable), 'desktop': desktop}
    root = None
    cleanup = None
    family = {}

    def owner():
        process.check_identity()
        if process.poll() is not None or Path(psutil.Process(process.pid).exe()) != executable:
            raise tagged(Conflict('自有应用进程已退出或模块身份改变'), 'APPLICATION_NOT_READY')
        if api.thread_name() != desktop or api.input_name() == desktop:
            raise Denied('应用宿主必须运行在非输入的私有桌面')
        for child in psutil.Process(process.pid).children(recursive=True):
            family[child.pid] = child.create_time()

    def alive(pid, created):
        try: return psutil.Process(pid).create_time() == created
        except psutil.NoSuchProcess: return False

    def close():
        nonlocal cleanup
        if cleanup is not None: return cleanup
        try:
            if process.poll() is None:
                owner()
                windows = [h for h in api.windows(api.thread_handle())
                           if win32gui.IsWindowVisible(h)
                           and win32process.GetWindowThreadProcessId(h)[1] == process.pid]
                if root is not None and win32gui.IsWindow(root.hwnd):
                    windows = [root.hwnd]
                else:
                    windows = [h for h in windows if win32gui.GetWindow(h, 4) not in windows]
                # Main-window ownership is rechecked even if readiness failed.
                if len(windows) == 1:
                    candidate = WindowBinding(windows[0], process.pid, process.created, desktop)
                    native = NativeWindow(candidate, check=owner)
                    write_new(directory / 'application-close-intent.json', {'hwnd': candidate.hwnd, **identity})
                    native.check(); win32gui.PostMessage(candidate.hwnd, 0x10, 0, 0)
                process.wait(6)
            remaining = [{'pid': pid, 'created': created} for pid, created in family.items() if alive(pid, created)]
            released = process.poll() is not None and not remaining
            cleanup = {'confirmed': released, 'processes_released': released, 'remaining_children': remaining}
        except Exception as error:
            cleanup = {'confirmed': False, 'error_type': type(error).__name__}
        finally:
            durable_json(directory / 'application-cleanup.json', cleanup)
            process.close()
        return cleanup

    try:
        write_new(directory / 'application-process.json', identity)
        until = time.monotonic() + 20
        while time.monotonic() < until:
            check(); owner()
            windows = [h for h in api.windows(api.thread_handle()) if win32gui.IsWindowVisible(h)
                       and win32process.GetWindowThreadProcessId(h)[1] == process.pid
                       and document.name in win32gui.GetWindowText(h)]
            if len(windows) > 1: raise Conflict('新文档对应多个窗口，无法唯一绑定')
            if windows:
                root = WindowBinding(windows[0], process.pid, process.created, desktop)
                NativeWindow(root, check=owner).check()
                write_new(directory / 'application-window.json', {**identity, 'hwnd': root.hwnd})
                break
            time.sleep(.05)
        if root is None:
            raise tagged(Conflict('应用未提供带本次文档名称的私有窗口；当前仅支持直接打开文本的应用'), 'APPLICATION_NOT_READY')

        def document_owner():
            owner()
            if not win32gui.IsWindow(root.hwnd) or document.name not in win32gui.GetWindowText(root.hwnd):
                raise tagged(Conflict('应用已离开本次授权的新文档'), 'RESOURCE_CHANGED')

        def metadata():
            return {'file_sha256': hashlib.sha256(safe(document).read_bytes()).hexdigest()}

        def clicked(before, target, after):
            if target.label in SAVE and before.private['host_metadata'] != after.private['host_metadata']:
                return VerificationEvidence.DOCUMENT_SAVED
            if target.label in FILE and not any(c.label in SAVE for c in before.controls) and any(c.label in SAVE for c in after.controls):
                return VerificationEvidence.SAVE_MENU_OPENED
            return False

        host = OwnedBackgroundWindow(root, hashlib.sha256(str(document).encode()).hexdigest(), document_owner, close,
            policy=document_policy(root), click_verifier=clicked, metadata=metadata,
            resources={'document.txt': document}, synthetic=False)
        write_new(directory / 'resources.json', {'document.txt': str(document)})
        yield host
    finally:
        close()
