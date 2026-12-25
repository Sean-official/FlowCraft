"""Runtime dispatch uses verified local materials and a single scoped decision."""

from hashlib import sha256
from shutil import copytree
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from flowcraft.execution.control import Budget, RunOptions
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked
from flowcraft.models.gateway import ModelError, ModelFailure
from flowcraft.web.server import create_app
from flowcraft.workflows import runner
from flowcraft.workflows.definition import ContentAgentSpec
from flowcraft.workflows.purpose.definition import PurposeSubflow, validate_purpose_editor
from flowcraft.workflows.purpose.planning_checks import preserve_goal_checks
from flowcraft.workflows.purpose.planning_schema import PlanningResponseInvalid, decode_planning_response


MODEL = 'scripted-runtime-dispatch'
INSTRUCTION = '按审核状态筛选待提交的记录。'
LABELS = {'1': '交付进度', '2': '审核意见'}
AMBIGUOUS = (
    '标题,交付进度,审核意见\n'
    '甲记录,待提交,已审核\n'
    '乙记录,已交付,待提交\n'
    '丙记录,已交付,已审核\n'
)
EXACT = (
    '标题,审核状态,交付进度\n'
    '甲记录,待提交,已交付\n'
    '乙记录,已审核,待提交\n'
)


class ScriptedModel:
    def __init__(self, choice='2', *, unknown=False, model=MODEL):
        self.settings = SimpleNamespace(api_key='simulated-test-key', model=model)
        self.choice = choice
        self.unknown = unknown
        self.requests = []

    def complete_json(self, prompt, *, trailing_prompt, **kwargs):
        self.requests.append((prompt, trailing_prompt))
        # The approved request includes the short candidate labels and the authored
        # task. Neither record contents nor the source filename may leave this run.
        assert json.loads(prompt) == {'candidates': LABELS}
        assert json.loads(trailing_prompt)['instruction'] == INSTRUCTION
        transmitted = json.dumps([json.loads(prompt), json.loads(trailing_prompt)], ensure_ascii=False)
        for private in ('甲记录', '乙记录', '丙记录', '已交付', 'source.csv'):
            assert private not in transmitted
        if self.unknown:
            raise ModelError('simulated uncertain request', diagnostic=ModelFailure(
                'outcome_unknown', 'request', 'MODEL_TIMEOUT', 10))
        return {'choice': self.choice}, {
            'usage': {'input_tokens': 80, 'output_tokens': 5, 'total_tokens': 85}
        }


def write_source(work, name, content):
    raw = content.encode('utf-8')
    (work / name).write_bytes(raw)
    return {'path': name, 'sha256': sha256(raw).hexdigest()}


def graph(work, source=AMBIGUOUS, *, independent=False):
    node = {
        'id': 'screen', 'kind': 'content', 'instruction': INSTRUCTION,
        'inputs': {'orders': {'kind': 'table', 'value': write_source(work, 'source.csv', source)}},
        'output': {'kind': 'json'},
        'agent': {'tools': ['data.transform'], 'dispatch': {
            'kind': 'filter_eq', 'column': '审核状态', 'value': '待提交'}},
    }
    nodes = [node]
    if independent:
        nodes.append({'id': 'notes', 'tool': 'text.write', 'inputs': {'body': '独立分支已完成'}})
    return validate_purpose_editor({'schema_version': 5, 'name': '按需处理', 'nodes': nodes})


def begin(tmp_path, *, source=AMBIGUOUS, independent=False, reader=None, authorized=False, options=None):
    work = tmp_path / 'project'
    work.mkdir()
    report, folder = runner.run_workflow(
        graph(work, source, independent=independent), work, tmp_path / 'runs',
        content_gateway=reader, content_authorized=authorized, options=options)
    return work, report, folder


def decision(report, *, recommended=None):
    assert report['status'] == 'NEEDS_REVIEW', report
    assert 'screen' not in report['outputs']
    pending = report['plan_decision']
    assert pending['kind'] == 'material_dispatch'
    assert pending['node_id'] == 'screen'
    assert pending['checkpoint_id'] == report['checkpoint_id']
    assert pending['options'] == ['1', '2']
    assert pending['option_labels'] == LABELS
    assert pending.get('recommended') == recommended
    assert pending['decline_option'] == 'decline_dispatch'
    return pending


