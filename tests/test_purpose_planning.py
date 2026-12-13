import json

import pytest

from flowcraft.computer.installed_apps import AppDiscoveryError
from flowcraft.workflows.definition import CONTENT_PROCESS
from flowcraft.workflows.purpose.catalog import PlanningCatalog
from flowcraft.workflows.purpose.definition import (
    AUTHORED_WORKFLOW_VERSION, PurposeWorkflowInvalid, compile_purpose, validate_purpose_editor,
)
from flowcraft.workflows.purpose.planning import purpose_operations, suggest_purpose_draft, suggest_purpose_steps


class ReplyGateway:
    def __init__(self, answer):
        self.answer = answer

    def complete_json(self, prompt, *, schema, system_prompt, max_output_tokens):
        self.prompt = json.loads(prompt)
        self.schema = schema
        self.system_prompt = system_prompt
        return self.answer, None


def test_scoped_catalog_sends_matching_apps_and_keeps_the_public_tools():
    applications = [
        {'id': 'archive', 'name': 'Archive Workbench', 'input_format': 'txt', 'output_kind': 'text', 'format': 'txt',
         'executable': 'personal-launch-path'},
        {'id': 'private', 'name': 'Personal Desk', 'input_format': 'txt', 'output_kind': 'text', 'format': 'txt'},
    ]
    available = purpose_operations(applications)
    inventory = {'apps': [
        {'id': 'a' * 64, 'name': 'Archive Workbench', 'arguments': 'personal-command'},
        {'id': 'b' * 64, 'name': 'Image Composer'},
        {'id': 'c' * 64, 'name': 'Personal Desk'},
        {'id': 'd' * 64, 'name': 'Photos'},
    ]}
    catalog = PlanningCatalog(lambda: inventory, {'archive': 'a' * 64, 'private': 'c' * 64})
    gateway = ReplyGateway({'workflow': None})
    _, issue = suggest_purpose_draft(gateway, 'Open Archive Workbench and use Image Composer.',
                                     available, catalog=catalog, catalog_tools=('json.select',))
    assert issue.code == 'no_plan'
    request = gateway.prompt
    assert list(request) == ['available', 'availability', 'instruction', 'discovery']
    assert set(request['available']['tools']) == set(available['tools'])
    assert 'literal_parameters' not in request['available']['tools']['json.select']
    assert 'literal_parameters' in request['discovery']['tool_details']['json.select']
    assert [item['id'] for item in request['availability']['computer']] == ['archive']
    apps = request['discovery']['applications']
    assert [app['name'] for app in apps] == ['Archive Workbench', 'Image Composer', 'Personal Desk', 'Photos']
    assert apps[0]['capability'] == 'archive' and apps[0]['registered']
    assert not apps[1]['registered'] and all(not app['authorized_for_run'] for app in apps)
    outbound = json.dumps(request) + json.dumps(gateway.schema)
    assert all(hidden not in outbound for hidden in ('personal-launch-path', 'personal-command'))
    _, issue = suggest_purpose_draft(gateway, '整理报告。Include photos as supporting evidence.', available, catalog=catalog)
    assert issue.code == 'no_plan'
    assert len(gateway.prompt['discovery']['applications']) == 4
    assert {item['id'] for item in gateway.prompt['availability']['computer']} == {'archive', 'private'}


def test_unmatched_or_unregistered_application_cannot_be_adopted():
    available = purpose_operations([{'id': 'registered_console', 'name': 'Private Console',
                                     'output_kind': 'file', 'format': 'txt'}])
    catalog = PlanningCatalog(lambda: {'apps': [{'id': 'c' * 64, 'name': 'Sketch Viewer'}]}, {})
    gateway = ReplyGateway({'workflow': {
        'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': 'Review', 'nodes': [
            {'id': 'view', 'kind': 'computer', 'capability': 'registered_console', 'task': 'Review',
             'output': {'kind': 'file', 'format': 'txt'}},
        ],
    }})
    workflow, issue = suggest_purpose_draft(gateway, 'Use Sketch Viewer for review.', available, catalog=catalog)
    assert workflow is None and issue.rule == 'TOOL'
    assert 'registered_console' not in json.dumps(gateway.schema)


def test_catalog_paginates_all_public_tools_and_keeps_registration_when_scan_is_unavailable():
    available = purpose_operations([{'id': 'archive', 'name': 'Archive Workbench',
                                     'output_kind': 'text', 'format': 'txt'}])

    def unavailable():
        raise AppDiscoveryError('private scanner error')

    catalog = PlanningCatalog(unavailable, {})
    seen, after = [], ''
    while True:
        page = catalog.search(available, '', after=after, limit=4)
        seen.extend(page['tools'])
        if not (after := page['next']):
            break
    assert seen == sorted(available['tools'])
    _, evidence, scoped = catalog.context(available, 'Use Archive Workbench.')
    assert [item['id'] for item in scoped['computer']] == ['archive']
    assert evidence['inventory']['status'] == 'unavailable'
    assert evidence['applications'][0]['installed'] is None


def test_draft_uses_named_file_output_and_one_business_binding():
    exported = {'node': 'export', 'output': 'path'}
    binding = {'source': exported, 'target': {'node': 'review', 'input': 'source'}}
    available = purpose_operations([{'id': 'review_schedule', 'output_kind': 'file', 'format': 'txt'}])
    gateway = ReplyGateway({'workflow': {
        'schema_version': AUTHORED_WORKFLOW_VERSION,
        'name': '审核排班表',
        'nodes': [
            {'id': 'export', 'tool': 'text.write', 'inputs': {'body': '本周排班说明'}},
            {'id': 'review', 'kind': 'computer', 'capability': 'review_schedule', 'task': '审核本周排班表',
             'inputs': {'target': 'reviewed.txt'}, 'output': {'kind': 'file', 'format': 'txt'}},
        ],
        'bindings': [binding],
    }})

    workflow, issue = suggest_purpose_draft(gateway, '发布「本周排班说明」后审核，保存为 reviewed.txt', available)

    assert issue is None
    assert workflow.model_dump(mode='json')['bindings'] == [binding]
    assert f'"schema_version":{AUTHORED_WORKFLOW_VERSION}' in gateway.system_prompt
    assert '实际可执行的 subflow' in gateway.system_prompt
    assert '{"id":"step_id","tool":"工具名","inputs":[{"name":"参数名","value":"参数值"}]}' in gateway.system_prompt
    assert '界面操作的 name 只用于展示能力目录' in gateway.system_prompt
    tools = gateway.prompt['available']['tools']
    assert set(tools['file.copy']['inputs']) == {'source', 'target'}
    assert tools['file.copy']['workspace_file_inputs'] == ['source']
    assert tools['file.copy']['inputs_from_outputs'] == ['source']
    assert set(tools['excel.combine']['inputs']) == {'source', 'second_source', 'columns', 'record_mapping', 'target'}
    assert tools['excel.combine']['source_content_alternates'] == ['json']
    assert all(operation['outputs'] == {'path': 'path'} for operation in tools.values())
    assert list(gateway.prompt)[:2] == ['available', 'availability']
    assert gateway.prompt['availability']['computer'] == [{
        'id': 'review_schedule', 'output_kind': 'file', 'format': 'txt',
        'inputs': {'source': 'path', 'target': 'path'}, 'outputs': {'path': 'path'}, 'managed_target': True,
    }]
    prompt = json.dumps(gateway.prompt)
    assert '"sha256":' not in prompt
    assert '"size"' not in prompt


