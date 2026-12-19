"""Local run control preserves a manually paused run across server restarts."""
from contextlib import contextmanager
import json
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
import uuid

from fastapi.testclient import TestClient
import pytest

from flowcraft.web.server import create_app, history_review_kind
from flowcraft.workflows import runner


FILES = '/api/workspace/workflows'
RUNS = '/api/runs'


@pytest.mark.parametrize(('status', 'details', 'expected'), [
    ('NEEDS_REVIEW', {'plan_decision': {'options': [{}, {}]}}, 'plan_choice'),
    ('NEEDS_REVIEW', {'plan_decision': {'kind': 'browser_archive', 'options': [{}, {}]}}, 'plan_review'),
    ('NEEDS_REVIEW', {'plan_decision': {'kind': 'browser_page'}}, 'page_choice'),
    ('NEEDS_REVIEW', {'plan_decision': {'kind': 'chart_type'}}, 'chart_choice'),
    ('NEEDS_REVIEW', {'plan_decision': {'options': [{}]}}, 'plan_review'),
    ('NEEDS_REVIEW', {}, 'result_review'),
    ('PAUSED', {'error_type': 'ReplayBlocked'}, 'result_review'),
    ('FAILED', {'failure': {'code': 'NEEDS_REVIEW'}}, 'result_review'),
    ('INTERRUPTED', {'failure': None}, None),
    ('RUNNING', {'plan_decision': {'options': [{}, {}]}}, None),
    ('NEEDS_REVIEW', {'format_retired': True}, None),
    ('PAUSED', {'paused_before': 'save'}, None),
])
def test_history_review_kind(status, details, expected):
    assert history_review_kind({'status': status, **details}) == expected


def test_business_review_is_durable_and_cannot_be_resumed_without_a_current_preview(project):
    root, workspace = project
    content = b'state,amount\nopen,16\nclosed,1\nopen,2\n'
    (workspace / 'items.csv').write_bytes(content)
    workflow = {
        'schema_version': 5, 'name': 'Scoped review',
        'nodes': [{'id': 'eligible', 'tool': 'data.transform',
                   'goal_checks': [{'kind': 'filter_eq', 'column': 'state', 'value': 'open'}],
                   'inputs': {'source': {'path':'items.csv','sha256':sha256(content).hexdigest()},
                              'target': 'eligible.json',
                              'rules': json.dumps({'where':[{'column':'state','op':'eq','value':'closed'}]})}}],
        'deliverables': [{'name':'checked','source':{'node':'eligible','output':'path'}}],
    }
    with workbench(root, workspace) as client:
        created = client.post(f'{FILES}/create',json={'name':workflow['name'],'directory':'','workflow':workflow})
        assert created.status_code == 201, created.text
        saved = created.json()
        path = workspace / saved['path']
        original = path.read_bytes()
        body = {'workflow_file':{k:saved[k] for k in ('path','workflow_id','revision')},
                'version':saved['version'],'request_id':str(uuid.uuid4())}
        admitted = client.post(RUNS,json=body)
        assert admitted.status_code == 202, admitted.text
        url = f"{RUNS}/{admitted.json()['run_id']}"
        before = wait_for(client,url,'PAUSED')
        assert history_review_kind(before) == 'goal_review'
        assert before['goal_review']['before'] == '保留 1 行'
        assert before['goal_review']['after'] == '保留 2 行'
        assert not (workspace / 'eligible.json').exists()
    with workbench(root, workspace) as client:
        pause = client.get(url).json()
        assert pause['goal_review'] == before['goal_review']
        assert pause['checkpoint_id'] == before['checkpoint_id']
        keys = {k:pause[k] for k in ('version','checkpoint_id')}
        assert client.post(url+'/resume',json={**keys,'request_id':str(uuid.uuid4())}).status_code == 409
        edit = {**keys,'workflow':pause['purpose_document'],'layout':{'positions':{}}}
        preview = client.post(url+'/paused-edit/preview',json=edit).json()
        assert preview['goal_reviews'] == [before['goal_review']]
        submitted = {**edit,'preview_digest':preview['preview_digest'],'request_id':str(uuid.uuid4())}
        assert client.post(url+'/paused-edit',json=submitted).status_code == 409
        edit['workflow']['nodes'][0]['inputs'].update(pause['goal_review']['patch'])
        checked = client.post(url+'/paused-edit/preview',json=edit).json()
        assert not checked['goal_reviews']
        assert checked['preview_digest'] != preview['preview_digest']
        applied = client.post(url+'/paused-edit',json={
            **edit,'preview_digest':checked['preview_digest'],'request_id':str(uuid.uuid4())})
        assert applied.status_code == 200, applied.text
        assert not (workspace / 'eligible.json').exists()
        start = client.post(url+'/resume',json={
            **keys,'checkpoint_id':applied.json()['checkpoint_id'],'request_id':str(uuid.uuid4())})
        assert start.status_code == 202, start.text
        final = wait_for(client,url,'SUCCEEDED')
        assert 'goal_review' not in final
        assert final['task_progress']['verified'] == 2 and final['runtime']['model_calls'] == 0
    assert path.read_bytes() == original
    assert [row['amount'] for row in json.loads((workspace/'eligible.json').read_bytes())['records']] == ['16','2']


