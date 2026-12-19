"""Exercise original checkpoints, typed column repair and independent file verification."""
from __future__ import annotations

import csv
from hashlib import sha256
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from flowcraft.execution.control import RunCancelled, RuntimeControl
from flowcraft.execution.file_policy import Conflict
from flowcraft.workflows import runner
from flowcraft.workflows.definition import NodeSpec
from flowcraft.workflows.purpose.definition import compile_purpose, validate_purpose_editor
from flowcraft.workflows.purpose.planning_groups import group_draft_results
from flowcraft.workflows.replanning import revisions
from flowcraft.workflows.replanning.column_routes import column_options, project_column_revisions, rebind_column
from flowcraft.workflows.replanning.scope import downstream
from flowcraft.workflows.replanning.table_trials import trial_path


RULES = {'types': {'amount': 'number'}, 'group': {'by': ['region'], 'measures': [
    {'column': 'amount', 'name': 'total', 'operation': 'sum'}]}}
DATA = 'region,revenue,cost,detail\nEast,17,2,PRIVATE_CELL\nWest,19,6,B\nEast,23,3,C\n'


def binding(source, target):
    return {'source': {'node': source, 'output': 'path'}, 'target': {'node': target, 'input': 'source'}}


def workflow(work, *, chart=False, lookup=False, independent=True, source='sales.csv', rules=RULES):
    path = work / source
    bound = {'path': path.name, 'sha256': sha256(path.read_bytes()).hexdigest()}
    nodes = [{'id': 'summary', 'tool': 'data.transform',
              'inputs': {'rules': json.dumps(rules), **({} if lookup else {'source': bound})}}]
    bindings = [binding('summary', 'export')]
    if lookup:
        nodes.insert(0, {'id': 'find', 'tool': 'file.find', 'inputs': {'directory': '', 'pattern': source}})
        bindings.insert(0, binding('find', 'summary'))
    if chart:
        nodes.append({'id': 'export', 'tool': 'data.chart', 'inputs': {
            'label_column': 'region', 'value_column': 'total', 'chart_type': 'pie', 'target': 'summary.png'}})
    else:
        nodes.append({'id': 'export', 'tool': 'data.export_csv', 'inputs': {'target': 'summary.csv'}})
    if independent:
        nodes.append({'id': 'notes', 'tool': 'text.write', 'inputs': {'body': 'ready', 'target': 'notes.txt'}})
    return validate_purpose_editor(dict(schema_version=5, name='sales', nodes=nodes, bindings=bindings,
        deliverables=[{'name': 'summary', 'source': {'node': 'export', 'output': 'path'}}]))


def start(tmp_path, *, data=DATA, review=False, **kwargs):
    work = tmp_path / 'project'
    work.mkdir()
    (work / 'sales.csv').write_text(data, encoding='utf8')
    authored = workflow(work, **kwargs)
    report, folder = runner.run_workflow(authored, work, tmp_path / 'runs', review_plan_changes=review)
    assert report['status'] == 'NEEDS_REVIEW', report.get('failure')
    return work, authored, report, folder


def choose(folder, report, name='revenue', **overrides):
    args = dict(expected_version=report['version'], expected_checkpoint=report['checkpoint_id'],
                expected_plan_revision=report['plan_decision']['revision'], plan_choice=name)
    return runner.resume_workflow(folder, **{**args, **overrides})[0]


@pytest.mark.parametrize('review', [True, False])
def test_change_only_the_missing_operand_and_leave_other_branches_intact(tmp_path, review):
    work, authored, report, folder = start(tmp_path, review=review, lookup=True)
    initial = (folder / 'manifest.json').read_bytes()
    decision = report['plan_decision']
    assert decision['kind'] == 'column_binding'
    assert decision['options'] == ['revenue', 'cost']
    assert decision['checked_steps'] == ['export']
    assert decision['repair_scope'] == {'retained': 1 if review else 2, 'independent': int(review),
                                        'dependents': ['export']}
    assert 'PRIVATE_CELL' not in json.dumps(decision)
    assert (work / 'notes.txt').exists() is not review
    assert not (work / 'summary.csv').exists()
    assert runner.resume_workflow(folder)[0] == report
    with pytest.raises(Conflict):
        choose(folder, report, 'detail')
    with pytest.raises(Conflict):
        choose(folder, report, expected_plan_revision=1)
    done = choose(folder, report)
    assert done['status'] == 'SUCCEEDED', done.get('failure')
    assert done['runtime']['model_calls'] == 0
    revision, = done['plan_revisions']
    assert revision['selected'] == 'revenue' and revision['requested_column'] == 'amount'
    assert revision['repair_scope'] == decision['repair_scope']
    assert revision['added_steps'] == []
    assert (folder / 'manifest.json').read_bytes() == initial
    assert done['outputs']['find'] == report['outputs']['find']
    with (work / 'summary.csv').open(encoding='utf-8-sig', newline='') as f:
        assert list(csv.reader(f)) == [['region', 'total'], ['East','40'], ['West','19']]
    rows = [json.loads(line) for line in (folder / 'events.jsonl').read_text('utf8').splitlines()]
    for node in ('find','notes','export'):
        assert sum(row['kind'] == 'node_started' and row.get('node') == node for row in rows) == 1
    base = compile_purpose(authored).execution
    projected, = project_column_revisions(base.model_dump(mode='json'), [revision])
    applied = json.loads(projected['parameter_patch']['rules'])
    assert applied['types'] == {'revenue':'number'} and applied['group']['measures'][0]['column'] == 'revenue'
    assert 'parameter_patch' not in revision
    assert runner.workflow_status(folder)['status'] == 'SUCCEEDED'