def test_draft_rejects_model_supplied_workspace_file_fingerprint():
    gateway = ReplyGateway({'workflow': {
        'schema_version': AUTHORED_WORKFLOW_VERSION,
        'name': '审核排班表',
        'nodes': [{
            'id': 'review', 'tool': 'text.read',
            'inputs': {'path': {'path': 'schedule.txt', 'sha256': 'a' * 64}},
        }],
    }})

    workflow, issue = suggest_purpose_draft(gateway, '审核本周排班表', purpose_operations())
    assert workflow is None and issue.rule == 'FILE_SELECTION' and issue.stage == 'parameters'
    assert issue.location == ('nodes', 0, 'inputs', 'path')
    assert 'schedule.txt' not in issue.model_dump_json()


def test_image_purpose_planning_uses_metadata_and_accepts_an_image_material_map():
    step = {'id': 'read', 'kind': 'content', 'instruction': 'Describe the selected image.',
            'inputs': {'photo': {'kind': 'image'}}, 'output': {'kind': 'text'}}
    workflow = validate_purpose_editor({'schema_version': 5, 'name': 'Photo review', 'nodes': [{
        'id': 'review', 'kind': 'purpose', 'name': 'Review', 'purpose': 'Describe a photo',
        'inputs': {'picture': {'kind': 'image', 'label': 'Photo to describe',
                               'value': {'path': 'private-photo.png', 'sha256': 'a' * 64}}},
        'outputs': {'description': {'kind': 'text'}},
    }]})
    gateway = ReplyGateway({'subflow': {
        'nodes': [step], 'input_map': [{'port': 'picture', 'node': 'read', 'input': 'photo'}],
        'output_map': {'description': {'node': 'read', 'output': 'path'}},
    }})
    proposed, issue = suggest_purpose_steps(gateway, workflow, workflow.nodes[0], instruction='',
                                            available=purpose_operations())
    assert issue is None and proposed.subflow.nodes[0].inputs['photo'].kind == 'image'
    assert gateway.prompt['available']['content']['input_formats']['image'] == ['png', 'jpeg']
    assert gateway.prompt['inputs']['picture'] == {
        'kind': 'image', 'label': 'Photo to describe', 'available': True, 'bound': False,
    }
    assert 'private-photo.png' not in json.dumps(gateway.prompt) and '"sha256":' not in json.dumps(gateway.prompt)


@pytest.mark.parametrize('prefix', [[], [{'id': 'read', 'tool': 'browser.browse', 'inputs': {'url': 'https://example.org/'}}]])
def test_ai_draft_rejects_purpose_placeholder_instead_of_offering_partial_workflow(prefix):
    gateway = ReplyGateway({'workflow': {'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': '汇总资料', 'nodes': [
        *prefix, {'id': 'summarize', 'kind': 'purpose', 'name': '汇总资料', 'purpose': '整理资料并交付汇总结果'}
    ]}})
    workflow, issue = suggest_purpose_draft(gateway, '整理资料并交付汇总结果', purpose_operations())
    assert workflow is None and issue.code == 'invalid_candidate'
    assert issue.location == ('nodes', len(prefix))


def test_ai_draft_can_report_no_route():
    workflow, issue = suggest_purpose_draft(ReplyGateway({'workflow': None}), '整理资料并交付汇总结果', purpose_operations())
    assert workflow is None and issue.code == 'no_plan'


def test_an_empty_candidate_graph_still_fails_candidate_validation():
    _, issue = suggest_purpose_draft(ReplyGateway({'workflow': {'schema_version': 5, 'name': 'Empty', 'nodes': []}}),
                                     '核对资料', purpose_operations())
    assert issue.code == 'invalid_candidate' and issue.rule == 'EXECUTION_STEP_REQUIRED'


def blocker(condition, reference=None, *, step='读取公开网页', needed='场馆目录', downstream=()):
    return {'step': step, 'needed': needed, 'condition': condition, 'reference': reference,
            'downstream': list(downstream)}


@pytest.mark.parametrize('legacy', [False, True])
def test_empty_plan_only_attributes_restrictions_needed_by_the_task(legacy):
    available = purpose_operations()
    message = '此项目的模型预算仅覆盖文本请求，桌面界面操作未开放。'
    scoped = {**available, 'restrictions': {'desktop_ui': message}}
    response = {'workflow': None, **(
        {'required_capability': 'desktop_ui'} if legacy else
        {'blocker': blocker('restriction', 'desktop_ui', step='操作桌面界面', needed='核对清单')})}

    for instruction, operations, expected in [
        ('必须操作桌面界面核对清单。', scoped, 'unsupported_capability'),
        ('根据本地材料整理数据。', scoped, 'no_plan'),
        ('必须操作桌面界面核对清单。', available, 'invalid_candidate' if legacy else 'no_plan'),
    ]:
        workflow, issue = suggest_purpose_draft(ReplyGateway(response), instruction, operations)
        assert workflow is None and issue.code == expected
        assert issue.action is None
        if expected == 'unsupported_capability':
            assert issue.message == message


