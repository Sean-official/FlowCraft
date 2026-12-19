"""The user declares checks independently of the planner's executable rules."""

import json

import pytest

from flowcraft.workflows.purpose.definition import (
    PurposeSubflow,
    PurposeWorkflowInvalid,
    PurposeWorkflowSpec,
)
from flowcraft.workflows.purpose.planning import (
    purpose_operations,
    suggest_purpose_draft,
    suggest_purpose_steps,
)
from flowcraft.workflows.purpose.planning_checks import (
    bind_explicit_goal_checks,
    explicit_goal_checks,
    preserve_goal_checks,
)
from flowcraft.workflows.purpose.planning_schema import (
    PlanningResponseInvalid,
    decode_planning_response,
    planning_response_schema,
)

FILTER = {'kind': 'filter_eq', 'column': '提交状态', 'value': '待提交'}
SUM = {'kind': 'sum', 'column': '预计分钟'}
INSTRUCTION = '只保留「提交状态」为「待提交」的行，按课程汇总「预计分钟」'


@pytest.mark.parametrize(
    ('text', 'checks'),
    [
        (INSTRUCTION, (FILTER, SUM)),
        ('只保留提交状态为待提交的行，按课程汇总预计分钟', (FILTER, SUM)),
        ('对「运输费用」求和。', ({'kind': 'sum', 'column': '运输费用'},)),
        ('提取 JSON 中的「本月」数组', ({'kind': 'selection', 'path': ['本月']},)),
        ('JSON 路径为 ["当前批次", 0]', ({'kind': 'selection', 'path': ['当前批次', 0]},)),
        ('左表每条作业必须且只能匹配一门课程', ({'kind': 'match_once'},)),
        ('左表中的每一行都必须在右表中恰好匹配一条记录', ({'kind': 'match_once'},)),
        ('每条作业必须且只能匹配一门课程', ()),  # Which table is on the left is not known.
        ('每条记录最多匹配一行', ()),
        ('不要按课程汇总「预计分钟」', ()),
        ('不按课程汇总「预计分钟」', ()),
        ('只保留提交状态不等于待提交的行', ()),
        ('只保留状态为待提交和已完成的行', ()),
        ('按课程汇总预计分钟与实际分钟', ()),
        ('只保留状态为「待提交」的行，或只保留状态为「已完成」的行', ()),
        ('只保留状态为待提交的行，只保留状态为已完成的行', ()),
        ('可以按课程汇总「预计分钟」', ()),
        ('汇总情况，筛选不合适的记录，提取有用的信息', ()),
        ('按课程汇总预计分钟到Excel', ()),
        ('按课程汇总待提交的作业', ()),
        ('按类别汇总视频并导出', ()),
        ('按类别汇总销量列', ({'kind': 'sum', 'column': '销量'},)),
        ('按地区汇总实收金额', ({'kind': 'sum', 'column': '实收金额'},)),
        ('只保留数量等于42的行', ()),
        ('只保留数量等于「42」的行', ({'kind': 'filter_eq', 'column': '数量', 'value': '42'},)),
        ('JSON 路径为 ["结果", -1]', ()),
        ('JSON 路径为 [""]', ()),
    ],
)
def test_conservative_instruction_recognition(text, checks):
    assert explicit_goal_checks(text) == checks


def transform(id, rules, **fields):
    return {
        'id': id,
        'tool': 'data.transform',
        'inputs': {'rules': json.dumps(rules, ensure_ascii=False)},
        **fields,
    }


WHERE = {'where': [{'column': '错误列', 'op': 'eq', 'value': '错误值'}]}
GROUP = {'group': {'by': ['课程'], 'measures': [{'operation': 'sum', 'name': '分钟', 'column': '错误列'}]}}


def dumped(graph):
    return [node.model_dump(mode='json').get('goal_checks', []) for node in graph.nodes]


def test_binding_does_not_read_the_proposed_columns_or_filter_values():
    graph = PurposeWorkflowSpec.model_validate(
        {
            'schema_version': 5,
            'name': '表格',
            'nodes': [
                transform('filter', WHERE),
                transform('group', GROUP),
            ],
        }
    )
    bound = bind_explicit_goal_checks(graph, INSTRUCTION)
    assert dumped(bound) == [[FILTER], [SUM]]
    assert bound.nodes[0].inputs == graph.nodes[0].inputs
    assert bound.nodes[1].inputs == graph.nodes[1].inputs
    assert dumped(bind_explicit_goal_checks(graph, '整理表格并汇总内容')) == [[], []]


def test_ambiguous_candidates_are_kept_without_attaching_a_check():
    graph = PurposeSubflow.model_validate({'nodes': [transform('first', GROUP), transform('second', GROUP)]})
    assert dumped(bind_explicit_goal_checks(graph, '对「预计分钟」求和')) == [[], []]


