"""Bind the specific window process handed off by a reviewed GUI launcher."""
from pathlib import Path
import time

import psutil

from flowcraft.computer.application_binding import verify_window_module
from flowcraft.computer.private_desktop import NativeProcessHandle
from flowcraft.execution.file_policy import Conflict
from flowcraft.execution.failures import tagged


def _candidates(job, launcher, executable):
    # Keep the launcher's original kernel handle open even after it exits. Its PID
    # cannot then be recycled for an unrelated parent before this run completes.
    launcher.check_identity()
    matches = []
    for pid in job.active_pids():
        if not pid or pid == launcher.pid:
            continue
        try:
            process = psutil.Process(pid)
            with process.oneshot():
                if Path(process.exe()) != executable:
                    continue
                created = process.create_time()
                if process.ppid() != launcher.pid or created < launcher.created:
                    raise Conflict('The window module in the job lacks the registered parent')
                matches.append((pid, created))
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            raise Conflict('The job members could not be identified') from None
    if len(matches) > 1:
        raise Conflict('Several job members match the window module')
    return matches


class WindowProcess:
    def __init__(self, handle, job, launcher, executable):
        self.handle = handle
        self.pid, self.created = handle.pid, handle.created
        self.job, self.launcher, self.executable = job, launcher, executable

    def check_binding(self):
        if (not self.job.contains(self.handle) or
                _candidates(self.job, self.launcher, self.executable) != [(self.pid, self.created)]):
            raise tagged(Conflict('The registered window process changed'), 'APPLICATION_NOT_READY')

    def poll(self):
        return self.handle.poll()

    def close(self):
        self.handle.close()


def bind_window_process(job, launcher, executable, module, launcher_path, check):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        check()
        candidates = _candidates(job, launcher, executable)
        if candidates:
            pid, created = candidates[0]
            handle = NativeProcessHandle.open(pid, created, observe_only=True)
            pinned = WindowProcess(handle, job, launcher, executable)
            try:
                pinned.check_binding()
                if verify_window_module(module, launcher_path) != executable or pinned.poll() is not None:
                    raise Conflict('The window module exited or changed during handoff')
                return pinned
            except BaseException:
                handle.close()
                raise
        if launcher.poll() is not None and job.active_count() == 0:
            break
        time.sleep(.05)
    raise tagged(Conflict('The registered launcher did not yield its named window process'), 'APPLICATION_NOT_READY')
