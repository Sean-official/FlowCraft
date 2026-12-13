import csv
from hashlib import sha256
import json

import pytest

from flowcraft.artifacts.data_transform import read_data_table
from flowcraft.workflows.purpose.definition import validate_purpose_editor
from flowcraft.workflows import runner
from flowcraft.workflows.replanning.table_routes import MERGE_ALL
from flowcraft.workflows.definition import WorkflowInvalid


def export_workflow(root, data, *, independent=False):
    path = root / 'materials.json'
    path.write_text(json.dumps(data), encoding='utf8')
    bound = {'path': path.name, 'sha256': sha256(path.read_bytes()).hexdigest()}
    nodes = [{'id': 'export', 'tool': 'data.export_csv', 'inputs': {'source': bound, 'target': 'output.csv'}}]
    if independent:
        nodes.append({'id': 'notes', 'tool': 'text.write', 'inputs': {'body': 'ready', 'target': 'notes.txt'}})
    return validate_purpose_editor({'schema_version': 5, 'name': 'Export', 'nodes': nodes})


def test_independent_work_advances_while_an_ambiguous_input_waits(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    spec = export_workflow(work, {'a': [{'id': 1}], 'b': [{'id': 2}]}, independent=True)
    report, directory = runner.run_workflow(spec, work, tmp_path / 'runs')
    assert report['nodes'] == {'export': 'NEEDS_REVIEW', 'notes': 'SUCCEEDED'}
    assert (work / 'notes.txt').read_text() == 'ready'
    assert not (work / 'output.csv').exists()
    done, _ = runner.resume_workflow(directory, expected_version=report['version'],
                                     expected_checkpoint=report['checkpoint_id'], expected_plan_revision=0, plan_choice='/b')
    assert done['status'] == 'SUCCEEDED'
    assert done['plan_revisions'][0]['selected'] == '/b'
    events = [json.loads(line) for line in (directory / 'events.jsonl').read_text(encoding='utf8').splitlines()]
    assert sum(e['kind'] == 'node_started' and e['node'] == 'notes' for e in events) == 1
    with (work / 'output.csv').open(encoding='utf-8-sig', newline='') as result:
        assert list(csv.reader(result)) == [['id'], ['2']]


@pytest.mark.parametrize(('data', 'choice', 'method'), [
    ([{'id': 7}], '文档根数组', 'field_mapping'),
    ({'a': [{'id': 7}], 'b': [{'id': 2}]}, '/a', 'field_mapping'),
    ({'payload': {'columns': ['id'], 'records': [{'id': 7}]}}, '/payload', 'extract_table'),
])
def test_review_stops_the_entire_plan_before_any_change(tmp_path, data, choice, method):
    work = tmp_path / 'project'
    work.mkdir()
    spec = export_workflow(work, data, independent=True)
    report, directory = runner.run_workflow(spec, work, tmp_path / 'runs', review_plan_changes=True)
    assert report['status'] == 'NEEDS_REVIEW'
    assert report['nodes'] == {'export': 'NEEDS_REVIEW', 'notes': 'BLOCKED'}
    assert report['plan_decision']['option_methods'][choice] == method
    assert report['plan_decision']['option_counts'][choice] == 1
    assert not report.get('plan_revisions')
    assert runner.resume_workflow(directory)[0] == report
    assert not (work / 'notes.txt').exists() and not (work / 'output.csv').exists()
    kwargs = dict(expected_version=report['version'], expected_checkpoint=report['checkpoint_id'],
                  expected_plan_revision=0, plan_choice=choice)
    with pytest.raises(runner.Conflict):
        runner.resume_workflow(directory, **{**kwargs, 'expected_plan_revision': 1})
    done, _ = runner.resume_workflow(directory, **kwargs)
    assert done['status'] == 'SUCCEEDED'
    assert done['runtime']['model_calls'] == 0
    assert done['plan_revisions'][0]['selected'] == choice
    assert (work / 'notes.txt').read_text() == 'ready'
    with (work / 'output.csv').open(encoding='utf-8-sig', newline='') as result:
        assert list(csv.reader(result)) == [['id'], ['7']]


@pytest.mark.parametrize('choice', ['/a', MERGE_ALL])
def test_review_cannot_adopt_a_route_after_material_changed(tmp_path, choice):
    work = tmp_path / 'project'
    work.mkdir()
    spec = export_workflow(work, {'a': [{'id': 1}], 'b': [{'id': 2}]}, independent=True)
    report, directory = runner.run_workflow(spec, work, tmp_path / 'runs', review_plan_changes=True)
    assert choice in report['plan_decision']['options']
    (work / 'materials.json').write_text('{"a":[{"id":2}]}', encoding='utf8')
    with pytest.raises(runner.Conflict):
        runner.resume_workflow(directory, expected_version=report['version'], expected_checkpoint=report['checkpoint_id'],
                               expected_plan_revision=0, plan_choice=choice)
    assert not (work / 'notes.txt').exists() and not (work / 'output.csv').exists()
    assert not runner.workflow_status(directory).get('plan_revisions')


@pytest.mark.parametrize(('review', 'choice', 'rows'), [(False, '/b', ['2']), (True, MERGE_ALL, ['1', '2'])])
def test_committed_choice_recovers_if_worker_stops_before_switching_checkpoint(tmp_path, monkeypatch, review, choice, rows):
    work = tmp_path / 'project'
    work.mkdir()
    spec = export_workflow(work, {'a': [{'id': 1}], 'b': [{'id': 2}]})
    report, directory = runner.run_workflow(spec, work, tmp_path / 'runs', review_plan_changes=review)
    assert choice in report['plan_decision']['options']
    if review:
        assert report['plan_decision']['option_counts'] == {'/a': 1, '/b': 1, MERGE_ALL: 2}
        assert runner.resume_workflow(directory)[0] == report

    class WorkerStopped(BaseException):
        pass

    original = runner.write_json
    def stop_before_report(path, value):
        if path.name == 'report.json' and value.get('plan_revisions'):
            raise WorkerStopped
        original(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(runner, 'write_json', stop_before_report)
        with pytest.raises(WorkerStopped):
            runner.resume_workflow(directory, expected_version=report['version'], expected_checkpoint=report['checkpoint_id'],
                                   plan_choice=choice, expected_plan_revision=0)
    interrupted = runner.workflow_status(directory)
    assert interrupted['status'] == 'INTERRUPTED'
    assert interrupted['plan_revisions'][0]['selected'] == choice
    assert not (work / 'output.csv').exists()
    done, _ = runner.resume_workflow(directory, expected_checkpoint=interrupted['checkpoint_id'])
    assert done['status'] == 'SUCCEEDED'
    assert done['plan_revisions'] == interrupted['plan_revisions']
    with (work / 'output.csv').open(encoding='utf-8-sig', newline='') as result:
        assert list(csv.reader(result)) == [['id'], *[[item] for item in rows]]


@pytest.mark.parametrize(('tool', 'suffix', 'extra'), [
    ('data.transform', '.json', {'rules': '{"select":["id"]}'}),
    ('data.export_xlsx', '.xlsx', {}),
])
def test_confirmed_groups_pass_through_the_original_data_tool(tmp_path, tool, suffix, extra):
    work = tmp_path / 'project'
    work.mkdir()
    workflow = export_workflow(work, {'first': [{'id': 3}], 'second': [{'id': 2}, {'id': 3}]})
    graph = workflow.model_dump(mode='json')
    node = graph['nodes'][0]
    node['tool'] = tool
    node['inputs'].update(target='output' + suffix, **extra)
    report, directory = runner.run_workflow(validate_purpose_editor(graph), work, tmp_path / 'runs',
                                           review_plan_changes=True)
    assert report['plan_decision']['option_methods'][MERGE_ALL] == 'merge_tables'
    done, _ = runner.resume_workflow(directory, expected_version=report['version'],
                                     expected_checkpoint=report['checkpoint_id'], expected_plan_revision=0,
                                     plan_choice=MERGE_ALL)
    assert done['status'] == 'SUCCEEDED'
    assert done['plan_revisions'][0]['method'] == tool
    table = read_data_table(suffix, (work / ('output' + suffix)).read_bytes(), None)
    assert table.columns == ('id',) and table.rows == ((3,), (2,), (3,))


def test_internal_group_mapping_cannot_be_authored_to_bypass_review(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    workflow = export_workflow(work, {'a': [{'id': 1}], 'b': [{'id': 2}]})
    graph = workflow.model_dump(mode='json')
    graph['nodes'][0]['inputs']['record_mapping'] = '{"records_paths":["/a","/b"],"columns":{"id":"id"}}'
    with pytest.raises(WorkflowInvalid):
        authored = validate_purpose_editor(graph)
        runner.run_workflow(authored, work, tmp_path / 'runs', review_plan_changes=True)
    assert not (work / 'output.csv').exists()


def test_full_authored_graph_has_room_for_its_observed_prerequisite(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    spec = export_workflow(work, {'inventory': {'columns': ['id'], 'records': [{'id': 7}]}})
    graph = spec.model_dump(mode='json')
    graph['nodes'].extend({'id': f'note_{i}', 'tool': 'text.write', 'inputs': {'body': str(i)}}
                          for i in range(11))
    report, _ = runner.run_workflow(validate_purpose_editor(graph), work, tmp_path / 'runs')
    assert report['status'] == 'SUCCEEDED', report.get('failure')
    assert len(report['nodes']) == 13
    assert report['plan_revisions'][0]['added_steps'] == ['export_table']


def test_two_branch_choices_remain_bound_to_their_own_revision(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    spec = export_workflow(work, {'a': [{'id': 1}], 'b': [{'id': 2}]})
    graph = spec.model_dump(mode='json')
    first = graph['nodes'][0]
    graph['nodes'].append({**first, 'id': 'other', 'inputs': {**first['inputs'], 'target': 'other.csv'}})
    report, directory = runner.run_workflow(validate_purpose_editor(graph), work, tmp_path / 'runs')
    chosen = {}
    for revision, choice in enumerate(('/a', '/b')):
        decision = report['plan_decision']
        assert decision['revision'] == revision
        assert decision['node_id'] not in chosen
        chosen[decision['node_id']] = choice
        report, _ = runner.resume_workflow(directory, expected_checkpoint=report['checkpoint_id'],
                                           expected_version=report['version'], expected_plan_revision=revision,
                                           plan_choice=choice)
    assert report['status'] == 'SUCCEEDED'
    assert {row['node_id']: row['selected'] for row in report['plan_revisions']} == chosen
