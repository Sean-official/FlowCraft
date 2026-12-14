"""Exercise the persisted v5 runner rather than a reconstruction of its states."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from flowcraft.execution.control import RuntimeControl
from flowcraft.workflows import runner
from flowcraft.workflows.deliveries import DeliveryStore
from flowcraft.workflows.paused_edit import (
    PausedEditConflict, edit_paused_workflow, preview_paused_edit, project_edited_run,
)
from flowcraft.workflows.purpose.definition import validate_purpose_editor


def document(body='first', *, extra=False, target='out.txt'):
    nodes = [
        {'id': 'input', 'tool': 'file.inspect', 'inputs': {'path': 'input.txt'}},
        {'id': 'draft', 'tool': 'text.write', 'inputs': {'body': body}},
        {'id': 'copy', 'tool': 'file.copy', 'inputs': {}},
        {'id': 'publish', 'tool': 'file.copy', 'inputs': {'target': target}},
    ]
    if extra:
        nodes.append({'id': 'extra', 'tool': 'text.write', 'inputs': {'body': 'extra', 'target': 'extra.txt'}})
    return validate_purpose_editor({
        'schema_version': 5, 'name': 'Review', 'nodes': nodes,
        'bindings': [{'source': {'node': parent, 'output': 'path'}, 'target': {'node': child, 'input': 'source'}}
                     for parent, child in [('draft', 'copy'), ('copy', 'publish')]],
        'deliverables': [{'name': 'Result', 'source': {'node': 'publish', 'output': 'path'}}],
    })


def paused(tmp_path, spec=None, after='copy'):
    work = tmp_path / 'work'
    work.mkdir()
    (work / 'input.txt').write_text('constant')
    run_id = str(uuid4())
    directory = tmp_path / 'runs' / run_id

    def pause(kind, **event):
        if kind == 'node_completed' and event['node'] == after:
            runner.pause_workflow(directory)

    report, _ = runner.run_workflow(spec or document(), work, directory.parent, run_id=run_id, event_callback=pause)
    assert report['status'] == 'PAUSED', report.get('failure')
    return directory, report


def proposal(report, spec):
    return dict(expected_version=report['version'], expected_checkpoint=report['checkpoint_id'],
                workflow=spec, layout={'positions': {}})


def apply(directory, args):
    preview = preview_paused_edit(directory, **args)
    options = dict(**args, preview_digest=preview['preview_digest'], request_id=str(uuid4()))
    return edit_paused_workflow(directory, **options), options


def resume(directory, receipt):
    return runner.resume_workflow(directory, expected_checkpoint=receipt['checkpoint_id'],
                                  expected_version=receipt['version'])[0]


def test_edit_recomputes_only_affected_closure_and_preserves_original(tmp_path):
    directory, original = paused(tmp_path)
    work = tmp_path / 'work'
    before = (directory / 'authored-workflow.json').read_bytes()
    draft = Path(original['outputs']['draft']['path'])
    args = proposal(original, document('second', extra=True, target='reviewed.txt'))
    preview = preview_paused_edit(directory, **args)
    assert preview['retained_steps'] == ['input']
    assert preview['invalidated_steps'] == ['draft', 'copy']
    assert set(preview['pending_steps']) == {'draft', 'copy', 'publish', 'extra'}
    assert runner.workflow_status(directory)['checkpoint_id'] == original['checkpoint_id']
    receipt, options = apply(directory, args)
    assert receipt['checkpoint_id'] != original['checkpoint_id']
    assert edit_paused_workflow(directory, **options) == receipt
    with pytest.raises(runner.Conflict):
        resume(directory, original)
    reopened = runner.workflow_status(directory)
    project_edited_run(directory, reopened)
    assert reopened['status'] == 'PAUSED' and set(reopened['outputs']) == {'input'}
    assert reopened['purpose_document']['nodes'][1]['inputs']['body'] == 'second'
    final = resume(directory, receipt)
    assert final['status'] == 'SUCCEEDED', final.get('failure')
    assert draft.read_text() == 'first'
    assert (work / 'reviewed.txt').read_text() == 'second'
    assert (work / 'extra.txt').read_text() == 'extra'
    assert not (work / 'out.txt').exists()
    assert (directory / 'authored-workflow.json').read_bytes() == before
    assert edit_paused_workflow(directory, **options) == receipt
    events = [json.loads(line) for line in (directory / 'events.jsonl').read_text(encoding='utf8').splitlines()]
    assert [e['node'] for e in events if e['kind'] == 'node_started'].count('input') == 1
    assert DeliveryStore(directory.parent, work).snapshot(directory.name)['state'] == 'available'


def test_repeated_edit_can_remove_next_step_and_change_delivery(tmp_path):
    directory, original = paused(tmp_path)
    receipt, _ = apply(directory, proposal(original, document(extra=True)))
    change = document(extra=True).model_dump(mode='json')
    change['nodes'].pop(3)
    change['bindings'].pop()
    change['deliverables'][0]['source']['node'] = 'extra'
    receipt, _ = apply(directory, proposal(receipt, validate_purpose_editor(change)))
    final = resume(directory, receipt)
    assert final['status'] == 'SUCCEEDED'
    assert 'publish' not in final['nodes']
    assert (tmp_path / 'work' / 'extra.txt').is_file()
    assert not (tmp_path / 'work' / 'out.txt').exists()
    archive = DeliveryStore(directory.parent, tmp_path / 'work')
    assert archive.retry(directory.name)['state'] == 'available'


def test_cannot_recompute_published_result_or_change_preview(tmp_path):
    directory, original = paused(tmp_path, document(extra=True), after='publish')
    with pytest.raises(PausedEditConflict):
        preview_paused_edit(directory, **proposal(original, document('changed', extra=True)))
    args = proposal(original, document(extra=True))
    with pytest.raises(PausedEditConflict):
        edit_paused_workflow(directory, **args, request_id=str(uuid4()), preview_digest='0' * 64)
    assert runner.workflow_status(directory)['checkpoint_id'] == original['checkpoint_id']
    assert (tmp_path / 'work' / 'out.txt').read_text() == 'first'


def test_changed_material_or_authorization_cannot_be_silently_accepted(tmp_path):
    directory, original = paused(tmp_path)
    change = document().model_dump(mode='json')
    change['nodes'].append({'id': 'page', 'tool': 'browser.browse',
                            'inputs': {'url': 'https://example.com/', 'target': 'page.json'}})
    with pytest.raises(PausedEditConflict):
        preview_paused_edit(directory, **proposal(original, validate_purpose_editor(change)))
    args = proposal(original, document('next'))
    preview = preview_paused_edit(directory, **args)
    (tmp_path / 'work' / 'input.txt').write_text('tampered')
    with pytest.raises(runner.Conflict):
        edit_paused_workflow(directory, **args, request_id=str(uuid4()), preview_digest=preview['preview_digest'])
    assert not (tmp_path / 'work' / 'out.txt').exists()


def test_crash_after_checkpoint_switch_recovers_without_replay(tmp_path, monkeypatch):
    directory, original = paused(tmp_path)
    args = proposal(original, document('after'))
    preview = preview_paused_edit(directory, **args)
    options = dict(**args, request_id=str(uuid4()), preview_digest=preview['preview_digest'])
    with monkeypatch.context() as patch:
        def interrupt(*args):
            raise OSError('simulated process loss')
        patch.setattr(RuntimeControl, 'rebind_manual_pause', interrupt)
        with pytest.raises(OSError):
            edit_paused_workflow(directory, **options)
    recovered = runner.workflow_status(directory)
    assert recovered['status'] == 'PAUSED'
    assert recovered['checkpoint_id'] != original['checkpoint_id']
    assert edit_paused_workflow(directory, **options)['checkpoint_id'] == recovered['checkpoint_id']
    assert resume(directory, recovered)['status'] == 'SUCCEEDED'
    assert (tmp_path / 'work' / 'out.txt').read_text() == 'after'


def test_paused_edit_preserves_an_earlier_table_decision(tmp_path):
    work = tmp_path / 'work'
    work.mkdir()
    (work / 'choices.json').write_text('{"first": [{"n": 1}], "second": [{"n": 2}]}')
    data = {
        'schema_version': 5, 'name': 'Select and publish',
        'nodes': [
            {'id': 'source', 'tool': 'file.inspect', 'inputs': {'path': 'choices.json'}},
            {'id': 'export', 'tool': 'data.export_csv', 'inputs': {'target': 'table.csv'}},
            {'id': 'note', 'tool': 'text.write', 'inputs': {'body': 'initial', 'target': 'note.txt'}},
        ],
        'bindings': [{'source': {'node': 'source', 'output': 'path'}, 'target': {'node': 'export', 'input': 'source'}}],
        'order': [{'source': 'export', 'target': 'note'}],
    }
    decision, directory = runner.run_workflow(validate_purpose_editor(data), work, tmp_path / 'runs',
                                               review_plan_changes=True)
    assert decision['status'] == 'NEEDS_REVIEW'

    def pause(kind, **event):
        if kind == 'node_completed' and event['node'] == 'export':
            runner.pause_workflow(directory)

    original, _ = runner.resume_workflow(directory, expected_checkpoint=decision['checkpoint_id'],
                                         expected_version=decision['version'], plan_choice='/second',
                                         expected_plan_revision=0, event_callback=pause)
    assert original['status'] == 'PAUSED'
    data['nodes'][-1]['inputs']['body'] = 'second batch'
    receipt, _ = apply(directory, proposal(original, validate_purpose_editor(data)))
    done = resume(directory, receipt)
    assert done['status'] == 'SUCCEEDED'
    assert done['plan_revisions'][0]['selected'] == '/second'
    assert done['plan_revisions'][1]['method'] == 'manual_edit'
    assert (work / 'table.csv').read_text(encoding='utf-8-sig').splitlines() == ['n', '2']
    assert (work / 'note.txt').read_text() == 'second batch'