def test_missing_public_source_can_be_supplied_and_available_source_is_a_planning_gap():
    instruction = '读取公开网页的场馆目录，整理并生成 Excel。'
    answer = {'workflow': None, 'blocker': blocker('source_url', downstream=('excel.combine', 'unknown.tool'))}

    workflow, issue = suggest_purpose_draft(ReplyGateway(answer), instruction, purpose_operations())
    assert workflow is None and (issue.code, issue.rule) == ('no_plan', 'SOURCE_URL_MISSING')
    assert (issue.step, issue.needed, issue.action) == ('读取公开网页', '场馆目录', 'add_source')
    assert len(issue.downstream) == 1 and 'unknown.tool' not in issue.model_dump_json()

    workflow, issue = suggest_purpose_draft(ReplyGateway(answer), instruction + ' https://example.org/catalog',
                                            purpose_operations())
    assert workflow is None and issue.code == 'planning_gap' and issue.action is None

    workflow, issue = suggest_purpose_draft(ReplyGateway(answer), '整理已选的本地场馆目录。', purpose_operations())
    assert workflow is None and issue.code == 'no_plan' and issue.action is None


@pytest.mark.parametrize('condition', ['page_script', 'cross_origin', 'coverage'])
def test_unobserved_website_traits_never_become_confirmed_limits(condition):
    gateway = ReplyGateway({'workflow': None, 'blocker': blocker(condition, 'browser.collect')})
    workflow, issue = suggest_purpose_draft(gateway, '读取公开网页的场馆目录并生成 Excel。', purpose_operations())
    assert workflow is None and issue.code == 'no_plan'
    assert (issue.stage, issue.rule) == ('planning', 'PAGE_UNVERIFIED')
    assert (issue.step, issue.needed, issue.action) == ('读取公开网页', '场馆目录', None)


@pytest.mark.parametrize(('mode', 'host_detail'), [
    ('public_snapshot', '授权站点内链接'), ('isolated_fixture', '隔离测试页面'),
])
def test_page_diagnosis_uses_effective_project_mode_and_discards_ungrounded_text(mode, host_detail):
    available = purpose_operations()
    available['tools']['browser.collect_pages']['environment'] = mode
    reason = blocker('page_script', step='unsupported model claim', needed='secret-key-1234567')
    workflow, issue = suggest_purpose_draft(ReplyGateway({'workflow': None, 'blocker': reason}),
                                            '核对一个公共网页。', available)
    assert workflow is None and issue.rule == 'PAGE_UNVERIFIED' and issue.action is None
    assert host_detail in issue.message and '仍待验证' in issue.message
    assert 'unsupported model claim' not in issue.model_dump_json() and 'secret-key' not in issue.model_dump_json()


def test_conditional_or_optional_method_is_not_a_required_host_capability():
    available = {**purpose_operations(), 'restrictions': {'desktop_ui': '当前项目没有桌面操作。'}}
    answer = {'workflow': None, 'blocker': blocker('restriction', 'desktop_ui')}
    for instruction in ('是否必须操作桌面界面？', '如果表格缺失，必须操作桌面界面。',
                        '必须操作桌面界面，或者用本地数据整理。'):
        _, issue = suggest_purpose_draft(ReplyGateway(answer), instruction, available)
        assert issue.code == 'no_plan' and issue.rule == 'RESTRICTION_UNCONFIRMED'


def test_empty_plan_does_not_report_an_available_catalog_tool_as_missing():
    gateway = ReplyGateway({'workflow': None, 'blocker': blocker('tool', 'excel.combine',
                                                                 step='生成 Excel', needed='工作簿')})
    workflow, issue = suggest_purpose_draft(gateway, '整理本地目录并生成 Excel 工作簿。', purpose_operations())
    assert workflow is None and issue.code == 'planning_gap' and issue.action is None


@pytest.mark.parametrize('change, location', [
    ({'step': ''}, ('blocker', 'step')),
    ({'condition': 'invented'}, ('blocker', 'condition')),
    ({'downstream': 'excel.combine'}, ('blocker', 'downstream')),
    ({'reason': 'provider detail'}, ('blocker',)),
])
def test_malformed_empty_plan_blocker_remains_a_response_error(change, location):
    gateway = ReplyGateway({'workflow': None, 'blocker': {**blocker('unknown'), **change}})
    workflow, issue = suggest_purpose_draft(gateway, '读取场馆目录。', purpose_operations())
    assert workflow is None and issue.code == 'invalid_candidate'
    assert (issue.stage, issue.rule, issue.location) == ('response', 'RESPONSE_SCHEMA', location)


def test_structured_draft_and_expansion_restore_named_entries_before_compilation():
    fixed = {'id': 'write', 'tool': 'text.write', 'inputs': [{'name': 'body', 'value': '已核对'}]}
    ref = {'node': 'write', 'output': 'path'}
    gateway = ReplyGateway({'workflow': {'schema_version': 5, 'name': '核对交接', 'nodes': [fixed],
                                       'order': [], 'bindings': [], 'deliverables': [{'name': '回执', 'source': ref}]},
                            'blocker': None})
    workflow, issue = suggest_purpose_draft(gateway, '输出核对回执', purpose_operations())
    assert issue is None and compile_purpose(workflow).execution.nodes[0].inputs['body'] == '已核对'
    assert gateway.schema['additionalProperties'] is False
    assert gateway.schema['required'] == ['workflow', 'blocker']
    blocker_schema, null_schema = gateway.schema['properties']['blocker']['anyOf']
    assert blocker_schema['required'] == ['step', 'needed', 'condition', 'reference', 'downstream']
    assert blocker_schema['additionalProperties'] is False and null_schema == {'type': 'null'}
    graph_schema = gateway.schema['properties']['workflow']['anyOf'][0]
    assert graph_schema['properties']['nodes']['items']['anyOf'][0] == {'$ref': '#/$defs/PlannerOperation'}
    fixed_schema = gateway.schema['$defs']['PlannerOperation']['anyOf'][0]
    assert set(fixed_schema['properties']['tool']['enum']) == set(purpose_operations()['tools'])
    assert fixed_schema['properties']['inputs']['items']['properties']['value'] == {'type': 'string'}
    assert 'WorkspaceFileInput' not in gateway.schema['$defs']

    source = purpose_workflow('生成核对回执', outputs={'receipt': {'kind': 'text'}})
    gateway = ReplyGateway({'subflow': {'nodes': [fixed], 'order': [], 'bindings': [], 'input_map': [],
                                       'output_map': [{'name': 'receipt', 'value': ref}], 'evidence': []},
                            'inputs': [], 'outputs': [], 'missing_input': None, 'blocker': None})
    candidate, issue = suggest_purpose_steps(gateway, source, source.nodes[0], instruction='', available=purpose_operations())
    assert issue is None and candidate.subflow.output_map['receipt'].node == 'write'
    assert gateway.schema['required'] == ['subflow', 'inputs', 'outputs', 'missing_input', 'blocker']


