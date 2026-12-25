"""A step can be inspected or reused without becoming an extra delivery."""
from copy import deepcopy
import json

import pytest

from flowcraft.workflows.purpose.definition import (
    compile_purpose, validate_purpose_editor,
)
from flowcraft.workflows.purpose.planning import purpose_operations, suggest_purpose_draft
from flowcraft.workflows.purpose.planning_goals import named_outputs, separate_step_results


@pytest.fixture(scope='module')
def tools():
    return purpose_operations()


def ref(node, port='path'):
    return {'node': node, 'output': port}


def link(source, node, port='source', output='path'):
    return {'source': ref(source, output), 'target': {'node': node, 'input': port}}


def delivery(node, name, port='path'):
    return {'name': name, 'source': ref(node, port)}


def fixed(node, tool, **inputs):
    return {'id': node, 'tool': tool, 'inputs': inputs}


class Replay:
    def __init__(self, graph):
        self.graph = graph

    def complete_json(self, prompt, **kwargs):
        self.goals = json.loads(prompt).get('required_outputs', [])
        return {'workflow': deepcopy(self.graph)}, {}


def report():
    return {'name': '整理资料', 'schema_version': 5,
            'nodes': [fixed('find', 'file.find', directory='', pattern='材料.json'),
                      fixed('pick', 'json.select', selection='["列表"]'),
                      fixed('export', 'data.export_csv', target='清单.csv')],
            'bindings': [link('find', 'pick'), link('pick', 'export')],
            'deliverables': [delivery('pick', '提取结果'), delivery('export', '清单.csv')]}


@pytest.mark.parametrize(('task', 'names'), [
    ('保存为数据.json，再导出清单.csv', ['数据.json', '清单.csv']),
    ('保存为数据.json，接着另存为明细.json，随后输出图表.png', ['数据.json', '明细.json', '图表.png']),
    ('导出主表.csv，并生成一份汇总.xlsx', ['主表.csv', '汇总.xlsx']),
    ('保存为数据.json，再读取其他.json，导出对比.csv', ['数据.json', '对比.csv']),
    ('生成A.csv，检查B.csv', ['A.csv']),
    ('保存为数据.json，然后导出为 “项目清单.csv”', ['数据.json', '项目清单.csv']),
    ('导出「再导出清单.csv」，再导出清单.csv', ['再导出清单.csv', '清单.csv']),
    ('生成“清单.csv”和“导出清单.csv”', ['清单.csv', '导出清单.csv']),
    ('生成清单.csv、导出清单.csv、结果.xlsx', ['清单.csv', '导出清单.csv', '结果.xlsx']),
    ('保存为A.json，另存为子目录/表格.csv', ['A.json', '子目录/表格.csv']),
    ('导出 A.csv 和 B.csv', ['A.csv', 'B.csv']),
])
def test_output_actions_are_not_part_of_a_previous_filename_list(task, names):
    assert [item.path for item in named_outputs(task)] == names


@pytest.mark.parametrize('task', [
    '从材料.json 里提取列表，给我核对后再导出清单.csv',
    '从材料.json 里提取列表，先让我单独核对提取结果，再导出“清单.csv”',
])
def test_intermediate_review_keeps_execution_and_breakpoint_but_not_extra_delivery(tools, task):
    gateway = Replay(report())
    plan, issue = suggest_purpose_draft(gateway, task, tools)
    assert issue is None
    assert [item.name for item in plan.deliverables] == ['清单.csv']
    assert [node.id for node in plan.nodes if node.suggest_pause_before] == ['export']
    original = validate_purpose_editor(gateway.graph)
    assert [item.name for item in original.deliverables] == ['提取结果', '清单.csv']
    first, revised = compile_purpose(original).execution, compile_purpose(plan).execution
    assert first.nodes == revised.nodes and first.edges == revised.edges
    assert [item.source.node for item in revised.deliverables] == ['export']


