import copy
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from flowcraft.execution.file_policy import FilePolicy, fingerprint
from flowcraft.workflows.definition import NodeSpec, WorkflowInvalid, validate_workflow
from flowcraft.workflows.purpose.definition import (
    PurposeWorkflowInvalid, compile_purpose, purpose_contract, purpose_needs_review,
    validate_candidate_subflow, validate_purpose_editor, validate_subflow,
)
from flowcraft.workflows.runner import run_workflow


def output(node, port='path'):
    return {'node': node, 'output': port}


def binding(source, port, target, name):
    return {'source': output(source, port), 'target': {'node': target, 'input': name}}


def order(source, target):
    return {'source': source, 'target': target}


def inspect(node, path='source.csv'):
    return {'id': node, 'tool': 'file.inspect', 'inputs': {'path': path}}


def document(nodes=(), *, bindings=(), order=(), deliverables=()):
    return {'schema_version': 5, 'name': '交付表格', 'nodes': list(nodes), 'bindings': list(bindings),
            'order': list(order), 'deliverables': list(deliverables)}


def adopt(value, index):
    card = validate_purpose_editor(value).nodes[index]
    value['nodes'][index]['review'] = purpose_contract(card).model_dump(mode='json')
    return value


def draft():
    return {'id': 'prepare', 'kind': 'purpose', 'name': '准备材料', 'purpose': '核对并复制表格',
            'inputs': {'source': {'kind': 'file'}}, 'outputs': {'report': {'kind': 'file'}},
            'completion': {'copied': '有已校验的副本', 'checked': '已检查辅助材料'}}


def branched_workflow():
    card = draft()
    card['subflow'] = {
        'nodes': [{'id': 'reader', 'tool': 'file.inspect', 'inputs': {}}, inspect('support'),
                  {'id': 'copy', 'tool': 'file.copy', 'inputs': {'target': 'staged.csv'}}, inspect('audit')],
        'bindings': [binding('reader', 'path', 'copy', 'source')],
        'order': [order('support', 'copy'), order('reader', 'audit')],
        'input_map': [{'port': 'source', 'node': 'reader', 'input': 'path'}],
        'output_map': {'report': output('copy')},
        'evidence': {'copied': output('copy'), 'checked': output('audit')},
    }
    value = document([inspect('source'), card, {'id': 'publish', 'tool': 'file.copy', 'inputs': {'target': 'final.csv'}}],
                     bindings=[binding('source', 'path', 'prepare', 'source'),
                               binding('prepare', 'report', 'publish', 'source')],
                     order=[order('source', 'prepare')],
                     deliverables=[{'name': '准备好的表格', 'source': output('prepare', 'report')}])
    return adopt(value, 1)


def test_unexpanded_card_is_immutable_and_round_trips_as_editable_draft():
    value = document([draft()])
    spec = validate_purpose_editor(value)
    assert validate_purpose_editor(json.loads(spec.canonical_json)).digest == spec.digest
    value['nodes'][0]['outputs'].clear()
    card = spec.nodes[0]
    assert card.outputs['report'].kind == 'file'
    with pytest.raises(TypeError):
        card.inputs['different'] = card.inputs['source']
    with pytest.raises(PurposeWorkflowInvalid) as error:
        compile_purpose(spec)
    assert (error.value.code, error.value.location, error.value.node_id) == (
        'PURPOSE_UNEXPANDED', ('nodes', 0, 'subflow'), 'prepare')


def test_blank_purpose_can_be_saved_but_cannot_expand_or_run():
    card = {'id': 'read', 'kind': 'purpose', 'name': '读取', 'purpose': '  '}
    workflow = validate_purpose_editor(document([card]))
    assert validate_purpose_editor(json.loads(workflow.canonical_json)).digest == workflow.digest
    with pytest.raises(PurposeWorkflowInvalid) as expansion:
        validate_subflow(workflow.nodes[0])
    assert (expansion.value.code, expansion.value.location) == ('PURPOSE_INCOMPLETE', ('purpose',))
    with pytest.raises(PurposeWorkflowInvalid) as execution:
        compile_purpose(workflow)
    assert (execution.value.code, execution.value.location) == ('PURPOSE_INCOMPLETE', ('nodes', 0, 'purpose'))