def test_invalid_response_reports_safe_location_without_generated_names(caplog):
    invalid = {'workflow': {'schema_version': 5, 'name': '核对', 'nodes': [
        {'id': 'write', 'tool': 'text.write', 'inputs': [
            {'name': 'private/generated/path', 'value': 'secret payload'},
            {'name': 'private/generated/path', 'value': 'second value'},
        ]},
    ]}}
    workflow, issue = suggest_purpose_draft(ReplyGateway(invalid), '独立核对', purpose_operations())
    assert workflow is None and issue.stage == 'response' and issue.rule == 'DUPLICATE_FIELD'
    assert issue.location == ('nodes', 0, 'inputs', 1)
    assert 'DUPLICATE_FIELD' in caplog.text
    for sentinel in ('private/generated/path', 'secret payload', 'second value'):
        assert sentinel not in issue.model_dump_json() and sentinel not in caplog.text


def test_candidate_diagnostics_distinguish_order_from_port_issues():
    nodes = [{'id': 'first', 'tool': 'text.write', 'inputs': {'body': '一'}},
             {'id': 'second', 'tool': 'text.write', 'inputs': {'body': '二'}}]
    gateway = ReplyGateway({'workflow': {'schema_version': 5, 'name': '相互约束', 'nodes': nodes, 'order': [
        {'source': 'first', 'target': 'second'}, {'source': 'second', 'target': 'first'},
    ]}})
    workflow, issue = suggest_purpose_draft(gateway, '生成两份文字资料', purpose_operations())
    assert workflow is None and issue.stage == 'dependencies' and issue.rule == 'CYCLE'


@pytest.mark.parametrize('separator', ['/', '\\'])
def test_draft_accepts_file_query_split_from_an_explicit_project_relative_source(separator):
    node = {'id': 'locate', 'tool': 'file.find', 'inputs': [
        {'name': 'directory', 'value': 'incoming/archive'}, {'name': 'pattern', 'value': 'source.csv'},
    ]}
    gateway = ReplyGateway({'workflow': {'schema_version': 5, 'name': '定位资料', 'nodes': [node]}})
    named = separator.join(('incoming', 'archive', 'source.csv'))
    workflow, issue = suggest_purpose_draft(gateway, f'核对 `{named}`。', purpose_operations())
    assert issue is None and workflow.nodes[0].inputs['pattern'] == 'source.csv'
    workflow, issue = suggest_purpose_draft(gateway, f'核对 `old{separator}{named}`。', purpose_operations())
    assert workflow is None and issue.rule in {'FILE_QUERY', 'FILE_SELECTION'}


def suggest_nodes(nodes, *, bindings=(), deliverables=()):
    gateway = ReplyGateway({'workflow': {
        'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': '准备材料', 'nodes': nodes,
        'bindings': bindings, 'deliverables': deliverables,
    }})
    return suggest_purpose_draft(gateway, '准备资料并交付结果', purpose_operations())


@pytest.mark.parametrize('directory', ['.', './', '.\\', 'unmentioned', '..', '/'])
def test_nested_file_query_only_normalizes_the_project_root(directory):
    location = {'id': 'locate', 'tool': 'file.find', 'inputs': {'directory': directory, 'pattern': '观测.csv'}}
    card = {'id': 'task', 'kind': 'purpose', 'name': '取数', 'purpose': '查找观测记录',
            'outputs': {'record': {'kind': 'file'}},
            'subflow': {'nodes': [location], 'output_map': {'record': {'node': 'locate', 'output': 'path'}}}}
    gateway = ReplyGateway({'workflow': {'schema_version': 5, 'name': '取数', 'nodes': [card]}})
    candidate, issue = suggest_purpose_draft(gateway, '请读取项目中的《观测.csv》。', purpose_operations())
    if directory.startswith('.') and directory != '..':
        assert issue is None and candidate.nodes[0].subflow.nodes[0].inputs['directory'] == ''
    else:
        assert candidate is None and issue.rule == 'FILE_SELECTION'
        assert issue.location == ('nodes', 0, 'subflow', 'nodes', 0, 'inputs', 'directory')
        assert '查找目录' in issue.message


@pytest.mark.parametrize('tool, actions', [
    ('browser.browse', {}),
    ('browser.interact', {'filter_name': 'Order', 'filter_value': 'Latest'}),
    ('browser.interact', {'next_pages': '2'}),
])
def test_ai_draft_accepts_valid_public_browser_parameters(tool, actions):
    node = {'id': 'page', 'tool': tool, 'inputs': {'url': 'https://example.org/', **actions}}
    workflow, issue = suggest_nodes([node])
    assert issue is None
    assert compile_purpose(workflow).execution.nodes[0].tool == tool


def test_ai_draft_rejects_known_invalid_browser_destination():
    operation = purpose_operations()['tools']['browser.browse']
    assert operation['publication_suffix'] == '.json'
    gateway = ReplyGateway({'workflow': {'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': '保存网页', 'nodes': [
        {'id': 'page', 'tool': 'browser.browse', 'inputs': {'url': 'https://example.org/', 'target': 'page.csv'}},
    ]}})
    workflow, issue = suggest_purpose_draft(gateway, '保存网页快照到 page.csv', purpose_operations())
    assert workflow is None and issue.location == ('nodes', 0, 'inputs', 'target')


def test_browser_combination_rules_appear_in_catalog_and_locate_url_only_draft_error():
    operation = purpose_operations()['tools']['browser.interact']
    assert operation['literal_parameters']['next_pages']['choices'] == ['0', '1', '2', '3']
    assert operation['parameter_rules'] == [
        {'any_of': [
            {'filter_name': {'present': True}, 'filter_value': {'present': True}},
            {'filter_name': {'present': False}, 'filter_value': {'present': False}},
        ]},
        {'any_of': [
            {'filter_name': {'present': True}, 'filter_value': {'present': True}},
            {'next_pages': {'one_of': ('1', '2', '3')}},
        ]},
    ]
    workflow, issue = suggest_nodes([
        {'id': 'page', 'tool': 'browser.interact', 'inputs': {'url': 'https://example.org/'}},
    ])
    assert workflow is None
    assert issue.model_dump(exclude_none=True) == {
        'code': 'invalid_candidate', 'location': ('nodes', 0, 'inputs', 'next_pages'),
        'message': '请填写筛选字段及选项，或设置至少翻一页。',
        'stage': 'parameters', 'rule': 'PARAMETER_COMBINATION',
    }


