"""Responsibilities and handoffs remain tied to the admitted graph."""

import json
from hashlib import sha256

import pytest

from flowcraft.workflows import runner
from flowcraft.workflows.purpose.definition import validate_purpose_editor
from scripts import accept_agent_handoffs as study


def test_paid_step_boundaries_and_handoffs_survive_a_downstream_review(tmp_path):
    work, reader, report, folder = study.begin(tmp_path, minutes='时长')
    assert report['status'] == 'NEEDS_REVIEW'
    assert sorted(reader.requests) == ['assignments', 'courses']
    before = report['business_agents']
    assert before['combine']['ready_inputs'] == {
        'source': {'node': 'assignments', 'output': 'path'},
        'second_source': {'node': 'courses', 'output': 'path'},
    }
    assert not before['export']['ready_inputs']
    assert before['export']['waiting_inputs'] == {'source': {'node': 'sum', 'output': 'path'}}
    assert before['export']['steps']['export']['calls'] == 0
    assert not (work / '用时.csv').exists()
    fresh = study.OfflineReader()
    after, _ = runner.resume_workflow(
        folder,
        expected_version=report['version'],
        expected_checkpoint=report['checkpoint_id'],
        expected_plan_revision=0,
        plan_choice='预计分钟',
        content_gateway=fresh,
    )
    study.verify(work, after)
    assert fresh.requests == []
    agents = after['business_agents']
    assert not agents['export']['waiting_inputs']
    assert agents['export']['ready_inputs'] == before['export']['waiting_inputs']
    for name in ('assignments', 'courses'):
        assert agents[name] == before[name]
        step = agents[name]['steps'][name]
        assert step['calls'] == step['model_calls'] == 1
        assert step['decision']['status'] == 'SUCCEEDED'
        assert step['decision']['output']['sha256'] == agents[name]['outputs']['path']['sha256']


@pytest.mark.parametrize('wrong_field', ['material', 'tool'])
def test_specialist_cannot_borrow_another_branch_authority(tmp_path, wrong_field):
    class Crossed(study.OfflineReader):
        def complete_json(self, prompt, **kwargs):
            response, usage = super().complete_json(prompt, **kwargs)
            decision = response['decision']
            if decision['material'] == 'assignments':
                decision[wrong_field] = 'courses' if wrong_field == 'material' else 'json.select'
            return response, usage

    work = tmp_path / 'project'
    work.mkdir()
    doc = study.document(work, minutes='预计分钟')
    report, folder = runner.run_workflow(
        doc, work, tmp_path / 'runs', content_authorized=True, content_gateway=Crossed()
    )
    assert report['failure']['code'] == 'AGENT_TOOL_AUTHORIZATION'
    assert 'combine' not in study.started(folder)
    assert 'source' in report['business_agents']['combine']['waiting_inputs']
    assert not (work / '用时.csv').exists()


@pytest.mark.parametrize('aggregate', [True, False])
def test_correct_owner_for_inserted_or_replaced_operation(tmp_path, aggregate):
    work = tmp_path / 'project'
    work.mkdir()
    data = json.dumps({'table': {'columns': ['id'], 'records': [{'id': 7}]}}).encode()
    (work / 'data.json').write_bytes(data)
    inputs = {'source': {'path': 'data.json', 'sha256': sha256(data).hexdigest()}, 'target': 'table.json'}
    if aggregate:
        inputs['rules'] = json.dumps({'group': {'measures': [{'operation': 'count', 'name': 'total'}]}})
    doc = validate_purpose_editor(
        {
            'schema_version': 5,
            'name': 'Review table',
            'nodes': [{'id': 'data', 'tool': 'data.transform', 'inputs': inputs}],
        }
    )
    before, folder = runner.run_workflow(doc, work, tmp_path / 'runs', review_plan_changes=True)
    after, _ = runner.resume_workflow(
        folder,
        expected_version=before['version'],
        expected_checkpoint=before['checkpoint_id'],
        expected_plan_revision=0,
        plan_choice='/table',
    )
    assert after['status'] == 'SUCCEEDED', after.get('failure')
    assert before['purpose_workflow'] == after['purpose_workflow']
    steps = after['business_agents']['data']['steps']
    assert all(s['status'] == 'SUCCEEDED' for s in steps.values())
    if aggregate:
        (extra,) = after['plan_revisions'][0]['added_steps']
        assert list(steps) == [extra, 'data'] and steps[extra]['calls'] == 1
        assert steps[extra]['tool'] == 'json.select' and steps['data']['tool'] == 'data.transform'
    else:
        assert list(steps) == ['data'] and steps['data']['tool'] == 'json.select'