@pytest.mark.parametrize('legacy_check', [False, True])
def test_card_can_run_without_declared_ports_or_completion(tmp_path, legacy_check):
    source = tmp_path / 'source.csv'
    source.write_bytes(b'a,b\n1,2\n')
    card = {'id': 'read', 'kind': 'purpose', 'name': '读取', 'purpose': '确认源表存在',
            'subflow': {'nodes': [inspect('verify')]}}
    if legacy_check:
        card['completion'] = {'check': ' '}
        card['subflow']['evidence'] = {'check': output('deleted_step')}

    workflow = validate_purpose_editor(adopt(document([card]), 0))
    compiled = compile_purpose(workflow)
    assert compiled.trace['purposes']['read'] == {
        'steps': ['read__verify'], 'inputs': {}, 'outputs': {}, 'evidence': {},
    }
    report, directory = run_workflow(workflow, tmp_path, tmp_path / 'runs')
    assert report['status'] == 'SUCCEEDED'
    progress = report['purpose_progress']['read']
    assert progress['status'] == 'SUCCEEDED'
    assert progress['outputs'] == {} and progress['unverified_completion'] == []
    frozen = json.loads((directory / 'authored-workflow.json').read_bytes())
    assert frozen == json.loads(workflow.canonical_json)


def test_managed_output_is_verified_and_passes_to_the_next_step(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    body = '列出本周检查事项'
    card = {'id': 'prepare', 'kind': 'purpose', 'name': '准备事项', 'purpose': '写出本周检查事项',
            'outputs': {'result': {'kind': 'text'}}, 'subflow': {
                'nodes': [{'id': 'write', 'tool': 'text.write', 'inputs': {'body': body}}],
                'output_map': {'result': output('write')},
            }}
    value = adopt(document([card, {'id': 'verify', 'tool': 'file.verify', 'inputs': {}}],
                           bindings=[binding('prepare', 'result', 'verify', 'path')]), 0)
    workflow = validate_purpose_editor(value)
    compiled = compile_purpose(workflow)
    assert compiled.execution.nodes[0].inputs == {'body': body, 'target': None}
    with pytest.raises(WorkflowInvalid, match='requires a publication target'):
        validate_workflow(compiled.execution, FilePolicy(workspace))

    report, directory = run_workflow(workflow, workspace, tmp_path / 'runs')
    assert report['status'] == 'SUCCEEDED'
    actual = Path(report['purpose_progress']['prepare']['outputs']['result'])
    assert actual.is_relative_to(workspace / '.flowcraft-artifacts' / directory.name)
    assert actual.read_text(encoding='utf-8') == body
    assert report['outputs']['verify']['sha256'] == report['outputs']['prepare__write']['sha256'] == fingerprint(actual)
    assert [entry.name for entry in workspace.iterdir()] == ['.flowcraft-artifacts']


def test_managed_fixed_target_keeps_literal_path_admission(tmp_path):
    policy = FilePolicy(tmp_path)
    steps = [{'id': 'write', 'tool': 'text.write', 'inputs': {'body': '内容'}}]
    value = document(steps)
    validate_workflow(compile_purpose(value).execution, policy, allow_content=True)
    steps[0]['inputs']['target'] = '.flowcraft-artifacts/custom.txt'
    with pytest.raises(WorkflowInvalid, match='internal artifact paths'):
        validate_workflow(compile_purpose(value).execution, policy, allow_content=True)


def test_managed_excel_target_accepts_two_verified_sources(tmp_path):
    inputs = {}
    for field, filename in [('source', 'first.csv'), ('second_source', 'second.csv')]:
        file = tmp_path / filename
        file.write_bytes(b'a,b\n1,2\n')
        inputs[field] = {'path': file.name, 'sha256': fingerprint(file)}
    value = document([{'id': 'combine', 'tool': 'excel.combine', 'inputs': inputs}])
    execution = compile_purpose(value).execution
    validate_workflow(execution, FilePolicy(tmp_path), allow_content=True)


def test_candidate_validation_checks_related_map_inputs_and_preserves_unrelated_drafts():
    original = branched_workflow()
    original['nodes'].extend([
        {'id': 'other', 'kind': 'purpose', 'name': '未完成', 'purpose': ''},
        {'id': 'other_receiver', 'tool': 'file.inspect', 'inputs': {}},
    ])
    original['bindings'].append(binding('other', 'removed_port', 'other_receiver', 'path'))
    workflow = validate_purpose_editor(original)
    candidate = workflow.nodes[1]
    validate_candidate_subflow(workflow, candidate)

    # A bound outer file is the source for this port, so it cannot drive a literal-only target.
    subflow = original['nodes'][1]['subflow']
    del subflow['nodes'][2]['inputs']['target']
    subflow['input_map'].append({'port': 'source', 'node': 'copy', 'input': 'target'})
    proposed = validate_purpose_editor(original).nodes[1]
    validate_subflow(proposed)
    with pytest.raises(PurposeWorkflowInvalid, match='requires a literal value'):
        validate_candidate_subflow(workflow, proposed)


@pytest.mark.parametrize('bound', [False, True])
def test_candidate_checks_fixed_parameters_with_mapped_inputs(bound):
    card = {'id': 'analyze', 'kind': 'purpose', 'name': '分析表格', 'purpose': '汇总数量',
            'inputs': {'table': {'kind': 'file'}}, 'subflow': {
                'nodes': [{'id': 'operation', 'tool': 'excel.analyze',
                           'inputs': {'operation': 'unsupported', 'value': '数量'}}],
                'input_map': [{'port': 'table', 'node': 'operation', 'input': 'source'}],
            }}
    bindings = [binding('source', 'path', 'analyze', 'table')] if bound else []
    workflow = validate_purpose_editor(document([inspect('source'), card], bindings=bindings))
    with pytest.raises(PurposeWorkflowInvalid) as error:
        validate_candidate_subflow(workflow, workflow.nodes[-1])
    assert error.value.location == ('subflow', 'nodes', 0, 'inputs', 'operation')


def test_branch_join_waits_for_whole_card_and_preserves_real_origins(tmp_path):
    value = branched_workflow()
    compiled = compile_purpose(value)
    repeat = compile_purpose(validate_purpose_editor(value))
    assert compiled.execution.canonical_json == repeat.execution.canonical_json
    assert compiled.trace == repeat.trace
    assert all(type(node) is NodeSpec for node in compiled.execution.nodes)
    assert not compiled.computer_steps
    schedule = ('source', 'prepare__reader', 'prepare__support', 'prepare__copy', 'prepare__audit', 'publish')
    assert compiled.schedule == schedule == validate_workflow(compiled.execution, FilePolicy(tmp_path)).order
    assert {(edge.source, edge.target) for edge in compiled.execution.edges} == {
        ('source', 'prepare__reader'), ('source', 'prepare__support'), ('prepare__reader', 'prepare__copy'),
        ('prepare__support', 'prepare__copy'), ('prepare__reader', 'prepare__audit'),
        ('prepare__copy', 'publish'), ('prepare__audit', 'publish'),
    }
    publish = compiled.execution.nodes[-1]
    assert publish.inputs == {'source': output('prepare__copy'), 'expected_sha256': output('prepare__copy', 'sha256'),
                              'target': 'final.csv'}
    assert compiled.trace['steps']['prepare__copy'] == {'node': 'prepare', 'step': 'copy'}
    trace = compiled.trace['purposes']['prepare']
    assert trace['inputs'] == {'source': [{'node': 'prepare__reader', 'input': 'path'}]}
    assert trace['outputs'] == {'report': output('prepare__copy')}
    assert trace['evidence']['checked'] == output('prepare__audit')
    assert compiled.execution.deliverables[0].source.model_dump() == output('prepare__copy')


def test_same_type_replacement_preserves_bindings_and_deliverables_with_current_review():
    previous = branched_workflow()
    changed = copy.deepcopy(previous)
    card = changed['nodes'][1]
    subflow = card['subflow']
    subflow['nodes'][2]['id'] = 'replacement'
    subflow['output_map']['report'] = output('replacement')
    subflow['evidence']['copied'] = output('replacement')
    for edge in subflow['bindings']:
        edge['target']['node'] = 'replacement'
    subflow['order'][0]['target'] = 'replacement'
    card['name'] = '重命名显示标题'
    card['outputs']['report']['label'] = ' 新产物名称  '
    edited = validate_purpose_editor(changed)
    assert edited.nodes[1].outputs['report'].label == '新产物名称'
    assert not purpose_needs_review(edited.nodes[1])
    assert changed['bindings'] == previous['bindings']
    assert changed['deliverables'] == previous['deliverables']
    assert compile_purpose(previous).execution.deliverables[0].source.node == 'prepare__copy'
    assert compile_purpose(changed).execution.deliverables[0].source.node == 'prepare__replacement'

    card['purpose'] = '修改后的目的'
    edited = validate_purpose_editor(changed)
    assert purpose_needs_review(edited.nodes[1])
    assert validate_subflow(edited.nodes[1]) is edited.nodes[1].subflow
    with pytest.raises(PurposeWorkflowInvalid) as error:
        compile_purpose(edited)
    assert (error.value.code, error.value.location) == ('PURPOSE_REVIEW_REQUIRED', ('nodes', 1, 'review'))


def test_card_rejects_bad_scope_type_and_missing_completion_evidence():
    value = branched_workflow()
    subflow = value['nodes'][1]['subflow']
    subflow['evidence']['checked'] = output('source')
    with pytest.raises(PurposeWorkflowInvalid) as error:
        validate_purpose_editor(value)
    assert error.value.location == ('nodes', 1, 'subflow', 'evidence', 'checked')
    assert error.value.node_id == 'prepare'

    del subflow['evidence']['checked']
    with pytest.raises(PurposeWorkflowInvalid) as error:
        compile_purpose(validate_purpose_editor(value))
    assert error.value.code == 'EVIDENCE_MISSING'

    value['nodes'][1]['outputs']['report']['kind'] = 'table'
    with pytest.raises(PurposeWorkflowInvalid) as error:
        compile_purpose(validate_purpose_editor(value))
    assert error.value.location == ('nodes', 1, 'subflow', 'output_map', 'report')


def test_draft_round_trip_preserves_stale_ports_and_deliverables_for_repair():
    value = branched_workflow()
    del value['nodes'][1]['outputs']['report']
    draft_spec = validate_purpose_editor(value)
    reopened = validate_purpose_editor(json.loads(draft_spec.canonical_json))
    assert reopened.bindings == draft_spec.bindings
    assert reopened.deliverables == draft_spec.deliverables
    with pytest.raises(PurposeWorkflowInvalid) as error:
        compile_purpose(reopened)
    assert error.value.location == ('bindings', 1, 'source')


def test_graph_rejects_duplicate_node_ids_cycles_and_duplicate_input_assignments():
    value = document([inspect('source'), {'id': 'copy', 'tool': 'file.inspect', 'inputs': {}}],
                     bindings=[binding('source', 'path', 'copy', 'path')], order=[order('copy', 'source')])
    with pytest.raises(PurposeWorkflowInvalid, match='acyclic'):
        validate_purpose_editor(value)

    value['order'].clear()
    value['bindings'].append(binding('source', 'path', 'copy', 'path'))
    with pytest.raises(PurposeWorkflowInvalid) as error:
        validate_purpose_editor(value)
    assert error.value.location == ('bindings', 1, 'target')

    value['nodes'][1]['id'] = 'Source'
    with pytest.raises(PurposeWorkflowInvalid) as error:
        validate_purpose_editor(value)
    assert error.value.location == ('nodes', 1, 'id')


def test_child_ids_are_deterministic_with_long_names_and_case_collision():
    prefix = 'p' * 47
    card = draft()
    card.update(id=prefix, inputs={}, outputs={}, completion={'checked': '核对结果存在'}, subflow={
        'nodes': [inspect('a'), inspect('b')], 'evidence': {'checked': output('a')},
    })
    value = adopt(document([inspect(prefix.upper() + '_'), card]), 1)
    first = compile_purpose(value)
    value['nodes'][1]['subflow']['nodes'].reverse()
    second = compile_purpose(value)
    assert first.trace['steps'] == second.trace['steps']
    assert len({step.id.casefold() for step in first.execution.nodes}) == 3
    assert all(re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,47}', step.id) for step in first.execution.nodes)


def test_source_replacement_rebinds_the_file_and_its_fingerprint_together():
    computer = {'id': 'export', 'kind': 'computer', 'capability': 'trusted-export', 'task': '导出材料',
                'inputs': {'target': 'exported.csv'}, 'output': {'kind': 'table', 'format': 'csv'}}
    fixed = {'id': 'rollup', 'tool': 'excel.orders_summary', 'inputs': {'target': 'totals.xlsx'}}
    value = document([inspect('source'), inspect('other'), computer, fixed], bindings=[
        binding('source', 'path', 'export', 'source'), binding('export', 'path', 'rollup', 'source'),
    ])
    compiled = compile_purpose(value)
    assert compiled.execution.nodes[2].tool == 'app.background_artifact'
    assert compiled.computer_steps['export'].output.kind == 'table'
    assert compiled.execution.nodes[3].inputs['source'] == output('export')
    assert compiled.execution.nodes[3].inputs['expected_sha256'] == output('export', 'sha256')
    value['bindings'][0]['source']['node'] = 'other'
    replaced = compile_purpose(value).execution.nodes[2].inputs
    assert replaced['source'] == output('other')
    assert replaced['expected_sha256'] == output('other', 'sha256')

    value['bindings'].append(binding('source', 'sha256', 'export', 'expected_sha256'))
    with pytest.raises(PurposeWorkflowInvalid) as error:
        validate_purpose_editor(value)
    assert error.value.location == ('bindings', 2, 'source')


def test_interface_steps_support_managed_targets_subject_to_registered_mode(tmp_path):
    computer = {'id': 'readback', 'kind': 'computer', 'capability': 'readback', 'task': '核验界面结果',
                'inputs': {}, 'output': {'kind': 'json'}}
    value = document([inspect('source'), computer], bindings=[
        binding('source', 'path', 'readback', 'source'),
    ])
    assert 'target' not in compile_purpose(value).execution.nodes[-1].inputs
    computer['output']['kind'] = 'text'
    produced = {'readback': SimpleNamespace(readback_only=False)}
    execution = compile_purpose(value).execution
    validate_workflow(execution, FilePolicy(tmp_path), artifact_tasks=produced, allow_content=True)
    with pytest.raises(WorkflowInvalid, match='admitted application result'):
        validate_workflow(execution, FilePolicy(tmp_path), artifact_tasks=produced)
    computer['output']['kind'] = 'json'
    computer['inputs']['target'] = 'terminal.json'
    readback = {'readback': SimpleNamespace(readback_only=True)}
    with pytest.raises(WorkflowInvalid, match='admitted application result'):
        validate_workflow(compile_purpose(value).execution, FilePolicy(tmp_path),
                          artifact_tasks=readback, allow_content=True)