def test_ai_draft_can_leave_project_files_but_checks_known_parameters_and_ports():
    analyze = {'id': 'analysis', 'tool': 'excel.analyze',
               'inputs': {'operation': 'group_sum', 'value': 'Revenue'}}
    workflow, issue = suggest_nodes([analyze])
    assert workflow is None and issue.location == ('nodes', 0, 'inputs', 'group_by')
    assert issue.message == '按组汇总需要填写分组列。'

    analyze['inputs']['group_by'] = 'Department'
    workflow, issue = suggest_nodes([analyze])
    assert issue is None
    assert dict(workflow.nodes[0].inputs) == analyze['inputs']

    material = {'id': 'summary', 'kind': 'content', 'instruction': 'Summarize the table',
                'inputs': {'data': {'kind': 'table'}}, 'output': {'kind': 'text'}}
    workflow, issue = suggest_nodes([material])
    assert issue is None
    assert not workflow.nodes[0].inputs['data'].value

    binding = {'source': {'node': 'summary', 'output': 'path'}, 'target': {'node': 'analysis', 'input': 'source'}}
    workflow, issue = suggest_nodes([material, analyze], bindings=[binding])
    assert workflow is None and issue.location == ('bindings', 0, 'target')

    delivery = {'name': 'Report', 'source': {'node': 'analysis', 'output': 'missing'}}
    workflow, issue = suggest_nodes([analyze], deliverables=[delivery])
    assert workflow is None and issue.location == ('deliverables', 0, 'source')

    combine = {'id': 'combine', 'tool': 'excel.combine', 'inputs': {'record_mapping': '{invalid-json}'}}
    workflow, issue = suggest_nodes([combine])
    assert workflow is None and issue.location == ('nodes', 0, 'inputs', 'record_mapping')


def test_json_producer_requires_record_mapping_in_suggestion_and_compilation():
    read = {'id': 'read', 'tool': 'browser.browse', 'inputs': {'url': 'https://example.org/'}}
    combine = {'id': 'combine', 'tool': 'excel.combine', 'inputs': {}}
    binding = {'source': {'node': 'read', 'output': 'path'}, 'target': {'node': 'combine', 'input': 'source'}}
    operation = purpose_operations()['tools']['excel.combine']
    assert operation['source_parameter_rules'] == {'json': {'any_of': [{'record_mapping': {'present': True}}]}}

    workflow, issue = suggest_nodes([read, combine], bindings=[binding])
    assert workflow is None and issue.location == ('nodes', 1, 'inputs', 'record_mapping')
    assert issue.message == '使用 JSON 记录时，需要填写记录列映射。'
    editor = validate_purpose_editor({'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': '准备数据',
                                      'nodes': [read, combine], 'bindings': [binding]})
    with pytest.raises(PurposeWorkflowInvalid) as error:
        compile_purpose(editor)
    assert error.value.location == issue.location

    combine['inputs']['record_mapping'] = '{"records_path":"/records","columns":{"Title":"name"}}'
    workflow, issue = suggest_nodes([read, combine], bindings=[binding])
    assert issue is None
    assert compile_purpose(workflow).execution.nodes[1].inputs['record_mapping'] == combine['inputs']['record_mapping']


def test_planner_distinguishes_observed_records_from_pages_for_derived_workbooks():
    available = purpose_operations()
    assert available['tools']['browser.collect']['output_content'] == 'table'
    pages = available['tools']['browser.collect_pages']
    assert pages['output_content'] == 'json' and pages['publication_suffix'] == '.json'
    assert set(pages['inputs']) == {'url', 'task', 'max_records', 'query', 'coverage', 'search_goal', 'target'}
    mapping = '{"records_path":"/records","columns":{"Amount":"amount"}}'
    nodes = [
        {'id': 'collect', 'tool': 'browser.collect_pages', 'inputs': {
            'url': 'https://example.org/', 'task': 'Collect the pages in scope through the last observed page.',
            'max_records': '20',
        }},
        {'id': 'calculate', 'kind': 'content', 'instruction': 'Calculate each total, rank by total, return records.',
         'inputs': {'evidence': {'kind': 'json'}}, 'output': {'kind': 'json', 'required_fields': ['records']}},
        {'id': 'workbook', 'tool': 'excel.combine', 'inputs': {'record_mapping': mapping}},
    ]
    bindings = [
        {'source': {'node': 'collect', 'output': 'path'}, 'target': {'node': 'calculate', 'input': 'evidence'}},
        {'source': {'node': 'calculate', 'output': 'path'}, 'target': {'node': 'workbook', 'input': 'source'}},
    ]
    gateway = ReplyGateway({'workflow': {
        'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': '按总量排序', 'nodes': nodes, 'bindings': bindings,
    }})

    workflow, issue = suggest_purpose_draft(gateway, '从 example.org 采集所有相关页面，计算总量并按总量排名，交付工作簿', available)

    assert issue is None
    assert '交付值可从页面原样读取、所需顺序可以在现场核实的情况下用 browser.collect' in gateway.system_prompt
    assert '用 browser.collect 交接给 data.transform' in gateway.system_prompt
    assert '分别绑定到 data.export_csv 和 data.export_xlsx' in gateway.system_prompt
    assert '全局排名需要覆盖限定范围内的候选页面' in gateway.system_prompt
    assert '"required_fields":["records"]' in gateway.system_prompt
    assert '在 record_mapping 中填 records_path 为 /records' in gateway.system_prompt
    collect, calculate, workbook = compile_purpose(workflow).execution.nodes
    assert [collect.tool, calculate.tool, workbook.tool] == ['browser.collect_pages', CONTENT_PROCESS, 'excel.combine']
    assert collect.inputs['coverage'] == 'exhausted'
    assert calculate.inputs['materials']['evidence']['source'] == {'node': 'collect', 'output': 'path'}
    assert workbook.inputs['source'] == {'node': 'calculate', 'output': 'path'}
    assert workbook.inputs['record_mapping'] == mapping


