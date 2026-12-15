"""Fixed private-Desktop supervisor for declarative, model-free CU tasks."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import os
import stat
import sqlite3
from pathlib import Path
import sys
import time
import uuid

from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.records import durable_json
from flowcraft.computer.artifact_handoff import parent_runtime
from flowcraft.computer.hosts.registry import ARTIFACT_APPLICATION_HOST
from flowcraft.computer.records import read_record
from flowcraft.computer.session import safe, write_new
from flowcraft.computer.task import BackgroundTask, run_background_task
from flowcraft.execution.control import Budget, RunOptions, RuntimeControl, RunCancelled, executor_lock
from flowcraft.paths import PROJECT_ROOT
from flowcraft.computer.private_desktop import (
    DesktopAPI,
    NativeProcessHandle,
    PrivateDesktopProcess,
    enable_physical_dpi,
    validate_desktop_name,
)

BASE = PROJECT_ROOT / ".runtime/computer-use"
MODULE = "flowcraft.computer_task_cli"
MAX_BYTES = 65536
TIMEOUT = 300
CLEANUP_GRACE = 20


def _task(path, *, visual=False):
    path = safe(path)
    if str(path).startswith(("\\\\", "//")) or not stat.S_ISREG(path.stat().st_mode):
        raise Denied("Task must be a local regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Denied("Task exceeds 64 KiB")
    try:
        model = BackgroundTask
        if visual:
            from flowcraft.computer.artifact_task import VisualArtifactTask
            model = VisualArtifactTask
        task = model.model_validate_json(data.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise Denied("Invalid UTF-8 background task JSON") from None
    return path, hashlib.sha256(data).hexdigest(), task


def _directory(run_id):
    if str(uuid.UUID(run_id)) != run_id:
        raise Denied("Canonical run UUID required")
    return safe(BASE / "runs" / run_id)


def _desktop_job(path):
    from flowcraft.desktop.workflow import DesktopJob
    path = safe(path)
    raw = path.read_bytes()
    if len(raw) > MAX_BYTES: raise Denied('Desktop plan exceeds 64 KiB')
    return path, hashlib.sha256(raw).hexdigest(), DesktopJob.model_validate_json(raw)


def _read(path):
    return read_record(safe(path))


def _provider(name):
    from flowcraft.computer.hosts.registry import get_provider

    return get_provider(name)


def _provider_name(name):
    from flowcraft.computer.hosts.registry import provider_names

    if name not in provider_names():
        raise Denied("Choose a registered background host")


def _process(args, desktop):
    # This module constructs the entire command; task JSON never supplies one.
    return PrivateDesktopProcess(args, desktop)


def _command_identity(pid, created, run_id, path):
    import psutil

    current = psutil.Process(pid)
    args = current.cmdline()
    interpreters = {
        Path(sys.executable).resolve(),
        Path(getattr(sys, "_base_executable", sys.executable)).resolve(),
    }
    return (
        current.create_time() == created
        and Path(current.exe()).resolve() in interpreters
        and args[1:] == ["-X", "utf8", "-m", MODULE, "--worker", run_id, str(path)]
    )


def _identity(process, run_id, path):
    import psutil

    if process.poll() is not None:
        return True
    try:
        matched = _command_identity(process.pid, process.created, run_id, path)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        matched = False
    # A normal exit between handle polling and psutil lookup is not an identity
    # violation. The retained OS handle remains authoritative for exit status.
    return matched or process.poll() is not None


def _stop(process, run_id, path):
    if process.poll() is not None:
        return
    if not _identity(process, run_id, path):
        raise Conflict("Worker identity changed")
    if process.poll() is not None:
        return
    import win32process

    win32process.TerminateProcess(process.handle, 124)
    process.wait(3)


def _actual_worker(info, launcher, run_id, path):
    import psutil

    launcher.check_identity()
    candidate = psutil.Process(info["pid"])
    if candidate.create_time() != info["created"]:
        raise Conflict("Actual worker identity changed")
    if info["pid"] == launcher.pid:
        if info["created"] != launcher.created:
            raise Conflict("Launcher identity changed")
        return launcher
    if candidate.ppid() != launcher.pid or info["created"] < launcher.created:
        raise Conflict("Actual worker is not the launched descendant")
    worker = NativeProcessHandle.open(info["pid"], info["created"])
    try:
        if not _identity(worker, run_id, path):
            raise Conflict("Actual worker command changed")
        return worker
    except Exception:
        worker.close()
        raise


def _state(result):
    state = result.get("task", {}).get("state")
    if result.get("passed"):
        return "SUCCEEDED"
    if state == "UNKNOWN":
        return "UNKNOWN"
    if state in {
        "DENIED",
        "CONFLICT",
        "NO_PROGRESS",
        "UNSUPPORTED",
        "NEEDS_APPROVAL",
        "CANCELLED",
        "BUDGET_EXCEEDED",
        "BLOCKED",
        "MODEL_UNCONFIRMED",
    }:
        return state
    if result.get("cancel_requested"):
        return "CANCELLED"
    return {
        "Denied": "DENIED",
        "Conflict": "CONFLICT",
        "Unsupported": "UNSUPPORTED",
        "BudgetExceeded": "BUDGET_EXCEEDED",
        "ReplayBlocked": "BLOCKED",
    }.get(result.get("error_type"), "FAILED")


def _audit_session(run_id):
    """Read both intent stores without creating, repairing or replaying either."""
    session = safe(BASE / "sessions" / run_id)
    ledger = safe(session / "computer.sqlite3")
    registry = safe(session.parent / "computer-control.sqlite3")
    audit = {"state": "NOT_STARTED", "unconfirmed_action_ids": [], "errors": []}
    local, indexed = {}, {}
    present = ledger.exists() or session.exists()

    def rows(path, query, parameters=()):
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)
        try:
            connection.execute("PRAGMA query_only=ON")
            return connection.execute(query, parameters).fetchall()
        finally:
            connection.close()

    try:
        if ledger.exists():
            local = dict(rows(ledger, "SELECT id,state FROM actions"))
        elif present:
            audit["errors"].append("session_ledger_missing")
    except Exception as error:
        audit["errors"].append("session_ledger_" + type(error).__name__)
    try:
        if registry.exists():
            indexed_rows = rows(registry, "SELECT id,state FROM actions WHERE directory=?", (str(session),))
            indexed = dict(indexed_rows)
            if indexed and not ledger.exists():
                audit["errors"].append("indexed_session_ledger_missing")
            present = present or bool(indexed)
            if len(indexed_rows) != len(indexed):
                audit["errors"].append("duplicate_indexed_action")
        elif ledger.exists():
            audit["errors"].append("session_registry_missing")
    except Exception as error:
        audit["errors"].append("session_registry_" + type(error).__name__)
    if local != indexed:
        audit["errors"].append("intent_stores_disagree")
    audit["unconfirmed_action_ids"] = sorted(action_id for action_id in local.keys() | indexed.keys()
        if local.get(action_id) != "VERIFIED" or indexed.get(action_id) != "VERIFIED")
    if audit["unconfirmed_action_ids"] or audit["errors"]:
        audit["state"] = "UNKNOWN"
    elif present:
        audit["state"] = "CLEAR"
        audit["verified_count"] = len(local)
    return audit


def _passed(result):
    return (
        result.get("task", {}).get("state") == "SUCCEEDED"
        and result.get("artifact_state") in {"NOT_REQUESTED", "PASSED"}
        and result.get("cleanup", {}).get("confirmed") is True
        and result.get("desktop_released") is True
        and result.get("worker_released") is True
        and result.get("worker_exit_code") == 0
        and result.get("session_ledger", {}).get("state") == "CLEAR"
        and not any(
            result.get(key) for key in ("error_type", "stopped", "worker_timeout", "input_desktop_changed")
        )
    )


def run_file(path: Path, provider_name: str, *, on_start=None) -> dict:
    path, sha, _ = _task(path)
    _provider_name(provider_name)  # Never load third-party code on the input Desktop.
    with executor_lock(PROJECT_ROOT / ".runtime/workflows"):
        return _run(path, sha, provider_name, on_start=on_start)


def run_desktop_job(path, run_id):
    path, sha, _ = _desktop_job(path)
    from flowcraft.computer.hosts.registry import WORKFLOW_HOST, APPLICATION_HOST
    owner = _read(path.parent / 'desktop-owner.json')
    provider_name = owner['host']
    if provider_name not in {WORKFLOW_HOST, APPLICATION_HOST}:
        raise Denied('Desktop workflow requires an admitted application host')
    with executor_lock(PROJECT_ROOT / '.runtime/workflows'):
        return _run(path, sha, provider_name, run_id=run_id, workflow=True)


def _run(path, sha, provider_name, *, on_start=None, run_id=None, workflow=False,
         parent_control=None, handoff=None):
    import psutil

    run_id = run_id or str(uuid.uuid4())
    directory = _directory(run_id)
    directory.mkdir(parents=True, exist_ok=workflow or parent_control is not None)
    control = parent_control
    if control is None:
        (directory / "budget").mkdir(exist_ok=workflow)
        control = RuntimeControl(
            directory / "budget",
            RunOptions(budget=Budget(max_seconds=TIMEOUT, max_actions=64, max_model_calls=0, max_tokens=0)),
        )
    desktop_name = "FlowCraft-" + uuid.uuid4().hex
    owner = {"pid": os.getpid(), "created": psutil.Process().create_time()}
    models = None
    if workflow:
        from flowcraft.models.gateway import ModelSettings
        # Existing prepared plans without a selection retain the legacy model.
        models = (_read(directory / 'models.json') if (directory / 'models.json').exists()
                  else {'computer': ModelSettings.load(PROJECT_ROOT).model})
    write_new(
        directory / "request.json",
        {"task_sha256": sha, "provider": provider_name, "desktop": desktop_name, "owner": owner,
         **({'artifact_handoff': handoff, 'parent_directory': str(safe(parent_control.directory))}
            if parent_control is not None else {}),
         **({'workflow': True, 'computer_model': models['computer'],
             'computer_reasoning_effort': models.get('computer_reasoning_effort', 'low')} if workflow else {})},
    )
    result = {
        "run_id": run_id,
        "state": "FAILED",
        "task": {"state": "UNCONFIRMED"},
        "artifact_state": "UNCONFIRMED",
        "cleanup": {"confirmed": False},
        "desktop_released": False,
        "worker_released": False,
        "input_desktop_changed": False,
        "passed": False,
    }
    if models is not None: result['models'] = models
    api = desktop = process = actual = None
    try:
        if on_start is not None:
            on_start(run_id)
        control.check()
        api = DesktopAPI()
        initial = api.input_name()
        desktop = api.create(desktop_name)
        process = _process(
            [sys.executable, "-X", "utf8", "-m", MODULE, "--worker", run_id, str(path)], desktop_name
        )
        write_new(directory / "worker.json", {"pid": process.pid, "created": process.created})
        # The parent still checks its cumulative deadline on every poll. This
        # monotonic watchdog also bounds a stalled worker if the wall clock moves.
        deadline = time.monotonic() + control.options.budget.max_seconds
        while True:
            if actual is None and (directory / "worker-started.json").exists():
                info = _read(directory / "worker-started.json")
                actual = _actual_worker(info, process, run_id, path)
                durable_json(directory / "actual-worker.json", info)
            actual_alive = actual is not None and actual.poll() is None
            if process.poll() is not None and not actual_alive:
                break
            if process.poll() is None and not _identity(process, run_id, path):
                raise Conflict("Worker identity changed")
            if actual_alive and not _identity(actual, run_id, path):
                raise Conflict("Actual worker command changed")
            if api.input_name() != initial:
                result["input_desktop_changed"] = True
                raise Conflict("Input Desktop changed")
            control.check()
            if (directory / "stop.flag").exists():
                raise RunCancelled("Task stopped")
            if time.monotonic() >= deadline:
                result["worker_timeout"] = True
                raise TimeoutError("Task worker timed out")
            time.sleep(0.1)
    except Exception as error:
        result["error_type"] = type(error).__name__
        result["cancel_requested"] = isinstance(error, RunCancelled)
        (directory / "stop.flag").touch()
    finally:
        if process:
            try:
                if process.poll() is None and not process.wait(CLEANUP_GRACE):
                    _stop(process, run_id, path)
                result["worker_exit_code"] = process.poll()
                result["worker_released"] = result["worker_exit_code"] is not None
            except Exception as error:
                result["error_type"] = type(error).__name__
            finally:
                try:
                    if actual is not process:
                        process.close()
                except Exception as error:
                    result["error_type"] = type(error).__name__
        if actual:
            try:
                if actual.poll() is None and not actual.wait(CLEANUP_GRACE):
                    _stop(actual, run_id, path)
                result["worker_exit_code"] = actual.poll()
                result["worker_released"] = result["worker_exit_code"] is not None
            except Exception as error:
                result["worker_released"] = False
                result["error_type"] = type(error).__name__
            finally:
                try:
                    actual.close()
                except Exception as error:
                    result["error_type"] = type(error).__name__
        else:
            result["worker_released"] = False
        if api and desktop:
            try:
                api.close(desktop)
                # The desktop can outlive both the fixture and its worker.
                # Observe disposal without sending another close or terminating helpers.
                deadline = time.monotonic() + (CLEANUP_GRACE if provider_name == 'native-fixture' else 3)
                while desktop_name in api.names() and time.monotonic() < deadline:
                    time.sleep(0.05)
                result["desktop_released"] = desktop_name not in api.names()
            except Exception as error:
                result["error_type"] = type(error).__name__
        try:
            report = _read(directory / "worker-report.json")
            if (
                not isinstance(report, dict)
                or not isinstance(report.get("task"), dict)
                or not isinstance(report.get("cleanup"), dict)
                or not isinstance(report["task"].get("state"), str)
            ):
                raise Conflict("Worker report is incomplete")
            result["task"] = report["task"]
            result["cleanup"] = report["cleanup"]
            result["artifact_state"] = report.get("artifact_state", "UNCONFIRMED")
            if 'artifacts' in report:result['artifacts'] = report['artifacts']
            if 'runtime' in report:result['runtime'] = report['runtime']
            if 'failure' in report:result['failure'] = report['failure']
            if 'window_admission' in report:result['window_admission'] = report['window_admission']
            if report.get("error_type"):
                result.setdefault("error_type", report["error_type"])
        except Exception as error:
            result.setdefault("error_type", type(error).__name__)
            if isinstance(error, RunCancelled):
                result["cancel_requested"] = True
        if (directory / "stop.flag").exists():
            result["stopped"] = True
        try:
            control.check()
        except Exception as error:
            result["error_type"] = type(error).__name__
            if isinstance(error, RunCancelled):
                result["cancel_requested"] = True
        try:
            result["session_ledger"] = _audit_session(run_id)
        except Exception as error:
            result["session_ledger"] = {
                "state": "UNKNOWN",
                "unconfirmed_action_ids": [],
                "errors": [type(error).__name__],
            }
        if not result["worker_released"] and result["session_ledger"]["state"] == "CLEAR":
            result["session_ledger"]["state"] = "UNKNOWN"
            result["session_ledger"]["errors"].append("worker_not_released")
        if result["session_ledger"]["state"] == "UNKNOWN":
            result["task"]["state"] = "UNKNOWN"
            result["unconfirmed_action_ids"] = result["session_ledger"]["unconfirmed_action_ids"]
            if len(result["unconfirmed_action_ids"]) == 1:
                result["action_id"] = result["unconfirmed_action_ids"][0]
        result["passed"] = _passed(result)
        result["task"]["resumable"] = False
        result["resumable"] = False
        result["state"] = _state(result)
        durable_json(directory / "report.json", result)
    return result


def worker(run_id, path):
    import psutil

    directory = _directory(run_id)
    request = _read(directory / "request.json")
    # Claim before any provider or GUI operation; an old worker is never replayed.
    write_new(
        directory / "worker-started.json", {"pid": os.getpid(), "created": psutil.Process().create_time()}
    )
    report = {"task": {"state": "FAILED"}, "cleanup": {"confirmed": False}, "artifact_state": "UNCONFIRMED"}
    session = None
    try:
        desktop_name = validate_desktop_name(request["desktop"])
        api = DesktopAPI()
        handoff = request.get('artifact_handoff')
        if handoff is None:
            control = RuntimeControl(directory / "budget")
        else:
            control = parent_runtime(request, directory)
        deadline = time.monotonic() + 5
        while not (directory / "worker.json").exists():
            control.check()
            owner = request["owner"]
            if (
                psutil.Process(owner["pid"]).create_time() != owner["created"]
                or (directory / "stop.flag").exists()
            ):
                raise RunCancelled("Supervisor stopped before registration")
            if time.monotonic() > deadline:
                raise TimeoutError("Worker registration missing")
            time.sleep(0.02)
        registered = _read(directory / "worker.json")
        current = psutil.Process()
        if registered["pid"] == current.pid:
            if registered["created"] != current.create_time():
                raise Conflict("Worker registration mismatch")
        else:
            parent = current.parent()
            if (
                parent is None
                or parent.pid != registered["pid"]
                or parent.create_time() != registered["created"]
            ):
                raise Conflict("Worker launcher registration mismatch")
            if not _command_identity(registered["pid"], registered["created"], run_id, path):
                raise Conflict("Worker launcher command mismatch")

        def check():
            control.check()
            owner = request["owner"]
            if psutil.Process(owner["pid"]).create_time() != owner["created"]:
                raise RunCancelled("Supervisor ownership changed")
            if (directory / "stop.flag").exists():
                raise RunCancelled("Task stopped")
            if api.thread_name() != desktop_name or api.input_name() == desktop_name:
                raise Conflict("Worker is not on its private Desktop")

        check()
        # Do not perform GUI work until the supervisor has acquired our exact
        # process handle. This also closes the fast-exit redirector race.
        until = time.monotonic() + 5
        while not (directory / "actual-worker.json").exists():
            check()
            if time.monotonic() >= until:
                raise TimeoutError("Supervisor did not acknowledge worker ownership")
            time.sleep(0.02)
        if _read(directory / "actual-worker.json") != {"pid": current.pid, "created": current.create_time()}:
            raise Conflict("Supervisor acknowledged a different worker")
        workflow = request.get('workflow', False)
        visual = handoff is not None and handoff.get('mode') == 'vision'
        _, sha, task = _desktop_job(path) if workflow else _task(path, visual=True) if visual else _task(path)
        if sha != request["task_sha256"]:
            raise Conflict("Task bytes changed after admission")
        provider = _provider(request["provider"])
        from flowcraft.computer.hosts.session_host import open_background_session

        with provider(directory, desktop_name, check) as host:
            if handoff is not None:
                host = replace(host, resource_key=handoff['resource_key'])
            if getattr(task, 'local_visual', None) is not None:
                if visual or not getattr(host, 'allow_local_visual', False):
                    raise Denied('Local visual task requires an admitted application')
                from flowcraft.computer.local_visual import LocalVisualReader
                host = replace(host, synthetic=False, local_visual_reader=LocalVisualReader(task.local_visual, directory))
            verify_result = getattr(host, "verify_result", None)
            report["artifact_state"] = "UNCONFIRMED" if verify_result is not None else "NOT_REQUESTED"

            def progress(kind, data):
                durable_json(directory / "progress.json", {"kind": kind, "data": data})

            session = open_background_session(
                host, safe(BASE / "sessions" / run_id), control=control, check=check, event_callback=progress
            )
            if handoff is not None:
                session.workflow_context = {key: handoff[key] for key in ('run_id', 'version', 'node_id', 'child_run_id')}
            try:
                if workflow:
                    from flowcraft.computer.agent import ComputerDecider
                    from flowcraft.desktop.workflow import run_desktop_plan, final_files
                    from flowcraft.models.gateway import OpenAIGateway, ModelSettings
                    presented = _read(directory / ('presented-' + task.plan.version + '.json'))
                    settings = ModelSettings.load(PROJECT_ROOT, role='computer')
                    selected = (request['computer_model'] if 'computer_model' in request
                                else ModelSettings.load(PROJECT_ROOT).model)
                    settings = replace(settings, model=selected,
                                       reasoning_effort=request.get('computer_reasoning_effort', 'low'))
                    decider = ComputerDecider(OpenAIGateway(settings), synthetic=host.synthetic, max_output_tokens=1024)
                    report['task'] = session.backend.run(lambda: run_desktop_plan(
                        session, task.plan, host.resources, decider, presented=presented,
                        persist=lambda value: durable_json(directory / 'workflow-progress.json', value)))
                    if 'failure' in report['task']:
                        report['failure'] = report['task']['failure']
                elif visual:
                    from flowcraft.computer.artifact_task import run_visual_artifact
                    report['task'] = session.backend.run(
                        lambda: run_visual_artifact(session, host, directory, handoff, task, check))
                elif handoff is not None and handoff.get('application') is not None:
                    from flowcraft.computer.artifact_task import run_scripted_artifact
                    report['task'] = session.backend.run(
                        lambda: run_scripted_artifact(session, host, directory, handoff, task, check))
                else:
                    report["task"] = run_background_task(session, task)
            finally:
                report["cleanup"] = session.close()
            if workflow:
                report['artifacts'] = final_files(task.plan, host.resources)
                report['artifact_state'] = 'PASSED' if all(item['passed'] for item in report['artifacts']) else 'FAILED'
        if verify_result is not None:
            report["artifact_state"] = "PASSED" if verify_result() is True else "FAILED"
        if workflow:
            # The context manager has now completed its final normal cleanup.
            # The U1 host returns its cached final receipt without further input.
            report['cleanup'] = host.close()
        check()
    except Exception as error:
        report["error_type"] = type(error).__name__
        if request.get('workflow') or request.get('provider') == ARTIFACT_APPLICATION_HOST:
            from flowcraft.execution.failures import failure_for
            report['failure'] = failure_for(error)
        import traceback

        origin = traceback.extract_tb(error.__traceback__)[-1]
        report["error_site"] = {
            "module": Path(origin.filename).stem,
            "function": origin.name,
            "line": origin.lineno,
        }
        if isinstance(error, RunCancelled) and report["task"]["state"] != "UNKNOWN":
            report["task"]["state"] = "CANCELLED"
        elif report["task"]["state"] == "FAILED":
            report["task"]["state"] = (
                "UNSUPPORTED"
                if isinstance(error, Unsupported)
                else "DENIED"
                if isinstance(error, Denied)
                else "CONFLICT"
                if isinstance(error, Conflict)
                else "FAILED"
            )
    finally:
        if session and not report["cleanup"].get("confirmed"):
            try:
                report["cleanup"] = session.close()
            except Exception as error:
                report["cleanup"] = {"confirmed": False, "error_type": type(error).__name__}
        if request.get('provider') == ARTIFACT_APPLICATION_HOST:
            # The provider may have verified release before it ever yielded a session.
            for key, name in (('cleanup', 'application-cleanup.json'),
                              ('window_admission', 'application-admission.json')):
                try:
                    report[key] = _read(directory / name)
                except FileNotFoundError:
                    continue
                except Exception as error:
                    report.setdefault('error_type', type(error).__name__)
        if session:report['runtime'] = control.summary()
        report["task"]["resumable"] = False
        durable_json(directory / "worker-report.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=2, required=True, metavar=("UUID", "TASK_FILE"))
    args = parser.parse_args(argv)
    enable_physical_dpi()
    report = worker(args.worker[0], Path(args.worker[1]))
    return (
        0
        if (
            report["task"]["state"] == "SUCCEEDED"
            and report["cleanup"].get("confirmed") is True
            and report["artifact_state"] in {"NOT_REQUESTED", "PASSED"}
            and not report.get("error_type")
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