@pytest.mark.parametrize('task', [
    '读取材料.json，提取结果也要作为独立成果一起交付，导出清单.csv',
    '读取材料.json，单独保留提取结果，再导出清单.csv',
    '读取材料.json，附上提取结果，导出清单.csv',
    '读取材料.json，导出清单.csv，另外交付提取结果',
    '读取材料.json，导出清单.csv，给出提取结果供归档',
    '读取材料.json，提供产品明细，同时导出清单.csv',
    '读取材料.json，单独把明细提供给我，导出清单.csv',
    '读取材料.json，保留明细并导出清单.csv',
    '读取材料.json，交付清单.csv 和一份分析摘要',
    '读取材料.json，提取并整理资料',
])
def test_respect_unnamed_or_additional_deliveries(tools, task):
    raw = report()
    if not named_outputs(task):
        raw['nodes'][2]['inputs'].pop('target')
    plan, issue = suggest_purpose_draft(Replay(raw), task, tools)
    assert issue is None
    assert [item.name for item in plan.deliverables] == ['提取结果', '清单.csv']


@pytest.mark.parametrize('instruction', [
    '不要把中间结果列为交付，只交付清单.csv',
    '不保留中间结果，再导出清单.csv',
    '只导出清单.csv，不要另行保存提取结果',
    '仅保留状态等于有效的记录，再导出清单.csv',
    '只保留有效记录并导出清单.csv',
    '只保留金额为零的记录然后生成清单.csv',
    '只交付“清单.csv”，核对结果不用导出',
    '先让我确认，不必单独保留明细，再导出清单.csv',
])
def test_filter_and_negative_retention_are_not_requests_for_extra_files(tools, instruction):
    plan, issue = suggest_purpose_draft(Replay(report()), '读取材料.json，' + instruction, tools)
    assert issue is None
    assert [d.name for d in plan.deliverables] == ['清单.csv']


def test_second_named_file_is_not_a_request_for_all_supporting_material():
    graph = report()
    graph['nodes'].append(fixed('more', 'data.export_xlsx', target='分析报告.xlsx'))
    graph['bindings'].append(link('pick', 'more'))
    graph['deliverables'].append(delivery('more', '分析报告.xlsx'))
    task = '读取材料.json，交付清单.csv 和分析报告.xlsx'
    cleaned = separate_step_results(validate_purpose_editor(graph), task, named_outputs(task))
    assert [d.name for d in cleaned.deliverables] == ['清单.csv', '分析报告.xlsx']


def repeated_export():
    graph = report()
    graph['nodes'][1]['inputs']['target'] = '列表.json'
    graph['nodes'].append(fixed('duplicate', 'data.export_csv', target='再导出清单.csv'))
    graph['bindings'].append(link('pick', 'duplicate'))
    graph['deliverables'][0]['name'] = '列表.json'
    graph['deliverables'].append(delivery('duplicate', '额外清单'))
    return graph


def test_repeat_is_removed_before_any_execution_and_named_intermediate_stays(tools):
    gateway = Replay(repeated_export())
    plan, issue = suggest_purpose_draft(gateway, '读取材料.json，保存为列表.json，再导出清单.csv', tools)
    assert issue is None
    assert gateway.goals == [{'path': '列表.json', 'publication': True}, {'path': '清单.csv', 'publication': False}]
    assert [item.name for item in plan.deliverables] == ['列表.json', '清单.csv']
    compiled = compile_purpose(plan)
    assert [node.id for node in compiled.execution.nodes] == ['find', 'pick', 'export']
    assert len(compiled.execution.edges) == 2
    assert '再导出清单.csv' not in plan.canonical_json


@pytest.mark.parametrize('difference', ['source', 'mapping', 'order', 'consumer'])
def test_inconsistent_duplicate_export_is_blocked_not_guessed(tools, difference):
    graph = repeated_export()
    if difference == 'source':
        graph['bindings'][-1] = link('find', 'duplicate')
    elif difference == 'mapping':
        graph['nodes'][-1]['inputs']['record_mapping'] = '{"records_path":"/records","columns":{"列":"字段"}}'
    elif difference == 'order':
        graph['order'] = [{'source': 'export', 'target': 'duplicate'}]
    else:
        graph['nodes'].append(fixed('read_again', 'file.inspect'))
        graph['bindings'].append(link('duplicate', 'read_again', 'path'))
    plan, issue = suggest_purpose_draft(Replay(graph), '读取材料.json，保存为列表.json，再导出清单.csv', tools)
    assert plan is None and issue.rule == 'DELIVERY_TARGET_CONFLICT'