def test_public_plan_uses_confirmed_entry_and_exact_search_terms():
    available = purpose_operations()
    available['tools']['browser.collect_pages']['environment'] = 'public_snapshot'
    inputs = {'url': 'news.example.org', 'task': '采集完整结果用来计算排名', 'query': '潮汐监测'}
    node = {'id': 'collect', 'tool': 'browser.collect_pages', 'inputs': inputs}
    gateway = ReplyGateway({'workflow': {'schema_version': 5, 'name': '采集网页', 'nodes': [node]}})
    task = '从 news.example.org 搜索潮汐监测，采集所有结果用于排名。'
    workflow, issue = suggest_purpose_draft(gateway, task, available)
    assert issue is None
    assert gateway.prompt['public_entries'] == ['https://news.example.org/']
    assert workflow.nodes[0].inputs == {**inputs, 'url': 'https://news.example.org/', 'coverage': 'exhausted'}

    inputs['url'] = 'https://news.example.org/search?q=guessed'
    _, issue = suggest_purpose_draft(gateway, task, available)
    assert issue.rule == 'PUBLIC_WEB_ENTRY_CHANGED'
    inputs['url'] = 'https://news.example.org/'
    inputs['query'] = '模型编造的关键词'
    _, issue = suggest_purpose_draft(gateway, task, available)
    assert issue.rule == 'PUBLIC_WEB_QUERY'
    inputs.pop('query')
    _, issue = suggest_purpose_draft(gateway, '从新闻站搜索潮汐监测并计算排名。', available)
    assert issue.rule == 'SOURCE_URL_MISSING' and issue.action == 'add_source'

    gateway.answer = {'workflow': None, 'blocker': blocker('coverage', 'browser.collect_pages')}
    _, issue = suggest_purpose_draft(gateway, task, available)
    assert issue.code == 'planning_gap' and issue.rule == 'WEB_EXECUTION_ROUTE_MISSING'


def test_ordered_public_plan_uses_explicit_metric_quantity_and_direction():
    inputs = {'url': 'https://example.org/', 'task': '取站内播放量前十', 'columns': '链接,播放量',
              'key_column': '链接', 'max_records': '10', 'rank_by': '播放量', 'rank_direction': 'desc'}
    gateway = ReplyGateway({'workflow': {'schema_version': 5, 'name': '取前十', 'nodes': [
        {'id': 'collect', 'tool': 'browser.collect', 'inputs': inputs},
    ]}})
    task = '从 example.org 按播放量降序取前十名。'
    workflow, issue = suggest_purpose_draft(gateway, task, purpose_operations())
    assert issue is None and workflow.nodes[0].inputs['coverage'] == 'exhausted'

    for key, wrong in {'max_records': '8', 'rank_by': '阅读量', 'rank_direction': 'asc'}.items():
        valid = inputs[key]
        inputs[key] = wrong
        _, issue = suggest_purpose_draft(gateway, task, purpose_operations())
        assert issue.rule == 'PUBLIC_WEB_RANK'
        inputs[key] = valid


def test_expansion_reuses_configured_file_without_exposing_its_path_or_fingerprint():
    material = {'path': 'private-schedule.txt', 'sha256': 'e' * 64}
    export = {'node': 'export', 'output': 'path'}
    review = {'node': 'review', 'output': 'path'}
    subflow = {
        'nodes': [
            {'id': 'export', 'tool': 'file.copy', 'inputs': {'target': 'staged-schedule.txt'}},
            {'id': 'review', 'kind': 'computer', 'capability': 'review_schedule', 'task': '审核本周排班表',
             'inputs': {'target': 'reviewed.txt'}, 'output': {'kind': 'file', 'format': 'txt'}},
        ],
        'bindings': [{'source': export, 'target': {'node': 'review', 'input': 'source'}}],
        'input_map': [{'port': 'schedule', 'node': 'export', 'input': 'source'}],
        'output_map': {'result': review},
        'evidence': {'ready': review},
    }
    workflow = validate_purpose_editor({
        'schema_version': AUTHORED_WORKFLOW_VERSION,
        'name': '审核排班表',
        'nodes': [{
            'id': 'work', 'kind': 'purpose', 'name': '审核', 'purpose': '得到已审核的本周排班表',
            'inputs': {'schedule': {'kind': 'file', 'value': material}},
            'outputs': {'result': {'kind': 'file'}}, 'completion': {'ready': '已生成审核后的排班表'},
            'subflow': subflow,
        }],
    })
    available = purpose_operations([{'id': 'review_schedule', 'output_kind': 'file', 'format': 'txt'}])
    gateway = ReplyGateway({'subflow': {
        **subflow, 'nodes': [{**step, 'inputs': {}} for step in subflow['nodes']],
    }})

    proposal, issue = suggest_purpose_steps(gateway, workflow, workflow.nodes[0],
                                            instruction='保留已配置的文件', available=available)

    assert issue is None
    proposed = proposal.subflow.model_dump(mode='json')
    assert proposed['bindings'] == subflow['bindings']
    assert proposed['input_map'] == subflow['input_map']
    assert proposed['nodes'][0]['inputs'] == {'target': 'staged-schedule.txt'}
    assert '{"id":"step_id","tool":"工具名","inputs":[{"name":"参数名","value":"参数值"}]}' in gateway.system_prompt
    assert gateway.prompt['inputs'] == {'schedule': {'kind': 'file', 'available': True, 'bound': False}}
    assert gateway.prompt['existing_steps']['nodes'][0]['inputs'] == {'target': {'configured': True}}
    prompt = json.dumps(gateway.prompt)
    assert all(value not in prompt for value in (*material.values(), 'staged-schedule.txt', 'reviewed.txt'))


def test_expansion_connects_browser_and_purpose_inputs_to_the_same_content_operation():
    private = {'path': 'before-private.txt', 'sha256': 'a' * 64}
    pinned = {'path': 'after-private.txt', 'sha256': 'b' * 64}
    result = {'node': 'process', 'output': 'path'}
    ai = {'id': 'process', 'kind': 'content', 'instruction': '比较材料',
          'inputs': {'before': {'kind': 'text'}, 'after': {'kind': 'text', 'label': '新版说明'}},
          'output': {'kind': 'json', 'required_fields': ['changes']}}
    routes = {'input_map': [{'port': 'original', 'node': 'process', 'input': 'before'}],
              'output_map': {'result': result}, 'evidence': {'ready': result}}
    saved_ai = {**ai, 'inputs': {**ai['inputs'], 'after': {**ai['inputs']['after'], 'value': pinned}}}
    workflow = validate_purpose_editor({'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': '材料核对', 'nodes': [{
        'id': 'review', 'kind': 'purpose', 'name': '分析', 'purpose': '查阅官方页面并比较更新前后的说明',
        'inputs': {'original': {'kind': 'text', 'value': private}}, 'outputs': {'result': {'kind': 'json'}},
        'completion': {'ready': '结果包含变更描述和出处'}, 'subflow': {**routes, 'nodes': [saved_ai]},
    }]})
    updated_ai = {**ai, 'inputs': {**ai['inputs'], 'snapshot': {'kind': 'json'}}}
    read_page = {'id': 'page', 'tool': 'browser.browse',
                 'inputs': {'url': 'https://example.org/reference'}}
    binding = {'source': {'node': 'page', 'output': 'path'}, 'target': {'node': 'process', 'input': 'snapshot'}}
    gateway = ReplyGateway({'subflow': {**routes, 'nodes': [read_page, updated_ai], 'bindings': [binding]}})
    adopted, issue = suggest_purpose_steps(gateway, workflow, workflow.nodes[0],
                                                instruction='使用官方说明核对', available=purpose_operations())

    assert issue is None
    assert gateway.prompt['available']['content']['input_kinds'] == ['text', 'json', 'table', 'image']
    old_inputs = gateway.prompt['existing_steps']['nodes'][0]['inputs']
    assert old_inputs['after'] == {'kind': 'text', 'label': '新版说明', 'configured': True}
    assert all(value not in json.dumps(gateway.prompt) for value in (*private.values(), *pinned.values()))
    compiled = compile_purpose(workflow.model_copy(update={'nodes': (adopted,)}))
    browser, content = compiled.execution.nodes
    assert content.tool == CONTENT_PROCESS
    sources = {name: material['source'] for name, material in content.inputs['materials'].items()}
    assert sources == {'before': private, 'after': pinned, 'snapshot': {'node': browser.id, 'output': 'path'}}


