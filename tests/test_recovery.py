import json
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy, ReplayBlocked
from flowcraft.execution.action_ledger import Ledger
from flowcraft.workflows.definition import load_spec
from flowcraft.workflows.runner import decide_workflow, resume_workflow, run_workflow, workflow_status, write_json
from flowcraft.workspace.workflow_files import load_cli_workflow


EXAMPLE = Path(__file__).resolve().parents[1] / 'tests/fixtures/copy-and-verify.json'


@pytest.fixture
def setup(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'source.txt').write_text('approved new contents', encoding='utf-8')
    (workspace / 'archive.txt').write_text('old contents', encoding='utf-8')
    report, directory = run_workflow(load_spec(EXAMPLE), workspace, tmp_path / 'runs')
    return workspace, report, directory


def approve(report, directory, *, allowed=True, decision_id=None):
    decide_workflow(directory, version=report['version'], action_digest=report['pending_approval']['digest'],
                    allowed=allowed, decision_id=decision_id or str(uuid.uuid4()))


@pytest.mark.parametrize('release', [True, False])
def test_report_sharing_conflict_retries_only_the_staged_record(tmp_path, monkeypatch, release):
    target = tmp_path / 'report.json'
    write_json(target, {'step': 1})
    replace = Path.replace
    attempts = []

    def held(staged, destination):
        attempts.append(staged)
        assert json.loads(target.read_text()) == {'step': 1}
        assert json.loads(staged.read_text()) == {'step': 2}
        if release and len(attempts) == 2:
            return replace(staged, destination)
        error = PermissionError('sharing violation')
        error.winerror = 32
        raise error

    monkeypatch.setattr(Path, 'replace', held)
    if release:
        write_json(target, {'step': 2})
    else:
        with pytest.raises(PermissionError):
            write_json(target, {'step': 2})
    assert len(attempts) == (2 if release else 6) and len(set(attempts)) == 1
    assert json.loads(target.read_text()) == {'step': 2 if release else 1}
    assert list(tmp_path.iterdir()) == [target]