def test_preview_looks_past_sum_to_exclude_negative_pie_values(tmp_path):
    work, _, report, folder = start(tmp_path, data=DATA.replace('17,2','17,-8'), chart=True)
    decision = report['plan_decision']
    assert decision['options'] == ['revenue'] and decision['downstream_rejections'] == 1
    assert decision['checked_steps'] == ['export']
    assert not (work / 'summary.png').exists()
    assert not report.get('plan_revisions')
    with pytest.raises(Conflict):
        choose(folder, report, 'cost')
    done = choose(folder, report)
    assert done['status'] == 'SUCCEEDED', done.get('failure')
    with Image.open(work / 'summary.png') as image:
        assert image.format == 'PNG'
        image.verify()


def test_repair_after_an_ambiguous_header_never_suggests_unrelated_columns(tmp_path):
    work, _, report, folder = start(tmp_path, data=DATA.replace('revenue,cost','AMOUNT,Amount'))
    assert report['failure']['code'] == 'TABLE_COLUMN_AMBIGUOUS'
    assert report['plan_decision']['options'] == ['AMOUNT','Amount']
    done = choose(folder, report, 'Amount')
    assert done['status'] == 'SUCCEEDED'
    assert 'East,5' in (work / 'summary.csv').read_text('utf-8-sig')


def test_stale_input_or_checkpoint_cannot_commit_a_choice(tmp_path):
    work, _, report, folder = start(tmp_path)
    with pytest.raises(Conflict):
        choose(folder, report, expected_checkpoint='not-current')
    (work / 'sales.csv').write_text(DATA.replace('17,2','29,2'), encoding='utf8')
    with pytest.raises(Conflict):
        choose(folder, report)
    assert not runner.workflow_status(folder).get('plan_revisions')
    assert not (work / 'summary.csv').exists()


def test_journal_recovery_keeps_exact_choice_and_detects_unrelated_mutations(tmp_path, monkeypatch):
    work, authored, report, folder = start(tmp_path)

    class Stopped(BaseException):
        pass

    write = runner.write_json
    def crash(path, data):
        if path.name == 'report.json' and data.get('plan_revisions'):
            raise Stopped
        write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(runner, 'write_json', crash)
        with pytest.raises(Stopped):
            choose(folder, report)
    interrupted = runner.workflow_status(folder)
    assert interrupted['status'] == 'INTERRUPTED'
    assert not (work / 'summary.csv').exists()
    control = RuntimeControl.for_execution(folder)
    history = revisions.load_history(control, json.loads((folder / 'manifest.json').read_bytes()))
    original = compile_purpose(authored).execution
    for change in ({'selected':'cost'}, {'requested_column':'region'}):
        with pytest.raises(Conflict):
            revisions.apply_route(original, {**history[0], **change})
    history[0]['replacement']['inputs']['source'] = 'other.csv'
    with pytest.raises(Conflict):
        revisions.apply_route(original, history[0])
    done, _ = runner.resume_workflow(folder, expected_checkpoint=interrupted['checkpoint_id'])
    assert done['status'] == 'SUCCEEDED'
    assert len(done['plan_revisions']) == 1
    assert 'East,40' in (work / 'summary.csv').read_text('utf-8-sig')