def choose(folder, report, choice, *, reader=None, **overrides):
    options = {
        'expected_version': report['version'], 'expected_checkpoint': report['checkpoint_id'],
        'expected_plan_revision': report['plan_decision']['revision'], 'plan_choice': choice,
    }
    return runner.resume_workflow(folder, content_gateway=reader, **{**options, **overrides})[0]


def receipt(report):
    return report['business_agents']['screen']['steps']['screen']['decision']['dispatch']


def output_rows(report):
    assert report['status'] == 'SUCCEEDED', report.get('failure')
    value = report['outputs']['screen']
    raw = Path(value['path']).read_bytes()
    assert value['sha256'] == sha256(raw).hexdigest()
    return json.loads(raw)['records']


def assert_stored_route(report, folder, *, route, label):
    dispatch = receipt(report)
    assert dispatch['route'] == route
    assert dispatch['choice'] == label
    assert type(dispatch['confirmed']) is bool
    if route != 'local':
        assert dispatch['confirmed'] is True
    assert receipt(runner.workflow_status(folder)) == dispatch


@pytest.mark.parametrize('authorized', [False, True])
def test_exact_column_is_local_even_with_zero_model_budget(tmp_path, authorized):
    reader = ScriptedModel()
    _, report, folder = begin(tmp_path, source=EXACT, reader=reader, authorized=authorized,
                              options=RunOptions(budget=Budget(max_model_calls=0, max_tokens=0)))
    assert output_rows(report) == [{'标题': '甲记录', '审核状态': '待提交', '交付进度': '已交付'}]
    assert report['runtime']['model_calls'] == 0
    assert reader.requests == []
    assert_stored_route(report, folder, route='local', label='审核状态')


def test_unapproved_ambiguous_dispatch_requires_human_and_preserves_checkpoint(tmp_path):
    reader = ScriptedModel()
    _, report, folder = begin(tmp_path, reader=reader)
    decision(report)
    assert report['runtime']['model_calls'] == 0 and not reader.requests
    restored = runner.workflow_status(folder)
    assert restored['plan_decision'] == report['plan_decision']
    still_waiting, _ = runner.resume_workflow(folder, expected_version=report['version'], content_gateway=reader)
    assert still_waiting['checkpoint_id'] == report['checkpoint_id']
    assert still_waiting['plan_decision'] == report['plan_decision']
    completed = choose(folder, restored, '2', reader=reader)
    assert output_rows(completed) == [{'标题': '乙记录', '交付进度': '已交付', '审核意见': '待提交'}]
    assert completed['runtime']['model_calls'] == 0 and not reader.requests
    assert_stored_route(completed, folder, route='human', label='审核意见')


@pytest.mark.parametrize('recommendation,chosen,route,row', [
    ('2', '2', 'agent', {'标题': '乙记录', '交付进度': '已交付', '审核意见': '待提交'}),
    (None, '1', 'agent', {'标题': '甲记录', '交付进度': '待提交', '审核意见': '已审核'}),
])
def test_model_only_recommends_then_operator_confirms(tmp_path, recommendation, chosen, route, row):
    reader = ScriptedModel(recommendation)
    _, stopped, folder = begin(tmp_path, reader=reader, authorized=True)
    decision(stopped, recommended=recommendation)
    assert len(reader.requests) == stopped['runtime']['model_calls'] == 1
    fresh_reader = ScriptedModel(recommendation)
    resumed = choose(folder, runner.workflow_status(folder), chosen, reader=fresh_reader)
    assert output_rows(resumed) == [row]
    assert resumed['runtime']['model_calls'] == 1
    assert fresh_reader.requests == []
    assert_stored_route(resumed, folder, route=route, label=LABELS[chosen])