def test_checks_survive_regeneration_and_cannot_be_reassigned():
    original = PurposeSubflow.model_validate({'nodes': [transform('first', WHERE, goal_checks=[FILTER])]})
    proposal = PurposeSubflow.model_validate({'nodes': [transform('first', GROUP)]})
    retained = preserve_goal_checks(original, proposal)
    assert dumped(retained) == [[FILTER]]
    with pytest.raises(PurposeWorkflowInvalid, match='已有业务要求'):
        bind_explicit_goal_checks(retained, '只保留提交状态为已提交的行')
    with pytest.raises(PurposeWorkflowInvalid, match='已有业务要求'):
        preserve_goal_checks(original, PurposeSubflow.model_validate({'nodes': [transform('different', WHERE)]}))
    with pytest.raises(PurposeWorkflowInvalid, match='已有业务要求'):
        preserve_goal_checks(
            original, PurposeSubflow.model_validate({'nodes': [{'id': 'first', 'tool': 'json.select'}]})
        )


def test_generic_match_request_preserves_a_manually_declared_record_id():
    check = {'kind': 'match_once', 'row_id': '订单号'}
    graph = PurposeSubflow.model_validate({'nodes': [{'id': 'a', 'tool': 'data.join', 'goal_checks': [check]}]})
    updated = bind_explicit_goal_checks(graph, '左表每条记录必须且只能匹配一行')
    assert updated.nodes[0].model_dump(mode='json')['goal_checks'] == [check]


@pytest.mark.parametrize('expansion', [False, True])
def test_model_cannot_supply_verification_fields(expansion):
    schema = planning_response_schema(purpose_operations(), expansion=expansion)
    assert 'goal_checks' not in json.dumps(schema)
    node = {'id': 'bad', 'tool': 'data.transform', 'inputs': [], 'goal_checks': [FILTER]}
    if expansion:
        packet = {'subflow': {'nodes': [node], 'output_map': [], 'evidence': []}, 'inputs': [], 'outputs': []}
    else:
        packet = {'workflow': {'nodes': [node]}}
    with pytest.raises(PlanningResponseInvalid):
        decode_planning_response(packet, expansion=expansion)


class Gateway:
    def __init__(self, response):
        self.response = response

    def complete_json(self, prompt, **options):
        self.prompt = json.loads(prompt)
        self.schema = options['schema']
        return self.response, None


def wire_node(id, tool, **inputs):
    return {'id': id, 'tool': tool, 'inputs': [{'name': name, 'value': value} for name, value in inputs.items()]}


def test_full_draft_binds_operator_text_to_the_actual_operation():
    source = {'node': 'find', 'output': 'path'}
    raw = {
        'workflow': {
            'schema_version': 5,
            'name': '汇总任务',
            'nodes': [
                wire_node('find', 'file.find', directory='', pattern='ledger.csv'),
                wire_node('process', 'data.transform', rules=json.dumps({**WHERE, **GROUP}, ensure_ascii=False)),
            ],
            'bindings': [{'source': source, 'target': {'node': 'process', 'input': 'source'}}],
            'deliverables': [{'name': '汇总', 'source': {'node': 'process', 'output': 'path'}}],
        }
    }
    gateway = Gateway(raw)
    workflow, issue = suggest_purpose_draft(gateway, '读取 ledger.csv，' + INSTRUCTION, purpose_operations())
    assert issue is None
    assert dumped(workflow) == [[], [FILTER, SUM]]
    assert 'goal_checks' not in json.dumps(gateway.schema)


def test_card_expansion_preserves_existing_user_check_without_sending_it_to_model():
    source = {'path': 'ledger.csv', 'sha256': 'a' * 64}
    ref = {'node': 'process', 'output': 'path'}
    card = {
        'id': 'prepare',
        'kind': 'purpose',
        'name': '整理台账',
        'purpose': '处理记录',
        'inputs': {'table': {'kind': 'table', 'value': source}},
        'outputs': {'result': {'kind': 'json'}},
        'subflow': {
            'nodes': [transform('process', WHERE, goal_checks=[FILTER])],
            'input_map': [{'node': 'process', 'input': 'source', 'port': 'table'}],
            'output_map': {'result': ref},
        },
    }
    workflow = PurposeWorkflowSpec.model_validate({'schema_version': 5, 'name': '台账', 'nodes': [card]})
    raw = {
        'subflow': {
            'nodes': [wire_node('process', 'data.transform')],
            'input_map': card['subflow']['input_map'],
            'output_map': [{'name': 'result', 'value': ref}],
            'evidence': [],
        },
        'inputs': [],
        'outputs': [],
    }
    gateway = Gateway(raw)
    candidate, issue = suggest_purpose_steps(
        gateway, workflow, workflow.nodes[0], instruction='', available=purpose_operations()
    )
    assert issue is None
    assert dumped(candidate.subflow) == [[FILTER]]
    assert 'goal_checks' not in json.dumps(gateway.prompt)
    assert '待提交' not in json.dumps(gateway.prompt, ensure_ascii=False)
