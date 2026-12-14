from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
import uuid

import pytest

from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows import runner
from flowcraft.workflows.definition import load_spec
from flowcraft.workflows.purpose.definition import validate_purpose_editor


def note_workflow(*, one_step=False):
    nodes = [{'id': 'first', 'tool': 'text.write', 'inputs': {'body': 'first', 'target': 'first.txt'}}]
    if not one_step:
        nodes.append({'id': 'second', 'tool': 'text.write', 'inputs': {'body': 'second', 'target': 'second.txt'}})
    return validate_purpose_editor({'schema_version': 5, 'name': 'Notes', 'nodes': nodes,
                                    'order': [] if one_step else [{'source': 'first', 'target': 'second'}]})


def work_directory(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    return work, tmp_path / 'runs', str(uuid.uuid4())


class NodeGate:
    def __init__(self, kind='node_started', node='first'):
        self.kind, self.node = kind, node
        self.arrived, self.release = Event(), Event()

    def __call__(self, kind, **details):
        if kind == self.kind and details.get('node') == self.node:
            self.arrived.set()
            assert self.release.wait(10), 'The test did not release the workflow step'


def test_concurrent_pause_requests_resume_the_durable_boundary_in_a_new_process(tmp_path):
    workspace, runs, run_id = work_directory(tmp_path)
    directory = runs / run_id
    gate = NodeGate()
    request_id = str(uuid.uuid4())
    with ThreadPoolExecutor(max_workers=3) as pool:
        execution = pool.submit(runner.run_workflow, note_workflow(), workspace, runs,
                                run_id=run_id, event_callback=gate)
        try:
            assert gate.arrived.wait(10)
            first = pool.submit(runner.pause_workflow, directory, request_id=request_id)
            second = pool.submit(runner.pause_workflow, directory, request_id=request_id)
            assert first.result(timeout=10)['status'] == second.result(timeout=10)['status'] == 'PAUSING'
            assert not (workspace / 'second.txt').exists()
            with pytest.raises(Conflict):
                runner.resume_workflow(directory)
        finally:
            gate.release.set()
        paused, _ = execution.result(timeout=10)

    assert paused['status'] == 'PAUSED'
    assert paused['error_type'] is None and paused['failure'] is None
    assert paused['nodes'] == {'first': 'SUCCEEDED', 'second': 'PENDING'}
    assert paused['next_nodes'] == ['second']
    assert paused['runtime']['actions'] == 1
    assert paused['business_agents']['second']['steps']['second']['calls'] == 0
    assert runner.workflow_status(directory)['checkpoint_id'] == paused['checkpoint_id']
    assert json.loads((directory / 'report.json').read_text(encoding='utf-8'))['status'] == 'PAUSED'
    assert (workspace / 'first.txt').read_text(encoding='utf-8') == 'first'
    with pytest.raises(Conflict):
        runner.resume_workflow(directory, expected_version=paused['version'], expected_checkpoint='stale')

    # Simulate leaving the workbench closed longer than the original run budget.
    control = runner.RuntimeControl.for_execution(directory)
    pause = json.loads(control.setting('manual_pause'))
    pause['paused_at'] -= 3600
    with control.db() as db:
        db.execute("UPDATE settings SET value=? WHERE key='started'", (str(float(control.setting('started')) - 3600),))
        db.execute("UPDATE settings SET value=? WHERE key='manual_pause'", (json.dumps(pause),))

    code = """import json, sys
from pathlib import Path
from flowcraft.workflows.runner import pause_workflow, resume_workflow, workflow_status
directory = Path(sys.argv[1])
paused = workflow_status(directory)
assert paused['status'] == 'PAUSED'
def replay_pause(kind, **details):
    if kind == 'run_resumed':
        assert pause_workflow(directory, request_id=sys.argv[2])['status'] == 'RUNNING'
report, _ = resume_workflow(directory, expected_version=paused['version'],
                            expected_checkpoint=paused['checkpoint_id'], event_callback=replay_pause)
print(json.dumps(report))
"""
    result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(directory), request_id],
                            capture_output=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    resumed = json.loads(result.stdout)
    assert resumed['status'] == 'SUCCEEDED', resumed
    assert resumed['outputs']['first'] == paused['outputs']['first']
    assert (workspace / 'second.txt').read_text(encoding='utf-8') == 'second'
    events = [json.loads(line) for line in (directory / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [event['node'] for event in events if event['kind'] == 'node_started'] == ['first', 'second']


@pytest.mark.parametrize('cancel_at', ['PAUSING', 'PAUSED'])
def test_cancel_keeps_completed_steps_and_prevents_resume(tmp_path, cancel_at):
    workspace, runs, run_id = work_directory(tmp_path)
    directory = runs / run_id
    gate = NodeGate('node_completed')
    with ThreadPoolExecutor() as pool:
        execution = pool.submit(runner.run_workflow, note_workflow(), workspace, runs,
                                run_id=run_id, event_callback=gate)
        try:
            assert gate.arrived.wait(10)
            assert runner.pause_workflow(directory)['status'] == 'PAUSING'
            if cancel_at == 'PAUSING':
                assert runner.cancel_workflow(directory)['status'] == 'CANCELLING'
        finally:
            gate.release.set()
        stopped, _ = execution.result(timeout=10)
    assert stopped['status'] == ('CANCELLED' if cancel_at == 'PAUSING' else 'PAUSED')
    if cancel_at == 'PAUSED':
        assert runner.cancel_workflow(directory)['status'] == 'CANCELLED'
    status = runner.workflow_status(directory)
    assert status['status'] == 'CANCELLED'
    assert status['nodes']['first'] == 'SUCCEEDED'
    assert status['outputs'] == stopped['outputs']
    assert not (workspace / 'second.txt').exists()
    with pytest.raises(Denied):
        runner.resume_workflow(directory, expected_version=stopped['version'], expected_checkpoint=stopped['checkpoint_id'])


@pytest.mark.parametrize('winner', ['SUCCEEDED', 'FAILED', 'WAITING_APPROVAL', 'NEEDS_REVIEW'])
def test_pause_preserves_the_active_steps_outcome(tmp_path, winner):
    workspace, runs, run_id = work_directory(tmp_path)
    directory = runs / run_id
    if winner == 'WAITING_APPROVAL':
        (workspace / 'source.txt').write_text('new contents', encoding='utf-8')
        (workspace / 'archive.txt').write_text('old contents', encoding='utf-8')
        spec = load_spec(Path(__file__).parent / 'fixtures' / 'copy-and-verify.json')
        gate = NodeGate(node='copy')
    else:
        spec = note_workflow(one_step=winner == 'SUCCEEDED')
        gate = NodeGate('node_completed' if winner == 'NEEDS_REVIEW' else 'node_started')

    def on_event(kind, **details):
        gate(kind, **details)
        if kind == gate.kind and details.get('node') == gate.node:
            if winner == 'FAILED':
                raise OSError('simulated tool admission failure')
            if winner == 'NEEDS_REVIEW':
                with runner.Ledger(directory / 'actions.sqlite3').connect() as db:
                    assert db.execute("UPDATE actions SET state='UNKNOWN' WHERE action_id='first'").rowcount == 1

    with ThreadPoolExecutor() as pool:
        execution = pool.submit(runner.run_workflow, spec, workspace, runs, run_id=run_id, event_callback=on_event)
        try:
            assert gate.arrived.wait(10)
            assert runner.pause_workflow(directory)['status'] == 'PAUSING'
        finally:
            gate.release.set()
        stopped, _ = execution.result(timeout=10)

    assert stopped['status'] == winner, stopped
    assert runner.RuntimeControl.for_execution(directory).setting('pause_requested') is None
    assert runner.RuntimeControl.for_execution(directory).manual_pause_checkpoint() is None
    assert not (workspace / 'second.txt').exists()


def test_checkpoint_receipt_survives_a_worker_loss_before_the_report(tmp_path, monkeypatch, capsys):
    from flowcraft.cli import main
    from flowcraft.workflows.paused_edit import preview_paused_edit

    workspace, runs, run_id = work_directory(tmp_path)
    directory = runs / run_id
    write = runner.write_json

    class WorkerLost(BaseException):
        pass

    def lose_worker(path, report):
        if path.name == 'report.json' and report['status'] == 'PAUSED':
            raise WorkerLost
        write(path, report)

    def request_pause(kind, **details):
        if kind == 'node_completed' and details['node'] == 'first':
            assert main(['workflow-pause', str(directory)]) == 0
            assert json.loads(capsys.readouterr().out)['status'] == 'PAUSING'

    with monkeypatch.context() as patch:
        patch.setattr(runner, 'write_json', lose_worker)
        with pytest.raises(WorkerLost):
            runner.run_workflow(note_workflow(), workspace, runs, run_id=run_id, event_callback=request_pause)

    assert json.loads((directory / 'report.json').read_text(encoding='utf-8'))['status'] == 'RUNNING'
    paused = runner.workflow_status(directory)
    assert paused['status'] == 'PAUSED'
    assert paused['nodes'] == {'first': 'SUCCEEDED', 'second': 'PENDING'}
    preview = preview_paused_edit(directory, expected_version=paused['version'],
                                  expected_checkpoint=paused['checkpoint_id'], workflow=note_workflow(), layout={})
    assert preview['retained_steps'] == ['first']
    assert preview['pending_steps'] == ['second']
    done, _ = runner.resume_workflow(directory, expected_version=paused['version'],
                                    expected_checkpoint=paused['checkpoint_id'])
    assert done['status'] == 'SUCCEEDED'


def test_cancel_can_settle_after_the_pause_receipt_before_the_report(tmp_path, monkeypatch):
    workspace, runs, run_id = work_directory(tmp_path)
    directory = runs / run_id
    write = runner.write_json
    gate = NodeGate('report', 'PAUSED')

    def block_report(path, report):
        if path.name == 'report.json':
            gate('report', node=report['status'])
        write(path, report)

    def request_pause(kind, **details):
        if kind == 'node_completed' and details['node'] == 'first':
            runner.pause_workflow(directory)

    monkeypatch.setattr(runner, 'write_json', block_report)
    with ThreadPoolExecutor() as pool:
        execution = pool.submit(runner.run_workflow, note_workflow(), workspace, runs,
                                run_id=run_id, event_callback=request_pause)
        try:
            assert gate.arrived.wait(10)
            assert runner.workflow_status(directory)['status'] == 'PAUSING'
            stopped = runner.cancel_workflow(directory)
            assert stopped['status'] == 'CANCELLED'
            assert stopped['nodes']['first'] == 'SUCCEEDED'
        finally:
            gate.release.set()
        final, _ = execution.result(timeout=10)
    assert final['status'] == 'CANCELLED'
    assert json.loads((directory / 'report.json').read_text(encoding='utf-8'))['status'] == 'CANCELLED'
    assert not (workspace / 'second.txt').exists()


def test_interrupted_resume_keeps_the_pause_until_the_executor_rearms(tmp_path, monkeypatch):
    workspace, runs, run_id = work_directory(tmp_path)
    directory = runs / run_id

    def request_pause(kind, **details):
        if kind == 'node_completed' and details['node'] == 'first':
            runner.pause_workflow(directory)

    paused, _ = runner.run_workflow(note_workflow(), workspace, runs, run_id=run_id, event_callback=request_pause)
    assert paused['status'] == 'PAUSED'

    def stop_before_open(control, *, checkpoint_id):
        assert checkpoint_id == paused['checkpoint_id']
        raise OSError('interrupted before consuming the paused checkpoint')

    with monkeypatch.context() as patch:
        patch.setattr(runner.RuntimeControl, 'open_manual_pause_window', stop_before_open)
        with pytest.raises(OSError):
            runner.resume_workflow(directory, expected_checkpoint=paused['checkpoint_id'])
    assert json.loads((directory / 'report.json').read_text(encoding='utf-8'))['status'] == 'RUNNING'
    assert runner.workflow_status(directory)['status'] == 'PAUSED'
    assert not (workspace / 'second.txt').exists()
    # The local resume command may bind to the latest verified pause automatically.
    done, _ = runner.resume_workflow(directory)
    assert done['status'] == 'SUCCEEDED'