def test_declined_dispatch_cannot_write_or_resume(tmp_path):
    reader = ScriptedModel()
    _, paused, folder = begin(tmp_path, reader=reader, authorized=True)
    pending = decision(paused, recommended='2')
    declined = choose(folder, paused, pending['decline_option'], reader=reader)
    assert declined['status'] == 'REJECTED'
    for result in (declined, runner.workflow_status(folder)):
        entry = result['business_agents']['screen']['steps']['screen']
        assert entry['status'] == entry['decision']['status'] == 'REJECTED'
        assert entry['decision']['dispatch']['confirmed'] is False
    assert not declined['outputs']
    assert len(reader.requests) == declined['runtime']['model_calls'] == 1
    with pytest.raises((Denied, Conflict, ReplayBlocked)):
        runner.resume_workflow(folder, expected_version=paused['version'], content_gateway=reader)
    assert len(reader.requests) == 1


def test_dispatch_choice_is_bound_to_the_previous_version_and_checkpoint(tmp_path):
    reader = ScriptedModel()
    _, paused, folder = begin(tmp_path, reader=reader, authorized=True)
    decision(paused, recommended='2')
    for invalid in (
        {'expected_version': '0' * 64}, {'expected_checkpoint': str(uuid4())},
        {'expected_plan_revision': paused['plan_decision']['revision'] + 1}, {'plan_choice': '3'},
    ):
        with pytest.raises(Conflict):
            choose(folder, paused, '2', reader=reader, **invalid)
        assert runner.workflow_status(folder)['checkpoint_id'] == paused['checkpoint_id']
    assert len(reader.requests) == 1
    wrong_model = ScriptedModel(model='another-model')
    with pytest.raises((Conflict, Denied)):
        choose(folder, paused, '2', reader=wrong_model)
    assert not wrong_model.requests
    assert output_rows(choose(folder, paused, '2', reader=reader))
    assert len(reader.requests) == 1


def test_changed_material_cannot_adopt_saved_dispatch_choice(tmp_path):
    reader = ScriptedModel()
    work, paused, folder = begin(tmp_path, reader=reader, authorized=True)
    decision(paused, recommended='2')
    (work / 'source.csv').write_text(EXACT, encoding='utf-8')
    try:
        changed = choose(folder, paused, '2', reader=reader)
    except (Conflict, Denied, ReplayBlocked):
        changed = runner.workflow_status(folder)
    assert changed['status'] != 'SUCCEEDED'
    assert 'screen' not in changed['outputs']
    assert len(reader.requests) == 1


def test_uncertain_model_request_never_automatically_turns_into_another_route(tmp_path):
    reader = ScriptedModel(unknown=True)
    _, paused, folder = begin(tmp_path, reader=reader, authorized=True)
    assert paused['status'] == 'NEEDS_REVIEW', paused
    assert 'screen' not in paused['outputs'] and not paused.get('plan_decision')
    assert paused['runtime']['model_calls'] == len(reader.requests) == 1
    fresh = ScriptedModel()
    try:
        resumed, _ = runner.resume_workflow(folder, expected_version=paused['version'],
                                           expected_checkpoint=paused['checkpoint_id'], content_gateway=fresh)
    except (Conflict, Denied, ReplayBlocked):
        resumed = runner.workflow_status(folder)
    assert resumed['status'] == 'NEEDS_REVIEW'
    assert 'screen' not in resumed['outputs']
    assert resumed['runtime']['model_calls'] == 1 and not fresh.requests
    with pytest.raises((Conflict, Denied, ReplayBlocked)):
        runner.resume_workflow(folder, expected_version=paused['version'],
                               expected_checkpoint=paused['checkpoint_id'], content_gateway=fresh,
                               retry_unknown_model=str(uuid4()), expected_model_calls=1)
    assert not fresh.requests


def test_no_dispatch_request_when_global_model_budget_is_exhausted(tmp_path):
    reader = ScriptedModel()
    _, report, folder = begin(tmp_path, reader=reader, authorized=True,
                              options=RunOptions(budget=Budget(max_model_calls=0, max_tokens=0)))
    assert not reader.requests and report['runtime']['model_calls'] == 0
    decision(report)
    assert '预算不足' in receipt(report)['reason']
    assert output_rows(choose(folder, report, '1', reader=reader))
    assert not reader.requests