def purpose_workflow(purpose, **card_fields):
    return validate_purpose_editor({
        'schema_version': AUTHORED_WORKFLOW_VERSION, 'name': '材料核对', 'nodes': [{
            'id': 'prepare', 'kind': 'purpose', 'name': '准备材料', 'purpose': purpose, **card_fields,
        }],
    })


def plan(workflow, answer, *, available=None, instruction=''):
    return suggest_purpose_steps(ReplyGateway(answer), workflow, workflow.nodes[-1], instruction=instruction,
                                 available=available if available is not None else purpose_operations())


def test_authored_purpose_expands_with_named_managed_result_and_no_extra_requirements():
    draft = purpose_workflow('写一条内容为「准备完成」的简短通知')
    before = draft.canonical_json

    candidate, issue = plan(draft, {
        'outputs': {'notice': {'kind': 'text', 'label': '通知'}},
        'subflow': {'nodes': [{'id': 'write', 'tool': 'text.write', 'inputs': {'body': '准备完成'}}],
                    'output_map': {'notice': {'node': 'write', 'output': 'path'}}},
    })

    assert issue is None
    assert draft.canonical_json == before
    assert not candidate.inputs and not candidate.completion and not candidate.subflow.evidence
    assert candidate.outputs['notice'].label == '通知'
    assert dict(candidate.review.outputs) == {'notice': 'text'}
    compiled = compile_purpose(draft.model_copy(update={'nodes': (candidate,)}))
    assert compiled.execution.nodes[0].inputs.get('target') is None


def test_candidate_may_add_explicit_url_input_when_user_gave_the_address():
    url = 'https://example.org/reference'
    workflow = purpose_workflow(f'取得 {url} 的内容快照。')
    answer = {
        'inputs': {'page': {'kind': 'url', 'label': '参考网页', 'value': url}},
        'outputs': {'snapshot': {'kind': 'json'}},
        'subflow': {'nodes': [{'id': 'read', 'tool': 'browser.browse'}],
                    'input_map': [{'port': 'page', 'node': 'read', 'input': 'url'}],
                    'output_map': {'snapshot': {'node': 'read', 'output': 'path'}}},
    }

    card, issue = plan(workflow, answer)

    assert issue is None
    assert card.inputs['page'].value == url
    assert card.review.inputs['page'] == 'url'
    assert compile_purpose(workflow.model_copy(update={'nodes': (card,)})).execution.nodes[0].inputs['url'] == url
    card, issue = plan(purpose_workflow('取得网页快照'), answer)
    assert card is None and issue.rule == 'SOURCE_URL_MISSING' and issue.action == 'add_source'


def test_expansion_reports_invalid_known_combination_with_url_still_unselected():
    workflow = purpose_workflow('取得网页结果。', inputs={'page': {'kind': 'url'}})
    answer = {'subflow': {
        'nodes': [{'id': 'read', 'tool': 'browser.interact'}],
        'input_map': [{'port': 'page', 'node': 'read', 'input': 'url'}],
    }}
    card, issue = plan(workflow, answer)
    assert card is None and issue.code == 'invalid_candidate'
    assert issue.location == ('subflow', 'nodes', 0, 'inputs', 'next_pages')

    answer['subflow']['nodes'][0]['inputs'] = {'next_pages': '1'}
    card, issue = plan(workflow, answer)
    assert card is None and issue.code == 'missing_material'
    assert issue.input == 'page'


def test_candidate_keeps_bound_inputs_outputs_and_delivery_identity():
    first = {'id': 'first_quote', 'tool': 'text.read', 'inputs': {'path': {'path': 'first.txt', 'sha256': 'a' * 64}}}
    second = {'id': 'last_quote', 'tool': 'text.read', 'inputs': {'path': {'path': 'second.txt', 'sha256': 'b' * 64}}}
    workflow = purpose_workflow('比较两份报价，列出价格差异', inputs={
        'before': {'kind': 'text', 'label': '上一份报价'}, 'after': {'kind': 'text', 'label': '新版报价'},
    }, outputs={'report': {'kind': 'text', 'label': '价格差异'}}, completion={'lines': '差异列出原文行号'})
    card = workflow.nodes[0]
    bindings = [
        {'source': {'node': 'first_quote', 'output': 'path'}, 'target': {'node': 'prepare', 'input': 'before'}},
        {'source': {'node': 'last_quote', 'output': 'path'}, 'target': {'node': 'prepare', 'input': 'after'}},
    ]
    deliveries = [{'name': '最终价差', 'source': {'node': 'prepare', 'output': 'report'}}]
    workflow = validate_purpose_editor({**workflow.model_dump(mode='json'), 'nodes': [first, second, card],
                                        'bindings': bindings, 'deliverables': deliveries})
    result = {'node': 'compare', 'output': 'path'}
    answer = {'subflow': {
        'nodes': [{'id': 'compare', 'kind': 'content', 'instruction': '比较两份报价，差异列出原文行号',
                   'inputs': {'first': {'kind': 'text'}, 'second': {'kind': 'text'}}, 'output': {'kind': 'text'}}],
        'input_map': [{'port': 'before', 'node': 'compare', 'input': 'first'},
                      {'port': 'after', 'node': 'compare', 'input': 'second'}],
        'output_map': {'report': result}, 'evidence': {'lines': result},
    }}

    proposal, issue = plan(workflow, answer)

    assert issue is None
    assert (proposal.inputs, proposal.outputs, proposal.completion) == (card.inputs, card.outputs, card.completion)
    changed = workflow.model_copy(update={'nodes': (*workflow.nodes[:-1], proposal)})
    assert changed.model_dump(mode='json')['bindings'] == bindings
    assert changed.model_dump(mode='json')['deliverables'] == deliveries
    compiled = compile_purpose(changed)
    sources = compiled.execution.nodes[-1].inputs['materials']
    assert sources['first']['source'] == {'node': 'first_quote', 'output': 'path'}
    assert sources['second']['source'] == {'node': 'last_quote', 'output': 'path'}

    proposal, issue = plan(workflow, {**answer, 'outputs': {'REPORT': {'kind': 'table'}}})
    assert proposal is None and issue.code == 'invalid_candidate'


