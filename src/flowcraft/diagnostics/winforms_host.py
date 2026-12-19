"""Independent, explicitly authorized test provider for the native fixture.

This creates only the existing fixed synthetic target, on the worker's already
private Desktop. It is not an arbitrary application launch capability.
"""

from contextlib import contextmanager
import hashlib
from pathlib import Path
import sys
import time
from typing import Callable
import uuid

from flowcraft.execution.file_policy import Conflict
from flowcraft.diagnostics.background_probe import Process
from flowcraft.computer.records import read_record
from flowcraft.diagnostics.controls_fixture import COMBO_ID, CONTROLS_MODE, MODAL_TITLE
from flowcraft.diagnostics.winforms_fixture import assert_private_desktop, checked_directory
from flowcraft.computer.window_messages import NativeWindow, WindowBinding
from flowcraft.records import durable_json
from flowcraft.computer.session import safe, write_new
from flowcraft.paths import PROJECT_ROOT


MODULE = "flowcraft.diagnostics.winforms_fixture"


def fixture_policy(ready):
    """Test-provider authorization, independent of the production/default policy."""

    def policy(action, observation, prepared):
        target = prepared.target
        if target is None:
            return "deny"
        entry = (observation.capture.private or {}).get("entries", {}).get(target.id, {})
        hwnd = entry.get("info", {}).get("hwnd")
        if (
            action.action == "type_text"
            and action.mode == "replace"
            and target.role in {"edit", "document"}
            and hwnd == ready["edit_hwnd"]
            and "type_text.replace" in target.capabilities
        ):
            return "allow"
        if (
            action.action == "click"
            and target.role == "checkbox"
            and target.label == "Enable option"
            and hwnd == ready["checkbox_hwnd"]
            and "click" in target.capabilities
        ):
            return "allow"
        return "deny"

    return policy


def close_picker_fixture(binding, directory, *, mode=None):
    """Dismiss only a proven owned dialog and then the generated fixture itself."""
    import win32gui
    from flowcraft.computer.hosts.session_host import active_owned_binding, settled_owned_binding
    from flowcraft.computer.private_desktop import DesktopAPI

    root = NativeWindow(binding)
    api = DesktopAPI()
    root.check()
    if not win32gui.IsWindowEnabled(binding.hwnd):
        modal = settled_owned_binding(lambda: active_owned_binding(binding, api), root.check, timeout=4)
        if (modal.hwnd == binding.hwnd or win32gui.GetClassName(modal.hwnd) != '#32770'
                or win32gui.GetWindow(modal.hwnd, 4) != binding.hwnd
                or mode == CONTROLS_MODE and win32gui.GetWindowText(modal.hwnd) != MODAL_TITLE):
            raise Conflict('Cannot prove the synthetic dialog owner')
        write_new(directory / 'picker-close-intent.json', {'hwnd':modal.hwnd, 'pid':binding.pid})
        NativeWindow(modal).check()
        if active_owned_binding(binding, api) != modal:
            raise Conflict('The file dialog changed before close')
        win32gui.PostMessage(modal.hwnd, 0x0010, 0, 0)
        until = time.monotonic() + 4
        while not win32gui.IsWindowEnabled(binding.hwnd) and time.monotonic() < until:
            time.sleep(.04)
    root.check()
    if not win32gui.IsWindowEnabled(binding.hwnd):
        raise Conflict('The fixture is still blocked by a dialog')
    write_new(directory / 'fixture-close-intent.json', {'hwnd':binding.hwnd, 'pid':binding.pid})
    root.check()
    win32gui.PostMessage(binding.hwnd, 0x0010, 0, 0)