def test_chart_asks_for_a_real_numeric_column_and_checks_every_row(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    path = work / 'hours.csv'
    path.write_text('name,bad,minutes\nreading,1,4\nwriting,n/a,3\n',encoding='utf8')
    inputs = {'source':{'path':path.name,'sha256':sha256(path.read_bytes()).hexdigest()},
              'label_column':'name','value_column':'time','target':'hours.png'}
    spec = validate_purpose_editor(dict(schema_version=5, name='hours',
        nodes=[dict(id='chart',tool='data.chart',inputs=inputs)]))
    report, folder = runner.run_workflow(spec, work, tmp_path / 'runs')
    assert report['failure']['code'] == 'TABLE_COLUMN_MISSING'
    assert report['plan_decision']['options'] == ['minutes']
    assert not (work / 'hours.png').exists()
    done = choose(folder, report, 'minutes')
    assert done['status'] == 'SUCCEEDED'
    assert (work / 'hours.png').is_file()


def test_operand_repair_cannot_rename_outputs_literals_or_unrelated_steps():
    settings = {**RULES, 'where':[{'column':'amount','op':'ne','value':'amount'}],
                'distinct_by':['amount'], 'sort':[{'column':'total'}]}
    node = NodeSpec(id='total', tool='data.transform',inputs={'rules':json.dumps(settings)})
    adjusted = json.loads(rebind_column(node,'amount','price').inputs['rules'])
    assert adjusted['where'] == [{'column':'price','op':'ne','value':'amount'}]
    assert adjusted['group']['measures'] == [{'name':'total','column':'price','operation':'sum'}]
    assert adjusted['distinct_by'] == ['price'] and adjusted['sort'] == settings['sort']
    for name in ('total','region'):
        with pytest.raises(Conflict):
            rebind_column(node,name,'price')
    with pytest.raises(Conflict):
        rebind_column(NodeSpec(id='publish', tool='text.write', inputs={'body':'amount'}),'amount','price')
    for rules in ({'types':{'amount':'text','price':'number'}},
                  {'select':['amount'],'types':{'amount':'number'}}):
        with pytest.raises(Conflict):
            rebind_column(node.model_copy(update={'inputs':{'rules':json.dumps(rules)}}),'amount','price')


@pytest.mark.parametrize('suffix', ['.json', '.xlsx'])
def test_same_local_repair_on_verified_json_and_workbooks(tmp_path, suffix):
    from flowcraft.artifacts.tables import TableData
    from flowcraft.artifacts.value_workbook import value_workbook

    work = tmp_path / 'project'
    work.mkdir()
    source = work / ('report' + suffix)
    table = TableData(('region','revenue'), (('North', 22), ('North', 8)))
    if suffix == '.xlsx':
        source.write_bytes(value_workbook(table, max_bytes=100000, check=lambda: None))
    else:
        source.write_text(json.dumps({'columns': table.columns,
            'records': [dict(zip(table.columns, row)) for row in table.rows]}), encoding='utf8')
    spec = workflow(work, source=source.name, independent=False)
    report, folder = runner.run_workflow(spec, work, tmp_path / 'runs')
    assert report['plan_decision']['options'] == ['revenue']
    done = choose(folder, report)
    assert done['status'] == 'SUCCEEDED'
    assert 'North,30' in (work / 'summary.csv').read_text('utf-8-sig')


def test_unknowns_and_effects_are_not_silently_replanned(tmp_path):
    source = tmp_path / 'sales.csv'
    source.write_text(DATA, encoding='utf8')
    missing = {**RULES, 'where':[{'column':'unrelated','op':'is_null'}]}
    spec = compile_purpose(workflow(tmp_path, rules=missing)).execution
    params = dict(source=source, expected_sha256=sha256(source.read_bytes()).hexdigest(), max_bytes=100000)
    assert column_options(spec, spec.nodes[0], check=lambda: None, **params) is None
    node = spec.nodes[0]
    fixed = compile_purpose(workflow(tmp_path)).execution
    with pytest.raises(RunCancelled):
        column_options(fixed, fixed.nodes[0], check=lambda: (_ for _ in ()).throw(RunCancelled()), **params)
    assert downstream(spec, [node.id]) == {'summary','export'}
    consumer = fixed.nodes[1]
    for tool in ('calendar.submit', 'app.background_artifact', 'file.move', 'content.process'):
        external = fixed.model_copy(update={'nodes':[fixed.nodes[0],consumer.model_copy(update={'tool':tool})]})
        candidate = rebind_column(fixed.nodes[0], 'amount', 'revenue')
        with pytest.raises(Conflict, match='authorization'):
            revisions._replace_step(external,'summary',candidate,None,column_change=('amount','revenue'))


def test_trial_crosses_only_matching_path_and_fingerprint_edges(tmp_path):
    (tmp_path / 'sales.csv').write_text(DATA, encoding='utf8')
    plan = compile_purpose(workflow(tmp_path)).execution
    root, export, other = plan.nodes
    assert trial_path(plan, root) == (export,)
    mismatch = export.model_copy(update={'inputs':{**export.inputs,'expected_sha256':{'node':other.id,'output':'sha256'}}})
    assert trial_path(plan.model_copy(update={'nodes':[root,mismatch,other]}), root) == ()
    assert trial_path(plan, other) == ()


def test_legacy_admissions_keep_their_frozen_repair_strategy(tmp_path):
    (tmp_path / 'sales.csv').write_text(DATA, encoding='utf8')
    spec = workflow(tmp_path, independent=False)
    base = compile_purpose(spec).execution
    validated = runner.validate_workflow(base, runner.workflow_file_policy(tmp_path), allow_content=True)
    snapshot = SimpleNamespace(next=('summary',), values={'completed':[],'outputs':{}})
    for strategy in (revisions.LEGACY_STRATEGY,revisions.TABLE_STRATEGY):
        manifest = {'adaptive_planning':strategy, 'purpose_workflow':{}}
        assert revisions.enabled(manifest)
        assert revisions.resolve_plan_change(validated, None, None, manifest, snapshot,
            {'code':'DATA_RULES_INVALID'}, [], None) is None


@pytest.mark.parametrize('rules, group', [
    ({},True), ({'where':[{'column':'region','op':'eq','value':'East'}]},False), (RULES,False),
    ({'select':['region']},False), ({'sort':[{'column':'region'}]},False)])
def test_plan_granularity_changes_with_decisions_not_step_count(tmp_path, rules, group):
    (tmp_path / 'sales.csv').write_text(DATA, encoding='utf8')
    original = workflow(tmp_path, independent=False, rules=rules)
    grouped = group_draft_results(original)
    assert len(grouped.nodes) == (1 if group else 2)
    assert compile_purpose(grouped).execution == compile_purpose(original).execution
    assert compile_purpose(grouped).schedule == compile_purpose(original).schedule


@pytest.mark.parametrize('nested', [True, False])
def test_shape_then_column_are_distinct_repairs_carried_through_a_paused_edit(tmp_path, nested):
    from uuid import uuid4
    from flowcraft.workflows.paused_edit import preview_paused_edit, edit_paused_workflow

    work = tmp_path / 'project'
    work.mkdir()
    rows = [{'region':'East','revenue':13}, {'region':'East','revenue':8}]
    payload = {'orders':{'columns':['region','revenue'],'records':rows} if nested else rows}
    (work / 'input.json').write_text(json.dumps(payload),encoding='utf8')
    graph = workflow(work, source='input.json').model_dump(mode='json')
    graph['order'] = [{'source':'export','target':'notes'}]
    spec = validate_purpose_editor(graph)
    first, folder = runner.run_workflow(spec, work, tmp_path / 'runs', review_plan_changes=True)
    assert first['plan_decision']['options'] == ['/orders']
    second = choose(folder, first, '/orders')
    assert second['plan_decision']['revision'] == 1
    assert second['plan_decision']['options'] == ['revenue']
    assert second['plan_decision']['node_id'] == first['plan_decision']['node_id']
    with pytest.raises(Conflict):
        choose(folder, first, '/orders')

    def pause(kind, **event):
        if kind == 'node_completed' and event['node'] == 'export':
            runner.pause_workflow(folder)

    paused = choose(folder, second, event_callback=pause)
    assert paused['status'] == 'PAUSED'
    history = revisions.load_history(RuntimeControl.for_execution(folder), json.loads((folder / 'manifest.json').read_bytes()))
    with pytest.raises(Conflict):
        revisions.active_routes([*history, history[-1]])
    graph['nodes'][-1]['inputs']['body'] = 'approved'
    args = dict(expected_version=paused['version'], expected_checkpoint=paused['checkpoint_id'],
                workflow=validate_purpose_editor(graph), layout={'positions': {}})
    preview = preview_paused_edit(folder, **args)
    receipt = edit_paused_workflow(folder, **args, preview_digest=preview['preview_digest'], request_id=str(uuid4()))
    done, _ = runner.resume_workflow(folder, expected_checkpoint=receipt['checkpoint_id'], expected_version=receipt['version'])
    assert done['status'] == 'SUCCEEDED'
    assert [r['method'] for r in done['plan_revisions']] == [
        'json.select' if nested else 'data.transform', 'column_binding', 'manual_edit']
    assert not any(r.get('superseded') for r in done['plan_revisions'])
    assert (work / 'notes.txt').read_text() == 'approved'
    assert 'East,21' in (work / 'summary.csv').read_text('utf-8-sig')
    assert done['outputs']['export'] == paused['outputs']['export']
