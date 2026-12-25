"""Invariants for operator-visible steps, independent of model response quality."""
import json
from itertools import product

import pytest

from flowcraft.workflows.purpose.catalog import PlanningCatalog
from flowcraft.workflows.purpose.definition import (
    PurposeSubflow, PurposeWorkflowInvalid, compile_purpose, validate_purpose_editor,
)
from flowcraft.workflows.purpose.planning import purpose_operations, suggest_purpose_draft
from flowcraft.workflows.purpose.planning_checks import (
    bind_explicit_goal_checks, explicit_goal_checks, preserve_goal_checks,
)
from flowcraft.workflows.purpose.planning_goals import named_outputs
from flowcraft.workflows.purpose.planning_schema import (
    PlanningResponseInvalid, decode_planning_response, planning_response_schema,
)


@pytest.fixture(scope='module')
def tools():
    return purpose_operations()


class Draft:
    def __init__(self, nodes, bindings, deliveries):
        self.graph = {'schema_version': 5, 'name': '统计明细', 'nodes': nodes, 'bindings': bindings,
                      'deliverables': [{'name': name, 'source': {'node': step, 'output': 'path'}}
                                       for name, step in deliveries]}

    def complete_json(self, prompt, **kwargs):
        return {'workflow': self.graph}, {}


def edge(start, end, port='source'):
    return {'source': {'node': start, 'output': 'path'}, 'target': {'node': end, 'input': port}}


def fixed(node, tool, **inputs):
    return {'id': node, 'tool': tool, 'inputs': inputs}


@pytest.mark.parametrize(('query', 'required'), [
    ('在 https://example.org 查找热门视频，按播放量降序整理，导出排行.xlsx，再分组画成分类.png',
     {'browser.collect_pages', 'data.transform', 'data.export_xlsx', 'data.chart'}),
    ('根据统计.csv 按名称计算最高值、平均值并绘制条形图', {'data.transform', 'data.chart'}),
    ('从文档.json 的嵌套数组保留指定字段，导出表格.csv', {'json.select', 'data.transform', 'data.export_csv'}),
    ('读取提案.pdf 和意见.txt，撰写评议.docx', {'document.extract_text', 'word.compose'}),
    ('列出将通知.txt 的日期改为明天的差异，先给我核对，确认后再修改原文件', {'text.edit', 'text.edit_preview'}),
    ('从数据.zip 中取出清单.csv，依次排列后导出列表.xlsx', {'archive.extract', 'data.export_xlsx'}),
])
def test_catalog_details_follow_operations_and_keep_actual_binding_ports(tools, query, required):
    compact, details, _ = PlanningCatalog(lambda: {'apps': []}, {}).context(tools, query)
    assert required <= set(details['tool_details'])
    assert len(details['tool_details']) <= 8
    assert compact['tools']['text.read']['inputs_from_outputs'] == ('path',)
    assert compact['tools']['word.compose']['inputs_from_outputs'] == ('source', 'text', 'table', 'image')


@pytest.mark.parametrize(('metric', 'filtered', 'chart'),
                         list(product(('count', 'sum', 'avg', 'min', 'max'), (False, True), (False, True))))
def test_public_boundaries_keep_shared_calculation_and_one_node_per_named_result(tools, metric, filtered, chart):
    nodes = [fixed('read', 'file.find', directory='', pattern='明细.csv')]
    instruction = '从明细.csv 中筛选状态为有效的明细，' if filtered else '读取明细.csv，'
    if filtered:
        nodes.append(fixed('filter', 'data.transform', rules=json.dumps(
            {'where': [{'column': '状态', 'op': 'eq', 'value': '有效'}]})))
    measure = {'operation': metric, 'name': '指标'}
    if metric != 'count':
        measure['column'] = '金额'
    rules = {'types': {'金额': 'number'}, 'group': {'by': ['部门'], 'measures': [measure]},
             'sort': [{'column': '指标', 'direction': 'desc'}]}
    nodes += [fixed('stats', 'data.transform', rules=json.dumps(rules)),
              fixed('sheet', 'data.export_xlsx', target='按部门.xlsx')]
    links = [edge(a['id'], b['id']) for a, b in zip(nodes, nodes[1:])]
    deliveries = [('按部门.xlsx', 'sheet')]
    instruction += '按部门统计，生成一份按部门.xlsx'
    if chart:
        nodes.append(fixed('chart', 'data.chart', label_column='部门', value_column='指标', target='指标.png'))
        links.append(edge('stats', 'chart'))
        deliveries.append(('指标.png', 'chart'))
        instruction += '，用同一结果画图，保存为指标.png'
    gateway = Draft(nodes, links, deliveries)
    workflow, issue = suggest_purpose_draft(gateway, instruction, tools)
    assert issue is None, issue
    assert [node.id for node in workflow.nodes] == [node['id'] for node in nodes]
    assert len(workflow.deliverables) == len(deliveries)
    original = validate_purpose_editor(gateway.graph)
    assert compile_purpose(workflow).execution == compile_purpose(original).execution
    if filtered:
        assert workflow.nodes[1].goal_checks[0].value == '有效'