def test_quoted_literal_export_name_is_not_deduplicated(tools):
    gateway = Replay(repeated_export())
    task = '读取材料.json，保存为列表.json，再导出清单.csv。另存为「再导出清单.csv」。'
    plan, issue = suggest_purpose_draft(gateway, task, tools)
    assert issue is None
    assert len(plan.nodes) == 4 and len(plan.deliverables) == 3


@pytest.mark.parametrize(('extra_request', 'expected'), [
    ('', ['改进意见.docx']),
    ('同时将制度要点和学生建议作为两份独立成果一起交付。', ['制度要点', '学生建议', '改进意见.docx']),
])
def test_two_analyses_can_be_supporting_material_or_separate_deliveries(extra_request, expected):
    def content(node, instruction, **labels):
        return {'id': node, 'kind': 'content', 'instruction': instruction,
                'inputs': {slot: {'kind': 'text', 'label': label} for slot, label in labels.items()},
                'output': {'kind': 'text'}}

    workflow = validate_purpose_editor({
        'schema_version': 5, 'name': '撰写改进意见',
        'nodes': [
            fixed('rules', 'file.find', directory='', pattern='制度.txt'),
            fixed('feedback', 'file.find', directory='', pattern='反馈.txt'),
            content('points', '提取制度要点', material='制度原文'),
            content('suggestions', '提取学生建议', material='学生反馈'),
            content('compare', '对照两份材料撰写改进意见', rules='制度要点', feedback='学生建议'),
            fixed('report', 'word.compose', title='改进意见', target='改进意见.docx'),
        ],
        'bindings': [link('rules', 'points', 'material'), link('feedback', 'suggestions', 'material'),
                     link('points', 'compare', 'rules'), link('suggestions', 'compare', 'feedback'),
                     link('compare', 'report', 'text')],
        'deliverables': [delivery('points', '制度要点'), delivery('suggestions', '学生建议'),
                         delivery('report', '改进意见.docx')],
    })
    task = '分别提取制度要点和学生建议，对照后撰写改进意见，导出为改进意见.docx。' + extra_request
    cleaned = separate_step_results(workflow, task, named_outputs(task))
    assert [d.name for d in cleaned.deliverables] == expected
    assert cleaned.nodes == workflow.nodes and cleaned.bindings == workflow.bindings


def test_structured_intermediates_follow_material_flow_not_order():
    raw = report()
    raw['nodes'] += [fixed('unrelated', 'text.write', body='校验说明')]
    raw['order'] = [{'source': 'unrelated', 'target': 'export'}]
    raw['deliverables'] += [delivery('find', '来源'), delivery('unrelated', '独立说明')]
    workflow = validate_purpose_editor(raw)
    task = '提取资料，导出清单.csv'
    cleaned = separate_step_results(workflow, task, named_outputs(task))
    assert [d.name for d in cleaned.deliverables] == ['清单.csv', '独立说明']
    assert workflow.nodes == cleaned.nodes and workflow.order == cleaned.order
    assert separate_step_results(cleaned, task, named_outputs(task)) is cleaned


def test_output_from_an_inner_step_is_only_intermediate_if_it_feeds_the_delivery():
    card = {'kind': 'purpose', 'id': 'card', 'purpose': '提取资料', 'name': '提取资料',
            'outputs': {'readback': {'kind': 'file'}, 'table': {'kind': 'json'}},
            'subflow': {'nodes': [fixed('source', 'file.find', pattern='材料.json', directory=''),
                                  fixed('select', 'json.select', selection='["列表"]')],
                        'bindings': [link('source', 'select')],
                        'output_map': {'readback': ref('source'), 'table': ref('select')}}}
    raw = {'schema_version': 5, 'name': '导出', 'nodes': [card, fixed('publish', 'data.export_csv', target='清单.csv')],
           'bindings': [link('card', 'publish', output='table')],
           'deliverables': [delivery('card', '原文', 'readback'), delivery('card', '列表', 'table'),
                            delivery('publish', '清单.csv')]}
    workflow = validate_purpose_editor(raw)
    task = '从材料.json 提取列表，导出清单.csv'
    cleaned = separate_step_results(workflow, task, named_outputs(task))
    assert [d.source.node for d in cleaned.deliverables] == ['publish']
    assert cleaned.nodes[0] == workflow.nodes[0]