def test_goal_only_can_propose_unique_look_up_of_material():
    workflow = purpose_workflow('在项目中查找唯一的报价表并生成摘要')
    answer = {'outputs': {'summary': {'kind': 'text'}}, 'subflow': {
        'nodes': [{'id': 'find', 'tool': 'file.find', 'inputs': {'directory': '', 'pattern': '*报价*.xlsx'}},
                  {'id': 'extract', 'kind': 'content', 'instruction': '汇总报价',
                   'inputs': {'quote': {'kind': 'table'}}, 'output': {'kind': 'text'}}],
        'bindings': [{'source': {'node': 'find', 'output': 'path'}, 'target': {'node': 'extract', 'input': 'quote'}}],
        'output_map': {'summary': {'node': 'extract', 'output': 'path'}},
    }}

    card, issue = plan(workflow, answer)

    assert issue is None
    assert not card.inputs
    assert card.subflow.nodes[0].inputs['pattern'] == '*报价*.xlsx'
    assert compile_purpose(workflow.model_copy(update={'nodes': (card,)})).execution.nodes[-1].tool == CONTENT_PROCESS


def test_goal_only_rejects_model_guessed_workspace_publication_path():
    workflow = purpose_workflow('写一条简短通知')
    answer = {'subflow': {'nodes': [{'id': 'write', 'tool': 'text.write',
                                     'inputs': {'body': '准备完成', 'target': 'guessed.txt'}}]}}

    card, issue = plan(workflow, answer)

    assert card is None
    assert issue.code == 'invalid_candidate' and issue.rule == 'FILE_SELECTION'
    assert issue.location == ('subflow', 'nodes', 0, 'inputs', 'target')


def test_invalid_connection_location_is_from_candidate_validator():
    workflow = purpose_workflow('读回文本结果')
    card, issue = plan(workflow, {'subflow': {
        'nodes': [{'id': 'read', 'tool': 'text.read'}],
        'bindings': [{'source': {'node': 'invented', 'output': 'path'},
                      'target': {'node': 'read', 'input': 'path'}}],
    }})

    assert card is None
    assert issue.code == 'invalid_candidate' and issue.stage == 'ports' and issue.rule == 'REFERENCE'
    assert issue.location[:3] == ('subflow', 'bindings', 0)


def test_capability_gap_requires_trusted_required_output_and_no_catalog_route():
    workflow = purpose_workflow('整理排班信息', outputs={'diagram': {'kind': 'image', 'label': '排班示意图'}})
    answer = {'subflow': None, 'inputs': [], 'outputs': [], 'missing_input': None}

    file_only = purpose_operations()
    file_only['tools'] = {name: tool for name, tool in file_only['tools'].items() if name.startswith('file.')}
    card, issue = plan(workflow, answer, available=file_only)

    assert card is None
    assert issue.model_dump(exclude_none=True) == {'code': 'unsupported_capability', 'label': '生成图片'}
    available = purpose_operations([{'id': 'export_image', 'output_kind': 'image', 'format': 'png'}])
    card, issue = plan(workflow, answer, available=available)
    assert card is None
    assert issue.model_dump(exclude_none=True) == {'code': 'no_plan'}
    card, issue = plan(workflow, {'subflow': {'nodes': [{'id': 'invented', 'tool': 'images.generate'}]}})
    assert card is None and issue.code == 'invalid_candidate'
    with_picture = purpose_workflow('裁剪排班示意图', inputs={'picture': {'kind': 'image'}},
                                    outputs={'diagram': {'kind': 'image'}})
    card, issue = plan(with_picture, {'subflow': None, 'missing_input': 'picture'})
    assert card is None and issue.code == 'missing_material' and issue.input == 'picture'


def test_structured_missing_hint_must_match_existing_unconfigured_material():
    workflow = purpose_workflow('比对两份报价', inputs={
        'first': {'kind': 'text', 'label': '第一份报价单', 'value': {'path': 'pinned.txt', 'sha256': 'a' * 64}},
        'second': {'kind': 'text', 'label': '第二份报价单', 'value': '  '},
    })
    for hint in ('unknown', 'first'):
        card, issue = plan(workflow, {'subflow': None, 'missing_input': hint})
        assert card is None
        assert issue.model_dump(exclude_none=True) == {'code': 'no_plan'}

    card, issue = plan(workflow, {'subflow': None, 'missing_input': 'second'})
    assert card is None
    assert issue.model_dump(exclude_none=True) == {
        'code': 'missing_material', 'label': '第二份报价单', 'input': 'second', 'kind': 'text',
    }


def test_new_missing_material_requires_a_valid_route_and_a_grounded_label():
    workflow = purpose_workflow('读取最新报价单并整理差异')
    subflow = {
        'nodes': [{'id': 'extract', 'kind': 'content', 'instruction': '整理差异',
                   'inputs': {'quote': {'kind': 'text'}}, 'output': {'kind': 'text'}}],
        'input_map': [{'port': 'quote', 'node': 'extract', 'input': 'quote'}],
    }
    for proposed, expected in [('最新报价单', '最新报价单'), ('unsafe model explanation', '文本材料')]:
        card, issue = plan(workflow, {'subflow': subflow, 'inputs': {'quote': {'kind': 'text', 'label': proposed}}})
        assert card is None
        assert issue.model_dump(exclude_none=True) == {'code': 'missing_material', 'label': expected, 'kind': 'text'}

    card, issue = plan(workflow, {'subflow': {**subflow, 'input_map': []}, 'inputs': {'quote': {'kind': 'text'}}})
    assert card is None and issue.code == 'invalid_candidate'