def test_independent_branch_finishes_while_dispatch_waits_for_human(tmp_path):
    _, paused, folder = begin(tmp_path, independent=True)
    decision(paused)
    assert paused['nodes']['notes'] == 'SUCCEEDED'
    retained = paused['outputs']['notes']
    completed = choose(folder, paused, '2')
    assert output_rows(completed)
    assert completed['outputs']['notes'] == retained
    assert completed['business_agents']['notes']['steps']['notes']['calls'] == 1
    assert completed['runtime']['model_calls'] == 0


def test_exact_json_path_uses_declared_output_contract_without_model(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    material = write_source(work, 'source.json', json.dumps(
        {'本学期': {'课程': ['操作系统', '数据库']}, '其他': {'课程': []}}, ensure_ascii=False))
    node = {
        'id': 'screen', 'kind': 'content', 'instruction': '提取本学期的课程安排。',
        'inputs': {'catalog': {'kind': 'json', 'value': material}},
        'output': {'kind': 'json', 'required_fields': ['课程']},
        'agent': {'tools': ['json.select'], 'dispatch': {'kind': 'selection', 'path': ['本学期']}},
    }
    doc = validate_purpose_editor({'schema_version': 5, 'name': '本学期课程', 'nodes': [node]})
    report, folder = runner.run_workflow(doc, work, tmp_path / 'runs',
                                         options=RunOptions(budget=Budget(max_model_calls=0, max_tokens=0)))
    assert report['status'] == 'SUCCEEDED', report.get('failure')
    assert json.loads(Path(report['outputs']['screen']['path']).read_bytes()) == {'课程': ['操作系统', '数据库']}
    assert report['runtime']['model_calls'] == 0
    assert_stored_route(report, folder, route='local', label='本学期')


def start_course_example(tmp_path, *, authorized, recommended='2'):
    work = copytree(Path(__file__).parents[1] / 'examples' / 'runtime-dispatch', tmp_path / 'project')
    workflow = validate_purpose_editor(json.loads(next(work.glob('*.workflow.json')).read_bytes())['workflow'])

    class CatalogReader(ScriptedModel):
        def complete_json(self, prompt, *, trailing_prompt, **kwargs):
            self.requests.append(json.loads(prompt))
            assert self.requests == [{'candidates': {'1': '归档课程', '2': '在读课程'}}]
            assert '排除已归档的课程' in json.loads(trailing_prompt)['instruction']
            return {'choice': self.choice}, {'usage': {'total_tokens': 105}}

    reader = CatalogReader(recommended)
    options = RunOptions(budget=Budget(max_model_calls=1))
    report, folder = runner.run_workflow(workflow, work, tmp_path / 'runs', content_gateway=reader,
                                         content_authorized=authorized, options=options)
    assert report['status'] == 'NEEDS_REVIEW', report.get('failure')
    pending = report['plan_decision']
    assert pending['node_id'] == 'term' and pending['kind'] == 'material_dispatch'
    assert pending.get('recommended') == (recommended if authorized else None)
    assert pending['option_summaries'] == {'1': '2 条记录，2 列', '2': '3 条记录，2 列'}
    assert report['business_agents']['todo']['steps']['todo']['decision']['dispatch']['route'] == 'local'
    assert not (work / '待交作业用时.csv').exists()
    return work, reader, report, folder


@pytest.mark.parametrize('authorized', [False, True])
def test_real_example_inspects_two_upstream_results_and_delegates_only_the_changed_branch(tmp_path, authorized):
    work, reader, report, folder = start_course_example(tmp_path, authorized=authorized)
    done = choose(folder, runner.workflow_status(folder), '2', reader=reader)
    assert done['status'] == 'SUCCEEDED', done.get('failure')
    assert done['runtime']['model_calls'] == len(reader.requests) == int(authorized)
    assert done['outputs']['todo'] == report['outputs']['todo']
    term = done['business_agents']['term']['steps']['term']
    assert term['calls'] == 1
    assert term['decision']['dispatch']['route'] == ('agent' if authorized else 'human')
    assert term['decision']['dispatch']['choice'] == '在读课程'
    assert (work / '待交作业用时.csv').read_text(encoding='utf-8-sig').splitlines() == [
        '课程,合计分钟', '操作系统,50', '数据库,25', '计算机网络,10']


def test_accepting_incorrect_advice_still_requires_every_assignment_to_match_one_course(tmp_path):
    work, reader, report, folder = start_course_example(tmp_path, authorized=True, recommended='1')
    stopped = choose(folder, report, report['plan_decision']['recommended'], reader=reader)
    assert stopped['status'] == 'PAUSED'
    review = stopped['goal_review']
    assert (review['step'], review['kind'], review['total'], review['missing']) == ('match', 'match_once', 4, 1)
    assert stopped['nodes']['publish'] == 'BLOCKED' and 'match' not in stopped['outputs']
    assert stopped['outputs']['todo'] == report['outputs']['todo']
    assert stopped['runtime']['model_calls'] == len(reader.requests) == 1
    assert not (work / '待交作业用时.csv').exists()


@pytest.mark.parametrize('count', [0, 33])
def test_an_empty_or_oversize_candidate_set_is_not_guessed_or_truncated(tmp_path, count):
    columns = ['标题'] + [f'候选{i}' for i in range(count)]
    values = ['作业甲'] + ['待提交'] * count
    source = ','.join(columns) + '\n' + ','.join(values) + '\n'
    reader = ScriptedModel()
    _, stopped, _ = begin(tmp_path, source=source, reader=reader, authorized=True)
    assert stopped['failure']['code'] == 'MATERIAL_DISPATCH_UNAVAILABLE'
    assert not stopped.get('plan_decision') and not stopped['outputs'] and not reader.requests


def test_exact_match_with_zero_rows_is_still_a_local_result(tmp_path):
    reader = ScriptedModel()
    _, report, _ = begin(tmp_path, source='审核状态,其他列\n已提交,待提交\n', reader=reader, authorized=True)
    assert output_rows(report) == [] and not reader.requests


def test_same_saved_plan_routes_each_new_file_after_the_upstream_read(tmp_path):
    """No pre-run schema inspection, graph rewrite or reused choice from a previous run."""
    work = tmp_path / 'project'
    work.mkdir()
    data = graph(work, EXACT).model_dump(mode='json')
    data['nodes'][0]['inputs']['orders'].pop('value')
    data['nodes'].insert(0, {'id': 'read', 'tool': 'file.inspect', 'inputs': {'path': 'source.csv'}})
    data['bindings'] = [{'source': {'node': 'read', 'output': 'path'},
                         'target': {'node': 'screen', 'input': 'orders'}}]
    saved = validate_purpose_editor(data)
    original = saved.canonical_json
    runs = []
    for source, route, expected_calls in (
        (EXACT, 'local', 0), (AMBIGUOUS, 'agent', 1), ('标题,进度\n甲记录,待提交\n', 'human', 0),
    ):
        write_source(work, 'source.csv', source)
        reader = ScriptedModel()
        report, folder = runner.run_workflow(saved, work, tmp_path / 'runs',
                                             content_gateway=reader, content_authorized=True)
        assert len(reader.requests) == expected_calls
        if route != 'local':
            assert report['status'] == 'NEEDS_REVIEW'
            assert report['plan_decision']['evidence_sha256'] == report['outputs']['read']['sha256']
            report = choose(folder, report, '1', reader=reader)
        assert saved.canonical_json == original
        assert output_rows(report)[0]['标题'] == '甲记录'
        assert receipt(report)['route'] == route
        assert report['runtime']['model_calls'] == len(reader.requests) == expected_calls
        runs.append(report)
    assert len({run['version'] for run in runs}) == 1
    assert len({run['run_id'] for run in runs}) == 3


def test_only_one_safe_candidate_needs_no_model_and_still_requires_a_choice(tmp_path):
    reader = ScriptedModel()
    _, report, folder = begin(tmp_path, source='标题,进度,token=hidden\n甲,待提交,待提交\n', reader=reader, authorized=True)
    assert report['status'] == 'NEEDS_REVIEW' and not reader.requests
    assert report['plan_decision']['option_labels'] == {'1': '进度'}
    assert 'hidden' not in json.dumps(report['plan_decision'])
    assert receipt(choose(folder, report, '1', reader=reader))['route'] == 'human'


def test_only_explicitly_declared_optional_agents_can_run_locally(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    payload = graph(work, EXACT).model_dump(mode='json')
    agent = payload['nodes'][0]['agent']
    payload['nodes'].append({**payload['nodes'][0], 'id': 'other', 'agent': {'tools': agent['tools']}})
    reader = ScriptedModel()
    with pytest.raises(Denied):
        runner.run_workflow(validate_purpose_editor(payload), work, tmp_path / 'runs', content_gateway=reader)
    assert not reader.requests


def test_model_cannot_submit_a_column_outside_the_candidates(tmp_path):
    reader = ScriptedModel('unbound')
    _, stopped, _ = begin(tmp_path, reader=reader, authorized=True)
    assert not stopped['outputs'] and not stopped.get('plan_decision')
    assert stopped['failure']['code'] == 'MODEL_RESPONSE_UNUSABLE'
    assert stopped['runtime']['model_calls'] == len(reader.requests) == 1


@pytest.mark.parametrize('review_changes', [False, True])
def test_two_ambiguous_branches_share_one_request_without_replaying_or_swapping_choices(tmp_path, review_changes):
    work = tmp_path / 'project'
    work.mkdir()
    body = graph(work).model_dump(mode='json')
    body['nodes'].append({**body['nodes'][0], 'id': 'other'})
    reader = ScriptedModel()
    first, folder = runner.run_workflow(
        validate_purpose_editor(body), work, tmp_path / 'runs', content_gateway=reader, content_authorized=True,
        options=RunOptions(budget=Budget(max_model_calls=1)), review_plan_changes=review_changes)
    one = first['plan_decision']['node_id']
    two = 'other' if one == 'screen' else 'screen'
    # Direct execution defers the first choice and reaches the second branch.
    # With a review gate the first choice is surfaced immediately. In both modes
    # the only AI call belongs to the same execution identity.
    assert one == ('screen' if review_changes else 'other')
    assert first['plan_decision'].get('recommended') == ('2' if one == 'screen' else None)
    assert first['nodes'][one] == 'NEEDS_REVIEW'
    if not review_changes:
        deferred = first['business_agents'][two]['steps'][two]
        assert first['nodes'][two] == deferred['status'] == deferred['decision']['status'] == 'WAITING_CHOICE'
    assert len(reader.requests) == 1
    second = choose(folder, first, '1', reader=reader)
    assert second['plan_decision']['node_id'] == two
    assert second['plan_decision'].get('recommended') == ('2' if two == 'screen' else None)
    assert second['plan_decision']['revision'] == 1
    assert second['nodes'][one] == 'SUCCEEDED'
    with pytest.raises(Conflict):
        choose(folder, first, '2', reader=reader)
    done = choose(folder, second, '2', reader=reader)
    assert done['status'] == 'SUCCEEDED'
    assert len(reader.requests) == done['runtime']['model_calls'] == 1
    for step, expected in ((one, '交付进度'), (two, '审核意见')):
        entry = done['business_agents'][step]['steps'][step]
        assert entry['calls'] == 1 and entry['decision']['dispatch']['choice'] == expected
        assert entry['decision']['dispatch']['route'] == ('agent' if step == 'screen' else 'human')
        assert entry['model_calls'] == int(step == 'screen')


def test_dispatch_rule_and_tools_are_operator_owned(tmp_path):
    step = graph(tmp_path).nodes[0]
    data = step.model_dump(mode='json')
    for change in ({'tools': ['data.transform', 'json.select']}, {'max_model_calls': 2},
                   {'max_tool_calls': 2}, {'dispatch': {'kind': 'selection', 'path': ['active']}}):
        with pytest.raises(ValidationError):
            ContentAgentSpec.model_validate({**data['agent'], **change})
    with pytest.raises(PlanningResponseInvalid):
        decode_planning_response({'workflow': {'nodes': [data]}}, expansion=False)
    regenerated = step.model_copy(update={'agent': None, 'instruction': '直接发送整份文件'})
    restored = preserve_goal_checks(PurposeSubflow(nodes=(step,)), PurposeSubflow(nodes=(regenerated,)))
    assert restored.nodes == (step,)


def test_web_optional_grant_rejects_partial_model_authority_and_works_without_a_key(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    reader = ScriptedModel()
    reader.settings.api_key = ''
    workflow = graph(work, EXACT).model_dump(mode='json')
    with TestClient(create_app(tmp_path / 'root', work, purpose_mode=True, content_gateway=reader),
                    base_url='http://127.0.0.1:8765') as client:
        client.headers.update({'X-FlowCraft-Session': client.get('/api/bootstrap').json()['session_token'],
                               'X-FlowCraft-Local': '1'})
        saved = client.post('/api/workspace/workflows/create', json={
            'name': workflow['name'], 'directory': '', 'workflow': workflow}).json()
        selected = {'workflow_file': {key: saved[key] for key in ('path','workflow_id','revision')}}
        checked = client.post('/api/validate', json=selected).json()
        grant = checked['content_processing']
        assert grant['optional'] and not grant['configured']
        assert grant['requests'][0]['agent']['dispatch']['column'] == '审核状态'
        request = {**selected, 'version': checked['version']}

        def admit(**fields):
            return client.post('/api/runs', json={**request, 'request_id': str(uuid4()), **fields})

        assert admit(content_model=MODEL, content_scope=grant['scope']).status_code == 403
        assert admit(allow_model_content=True, content_model=MODEL, content_scope='0'*64).status_code == 403
        assert admit(allow_model_content=True, content_model=MODEL, content_scope=grant['scope']).status_code == 422
        assert admit().status_code == 202
    assert not reader.requests


def test_live_status_does_not_show_a_waiting_branch_as_a_second_running_worker(tmp_path):
    work = tmp_path / 'project'
    work.mkdir()
    workflow = graph(work).model_dump(mode='json')
    workflow['nodes'].append({**workflow['nodes'][0], 'id': 'other'})
    reached, release = Event(), Event()

    class WaitOnSecondRecommendation(ScriptedModel):
        def complete_json(self, *args, **kwargs):
            if self.requests:
                reached.set()
                assert release.wait(20)
            return super().complete_json(*args, **kwargs)

    reader = WaitOnSecondRecommendation()
    with TestClient(create_app(tmp_path / 'root', work, purpose_mode=True, content_gateway=reader),
                    base_url='http://127.0.0.1:8765') as client:
        client.headers.update({'X-FlowCraft-Session': client.get('/api/bootstrap').json()['session_token'],
                               'X-FlowCraft-Local': '1'})
        saved = client.post('/api/workspace/workflows/create', json={
            'name': workflow['name'], 'directory': '', 'workflow': workflow}).json()
        selected = {'workflow_file': {key: saved[key] for key in ('path', 'workflow_id', 'revision')}}
        checked = client.post('/api/validate', json=selected).json()
        accepted = client.post('/api/runs', json={**selected, 'version': checked['version'],
            'request_id': str(uuid4()), 'allow_model_content': True, 'content_model': MODEL,
            'content_scope': checked['content_processing']['scope'], 'review_plan_changes': False})
        assert accepted.status_code == 202
        try:
            assert reached.wait(20)
            live = client.get('/api/runs/' + accepted.json()['run_id']).json()
            assert live['status'] == 'RUNNING'
            assert live['nodes'] == {'screen': 'WAITING_CHOICE', 'other': 'RUNNING'}
            entry = live['business_agents']['screen']['steps']['screen']
            assert entry['status'] == entry['decision']['status'] == 'WAITING_CHOICE'
        finally:
            release.set()
