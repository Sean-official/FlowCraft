import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest

from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked
from flowcraft.workflows import runner
from flowcraft.workflows.definition import load_spec
from flowcraft.workflows.paused_edit import PausedEditConflict, edit_paused_workflow, preview_paused_edit
from flowcraft.workflows.purpose.definition import validate_purpose_editor


def workflow(nodes, **connections):
    return validate_purpose_editor({'schema_version': 5, 'name': 'Review before writing',
                                    'nodes': nodes, **connections})


def note(step, body=None):
    return {'id': step, 'tool': 'text.write', 'inputs': {'body': body or step, 'target': f'{step}.txt'}}


def chain(*nodes):
    return workflow(nodes, order=[{'source': left['id'], 'target': right['id']}
                                  for left, right in zip(nodes, nodes[1:])])


@pytest.fixture
def directories(tmp_path):
    workspace = tmp_path / 'project'
    workspace.mkdir()
    runs = tmp_path / 'runs'
    return workspace, runs, str(uuid4())


def events(directory, kind):
    rows = (directory / 'events.jsonl').read_text(encoding='utf-8').splitlines()
    return [row['node'] for line in rows if (row := json.loads(line))['kind'] == kind]


def resume(directory, report, **options):
    return runner.resume_workflow(directory, expected_checkpoint=report['checkpoint_id'],
                                  expected_version=report['version'], **options)[0]


def copy_workflow():
    return workflow([
        {'id': 'inspect', 'tool': 'file.inspect', 'inputs': {'path': 'source.txt'}},
        {'id': 'copy', 'tool': 'file.copy', 'inputs': {'target': 'archive.txt'}},
        note('finish'),
    ], bindings=[{'source': {'node': 'inspect', 'output': 'path'},
                  'target': {'node': 'copy', 'input': 'source'}}],
        order=[{'source': 'copy', 'target': 'finish'}])


def test_cli_accepts_repeatable_stops_and_resumes_the_same_order_run(tmp_path, capsys):
    from shutil import copytree
    from flowcraft.cli import main

    workspace = tmp_path / 'work'
    copytree(Path(__file__).resolve().parents[1] / 'examples' / 'orders', workspace)

    def invoke(*args):
        result = main(['--project-root', str(tmp_path), *args])
        payload = json.loads(capsys.readouterr().out)
        assert result == (0 if payload.get('status') == 'SUCCEEDED' else 1), payload
        return payload

    first = invoke('workflow-run', str(workspace / '订单分析.workflow.json'), '--workspace', str(workspace),
                   '--pause-before', 'chart', '--pause-before', 'summary')
    assert first['status'] == 'PAUSED' and first['report']['paused_before'] == 'chart'
    assert not (workspace / '地区销售额.png').exists()
    second = invoke('workflow-resume', first['run_dir'])
    assert second['status'] == 'PAUSED' and second['report']['paused_before'] == 'summary'
    assert (workspace / '地区销售额.png').is_file() and not (workspace / '商品销量.csv').exists()
    last = invoke('workflow-resume', first['run_dir'])
    assert last['status'] == 'SUCCEEDED' and last['run_dir'] == first['run_dir']
    assert last['report']['runtime']['model_calls'] == 0
    assert (workspace / '商品销量.csv').is_file()
    assert events(Path(last['run_dir']), 'breakpoint_hit') == ['chart', 'summary']


