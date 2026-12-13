"""An offline calculation backend. User programs run only inside Bubblewrap namespaces."""
import json
import os
from pathlib import Path
import subprocess
from threading import Lock, Thread
from tempfile import TemporaryFile
from time import monotonic

from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied, ReplayBlocked, Unsupported
from flowcraft.execution.process_environment import helper_environment


def _launcher():
    if os.name == 'nt':
        system = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/wsl.exe'
        if not system.is_file():
            return None
        prefix = [str(system)]
        if distro := os.environ.get('FLOWCRAFT_COMPUTE_DISTRO'):
            prefix.extend(['--distribution', distro])
        prefix.extend(['--cd', '/', '--exec'])
    else:
        if not Path('/usr/bin/bwrap').is_file():
            return None
        prefix = []
    return prefix


def _command():
    prefix = _launcher()
    if prefix is None:
        return None
    worker = Path(__file__).with_name('_compute_worker.py').read_text(encoding='utf8')
    return [*prefix, '/usr/bin/timeout', '--kill-after=1', '12', '/usr/bin/bwrap', '--unshare-all', '--unshare-user',
            '--unshare-net', '--disable-userns', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
            '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', 'lib', '--symlink', 'usr/lib64', 'lib64',
            '--dev', '/dev', '--tmpfs', '/tmp', '--chdir', '/tmp', '--clearenv', '--', '/usr/bin/prlimit',
            '--cpu=5:6', '--as=201326592', '--fsize=1048576', '--nofile=32','--core=0',
            '/usr/bin/python3', '-I', '-S', '-c', worker]


def _call(task, check):
    command = _command()
    if command is None:
        raise Unsupported('Isolated computation backend is unavailable')
    payload = json.dumps(task, allow_nan=False).encode('utf8')
    deadline = monotonic() + 25
    check()
    # A pipe write before the guest consumes stdin can block Windows communicate()
    # before its timeout starts. Anonymous spool handles also bound host RAM use.
    with TemporaryFile() as incoming, TemporaryFile() as outgoing:
        incoming.write(payload)
        incoming.seek(0)
        with subprocess.Popen(command, stdin=incoming, stdout=outgoing, stderr=subprocess.DEVNULL,
                              env=helper_environment(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as child:
            try:
                while monotonic() < deadline:
                    check()
                    try:
                        code = child.wait(timeout=.2)
                    except subprocess.TimeoutExpired:
                        continue
                    outgoing.seek(0)
                    return code, outgoing.read(task.get('limit', 64) + 1)
                raise Unsupported('Isolated calculation timed out')
            finally:
                if child.poll() is None:
                    # The in-guest supervisor terminates the namespace after 12 s.
                    # Allow it to reap the actual interpreter before closing WSL.
                    try:
                        child.wait(timeout=14)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)
                        raise ReplayBlocked('The isolated calculation supervisor did not confirm guest exit')


_probe_lock = Lock()
_probe = {'checked': 0., 'state': 'unverified', 'active': False}


def _probe_backend():
    try:
        code, value = _call({'probe':True}, lambda: None)
        available = code == 0 and value.strip() == b'isolated-v1'
    except (OSError, ValueError, subprocess.SubprocessError, Unsupported, ReplayBlocked):
        available = False
    with _probe_lock:
        _probe.update(checked=monotonic(), state='available' if available else 'unavailable', active=False)


def availability(*, probe=False):
    if _launcher() is None:
        return {'backend': {'status':'unavailable', 'name':'bubblewrap'}}
    with _probe_lock:
        stale = not _probe['checked'] or monotonic() - _probe['checked'] > 300
        if probe and not _probe['active'] and stale:
            _probe['active'] = True
            Thread(target=_probe_backend, name='flowcraft-compute-check', daemon=True).start()
        status = 'checking' if _probe['active'] else 'unverified' if stale else _probe['state']
        return {'backend': {'status':status, 'name':'bubblewrap'}}


def _run_task(task, check):
    try:
        code, result = _call(task, check)
    except (OSError, subprocess.SubprocessError, Unsupported) as error:
        raise tagged(Unsupported('The isolated Python backend is unavailable'), 'APPLICATION_UNAVAILABLE') from error
    if code == 2:
        raise tagged(Denied('Calculation must produce bounded JSON in result using supported data operations'),
                     'DATA_INPUT_INVALID', field='program')
    if code or not result or len(result) > task['limit']:
        raise tagged(Unsupported('Isolated calculation did not return a verified result'), 'APPLICATION_UNAVAILABLE')
    json.loads(result)
    with _probe_lock:
        _probe.update(checked=monotonic(), state='available')
    return result


def compute(raw, program, *, limit, check):
    try:
        material = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise tagged(Denied('Calculation material must be valid JSON'), 'DATA_INPUT_INVALID', field='source') from error
    return _run_task({'data':material, 'program':program, 'limit':limit}, check)


def evaluate_cases(inputs, program, *, limit, check):
    """Only case inputs are passed to the guest. The host compares expected values."""
    return json.loads(_run_task({'cases':inputs,'program':program,'limit':limit}, check))
