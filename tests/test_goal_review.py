"""Exercise goal checks through the genuine checkpoint, edit, and delivery paths."""

import csv
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from uuid import uuid4

import pytest
from pydantic import ValidationError

from flowcraft.execution.control import RuntimeControl
from flowcraft.execution.file_policy import Conflict
from flowcraft.workflows import runner
from flowcraft.workflows.paused_edit import (
    PausedEditConflict,
    edit_paused_workflow,
    preview_paused_edit,
)
from flowcraft.workflows.purpose.definition import (
    FixedNodeSpec,
    compile_purpose,
    validate_purpose_editor,
)

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'goal-review'
OUTPUT = '待交作业用时.csv'


@pytest.fixture
def project(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    for name in ('作业清单.csv', '课程目录.json'):
        copyfile(EXAMPLE / name, work / name)
    graph = json.loads((EXAMPLE / '作业用时核对.workflow.json').read_bytes())['workflow']
    return work, graph


def node(graph, key):
    return next(item for item in graph['nodes'] if item['id'] == key)


def begin(project, **kw):
    work, graph = project
    return runner.run_workflow(validate_purpose_editor(graph), work, work.parent / 'runs', **kw)


def starts(folder):
    return [
        row['node']
        for row in map(json.loads, (folder / 'events.jsonl').read_bytes().splitlines())
        if row['kind'] == 'node_started'
    ]


def parameters(report, graph):
    return dict(
        expected_version=report['version'],
        expected_checkpoint=report['checkpoint_id'],
        workflow=validate_purpose_editor(graph),
        layout={'positions': {}},
    )


def confirm(folder, args, preview):
    return edit_paused_workflow(folder, **args, preview_digest=preview['preview_digest'], request_id=str(uuid4()))


def resume(folder, receipt):
    return runner.resume_workflow(
        folder, expected_checkpoint=receipt['checkpoint_id'], expected_version=receipt['version']
    )[0]


def check_csv(work):
    with (work / OUTPUT).open(encoding='utf-8-sig', newline='') as stream:
        header, *data = csv.reader(stream)
    assert header == ['课程', '合计分钟']
    assert sorted(data) == sorted([['操作系统', '50'], ['数据库', '25'], ['计算机网络', '10']])


@pytest.mark.parametrize('review_plan_changes', [False, True])
def test_goal_stop_precedes_dispatch_and_edit_is_local(project, review_plan_changes):
    work, graph = project
    stopped, folder = begin(project, review_plan_changes=review_plan_changes)
    assert stopped['status'] == 'PAUSED'
    assert stopped['paused_before'] is None
    issue = stopped['goal_review']
    assert issue['step'] == 'total' and issue['kind'] == 'sum'
    assert issue['before'].startswith('合计 121') and issue['after'].startswith('合计 85')
    assert stopped['task_progress']['state'] == 'NEEDS_REVIEW'
    assert [x['step'] for x in stopped['task_progress']['items'] if x['state'] == 'NEEDS_REVIEW'] == ['total']
    assert not (work / OUTPUT).exists() and 'total' not in starts(folder)
    original = (folder / 'authored-workflow.json').read_bytes()
    assert runner.workflow_status(folder)['goal_review'] == issue
    with pytest.raises(Conflict):
        resume(folder, stopped)
    original_args = parameters(stopped, graph)
    unresolved = preview_paused_edit(folder, **original_args)
    assert unresolved['goal_reviews'] == [issue]
    with pytest.raises(PausedEditConflict):
        confirm(folder, original_args, unresolved)
    node(graph, 'total')['inputs'].update(issue['patch'])
    args = parameters(stopped, graph)
    preview = preview_paused_edit(folder, **args)
    assert preview['goal_reviews'] == [] and not preview['goals_changed']
    assert preview['retained_steps'] == starts(folder)
    assert preview['pending_steps'] == ['total', 'publish']
    assert len(preview['execution_edges']) == 7
    assert all(edge['kind'] == 'data' for edge in preview['execution_edges'])
    assert not (work / OUTPUT).exists()
    with pytest.raises(PausedEditConflict):
        confirm(folder, args, unresolved)
    receipt = confirm(folder, args, preview)
    assert receipt['checkpoint_id'] != stopped['checkpoint_id']
    with pytest.raises(Conflict):
        resume(folder, stopped)
    assert 'goal_review' not in runner.workflow_status(folder)
    done = resume(folder, receipt)
    assert done['run_id'] == stopped['run_id'] and done['status'] == 'SUCCEEDED'
    assert done['task_progress']['state'] == 'VERIFIED' and done['task_progress']['verified'] == 5
    assert done['runtime']['model_calls'] == 0
    assert starts(folder) == [*preview['retained_steps'], 'total', 'publish']
    assert (folder / 'authored-workflow.json').read_bytes() == original
    check_csv(work)


def test_match_once_rejects_compensating_misses_and_only_replays_updated_branch(project):
    work, graph = project
    source = json.loads((work / '课程目录.json').read_bytes())
    records = source['本学期']['records']
    records[-1] = records[1]
    (work / '错位.json').write_text(json.dumps(source))
    node(graph, 'directory')['inputs']['path'] = '错位.json'
    report, folder = begin(project)
    issue = report['goal_review']
    assert (issue['missing'], issue['multiple'], issue['total']) == (1, 1, 4)
    assert 'patch' not in issue and report['next_nodes'] == ['match']
    assert 'match' not in starts(folder) and not (work / OUTPUT).exists()
    node(graph, 'directory')['inputs']['path'] = '课程目录.json'
    args = parameters(report, graph)
    preview = preview_paused_edit(folder, **args)
    assert set(preview['retained_steps']) == {'items', 'todo'}
    assert set(preview['invalidated_steps']) == {'directory', 'term'}
    assert 'match' in preview['pending_goal_steps']
    assert not preview['goal_reviews']
    next_stop = resume(folder, confirm(folder, args, preview))
    assert next_stop['goal_review']['kind'] == 'sum'
    node(graph, 'total')['inputs'].update(next_stop['goal_review']['patch'])
    args = parameters(next_stop, graph)
    final = resume(folder, confirm(folder, args, preview_paused_edit(folder, **args)))
    assert final['status'] == 'SUCCEEDED'
    assert starts(folder).count('todo') == 1 and starts(folder).count('term') == 2
    check_csv(work)


def test_a_new_requirement_rechecks_completed_work_before_publication(project):
    work, graph = project
    previous = deepcopy(graph)
    del node(graph, 'total')['goal_checks']
    stopped, folder = begin(project, pause_before=('publish',))
    assert stopped['paused_before'] == 'publish' and 'goal_review' not in stopped
    args = parameters(stopped, previous)
    preview = preview_paused_edit(folder, **args)
    assert preview['goals_changed'] and preview['invalidated_steps'] == ['total']
    assert preview['goal_reviews'][0]['kind'] == 'sum'
    assert '核对要求' in {change['field'] for change in preview['changes']}
    with pytest.raises(PausedEditConflict):
        confirm(folder, args, preview)
    node(previous, 'total')['inputs'].update(preview['goal_reviews'][0]['patch'])
    args = parameters(stopped, previous)
    fixed = preview_paused_edit(folder, **args)
    assert fixed['goals_changed'] and not fixed['goal_reviews']
    done = resume(folder, confirm(folder, args, fixed))
    assert done['status'] == 'SUCCEEDED' and starts(folder).count('total') == 2
    check_csv(work)


def test_review_survives_lost_report_but_does_not_survive_cancellation(project):
    report, folder = begin(project)
    assert report['status'] == 'PAUSED'
    interrupted = {**report, 'status': 'RUNNING'}
    interrupted.pop('goal_review')
    runner.write_json(folder / 'report.json', interrupted)
    restored = runner.workflow_status(folder)
    assert restored['goal_review'] == report['goal_review']
    assert restored['task_progress']['state'] == 'NEEDS_REVIEW'
    assert restored['checkpoint_id'] == report['checkpoint_id']
    cancelled = runner.cancel_workflow(folder)
    assert cancelled['status'] == 'CANCELLED' and 'goal_review' not in cancelled
    assert 'goal_review' not in runner.workflow_status(folder)
    assert RuntimeControl.for_execution(folder).setting('cancelled')


def test_goal_review_cannot_reuse_changed_artifacts(project):
    _, graph = project
    stopped, folder = begin(project)
    node(graph, 'total')['inputs'].update(stopped['goal_review']['patch'])
    args = parameters(stopped, graph)
    preview = preview_paused_edit(folder, **args)
    Path(stopped['outputs']['rows']['path']).write_bytes(b'[]')
    with pytest.raises(Conflict):
        confirm(folder, args, preview)
    assert 'total' not in starts(folder)


def test_legacy_serialization_and_allowed_shapes(project):
    _, graph = project
    graph = validate_purpose_editor(graph).model_dump(mode='json')
    for item in graph['nodes']:
        item.pop('goal_checks', None)
    base = validate_purpose_editor(graph)
    assert 'goal_checks' not in base.canonical_json
    node(graph, 'total')['goal_checks'] = []
    assert validate_purpose_editor(graph).digest == base.digest
    for checks in [
        [dict(kind='match_once')],
        [dict(kind='sum', column='x')] * 2,
        [dict(kind='filter_eq', column='ok', value=7)],
        [dict(kind='selection', path=[-1])],
        [dict(kind='sum', column='  ')],
        [dict(kind='sum', column='a' * 64)],
    ]:
        with pytest.raises(ValidationError):
            FixedNodeSpec(id='a', tool='data.transform', inputs={}, goal_checks=checks)


@pytest.mark.parametrize('mode', ['missing_purpose', 'dropped_checks', 'moved_checks'])
def test_lost_or_modified_goal_binding_never_reaches_the_tool(project, mode):
    work, _ = project
    stopped, folder = begin(project, pause_before=('total',))
    path = folder / 'manifest.json'
    state = json.loads(path.read_bytes())
    if mode == 'missing_purpose':
        state.pop('purpose_workflow')
    else:
        purpose = state['purpose_workflow']
        checks = purpose['goal_checks'].pop('total')
        if mode == 'moved_checks':
            purpose['goal_checks']['todo'].extend(checks)
        with RuntimeControl.for_execution(folder).db() as db:
            db.execute("UPDATE settings SET value=? WHERE key='purpose_binding'", (json.dumps(purpose),))
    runner.write_json(path, state)
    with pytest.raises(Conflict):
        resume(folder, stopped)
    assert 'total' not in starts(folder)
    assert not (work / OUTPUT).exists()


def test_edit_preview_does_not_prevent_automatic_json_table_repair(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    raw = b'{"nested":[{"status":"open"},{"status":"closed"}]}'
    (work / 'items.json').write_bytes(raw)
    graph = {
        'schema_version': 5,
        'name': 'Nested source',
        'nodes': [
            {
                'id': 'calc',
                'tool': 'data.transform',
                'goal_checks': [{'kind': 'filter_eq', 'column': 'status', 'value': 'open'}],
                'inputs': {
                    'source': {'path': 'items.json', 'sha256': sha256(raw).hexdigest()},
                    'rules': json.dumps({'where': [{'column': 'status', 'op': 'eq', 'value': 'open'}]}),
                },
            }
        ],
    }
    stopped, folder = begin((work, graph), pause_before=('calc',))
    graph['name'] = 'Renamed'
    args = parameters(stopped, graph)
    preview = preview_paused_edit(folder, **args)
    assert preview['pending_goal_steps'] == ['calc']
    done = resume(folder, confirm(folder, args, preview))
    assert done['status'] == 'SUCCEEDED'
    assert done['task_progress']['verified'] == 1
    assert json.loads(Path(done['outputs']['calc']['path']).read_bytes())['records'] == [{'status': 'open'}]


@pytest.mark.parametrize('mapped', [False, True, 'shared'])
def test_checked_step_inside_a_group_uses_its_frozen_origin(project, mapped):
    work, graph = project
    target = node(graph, 'total')
    group = {
        'id': 'total',
        'kind': 'purpose',
        'name': '汇总作业',
        'purpose': '汇总每门课的预计用时',
        'inputs': {'source': {'kind': 'file'}},
        'outputs': {'path': {'kind': 'file'}},
        'subflow': {
            'nodes': [{**target, 'id': 'subtotal'}],
            'input_map': [{'port': 'source', 'node': 'subtotal', 'input': 'source'}],
            'output_map': {'path': {'node': 'subtotal', 'output': 'path'}},
        },
    }
    graph['nodes'][graph['nodes'].index(target)] = group
    if mapped:
        rules = group['subflow']['nodes'][0]['inputs'].pop('rules')
        group['inputs']['options'] = {'kind': 'text', 'value': rules}
        group['subflow']['input_map'].append({'port': 'options', 'node': 'subtotal', 'input': 'rules'})
        if mapped == 'shared':
            group['subflow']['nodes'].append({'id': 'other', 'tool': 'data.transform', 'inputs': {}})
            group['subflow']['input_map'].extend(
                [
                    {'port': 'source', 'node': 'other', 'input': 'source'},
                    {'port': 'options', 'node': 'other', 'input': 'rules'},
                ]
            )
    group['review'] = validate_purpose_editor(graph).nodes[-2].contract.model_dump(mode='json')
    stopped, folder = begin(project)
    issue = stopped['goal_review']
    assert stopped['purpose_workflow']['trace']['steps'][issue['step']] == {'node': 'total', 'step': 'subtotal'}
    if mapped == 'shared':
        assert 'patch' not in issue and '共用' in issue['actual']
        assert not (work / OUTPUT).exists()
        return
    if mapped:
        assert issue['input_port'] == 'options'
        group['inputs']['options']['value'] = issue['patch']['rules']
    else:
        group['subflow']['nodes'][0]['inputs'].update(issue['patch'])
    args = parameters(stopped, graph)
    preview = preview_paused_edit(folder, **args)
    assert preview['retained_steps'] == starts(folder)
    assert any(
        change['node_id'] == 'total' and (mapped or '汇总' in change['field']) for change in preview['changes']
    )
    final = resume(folder, confirm(folder, args, preview))
    assert final['status'] == 'SUCCEEDED'
    check_csv(work)


def test_multiple_conflicts_on_a_node_are_all_visible_and_precede_explicit_write(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    data = b'state,old,wanted\nopen,3,8\nclosed,5,1\n'
    (work / 'source.csv').write_bytes(data)
    rules = {
        'where': [{'column': 'state', 'op': 'eq', 'value': 'closed'}],
        'types': {'old': 'number'},
        'group': {'measures': [{'column': 'old', 'operation': 'sum', 'name': 'total'}]},
    }
    raw = {
        'schema_version': 5,
        'name': 'Checked write',
        'nodes': [
            {
                'id': 'write',
                'tool': 'data.transform',
                'goal_checks': [
                    {'kind': 'filter_eq', 'column': 'state', 'value': 'open'},
                    {'kind': 'sum', 'column': 'wanted'},
                ],
                'inputs': {
                    'rules': json.dumps(rules),
                    'target': 'total.json',
                    'source': {'path': 'source.csv', 'sha256': sha256(data).hexdigest()},
                },
            }
        ],
    }
    stopped, folder = begin((work, raw))
    assert not starts(folder) and not (work / 'total.json').exists()
    assert [r['state'] for r in stopped['task_progress']['items']] == ['NEEDS_REVIEW'] * 2
    fixed = stopped['goal_review']['patch']
    node(raw, 'write')['inputs'].update(fixed)
    args = parameters(stopped, raw)
    result = resume(folder, confirm(folder, args, preview_paused_edit(folder, **args)))
    assert result['status'] == 'SUCCEEDED'
    assert starts(folder) == ['write']
    assert json.loads((work / 'total.json').read_bytes())['records'] == [{'total': 8}]


def test_same_tool_inputs_can_be_cached_but_never_override_new_requirements(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    data = b'state\nold\nnew\n'
    (work / 'items.csv').write_bytes(data)
    raw = {
        'schema_version': 5,
        'name': 'Cache review',
        'nodes': [
            {
                'id': 'select',
                'tool': 'data.transform',
                'inputs': {
                    'source': {'path': 'items.csv', 'sha256': sha256(data).hexdigest()},
                    'rules': json.dumps({'where': [{'column': 'state', 'op': 'eq', 'value': 'old'}]}),
                },
            }
        ],
        'deliverables': [{'name': 'selected', 'source': {'node': 'select', 'output': 'path'}}],
    }
    workflow_id = str(uuid4())
    root = tmp_path / 'runs'

    def run_queued(graph):
        spec = validate_purpose_editor(graph)
        editor = {
            'workflow_file': {'workflow_id': workflow_id, 'path': 'items.workflow', 'revision': spec.digest},
            'version': compile_purpose(spec).execution.digest,
            'layout': {'positions': {}},
        }
        *_, folder = runner.prepare_workflow(spec, work, root, editor_snapshot=editor)
        return runner.run_workflow(spec, work, root, prepared=True, run_id=folder.name)

    first, _ = run_queued(raw)
    again, _ = run_queued(raw)
    assert first['status'] == again['status'] == 'SUCCEEDED'
    assert again['reused_outputs']['select']['source_run_id'] == first['run_id']
    node(raw, 'select')['goal_checks'] = [{'kind': 'filter_eq', 'column': 'state', 'value': 'new'}]
    checked, folder = run_queued(raw)
    assert checked['version'] == again['version']
    assert checked['status'] == 'PAUSED' and checked['goal_review']['kind'] == 'filter_eq'
    assert 'reused_outputs' not in checked and not starts(folder)