@contextmanager
def workbench(root, workspace):
    with TestClient(create_app(root, workspace, purpose_mode=True), base_url='http://127.0.0.1:8765') as client:
        token = client.get('/api/bootstrap').json()['session_token']
        client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': token})
        yield client


@pytest.fixture
def project(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'source.txt').write_text('Source', encoding='utf-8')
    return tmp_path / 'server', workspace


def wait_for(client, run_url, status):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        response = client.get(run_url)
        assert response.status_code == 200, response.text
        job = response.json()
        if job['status'] == status:
            return job
        sleep(0.05)
    pytest.fail(f"Expected {status}, got {job['status']}: {job.get('failure')}")


def start_and_pause(client, monkeypatch):
    workflow = {
        'schema_version': 5, 'name': 'Prepared report',
        'nodes': [
            {'id': 'inspect', 'tool': 'file.inspect', 'inputs': {'path': 'source.txt'}},
            {'id': 'publish', 'tool': 'text.write', 'inputs': {'body': 'Draft', 'target': 'report.txt'}},
            {'id': 'audit', 'tool': 'file.inspect', 'inputs': {'path': 'source.txt'}},
        ],
        'order': [{'source': 'inspect', 'target': 'publish'}, {'source': 'publish', 'target': 'audit'}],
    }
    response = client.post(f'{FILES}/create', json={'name': workflow['name'], 'directory': '', 'workflow': workflow})
    assert response.status_code == 201, response.text
    saved = response.json()
    entering, release = Event(), Event()
    read_artifact = runner.read_artifact

    def inspect_first(*args, **kwargs):
        if not entering.is_set():
            entering.set()
            assert release.wait(15)
        return read_artifact(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(runner, 'read_artifact', inspect_first)
        reference = {key: saved[key] for key in ('path', 'workflow_id', 'revision')}
        start = {'workflow_file': reference, 'version': saved['version'], 'request_id': str(uuid.uuid4())}
        response = client.post(RUNS, json=start)
        assert response.status_code == 202, response.text
        started = response.json()
        run_url = f"{RUNS}/{started['run_id']}"
        body = {'version': started['version'], 'request_id': str(uuid.uuid4())}
        try:
            assert entering.wait(10)
            assert client.post(f'{run_url}/pause', json=body, headers={'X-FlowCraft-Session': ''}).status_code == 403
            assert client.post(f'{run_url}/pause', json=body, headers={'Origin': 'https://other.invalid'}).status_code == 403
            assert client.post(f'{run_url}/pause', json={**body, 'version': '0' * 64}).status_code == 409
            assert client.get(run_url).json()['status'] == 'RUNNING'
            response = client.post(f'{run_url}/pause', json=body)
            assert response.status_code == 202, response.text
            assert response.json() == {'run_id': started['run_id'], 'status': 'PAUSING'}
            assert client.post(f'{run_url}/pause', json=body).json() == response.json()
            assert client.get(run_url).json()['status'] == 'PAUSING'
            history, = client.get(RUNS, params={'workflow_id': saved['workflow_id']}).json()
            assert history['status'] == 'PAUSING'
        finally:
            release.set()
        paused = wait_for(client, run_url, 'PAUSED')
    assert paused['checkpoint_id']
    assert paused['nodes'] == {'inspect': 'SUCCEEDED', 'publish': 'PENDING', 'audit': 'BLOCKED'}
    assert paused['next_nodes'] == ['publish']
    assert set(paused['outputs']) == {'inspect'}
    return saved, start, paused, run_url, body


def test_reopen_paused_run_preview_edit_and_resume_same_checkpoint_thread(project, monkeypatch):
    root, workspace = project
    with workbench(root, workspace) as client:
        saved, start, paused, run_url, pause_body = start_and_pause(client, monkeypatch)
        old_session = client.headers['X-FlowCraft-Session']
    assert not (workspace / 'report.txt').exists()

    with workbench(root, workspace) as client:
        assert client.get(run_url, headers={'X-FlowCraft-Session': old_session}).status_code == 403
        history, = client.get(RUNS, params={'workflow_id': saved['workflow_id']}).json()
        assert history['run_id'] == paused['run_id'] and history['status'] == 'PAUSED'
        opened = client.get(FILES, params={'path': saved['path']}).json()
        assert opened['active_run'] == {'run_id': paused['run_id'], 'status': 'PAUSED'}
        assert client.post(RUNS, json={**start, 'request_id': str(uuid.uuid4())}).status_code == 409
        update = {key: saved[key] for key in ('path', 'workflow_id', 'revision', 'workflow', 'layout')}
        assert client.post(f'{FILES}/update', json=update).status_code == 409
        original = (workspace / saved['path']).read_bytes()
        current = client.get(run_url).json()
        assert current['checkpoint_id'] == paused['checkpoint_id']

        revised = current['purpose_document']
        revised['nodes'][1]['inputs']['body'] = 'Revised report'
        layout = {'positions': {'inspect': {'x': 20, 'y': 50}}}
        edit = {**{key: current[key] for key in ('version', 'checkpoint_id')}, 'workflow': revised, 'layout': layout}
        preview = f'{run_url}/paused-edit/preview'
        apply = f'{run_url}/paused-edit'
        assert client.post(preview, json=edit, headers={'X-FlowCraft-Session': ''}).status_code == 403
        response = client.post(preview, json=edit)
        assert response.status_code == 200, response.text
        impact = response.json()
        assert impact['retained_steps'] == ['inspect'] and impact['invalidated_steps'] == []
        assert set(impact['pending_steps']) == {'publish', 'audit'}
        assert impact['purpose_trace']['steps']['publish']['node'] == 'publish'
        assert client.get(run_url).json()['checkpoint_id'] == paused['checkpoint_id']

        commit = {**edit, 'request_id': str(uuid.uuid4()), 'preview_digest': impact['preview_digest']}
        assert client.post(apply, json=commit, headers={'X-FlowCraft-Session': ''}).status_code == 403
        rejected = client.post(apply, json={**commit, 'preview_digest': '0' * 64})
        assert rejected.status_code == 409
        assert rejected.json()['failure']['message'] == rejected.json()['detail']
        response = client.post(apply, json=commit)
        assert response.status_code == 200, response.text
        applied = response.json()
        assert applied['run_id'] == paused['run_id'] and applied['status'] == 'PAUSED'
        assert applied['version'] == paused['version'] and applied['checkpoint_id'] != paused['checkpoint_id']
        assert client.post(apply, json=commit).json() == applied
        assert client.post(apply, json={**commit, 'preview_digest': '0' * 64}).status_code == 409
        assert (workspace / saved['path']).read_bytes() == original
        stale = {'version': paused['version'], 'checkpoint_id': paused['checkpoint_id'], 'request_id': str(uuid.uuid4())}
        assert client.post(f'{run_url}/resume', json=stale).status_code == 409

    with workbench(root, workspace) as client:
        current = client.get(run_url).json()
        assert current['status'] == 'PAUSED' and current['checkpoint_id'] == applied['checkpoint_id']
        assert current['editing_layout']['positions'] == layout['positions']
        assert current['purpose_document']['nodes'][1]['inputs']['body'] == 'Revised report'
        assert current['outputs'] == paused['outputs']

        publishing, release = Event(), Event()
        execute = runner.TaskTools.execute

        def hold_publication(self, node, tool, arguments, **kwargs):
            if node == 'publish':
                publishing.set()
                assert release.wait(15)
            return execute(self, node, tool, arguments, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(runner.TaskTools, 'execute', hold_publication)
            resume = {**stale, 'checkpoint_id': current['checkpoint_id']}
            try:
                response = client.post(f'{run_url}/resume', json=resume)
                assert response.status_code == 202, response.text
                assert response.json()['run_id'] == paused['run_id'] and publishing.wait(10)
                assert client.get(run_url).json()['status'] == 'RUNNING'
                assert client.post(f'{run_url}/pause', json=pause_body).json()['status'] == 'RUNNING'
            finally:
                release.set()
            succeeded = wait_for(client, run_url, 'SUCCEEDED')
        assert succeeded['outputs']['inspect'] == paused['outputs']['inspect']
        assert client.get(FILES, params={'path': saved['path']}).json()['active_run'] is None

    assert (workspace / 'report.txt').read_text(encoding='utf-8') == 'Revised report'
    events = root / '.runtime' / 'workflows' / paused['run_id'] / 'events.jsonl'
    started = [item['node'] for line in events.read_text(encoding='utf-8').splitlines()
               if (item := json.loads(line))['kind'] == 'node_started']
    assert started == ['inspect', 'publish', 'audit']


def test_cancelling_a_reopened_pause_removes_its_file_lock_and_blocks_resume(project, monkeypatch):
    root, workspace = project
    with workbench(root, workspace) as client:
        saved, _, paused, run_url, _ = start_and_pause(client, monkeypatch)
    with workbench(root, workspace) as client:
        response = client.post(f'{run_url}/cancel', json={'version': paused['version']})
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'CANCELLED'
    with workbench(root, workspace) as client:
        assert client.get(run_url).json()['status'] == 'CANCELLED'
        assert client.get(FILES, params={'path': saved['path']}).json()['active_run'] is None
        resume = {**{key: paused[key] for key in ('version', 'checkpoint_id')}, 'request_id': str(uuid.uuid4())}
        assert client.post(f'{run_url}/resume', json=resume).status_code == 409
    assert not (workspace / 'report.txt').exists()