def test_prepared_breakpoints_stop_before_first_dispatch_and_survive_reopening(directories):
    workspace, runs, run_id = directories
    directory = runs / run_id
    spec = chain(note('first'), note('second'))
    runner.prepare_workflow(spec, workspace, runs, run_id=run_id, pause_before=('second', 'first'))
    assert runner.workflow_status(directory)['pause_before'] == ['first', 'second']
    with pytest.raises(Conflict, match='frozen at admission'):
        runner.run_workflow(spec, workspace, runs, run_id=run_id, prepared=True, pause_before=('second',))
    paused, _ = runner.run_workflow(spec, workspace, runs, run_id=run_id, prepared=True)
    assert paused['status'] == 'PAUSED'
    assert paused['paused_before'] == 'first'
    assert paused['pause_before'] == ['second']
    assert paused['next_nodes'] == ['first']
    assert paused['runtime']['actions'] == 0
    assert events(directory, 'node_started') == []
    assert not (workspace / 'first.txt').exists()
    assert paused['business_agents']['first']['steps']['first']['calls'] == 0

    child = """import json, sys
from pathlib import Path
from flowcraft.workflows.runner import resume_workflow, workflow_status
directory = Path(sys.argv[1])
first = workflow_status(directory)
assert first['status'] == 'PAUSED' and first['paused_before'] == 'first', first
report, _ = resume_workflow(directory, expected_version=first['version'], expected_checkpoint=first['checkpoint_id'])
print(json.dumps(report))
"""
    result = subprocess.run([sys.executable, '-X', 'utf8', '-c', child, str(directory)], capture_output=True,
                            encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    second = json.loads(result.stdout)
    assert second['status'] == 'PAUSED' and second['paused_before'] == 'second'
    assert second['pause_before'] == []
    assert not (workspace / 'second.txt').exists()
    with pytest.raises(Conflict, match='checkpoint changed'):
        resume(directory, paused)

    final = resume(directory, second)
    assert final['status'] == 'SUCCEEDED' and final['paused_before'] is None
    assert final['pause_before'] == final['invalidated_breakpoints'] == []
    assert events(directory, 'node_started') == ['first', 'second']
    assert events(directory, 'breakpoint_hit') == ['first', 'second']
    assert (workspace / 'first.txt').read_text(encoding='utf-8') == 'first'
    assert (workspace / 'second.txt').read_text(encoding='utf-8') == 'second'


@pytest.mark.parametrize('steps', [('unknown',), ('first', 'first'), ('FIRST',)])
def test_admission_rejects_invalid_breakpoints_before_creating_a_run(directories, steps):
    workspace, runs, run_id = directories
    with pytest.raises(Conflict, match='distinct execution steps'):
        runner.prepare_workflow(chain(note('first')), workspace, runs, run_id=run_id, pause_before=steps)
    assert not (runs / run_id).exists()


def test_breakpoints_require_v5_admission(directories):
    workspace, runs, run_id = directories
    (workspace / 'source.txt').write_text('input', encoding='utf-8')
    old = load_spec(Path(__file__).parent / 'fixtures' / 'copy-and-verify.json')
    with pytest.raises(Conflict, match='v5 workflow'):
        runner.prepare_workflow(old, workspace, runs, run_id=run_id, pause_before=('inspect',))
    assert not (runs / run_id).exists()


def test_manual_pause_and_approval_share_the_execution_boundary(directories):
    workspace, runs, run_id = directories
    directory = runs / run_id
    (workspace / 'source.txt').write_text('new', encoding='utf-8')
    archive = workspace / 'archive.txt'
    archive.write_text('old', encoding='utf-8')

    def request_pause_repeatedly():
        request_id = str(uuid4())
        for _ in range(2):
            assert runner.pause_workflow(directory, request_id=request_id)['status'] == 'PAUSING'

    def after_inspect(kind, **details):
        if kind == 'node_completed' and details['node'] == 'inspect':
            request_pause_repeatedly()

    first, _ = runner.run_workflow(copy_workflow(), workspace, runs, run_id=run_id, pause_before=('copy', 'finish'),
                                   event_callback=after_inspect)
    assert first['status'] == 'PAUSED' and first['paused_before'] == 'copy'
    assert first['pending_approval'] is None
    assert events(directory, 'node_started') == ['inspect']
    ledger = runner.Ledger(directory / 'actions.sqlite3')
    assert ledger.get_proposal(run_id, 'copy') is None

    def during_copy(kind, **details):
        if kind == 'node_started' and details['node'] == 'copy':
            request_pause_repeatedly()

    waiting = resume(directory, first, event_callback=during_copy)
    assert waiting['status'] == 'WAITING_APPROVAL'
    assert waiting['paused_before'] is None and waiting['pause_before'] == ['finish']
    assert archive.read_text(encoding='utf-8') == 'old'
    approval = str(uuid4())
    for _ in range(2):
        runner.decide_workflow(directory, version=waiting['version'], action_digest=waiting['pending_approval']['digest'],
                               allowed=True, decision_id=approval)

    stopped = resume(directory, waiting)
    assert stopped['status'] == 'PAUSED' and stopped['paused_before'] == 'finish'
    assert ledger.decision(approval)['consumed'] == 1
    assert archive.read_text(encoding='utf-8') == 'new'
    stamp = archive.stat().st_mtime_ns
    assert resume(directory, stopped)['status'] == 'SUCCEEDED'
    assert archive.stat().st_mtime_ns == stamp
    assert events(directory, 'node_completed') == ['inspect', 'copy', 'finish']
    assert events(directory, 'breakpoint_hit') == ['copy', 'finish']


def test_changed_checkpoint_source_keeps_the_breakpoint_until_cancellation(directories):
    workspace, runs, run_id = directories
    source = workspace / 'source.txt'
    source.write_text('original material', encoding='utf-8')
    first, directory = runner.run_workflow(copy_workflow(), workspace, runs, run_id=run_id, pause_before=('copy',))
    assert first['paused_before'] == 'copy'
    source.write_text('changed material', encoding='utf-8')
    with pytest.raises(Conflict, match='checkpoint artifact changed'):
        resume(directory, first)
    paused = runner.workflow_status(directory)
    assert paused['status'] == 'PAUSED' and paused['paused_before'] == 'copy'
    assert paused['checkpoint_id'] == first['checkpoint_id']
    assert events(directory, 'node_started') == ['inspect']

    cancelled = runner.cancel_workflow(directory)
    assert cancelled['status'] == 'CANCELLED' and cancelled['paused_before'] is None
    assert cancelled['outputs'] == first['outputs']
    with pytest.raises(Denied):
        resume(directory, first)
    assert not (workspace / 'archive.txt').exists()


def test_breakpoint_receipt_is_durable_before_the_report(directories, monkeypatch):
    workspace, runs, run_id = directories
    directory = runs / run_id
    write_json = runner.write_json

    class WorkerLost(BaseException):
        pass

    def interrupt(path, record):
        if path.name == 'report.json' and record['status'] == 'PAUSED':
            raise WorkerLost
        write_json(path, record)

    with monkeypatch.context() as patch:
        patch.setattr(runner, 'write_json', interrupt)
        with pytest.raises(WorkerLost):
            runner.run_workflow(chain(note('first')), workspace, runs, run_id=run_id, pause_before=('first',))

    saved = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
    assert saved['status'] == 'RUNNING' and saved['pause_before'] == ['first']
    paused = runner.workflow_status(directory)
    assert paused['status'] == 'PAUSED' and paused['paused_before'] == 'first'
    assert paused['pause_before'] == []
    assert not (workspace / 'first.txt').exists()
    assert resume(directory, paused)['status'] == 'SUCCEEDED'
    assert events(directory, 'node_started') == ['first']


def test_unconfirmed_effect_wins_over_a_breakpoint(directories):
    workspace, runs, run_id = directories
    directory = runs / run_id

    def lose_confirmation(kind, **details):
        if kind == 'node_completed' and details['node'] == 'first':
            with runner.Ledger(directory / 'actions.sqlite3').connect() as db:
                assert db.execute("UPDATE actions SET state='UNKNOWN' WHERE action_id='first'").rowcount == 1

    stopped, _ = runner.run_workflow(chain(note('first'), note('second')), workspace, runs, run_id=run_id,
                                     event_callback=lose_confirmation, pause_before=('second',))
    assert stopped['status'] == 'NEEDS_REVIEW'
    assert stopped['paused_before'] is None and stopped['pause_before'] == ['second']
    assert events(directory, 'breakpoint_hit') == []
    with pytest.raises(ReplayBlocked):
        resume(directory, stopped)
    assert not (workspace / 'second.txt').exists()


def test_edit_invalidates_removed_and_replaced_breakpoints_and_keeps_other_steps(directories, monkeypatch):
    workspace, runs, run_id = directories
    (workspace / 'source.txt').write_text('input', encoding='utf-8')
    first, directory = runner.run_workflow(chain(note('first'), note('second'), note('third')), workspace, runs,
                                           run_id=run_id, pause_before=('first', 'second', 'third'))
    assert first['paused_before'] == 'first'
    replacement = {'id': 'second', 'tool': 'file.inspect', 'inputs': {'path': 'source.txt'}}
    args = dict(expected_version=first['version'], expected_checkpoint=first['checkpoint_id'],
                workflow=chain(replacement, note('third', 'edited')), layout={})
    preview = preview_paused_edit(directory, **args)
    assert set(preview['invalidated_breakpoints']) == {'first', 'second'}
    unedited = runner.workflow_status(directory)
    assert unedited['paused_before'] == 'first' and unedited['pause_before'] == ['second', 'third']
    options = dict(**args, request_id=str(uuid4()), preview_digest=preview['preview_digest'])

    def interrupt(*args, **kwargs):
        raise OSError('Worker stopped before binding the edited checkpoint')

    with monkeypatch.context() as patch:
        patch.setattr(runner.RuntimeControl, 'rebind_manual_pause', interrupt)
        with pytest.raises(OSError, match='before binding'):
            edit_paused_workflow(directory, **options)
    paused = runner.workflow_status(directory)
    receipt = edit_paused_workflow(directory, **options)
    assert receipt['checkpoint_id'] == paused['checkpoint_id'] != first['checkpoint_id']
    assert paused['status'] == 'PAUSED' and paused['paused_before'] is None
    assert paused['pause_before'] == ['third']
    assert set(paused['invalidated_breakpoints']) == {'first', 'second'}
    with pytest.raises(Conflict, match='checkpoint changed'):
        resume(directory, first)

    third = resume(directory, paused)
    assert third['paused_before'] == 'third'
    assert events(directory, 'node_started') == ['second']
    assert resume(directory, third)['status'] == 'SUCCEEDED'
    assert (workspace / 'third.txt').read_text(encoding='utf-8') == 'edited'


@pytest.mark.parametrize('review_first', [False, True])
def test_breakpoint_reports_when_an_unresolved_plan_choice_blocks_editing(directories, review_first):
    workspace, runs, run_id = directories
    (workspace / 'source.json').write_text('{"a": [{"n": 1}], "b": [{"n": 2}]}', encoding='utf-8')
    spec = workflow([
        {'id': 'inspect', 'tool': 'file.inspect', 'inputs': {'path': 'source.json'}},
        {'id': 'export', 'tool': 'data.export_csv', 'inputs': {'target': 'result.csv'}},
        note('review'),
    ], bindings=[{'source': {'node': 'inspect', 'output': 'path'},
                  'target': {'node': 'export', 'input': 'source'}}])
    report, directory = runner.run_workflow(spec, workspace, runs, run_id=run_id, pause_before=('review',),
                                            review_plan_changes=review_first)
    if review_first:
        assert report['status'] == 'NEEDS_REVIEW' and report['pause_before'] == ['review']
        paused = resume(directory, report, plan_choice='/b', expected_plan_revision=0)
        assert paused['status'] == 'PAUSED' and paused['paused_before'] == 'review'
        assert 'edit_waits_for_review' not in paused
        final = resume(directory, paused)
    else:
        assert report['status'] == 'PAUSED' and report['paused_before'] == 'review'
        assert report['edit_waits_for_review'] is True
        assert runner.workflow_status(directory)['edit_waits_for_review'] is True
        with pytest.raises(PausedEditConflict):
            preview_paused_edit(directory, expected_version=report['version'],
                                expected_checkpoint=report['checkpoint_id'], workflow=spec, layout={})
        decision = resume(directory, report)
        assert decision['status'] == 'NEEDS_REVIEW' and 'edit_waits_for_review' not in decision
        final = resume(directory, decision, plan_choice='/b', expected_plan_revision=0)

    assert final['status'] == 'SUCCEEDED'
    assert events(directory, 'breakpoint_hit') == ['review']
    assert (workspace / 'review.txt').read_text(encoding='utf-8') == 'review'
    assert (workspace / 'result.csv').read_text(encoding='utf-8-sig').splitlines() == ['n', '2']