def test_approve_then_continue_in_fresh_process_does_not_repeat_completed_node(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'source.txt').write_text('approved new contents', encoding='utf-8')
    (workspace / 'archive.txt').write_text('old contents', encoding='utf-8')
    purpose = load_cli_workflow(EXAMPLE.parents[2] / 'examples/quickstart/复核材料副本.workflow.json', required_version=5)
    report, directory = run_workflow(purpose, workspace, tmp_path / 'runs')
    assert report['status'] == 'WAITING_APPROVAL'
    decision_id = str(uuid.uuid4())
    approve(report, directory, decision_id=decision_id)
    approve(report, directory, decision_id=decision_id)  # Duplicate delivery is idempotent.
    result = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'flowcraft', 'workflow-resume', str(directory)],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    resumed = json.loads(result.stdout)['report']
    assert resumed['status'] == 'SUCCEEDED'
    assert (workspace / 'archive.txt').read_text(encoding='utf-8') == 'approved new contents'
    events = [json.loads(s) for s in (directory / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
    inspect = next(node for node, origin in report['purpose_workflow']['trace']['steps'].items()
                   if origin.get('step') == 'inspect')
    assert sum(e['kind'] == 'node_started' and e['node'] == inspect for e in events) == 1
    row = Ledger(directory / 'actions.sqlite3').decision(decision_id)
    assert row['consumed'] == 1
    before = (workspace / 'archive.txt').stat().st_mtime_ns
    assert resume_workflow(directory)[0]['status'] == 'SUCCEEDED'
    assert (workspace / 'archive.txt').stat().st_mtime_ns == before


def test_rejected_action_cannot_be_resumed_or_later_approved(setup):
    workspace, report, directory = setup
    approve(report, directory, allowed=False)
    with pytest.raises(Denied):
        resume_workflow(directory)
    with pytest.raises(Conflict):
        approve(report, directory)
    assert (workspace / 'archive.txt').read_text(encoding='utf-8') == 'old contents'


@pytest.mark.parametrize('file', ['source.txt', 'archive.txt'])
def test_changed_resources_invalidate_pending_approval(setup, file):
    workspace, report, directory = setup
    (workspace / file).write_text('changed after pause', encoding='utf-8')
    with pytest.raises(Conflict):
        approve(report, directory)
    assert (workspace / 'archive.txt').read_text(encoding='utf-8') != 'approved new contents'


def test_expired_approval_waits_again_and_does_not_overwrite(setup):
    workspace, report, directory = setup
    ledger = Ledger(directory / 'actions.sqlite3')
    p = ledger.get_proposal(report['run_id'], 'copy')
    ledger.decide(p, True, actor='test', ttl_s=-1)
    resumed, _ = resume_workflow(directory)
    assert resumed['status'] == 'WAITING_APPROVAL'
    assert (workspace / 'archive.txt').read_text(encoding='utf-8') == 'old contents'


def test_version_digest_and_checkpoint_mismatch_block_continuation(setup):
    _, report, directory = setup
    with pytest.raises(Conflict):
        decide_workflow(directory, version='0'*64, action_digest=report['pending_approval']['digest'],
                        allowed=True, decision_id=str(uuid.uuid4()))
    with pytest.raises(Conflict):
        resume_workflow(directory, expected_checkpoint='stale-checkpoint')
    changed = json.loads((directory / 'workflow.json').read_text(encoding='utf-8'))
    changed['name'] = 'changed'
    write_json(directory / 'workflow.json', changed)
    with pytest.raises(Conflict):
        resume_workflow(directory)


def test_unknown_write_intent_remains_blocked_after_recovery(setup):
    workspace, report, directory = setup
    ledger = Ledger(directory / 'actions.sqlite3')
    p = ledger.get_proposal(report['run_id'], 'copy')
    approval = ledger.decide(p, True, actor='test')
    ledger.claim(p, 'api', approval)  # Simulate process death after durable intent.
    with pytest.raises(ReplayBlocked):
        resume_workflow(directory)
    assert (workspace / 'archive.txt').read_text(encoding='utf-8') == 'old contents'


def test_verified_action_after_checkpoint_gap_is_reused_without_second_write(setup, monkeypatch):
    import flowcraft.workflows.runner as module
    workspace, report, directory = setup
    approve(report, directory)
    original = module.read_artifact
    def fail_after_commit(policy, resource):
        if Path(resource).name == 'archive.txt':
            raise OSError('injected failure after action verified, before node checkpoint')
        return original(policy, resource)
    monkeypatch.setattr(module, 'read_artifact', fail_after_commit)
    failed, _ = resume_workflow(directory)
    assert failed['status'] == 'FAILED'
    before = (workspace / 'archive.txt').stat().st_mtime_ns
    monkeypatch.setattr(module, 'read_artifact', original)
    resumed, _ = resume_workflow(directory)
    assert resumed['status'] == 'SUCCEEDED'
    assert (workspace / 'archive.txt').stat().st_mtime_ns == before


def test_process_death_between_nodes_recovers_from_sqlite_checkpoint(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'source.txt').write_text('crash experiment', encoding='utf-8')
    run_id = str(uuid.uuid4())
    directory = tmp_path / 'runs' / run_id
    code = '''import os, sys
from pathlib import Path
from flowcraft.workflows.definition import load_spec
from flowcraft.workflows.runner import run_workflow
def event(kind, **details):
    if kind == 'node_started' and details.get('node') == 'copy':
        os._exit(73)
run_workflow(load_spec(Path(sys.argv[1])), Path(sys.argv[2]), Path(sys.argv[3]),run_id=sys.argv[4],event_callback=event)
'''
    result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(EXAMPLE), str(workspace),
                             str(tmp_path / 'runs'), run_id], timeout=20)
    assert result.returncode == 73
    interrupted = workflow_status(directory)
    assert interrupted['status'] == 'INTERRUPTED'
    assert interrupted['nodes']['inspect'] == 'SUCCEEDED'
    report, _ = resume_workflow(directory, expected_checkpoint=interrupted['checkpoint_id'])
    assert report['status'] == 'SUCCEEDED'
    assert (workspace / 'archive.txt').read_text(encoding='utf-8') == 'crash experiment'


def test_changed_checkpoint_output_blocks_recovery_before_copy(setup):
    workspace, _, directory = setup
    (workspace / 'source.txt').write_text('different content', encoding='utf-8')
    with pytest.raises(Conflict):
        resume_workflow(directory)


@pytest.mark.parametrize('crash_stage', ['published_unconfirmed', 'verified_before_checkpoint'])
def test_real_process_death_during_copy_publication(tmp_path, crash_stage):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'source.txt').write_text('publication crash input', encoding='utf-8')
    run_id = str(uuid.uuid4())
    directory = tmp_path / 'runs' / run_id
    code = '''import os, sys
from pathlib import Path
from flowcraft.execution.action_ledger import Ledger
from flowcraft.workflows.definition import load_spec
from flowcraft.workflows.runner import run_workflow
stage = sys.argv[5]
original = Ledger.finish
def finish(self,p,state,result):
    if stage == 'published_unconfirmed' and state == 'VERIFIED':
        os._exit(74)
    return original(self,p,state,result)
Ledger.finish = finish
def event(kind,**details):
    if stage == 'verified_before_checkpoint' and kind == 'node_completed' and details.get('node') == 'copy':
        os._exit(75)
run_workflow(load_spec(Path(sys.argv[1])),Path(sys.argv[2]),Path(sys.argv[3]),run_id=sys.argv[4],event_callback=event)
'''
    process = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(EXAMPLE), str(workspace),
                              str(tmp_path / 'runs'), run_id, crash_stage], timeout=20)
    assert process.returncode in {74, 75}
    assert (workspace / 'archive.txt').read_text(encoding='utf-8') == 'publication crash input'
    modified = (workspace / 'archive.txt').stat().st_mtime_ns
    if crash_stage == 'published_unconfirmed':
        with pytest.raises(ReplayBlocked):
            resume_workflow(directory)
    else:
        assert resume_workflow(directory)[0]['status'] == 'SUCCEEDED'
    assert (workspace / 'archive.txt').stat().st_mtime_ns == modified