@contextmanager
def open_fixture_host(run_directory: Path, desktop: str, check: Callable, *, file_dialog=None):
    """Yield an OwnedBackgroundWindow; close normally and audit actual PIDs.

    fixture-evidence.json preregisters case_id before launch. After context exit,
    that UUID locates .runtime/background-cu/<case_id>/fixture/state.json for an
    external read-only oracle. Only its text hash and checkbox boolean are copied
    into the evidence file; no text enters the provider's public evidence.
    """
    import psutil, win32gui
    from flowcraft.computer.private_desktop import NativeProcessHandle
    from flowcraft.computer.hosts.session_host import OwnedBackgroundWindow

    run_directory = safe(run_directory)
    assert_private_desktop(desktop)
    check()
    case_id = str(uuid.uuid4())
    fixture = PROJECT_ROOT / ".runtime/background-cu" / case_id / "fixture"
    fixture.mkdir(parents=True)
    fixture = checked_directory(fixture)
    if file_dialog not in (None, 'open', 'save', CONTROLS_MODE):
        raise ValueError('Unsupported test dialog')
    if file_dialog == 'open':
        with (fixture / 'sample.txt').open('xb') as stream:
            stream.write(b'FlowCraft picker sample')
    evidence_path = run_directory / "fixture-evidence.json"
    if evidence_path.exists():
        raise Conflict("Fixture evidence cannot be reused")
    evidence = {
        "case_id": case_id,
        "fixture_closed": False,
        "processes_released": False,
        "cleanup_confirmed": False,
    }
    durable_json(evidence_path, evidence)
    launcher = None
    target_process = None
    ready = None
    binding = None
    closed = None
    interpreters = {
        Path(sys.executable).resolve(),
        Path(getattr(sys, "_base_executable", sys.executable)).resolve(),
    }

    def identity(process):
        args = process.cmdline()
        # Windows may temporarily use the dialog's initial directory as CWD
        # even with OFN_NOCHANGEDIR. Neither location is supplied by a model.
        allowed_cwd = {PROJECT_ROOT.resolve()}
        if file_dialog:
            allowed_cwd.add(fixture)
        if (
            Path(process.exe()).resolve() not in interpreters
            or Path(process.cwd()).resolve() not in allowed_cwd
            or file_dialog and args[-2:] != ["--file-dialog", file_dialog]
            or "-m" not in args
            or args[args.index("-m") + 1 : args.index("-m") + 2] != [MODULE]
            or "--directory" not in args
            or args[args.index("--directory") + 1 : args.index("--directory") + 2] != [str(fixture)]
            or "--desktop" not in args
            or args[args.index("--desktop") + 1 : args.index("--desktop") + 2] != [desktop]
        ):
            raise Conflict("Fixture process is outside the registered module and directory")

    def owner_check():
        assert_private_desktop(desktop)
        process = psutil.Process(binding.pid)
        if process.create_time() != binding.created:
            raise Conflict("Fixture process identity changed")
        identity(process)
        NativeWindow(binding).check()
        if (
            win32gui.GetWindowText(binding.hwnd) != "FlowCraft Background Fixture " + case_id
            or win32gui.GetClassName(binding.hwnd) != "FlowCraftBackgroundFixture-" + case_id
        ):
            raise Conflict("Fixture window identity changed")

    def bind_ready():
        nonlocal ready, binding, target_process
        value = read_record(fixture / "ready.json")
        if value.get("desktop") != desktop:
            raise Conflict("Fixture announced another Desktop")
        actual = psutil.Process(value["pid"])
        if actual.create_time() != value["created"]:
            raise Conflict("Fixture ready process identity changed")
        identity(actual)
        ancestors = [actual, *actual.parents()]
        if not any(p.pid == launcher.pid and p.create_time() == launcher.created for p in ancestors):
            raise Conflict("Fixture is not the registered launcher or its descendant")
        binding = WindowBinding(value["hwnd"], value["pid"], value["created"], desktop)
        owner_check()
        controls = ('edit', 'checkbox', 'button', 'combo') if file_dialog == CONTROLS_MODE else ('edit', 'checkbox')
        for name in controls:
            child = value[name + "_hwnd"]
            NativeWindow(binding).check(child)
            if win32gui.GetParent(child) != binding.hwnd:
                raise Conflict("Fixture control parent changed")
        if file_dialog == CONTROLS_MODE and (
                win32gui.GetDlgItem(binding.hwnd, COMBO_ID) != value['combo_hwnd']
                or win32gui.GetClassName(value['combo_hwnd']).casefold() != 'combobox'):
            raise Conflict('Fixture choice control identity changed')
        # The launcher and its child can be different processes in a venv.
        # A retained PID can still have a creation time after its process exits.
        target_process = NativeProcessHandle.open(binding.pid, binding.created, observe_only=True)
        ready = value
        evidence.update(target_pid=binding.pid, target_created=binding.created)
        durable_json(evidence_path, evidence)

    def close():
        nonlocal closed
        if closed is not None:
            return closed
        try:
            # Cleanup deliberately omits the cancellation/deadline callback.
            assert_private_desktop(desktop)
            if launcher is not None and binding is None:
                until = time.monotonic() + 8
                while (
                    not (fixture / "ready.json").exists()
                    and launcher.poll() is None
                    and time.monotonic() < until
                ):
                    time.sleep(0.03)
                if (fixture / "ready.json").exists():
                    bind_ready()
            if target_process is not None and target_process.poll() is None:
                owner_check()
                if file_dialog:
                    close_picker_fixture(binding, run_directory, mode=file_dialog)
                else:
                    win32gui.PostMessage(binding.hwnd, 0x0010, 0, 0)
            until = time.monotonic() + 12
            for key, process in (("target_released", target_process), ("launcher_released", launcher)):
                evidence[key] = bool(process and process.wait(max(0, until-time.monotonic())))
            evidence["processes_released"] = evidence["target_released"] and evidence["launcher_released"]
            if evidence["processes_released"] and (fixture / "state.json").exists():
                state = read_record(fixture / "state.json")
                evidence["text_sha256"] = hashlib.sha256(state["text"].encode("utf-8")).hexdigest()
                evidence["checkbox_checked"] = state["checkbox_checked"]
                evidence["fixture_closed"] = state.get("closed") is True and state.get("error_type") is None
            evidence["cleanup_confirmed"] = evidence["processes_released"] and evidence["fixture_closed"]
            closed = {"confirmed": evidence["cleanup_confirmed"]}
        except Exception as error:
            evidence["cleanup_error_type"] = type(error).__name__
            closed = {"confirmed": False, "error_type": type(error).__name__}
        finally:
            durable_json(evidence_path, evidence)
        return closed

    try:
        launcher = Process(
            [sys.executable, "-X", "utf8", "-m", MODULE, "--directory", fixture, "--desktop", desktop,
             *(['--file-dialog', file_dialog] if file_dialog else [])],
            desktop,
        )
        evidence.update(launcher_pid=launcher.pid, launcher_created=launcher.created)
        durable_json(evidence_path, evidence)
        until = time.monotonic() + 12
        while not (fixture / "ready.json").exists():
            assert_private_desktop(desktop)
            check()
            if launcher.poll() is not None:
                raise Conflict("Fixture exited before readiness")
            if time.monotonic() > until:
                raise TimeoutError("Fixture readiness deadline exhausted")
            time.sleep(0.03)
        bind_ready()
        check()
        yield OwnedBackgroundWindow(
            binding=binding,
            resource_key=hashlib.sha256(str(fixture).encode("utf-8")).hexdigest(),
            check_owner=owner_check,
            policy=fixture_policy(ready),
            resources={
                'test_directory': fixture,
                **({'controls': {name: ready[name + '_hwnd'] for name in ('checkbox', 'button', 'combo')}}
                   if file_dialog == CONTROLS_MODE else {}),
            } if file_dialog else {},
            close=close,
        )
    finally:
        try:
            close()
        finally:
            try:
                if target_process is not None:
                    target_process.close()
            finally:
                if launcher is not None:
                    launcher.close()