@pytest.mark.parametrize(('utterance', 'pause'), [
    ('先让我单独核对提取结果，再导出列表.csv', True),
    ('给我核对，确认后再导出列表.csv', True),
    ('先自动核对字段，再导出列表.csv', False),
    ('不需要让我核对，再导出列表.csv', False),
    ('如果需要让我核对后再导出列表.csv', False),
    ('文档内容是“先让我确认后再导出”，生成列表.csv', False),
    ('直接导出列表.csv', False),
])
def test_review_intent_is_bound_to_the_consumer_not_a_model_goal(tools, utterance, pause):
    nodes = [fixed('find', 'file.find', directory='', pattern='资料.json'),
             fixed('select', 'json.select', selection='["data","orders"]'),
             {**fixed('publish', 'data.export_csv', target='列表.csv'), 'goal': '让我核对后再导出'}]
    gateway = Draft(nodes, [edge('find', 'select'), edge('select', 'publish')], [('列表.csv', 'publish')])
    workflow, issue = suggest_purpose_draft(gateway, '从资料.json 提取数据，' + utterance, tools)
    assert issue is None
    assert [step.id for step in workflow.nodes] == ['find', 'select', 'publish']
    assert [step.suggest_pause_before for step in workflow.nodes] == [False, False, pause]
    assert ('suggest_pause_before' in workflow.canonical_json) == pause


def test_review_preset_requires_one_real_consumer_and_is_preserved_across_card_edits():
    read = fixed('find', 'file.find', directory='', pattern='材料.csv')
    save = fixed('save', 'data.export_csv', target='明细.csv')
    more = fixed('book', 'data.export_xlsx', target='明细.xlsx')
    request = '让我确认后再导出'
    original = PurposeSubflow.model_validate({'nodes': [read, save], 'bindings': [edge('find', 'save')]})
    marked = bind_explicit_goal_checks(original, request)
    assert marked.nodes[1].suggest_pause_before
    assert preserve_goal_checks(marked, original).nodes[1].suggest_pause_before
    with pytest.raises(PurposeWorkflowInvalid):
        preserve_goal_checks(marked, PurposeSubflow.model_validate({'nodes': [read]}))
    for bindings, nodes in [([], [read, save]), ([edge('find', 'save'), edge('find', 'book')], [read, save, more])]:
        graph = PurposeSubflow.model_validate({'nodes': nodes, 'bindings': bindings})
        assert bind_explicit_goal_checks(graph, request) == graph


def test_model_cannot_prescribe_pauses_or_business_specific_titles(tools):
    projection = planning_response_schema(tools, expansion=False)
    fixed_fields = projection['$defs']['PlannerOperation']['anyOf'][0]['properties']
    assert fixed_fields['name'] == {'type': 'null'}
    assert 'suggest_pause_before' not in json.dumps(projection)
    forged = {**fixed('one', 'data.transform'), 'suggest_pause_before': True}
    with pytest.raises(PlanningResponseInvalid):
        decode_planning_response({'workflow': {'nodes': [forged]}}, expansion=False)
    custom = validate_purpose_editor({'schema_version': 5, 'name': '自定义',
                                      'nodes': [{**fixed('one', 'data.transform'), 'name': '我的明细'}]})
    assert custom.nodes[0].name == '我的明细'


@pytest.mark.parametrize(('phrase', 'expected'), [
    ('生成一份部门统计.xlsx', '部门统计.xlsx'),
    ('生成一份「部门统计.xlsx」', '部门统计.xlsx'),
    ('生成「一份部门统计.xlsx」', '一份部门统计.xlsx'),
    ('保存为一份部门统计.xlsx', '一份部门统计.xlsx'),
    ('生成一份.csv', '一份.csv'),
    ('导出一张汇总表.csv', '汇总表.csv'),
])
def test_output_classifier_is_not_mistaken_for_a_filename(phrase, expected):
    assert [item.path for item in named_outputs(phrase)] == [expected]


def test_assignment_check_needs_explicit_named_source_and_correct_side():
    def bind(left, right, suffix):
        graph = PurposeSubflow.model_validate({
            'nodes': [fixed('first', 'file.find', directory='', pattern=left),
                      fixed('second', 'file.find', directory='', pattern=right),
                      fixed('keep', 'data.transform', rules='{}'),
                      fixed('pair', 'data.join', left_key='编号', right_key='号码')],
            'bindings': [edge('first', 'keep'), edge('keep', 'pair'), edge('second', 'pair', 'second_source')]})
        marked = bind_explicit_goal_checks(graph, '关联发票.csv 和客户.csv，' + suffix)
        return [check.kind for check in marked.nodes[-1].goal_checks]

    rule = '要求每笔发票只匹配一个客户'
    assert bind('发票.csv', '客户.csv', rule) == ['match_once']
    assert bind('客户.csv', '发票.csv', rule) == []
    assert bind('发票.csv', '客户.csv', '每笔发票最多匹配一个客户') == []
    assert bind('发票.csv', '客户.csv', '如果每笔发票只匹配一个客户') == []
    assert bind('发票.csv', '客户.csv', '要求每笔记录只匹配一个客户') == []
    assert not explicit_goal_checks('从明细.csv 中筛选状态为归档的附件')


def test_json_parameter_normalization_keeps_literal_path_and_rejects_conflicts():
    def decode(**inputs):
        packet = {'workflow': {'nodes': [fixed('pick', 'json.select', **inputs)]}}
        return decode_planning_response(packet, expansion=False)['workflow']['nodes'][0]['inputs']

    path = '["data", "items", 1]'
    assert decode(selector=path) == {'selection': path}
    for invalid in ({'selector': '$.items'}, {'selector': '{}'}, {'selector': '[-1]'},
                    {'selector': path, 'selection': '[]'}):
        with pytest.raises(PlanningResponseInvalid):
            decode(**invalid)
