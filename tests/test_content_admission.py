from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
from threading import Event
import time
import uuid

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from flowcraft.cli import main
from flowcraft.execution.action_ledger import Ledger
from flowcraft.execution.control import Budget, RunOptions, RuntimeControl
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked
from flowcraft.models.gateway import ModelSettings, OpenAIGateway
from flowcraft.web.server import create_app
from flowcraft.workflows.nodes import browser as browser_nodes
from flowcraft.workflows.purpose.definition import PurposeWorkflowSpec
from flowcraft.workflows.runner import decide_workflow, resume_workflow, run_workflow, workflow_status
from openai_fixtures import completed_content, sse_event, sse_response


MODEL = 'content-admission-test'
SOURCE = 'Synthetic source. A permit now needs two signatures.'
RESULT = {'changes': ['Two signatures are now required.']}


def document(workspace):
    content = SOURCE.encode()
    (workspace / 'notice.txt').write_bytes(content)
    return {
        'schema_version': 5, 'name': 'Permit changes',
        'nodes': [{'id': 'extract', 'kind': 'content', 'instruction': 'Extract the change.',
                   'inputs': {'notice': {'kind': 'text', 'value': {
                       'path': 'notice.txt', 'sha256': sha256(content).hexdigest()}}},
                   'output': {'kind': 'json', 'required_fields': ['changes']}}],
        'deliverables': [{'name': 'Changes', 'source': {'node': 'extract', 'output': 'path'}}],
    }


def content_gateway(calls, *, model=MODEL, timed_out=False, before_terminal=None):
    def complete(request):
        calls.append(json.loads(request.content))
        if timed_out:
            raise httpx.ReadTimeout('simulated uncertain request', request=request)
        # The runtime requests an envelope that it unwraps into its JSON artifact.
        return completed_content({'result': RESULT}, model=model, before_terminal=before_terminal,
                                 tokens={'input_tokens': 120, 'output_tokens': 30, 'total_tokens': 150})

    return OpenAIGateway(ModelSettings('simulated-test-key', model, role='content'), httpx.MockTransport(complete))


@pytest.mark.parametrize('mentioned', [True, False])
def test_verified_reference_links_a_filename_to_its_label_without_revealing_new_paths(tmp_path, mentioned):
    workspace = tmp_path / 'project'
    workspace.mkdir()
    incoming = workspace / 'private-directory'
    incoming.mkdir()
    (incoming / '反馈.txt').write_text(SOURCE, encoding='utf-8')
    instruction = '提取反馈.txt中的变化' if mentioned else '提取变化'
    workflow = PurposeWorkflowSpec.model_validate({
        'schema_version': 5, 'name': '反馈分析',
        'nodes': [{'id': 'find', 'tool': 'file.find',
                   'inputs': {'directory': 'private-directory', 'pattern': '反馈.txt'}},
                  {'id': 'review', 'kind': 'content', 'instruction': instruction,
                   'inputs': {'comments': {'kind': 'text', 'label': '学生反馈原文'}},
                   'output': {'kind': 'json', 'required_fields': ['changes']}}],
        'bindings': [{'source': {'node': 'find', 'output': 'path'}, 'target': {'node': 'review', 'input': 'comments'}}],
        'deliverables': [{'name': '摘要', 'source': {'node': 'review', 'output': 'path'}}],
    })
    calls = []
    report, _ = run_workflow(workflow, workspace, tmp_path / 'runs', content_authorized=True,
                             content_gateway=content_gateway(calls))
    assert report['status'] == 'SUCCEEDED' and len(calls) == 1
    outgoing = calls[0]['input']
    block = json.loads(outgoing[1]['content'][0]['text'])['materials']['comments']
    assert block['label'] == '学生反馈原文' and block['content'] == SOURCE
    request = json.loads(outgoing[-1]['content'][-1]['text'])
    assert request['instruction'] == instruction
    assert request.get('verified_references') == ({'comments': '反馈.txt'} if mentioned else None)
    payload = json.dumps(outgoing, ensure_ascii=False)
    assert 'private-directory' not in payload
    assert ('反馈.txt' in payload) == mentioned


def test_ambiguous_or_managed_names_are_not_confirmed_as_operator_sources():
    from flowcraft.workflows.nodes.content import _verified_references

    evidence = {'a': {'path': 'first/notes.txt', 'kind': 'text'},
                'b': {'path': 'second/NOTES.txt', 'kind': 'text'},
                'c': {'path': '.flowcraft-artifacts/run/report.txt', 'kind': 'text'},
                'd': {'path': 'export.txt', 'kind': 'text', 'upstream': {'tool': 'text.write'}},
                'e': {'path': 'memo.txt', 'kind': 'text'}}
    assert not _verified_references('Compare notes.txt, report.txt, export.txt and old_memo.txt', evidence)


def test_saved_web_run_requires_current_session_revision_and_content_model(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    root = tmp_path / 'root'
    calls = []
    graph = document(workspace)
    generating, finish = Event(), Event()

    def before_terminal():
        generating.set()
        assert finish.wait(timeout=10)

    gateway = content_gateway(calls, before_terminal=before_terminal)
    with TestClient(create_app(root, workspace, purpose_mode=True, content_gateway=gateway),
                    base_url='http://127.0.0.1:8765') as client:
        session = client.get('/api/bootstrap').json()['session_token']
        client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': session})
        created = client.post('/api/workspace/workflows/create',
                              json={'name': graph['name'], 'directory': '', 'workflow': graph})
        assert created.status_code == 201, created.json()
        saved = created.json()
        ref = {key: saved[key] for key in ('path', 'workflow_id', 'revision')}
        selected = {'workflow_file': ref}
        checked = client.post('/api/validate', json=selected)
        assert checked.status_code == 200, checked.json()
        assert checked.json()['content_processing'] == {'model': MODEL, 'steps': ['extract']}

        request = {**selected, 'version': checked.json()['version'], 'request_id': str(uuid.uuid4())}
        rejected = client.post('/api/runs', json=request)
        assert rejected.status_code == 403
        assert rejected.json()['failure']['code'] == 'MODEL_CONTENT_AUTHORIZATION'
        authorized = {**request, 'allow_model_content': True, 'content_model': MODEL}
        assert client.post('/api/runs', json={**authorized, 'content_model': 'another-model'}).status_code == 403
        assert client.post('/api/runs', json=authorized, headers={'X-FlowCraft-Session': ''}).status_code == 403
        assert client.post('/api/runs', json={**authorized, 'version': '0' * 64}).status_code == 409
        assert not calls
        accepted = client.post('/api/runs', json=authorized)
        assert accepted.status_code == 202, accepted.json()
        run_id = accepted.json()['run_id']
        try:
            assert generating.wait(timeout=10)
            live = client.get(f'/api/runs/{run_id}').json()
            assert live['status'] == 'RUNNING' and live['content_model_progress'] == 'generating'
            assert 'extract' not in live['outputs'] and '{"result":' not in str(live)
            assert client.post('/api/runs', json=authorized).json()['run_id'] == run_id
        finally:
            finish.set()

    run_dir = root / '.runtime' / 'workflows' / run_id
    report = workflow_status(run_dir)
    assert report['status'] == 'SUCCEEDED', report
    assert report['content_processing'] == {'model': MODEL, 'steps': ['extract']}
    assert report['runtime']['model_calls'] == len(calls) == 1
    assert calls[0]['stream'] is True and calls[0]['model'] == MODEL and 'tools' not in calls[0]
    assert SOURCE in calls[0]['input'][1]['content'][0]['text']
    assert json.loads((workspace / report['outputs']['extract']['path']).read_bytes()) == RESULT


def test_web_image_selection_preview_and_scope_are_bound_before_dispatch(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    root = tmp_path / 'root'
    calls = []
    source = workspace / 'signed-notice.jpg'
    Image.new('RGB', (31, 19), 'orange').save(source)
    image = source.read_bytes()
    (workspace / 'invalid.png').write_text('This is a regular text file.', encoding='utf-8')
    selection = {'path': source.name, 'sha256': sha256(image).hexdigest()}
    graph = document(workspace)
    graph['nodes'][0]['inputs']['photo'] = {'kind': 'image', 'label': 'Signed notice', 'value': selection}
    with TestClient(create_app(root, workspace, purpose_mode=True, content_gateway=content_gateway(calls)),
                    base_url='http://127.0.0.1:8765') as client:
        session = client.get('/api/bootstrap').json()['session_token']
        client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': session})
        selected = client.get('/api/workspace/file-reference', params={'path': source.name, 'kind': 'image'})
        assert selected.json() == selection
        rejected = client.get('/api/workspace/file-reference', params={'path': 'invalid.png', 'kind': 'image'})
        assert rejected.status_code == 422 and rejected.json()['failure']['code'] == 'CONTENT_IMAGE_FORMAT'
        preview = client.get('/api/workspace/image-preview', params=selection)
        assert preview.content == image and preview.headers['content-type'] == 'image/jpeg'
        assert client.get('/api/workspace/image-preview', params=selection,
                          headers={'X-FlowCraft-Session': ''}).status_code == 403
        assert client.get('/api/workspace/image-preview', params={**selection, 'sha256': '0' * 64}).status_code == 409

        created = client.post('/api/workspace/workflows/create',
                              json={'name': graph['name'], 'directory': '', 'workflow': graph})
        assert created.status_code == 201, created.json()
        selected = {'workflow_file': {key: created.json()[key] for key in ('path', 'workflow_id', 'revision')}}
        checked = client.post('/api/validate', json=selected)
        assert checked.status_code == 200, checked.json()
        grant = checked.json()['content_processing']
        request, = grant['requests']
        assert request['instruction'] == graph['nodes'][0]['instruction']
        assert request['materials'][1] == {
            'name': 'photo', 'label': 'Signed notice', 'kind': 'image', 'workspace_path': source.name,
            'filename': source.name, 'mime_types': ['image/jpeg'],
        }
        admission = {**selected, 'version': checked.json()['version'], 'request_id': str(uuid.uuid4()),
                     'allow_model_content': True, 'content_model': MODEL}
        assert client.post('/api/runs', json=admission).status_code == 403
        assert client.post('/api/runs', json={**admission, 'content_scope': '0' * 64}).status_code == 403
        assert client.post('/api/runs', json={**admission, 'allow_model_content': False,
                                              'content_scope': grant['scope']}).status_code == 403
        assert not calls
        accepted = client.post('/api/runs', json={**admission, 'content_scope': grant['scope']})
        assert accepted.status_code == 202, accepted.json()
        run_id = accepted.json()['run_id']

    assert workflow_status(root / '.runtime' / 'workflows' / run_id)['status'] == 'SUCCEEDED'
    assert len(calls) == 1 and calls[0]['input'][1]['content'][1]['image_url'].startswith('data:image/jpeg;base64,')


def test_image_content_grant_cannot_cross_project_roots(tmp_path):
    root = tmp_path / 'root'
    calls = []
    grant_from_first_project = None
    for name in ('first', 'second'):
        workspace = tmp_path / name
        workspace.mkdir()
        source = workspace / 'notice.png'
        Image.new('RGB', (31, 19), 'orange').save(source)
        graph = document(workspace)
        graph['nodes'][0]['inputs']['photo'] = {
            'kind': 'image', 'value': {'path': source.name, 'sha256': sha256(source.read_bytes()).hexdigest()},
        }
        with TestClient(create_app(root, workspace, purpose_mode=True, content_gateway=content_gateway(calls)),
                        base_url='http://127.0.0.1:8765') as client:
            session = client.get('/api/bootstrap').json()['session_token']
            client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': session})
            created = client.post('/api/workspace/workflows/create',
                                  json={'name': graph['name'], 'directory': '', 'workflow': graph})
            assert created.status_code == 201
            selection = {'workflow_file': {key: created.json()[key] for key in ('path', 'workflow_id', 'revision')}}
            checked = client.post('/api/validate', json=selection).json()
            if grant_from_first_project is None:
                grant_from_first_project = checked
                continue
            assert checked['version'] == grant_from_first_project['version']
            admission = {**selection, 'version': checked['version'], 'request_id': str(uuid.uuid4()),
                         'allow_model_content': True, 'content_model': MODEL}
            foreign_scope = grant_from_first_project['content_processing']['scope']
            rejected = client.post('/api/runs', json={**admission, 'content_scope': foreign_scope})
            assert rejected.status_code == 403 and rejected.json()['failure']['code'] == 'MODEL_CONTENT_AUTHORIZATION'
            assert not calls
            local_scope = checked['content_processing']['scope']
            assert client.post('/api/runs', json={**admission, 'content_scope': local_scope}).status_code == 202
    assert len(calls) == 1


def test_unconfirmed_content_call_blocks_cold_recovery(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    runs = tmp_path / 'runs'
    calls = []
    spec = PurposeWorkflowSpec.model_validate(document(workspace))
    gateway = content_gateway(calls, timed_out=True)

    with pytest.raises(Denied) as error:
        run_workflow(spec, workspace, runs, content_gateway=gateway)
    assert error.value.user_failure_code == 'MODEL_CONTENT_AUTHORIZATION'
    assert not runs.exists() and not calls
    report, run_dir = run_workflow(spec, workspace, runs, content_authorized=True, content_gateway=gateway)
    assert report['status'] == 'NEEDS_REVIEW' and report['outputs'] == {}
    assert report['runtime']['model_calls'] == len(calls) == 1
    assert report['model_failure']['kind'] == 'outcome_unknown' and report['model_failure']['code'] == 'MODEL_TIMEOUT'
    running = {**report, 'status': 'RUNNING'}
    running.pop('model_failure')
    (run_dir / 'report.json').write_text(json.dumps(running), encoding='utf-8')
    recovered_status = workflow_status(run_dir)
    assert recovered_status['status'] == 'NEEDS_REVIEW' and recovered_status['model_failure'] == report['model_failure']
    with pytest.raises(ReplayBlocked):
        resume_workflow(run_dir, content_gateway=content_gateway(calls))
    assert len(calls) == 1


@pytest.mark.parametrize('legacy', [False, True])
def test_saved_run_detail_identifies_only_the_matching_unconfirmed_content_request(tmp_path, monkeypatch, legacy):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    root = tmp_path / 'root'
    url = 'https://example.org/reference'
    purpose = 'Summarize the reference page.'
    spec = PurposeWorkflowSpec.model_validate({
        'schema_version': 5, 'name': 'Reference summary',
        'nodes': [{'id': 'reference', 'kind': 'purpose', 'name': 'Summarize', 'purpose': purpose,
                   'outputs': {'summary': {'kind': 'json'}},
                   'review': {'purpose': purpose, 'inputs': {}, 'outputs': {'summary': 'json'}, 'completion': {}},
                   'subflow': {
                       'nodes': [{'id': 'browse', 'tool': 'browser.browse', 'inputs': {'url': url}},
                                 {'id': 'summarize', 'kind': 'content', 'instruction': purpose,
                                  'inputs': {'page': {'kind': 'json'}}, 'output': {'kind': 'json'}}],
                       'bindings': [{'source': {'node': 'browse', 'output': 'path'},
                                     'target': {'node': 'summarize', 'input': 'page'}}],
                       'output_map': {'summary': {'node': 'summarize', 'output': 'path'}},
                   }}],
    })

    def read_page(address, *, check, scope):
        check()
        assert address == url
        return {'url': url, 'title': 'Reference', 'text': SOURCE}, 'isolated_edge'

    monkeypatch.setattr(browser_nodes, 'read_public_page', read_page)
    calls = []
    report, run_dir = run_workflow(spec, workspace, root / '.runtime' / 'workflows', browser_authorized=True,
                                   content_authorized=True, content_gateway=content_gateway(calls, timed_out=True))
    node_id = 'reference__summarize'
    assert report['status'] == 'NEEDS_REVIEW'
    assert report['nodes'] == {'reference__browse': 'SUCCEEDED', node_id: 'NEEDS_REVIEW'}
    assert 'review' not in report and len(calls) == 1
    report_path = run_dir / 'report.json'
    if legacy:
        report.pop('model_failure')
        report_path.write_text(json.dumps(report), encoding='utf-8')
        with RuntimeControl(run_dir, create=False).db() as db:
            db.execute("UPDATE models SET state='IN_FLIGHT' WHERE id=?", (node_id,))
            db.execute('DELETE FROM settings WHERE key=?', (f'content_model_failure:{node_id}',))
    saved_report = report_path.read_bytes()

    app = create_app(root, workspace, purpose_mode=True)
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        session = client.get('/api/bootstrap').json()['session_token']
        client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': session})
        endpoint = '/api/runs/' + run_dir.name
        response = client.get(endpoint)
        assert response.status_code == 200, response.json()
        assert response.json()['review'] == {'kind': 'content_request_unconfirmed', 'node_id': node_id}
        assert response.json()['nodes'] == report['nodes']
        assert 'simulated uncertain request' not in response.text
        assert response.json().get('model_failure') == report.get('model_failure')
        entry = client.get('/api/runs').json()[0]
        assert entry['model_failure_kind'] == 'outcome_unknown'
        assert 'review_kind' not in entry
        assert 'can_continue_model' not in response.json()
        refused = client.post(endpoint + '/resume', json={
            'version': report['version'], 'checkpoint_id': report['checkpoint_id'],
            'request_id': str(uuid.uuid4()), 'retry_unsent_model': True,
        })
        assert refused.status_code == 409 and refused.json()['failure']['code'] == 'MODEL_CONTINUATION_UNAVAILABLE'

        with RuntimeControl(run_dir, create=False).db() as db:
            db.execute('UPDATE models SET id=? WHERE id=?', (f'{node_id}-goal-model-1', node_id))
        response = client.get(endpoint)
        assert response.status_code == 200, response.json()
        assert response.json()['status'] == 'NEEDS_REVIEW' and 'review' not in response.json()
        assert 'model_failure_kind' not in client.get('/api/runs').json()[0]
    assert report_path.read_bytes() == saved_report and len(calls) == 1


@pytest.mark.parametrize('outcome', ['complete', 'legacy_pause', 'unknown', 'expired'])
def test_operator_continues_only_confirmed_unsent_model_step_using_its_original_checkpoint(tmp_path, outcome):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    graph = document(workspace)
    graph['nodes'][0]['inputs']['notice'].pop('value')
    graph['nodes'].insert(0, {'id': 'read', 'tool': 'text.read', 'inputs': {'path': 'notice.txt'}})
    graph['bindings'] = [{'source': {'node': 'read', 'output': 'path'},
                          'target': {'node': 'extract', 'input': 'notice'}}]
    root = tmp_path / 'root'
    runs = root / '.runtime' / 'workflows'
    calls = []
    complete = content_gateway([]).transport.handler

    def send(request):
        calls.append(request.content)
        if len(calls) <= 2:
            raise httpx.ConnectTimeout('synthetic unsent request', request=request)
        if outcome == 'unknown':
            raise httpx.ReadTimeout('synthetic uncertain request', request=request)
        return complete(request)

    gateway = OpenAIGateway(ModelSettings('simulated-test-key', MODEL, role='content'), httpx.MockTransport(send))
    report, run_dir = run_workflow(PurposeWorkflowSpec.model_validate(graph), workspace, runs,
                                   content_authorized=True, content_gateway=gateway)
    assert report['status'] == 'FAILED' and report['model_failure']['kind'] == 'not_sent'
    assert report['model_failure']['attempt'] == len(calls) == 2
    earlier_output = report['outputs']['read']
    control = RuntimeControl(run_dir, create=False)
    wait_seconds = 2 * control.options.budget.max_seconds
    with control.db() as db:
        db.execute("UPDATE settings SET value=CAST(value AS REAL)-? WHERE key='started'", (wait_seconds,))
        if outcome != 'expired':
            db.execute("UPDATE settings SET value=CAST(value AS REAL)-? WHERE key='model_paused_at'", (wait_seconds,))
        if outcome == 'legacy_pause':
            db.execute("DELETE FROM settings WHERE key='model_paused_at'")
    if outcome == 'legacy_pause':
        report['finished_utc'] = (datetime.fromisoformat(report['finished_utc']) - timedelta(seconds=wait_seconds)).isoformat()
        (run_dir / 'report.json').write_text(json.dumps(report), encoding='utf-8')

    with TestClient(create_app(root, workspace, purpose_mode=True, content_gateway=gateway),
                    base_url='http://127.0.0.1:8765') as client:
        session = client.get('/api/bootstrap').json()['session_token']
        client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': session})
        endpoint = '/api/runs/' + run_dir.name
        stopped = client.get(endpoint).json()
        assert stopped.get('can_continue_model', False) is (outcome != 'expired')
        body = {'version': report['version'], 'checkpoint_id': report['checkpoint_id'], 'request_id': str(uuid.uuid4())}
        assert client.post(endpoint+'/resume', json=body).status_code == 409
        body['retry_unsent_model'] = True
        response = client.post(endpoint+'/resume', json=body)
        if outcome == 'expired':
            assert response.status_code == 409 and response.json()['failure']['code'] == 'MODEL_CONTINUATION_UNAVAILABLE'
            assert len(calls) == 2
            return
        assert response.status_code == 202 and response.json()['run_id'] == run_dir.name
        assert client.post(endpoint+'/resume', json=body).status_code == 202
        assert client.post(endpoint+'/resume', json={**body, 'retry_unsent_model': False}).status_code == 409
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = client.get(endpoint).json()
            if result['status'] not in {'QUEUED', 'RUNNING'}:
                break
            assert 'model_failure' not in result and 'can_continue_model' not in result
            time.sleep(.02)
        assert result['outputs']['read'] == earlier_output and result['runtime']['model_calls'] == 1
        assert len(calls) == 3 and len(set(calls)) == 1
        assert [run.name for run in runs.iterdir()] == [run_dir.name]
        assert 'can_continue_model' not in result
        if outcome in {'complete', 'legacy_pause'}:
            assert result['status'] == 'SUCCEEDED' and 'model_failure' not in result
            assert json.loads((workspace / '.flowcraft-artifacts' / run_dir.name / 'extract.json').read_bytes()) == RESULT
        else:
            assert result['status'] == 'NEEDS_REVIEW' and result['model_failure']['kind'] == 'outcome_unknown'
            refused = client.post(endpoint+'/resume', json={**body, 'request_id': str(uuid.uuid4()),
                                                             'checkpoint_id': result['checkpoint_id']})
            assert refused.status_code == 409 and len(calls) == 3
    events = [json.loads(line) for line in (run_dir / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
    assert sum(event['kind'] == 'node_started' and event.get('node') == 'read' for event in events) == 1


@pytest.mark.parametrize('outcome', ['legacy_success', 'unknown_again', 'unknown_write', 'changed_input'])
def test_unknown_content_resumes_once_per_confirmation_without_reprocessing_inputs(tmp_path, monkeypatch, outcome):
    workspace, root = tmp_path / 'workspace', tmp_path / 'root'
    workspace.mkdir()
    runs = root / '.runtime' / 'workflows'
    graph = document(workspace)
    graph['nodes'][0]['inputs']['notice'] = {'kind': 'json'}
    graph['nodes'].insert(0, {'id': 'read', 'tool': 'browser.browse', 'inputs': {'url': 'https://example.org/reference'}})
    graph['nodes'].append({'id': 'publish', 'tool': 'file.copy', 'inputs': {'target': 'summary.json'}})
    graph['bindings'] = [
        {'source': {'node': 'read', 'output': 'path'}, 'target': {'node': 'extract', 'input': 'notice'}},
        {'source': {'node': 'extract', 'output': 'path'}, 'target': {'node': 'publish', 'input': 'source'}},
    ]
    reads, calls = [], []

    def read_page(address, *, check, scope):
        check()
        reads.append(address)
        return {'url': address, 'title': 'Reference', 'text': SOURCE}, 'isolated_edge'

    monkeypatch.setattr(browser_nodes, 'read_public_page', read_page)
    generating, finish = Event(), Event()

    def before_terminal():
        generating.set()
        assert finish.wait(timeout=10)

    complete = content_gateway([], before_terminal=before_terminal if outcome == 'unknown_again' else None).transport.handle_request

    def send(request):
        calls.append(request.content)
        if len(calls) == 1 or (len(calls) == 2 and outcome == 'unknown_again'):
            return sse_response([sse_event('response.created'),
                                 sse_event('response.output_text.delta', delta='{"result":"Unconfirmed"}')])
        return complete(request)

    gateway = OpenAIGateway(ModelSettings('simulated-test-key', MODEL, role='content'), httpx.MockTransport(send))
    report, run_dir = run_workflow(PurposeWorkflowSpec.model_validate(graph), workspace, runs,
                                   browser_authorized=True, content_authorized=True, content_gateway=gateway,
                                   options=RunOptions(budget=Budget(max_model_calls=1, max_tokens=8192)))
    assert report['status'] == 'NEEDS_REVIEW' and len(calls) == len(reads) == 1
    control = RuntimeControl(run_dir, create=False)
    prior_tokens = report['runtime']['tokens_charged']
    if outcome == 'legacy_success':
        # Adapt an existing run with only the original pending ledger row and an older final timestamp.
        waited = 1200
        report.pop('model_failure')
        report['finished_utc'] = (datetime.fromisoformat(report['finished_utc']) - timedelta(seconds=waited)).isoformat()
        (run_dir / 'report.json').write_text(json.dumps(report), encoding='utf-8')
        with control.db() as db:
            db.execute("UPDATE models SET state='IN_FLIGHT' WHERE id='extract'")
            db.execute("DELETE FROM settings WHERE key='content_model_failure:extract'")
            db.execute("UPDATE settings SET value=CAST(value AS REAL)-? WHERE key='started'", (waited,))
    elif outcome == 'unknown_write':
        with Ledger(run_dir / 'actions.sqlite3').connect() as db:
            db.execute('INSERT INTO actions(run_id,action_id,digest,proposal,state) VALUES(?,?,?,?,?)',
                       (run_dir.name, 'prior_write', 'f' * 64, '{}', 'UNKNOWN'))
    elif outcome == 'changed_input':
        Path(report['outputs']['read']['path']).write_text('{}', encoding='utf-8')

    with TestClient(create_app(root, workspace, purpose_mode=True, content_gateway=gateway),
                    base_url='http://127.0.0.1:8765') as client:
        session = client.get('/api/bootstrap').json()['session_token']
        client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': session})
        endpoint = '/api/runs/' + run_dir.name
        approvals = 'content_model_retry:'

        def finished_attempt():
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                result = client.get(endpoint).json()
                if result['status'] not in {'QUEUED', 'RUNNING'}:
                    return result
                time.sleep(.02)
            pytest.fail('The accepted model attempt did not settle')

        stopped = client.get(endpoint).json()
        assert stopped.get('can_retry_unknown_model', False) is (outcome != 'unknown_write')
        body = {'version': report['version'], 'checkpoint_id': report['checkpoint_id'], 'request_id': str(uuid.uuid4())}
        assert client.post(endpoint + '/resume', json=body).status_code == 409
        body['retry_unknown_model'] = True
        assert client.post(endpoint + '/resume', json=body).status_code == 422
        body['expected_model_calls'] = stopped['runtime']['model_calls']
        assert client.post(endpoint + '/resume', json={**body, 'checkpoint_id': 'stale'}).status_code == 409
        response = client.post(endpoint + '/resume', json=body)
        if outcome == 'unknown_write':
            assert response.status_code == 409 and len(calls) == 1
            assert control.setting(approvals + body['request_id']) is None
            return
        assert response.status_code == 202 and response.json()['run_id'] == run_dir.name
        assert client.post(endpoint + '/resume', json=body).status_code == 202
        result = finished_attempt()
        assert len(reads) == 1 and len(list(runs.iterdir())) == 1
        assert result.get('can_retry_unknown_model', False) is (outcome == 'unknown_again')
        if outcome == 'changed_input':
            assert result['status'] == 'CONFLICT' and len(calls) == 1
            assert control.setting(approvals + body['request_id']) is None
            return
        assert len(calls) == 2 and calls[0] == calls[1]
        assert result['outputs']['read'] == report['outputs']['read']
        assert result['runtime']['model_calls'] == 2
        first_approval = json.loads(control.setting(approvals + body['request_id']))
        assert first_approval['request_id'] == body['request_id']
        with control.db(read_only=True) as db:
            original = db.execute('SELECT state,reserved FROM models WHERE id=?',
                                  (first_approval['archived_request'],)).fetchone()
        assert dict(original) == {'state': 'IN_FLIGHT' if outcome == 'legacy_success' else 'UNKNOWN', 'reserved': prior_tokens}
        if outcome == 'legacy_success':
            assert result['status'] == 'SUCCEEDED'
            assert result['runtime']['tokens_charged'] == prior_tokens + 150
            assert json.loads((workspace / 'summary.json').read_bytes()) == RESULT
        else:
            assert result['status'] == 'NEEDS_REVIEW' and not (workspace / 'summary.json').exists()
            assert client.post(endpoint + '/resume', json=body).status_code == 202
            with pytest.raises(Conflict, match='confirmation has already been used'):
                control.allow_unknown_content_model_retry('extract', body['request_id'], expected_model_calls=2)

            fresh = {**body, 'checkpoint_id': result['checkpoint_id'], 'request_id': str(uuid.uuid4())}
            assert client.post(endpoint + '/resume', json=fresh).status_code == 409 and len(calls) == 2
            fresh['expected_model_calls'] = result['runtime']['model_calls']
            assert client.post(endpoint + '/resume', json=fresh).status_code == 202
            try:
                assert generating.wait(timeout=10)
                live = client.get(endpoint).json()
                assert live['status'] == 'RUNNING' and live['nodes']['extract'] == 'RUNNING'
                assert live['failure'] is None and live['error_type'] is None
                assert 'model_failure' not in live and 'review' not in live
                assert live['outputs']['read'] == result['outputs']['read']
                assert client.post(endpoint + '/resume', json=fresh).status_code == 202
            finally:
                finish.set()
            final = finished_attempt()
            assert final['status'] == 'SUCCEEDED' and final['run_id'] == run_dir.name
            assert len(calls) == 3 and len(set(calls)) == len(reads) == 1
            assert final['outputs']['read'] == report['outputs']['read'] and not final.get('can_retry_unknown_model')
            assert final['runtime']['model_calls'] == 3 and final['runtime']['tokens_charged'] == 2 * prior_tokens + 150
            second_approval = json.loads(control.setting(approvals + fresh['request_id']))
            assert second_approval['archived_request'] != first_approval['archived_request']
            assert second_approval['previous_failure']['kind'] == 'outcome_unknown'
            assert json.loads((workspace / 'summary.json').read_bytes()) == RESULT


def test_resume_keeps_authorized_model_and_reuses_verified_output(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    target = workspace / 'changes.json'
    target.write_text('{}', encoding='utf-8')
    graph = document(workspace)
    graph['nodes'].append({'id': 'publish', 'tool': 'file.copy', 'inputs': {'target': target.name}})
    graph['bindings'] = [{'source': {'node': 'extract', 'output': 'path'},
                          'target': {'node': 'publish', 'input': 'source'}}]
    calls = []
    gateway = content_gateway(calls)
    report, run_dir = run_workflow(PurposeWorkflowSpec.model_validate(graph), workspace, tmp_path / 'runs',
                                   content_authorized=True, content_gateway=gateway)
    assert report['status'] == 'WAITING_APPROVAL', report
    assert len(calls) == 1
    control = RuntimeControl(run_dir, create=False)
    authorization = json.loads(control.setting('content_binding'))
    assert (authorization['run_id'], authorization['version'], authorization['workspace']) == (
        run_dir.name, report['version'], str(workspace))
    with pytest.raises(Conflict, match='content model differs'):
        resume_workflow(run_dir, content_gateway=content_gateway(calls, model='different-model'))
    decide_workflow(run_dir, version=report['version'], action_digest=report['pending_approval']['digest'],
                    allowed=True, decision_id=str(uuid.uuid4()))
    resumed, _ = resume_workflow(run_dir)
    assert resumed['status'] == 'SUCCEEDED', resumed
    assert json.loads(target.read_bytes()) == RESULT and len(calls) == 1


def test_content_recovery_reuses_multiple_non_browser_products_and_continues_downstream(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    catalog = workspace / 'catalog'
    catalog.mkdir()
    (catalog / 'notice.txt').write_text(SOURCE, encoding='utf-8')
    table = workspace / 'items.csv'
    table.write_text('item,amount\npermit,2\n', encoding='utf-8')
    spec = PurposeWorkflowSpec.model_validate({
        'schema_version': 5, 'name': 'Prepare a catalog summary',
        'nodes': [
            {'id': 'notes', 'tool': 'text.write', 'inputs': {'body': SOURCE}},
            {'id': 'inventory', 'tool': 'fs.list', 'inputs': {'path': 'catalog'}},
            {'id': 'extract', 'kind': 'content', 'instruction': 'Combine notes, catalog and quantities.',
             'inputs': {'notes': {'kind': 'text'}, 'inventory': {'kind': 'json'},
                        'quantities': {'kind': 'table', 'value': {'path': table.name,
                                       'sha256': sha256(table.read_bytes()).hexdigest()}}},
             'output': {'kind': 'json', 'required_fields': ['changes']}},
            {'id': 'publish', 'tool': 'file.copy', 'inputs': {'target': 'catalog-summary.json'}},
        ],
        'bindings': [
            {'source': {'node': source, 'output': 'path'}, 'target': {'node': destination, 'input': port}}
            for source, destination, port in [('notes', 'extract', 'notes'), ('inventory', 'extract', 'inventory'),
                                               ('extract', 'publish', 'source')]
        ],
    })
    calls = []
    stopped, run_dir = run_workflow(spec, workspace, tmp_path / 'runs', content_authorized=True,
                                    content_gateway=content_gateway(calls, timed_out=True))
    assert stopped['status'] == 'NEEDS_REVIEW' and set(stopped['outputs']) == {'notes', 'inventory'}
    assert 'browser_authorized' not in stopped
    first_decision = str(uuid.uuid4())
    timed_out, _ = resume_workflow(run_dir, expected_version=stopped['version'], expected_checkpoint=stopped['checkpoint_id'],
                                  retry_unknown_model=first_decision, expected_model_calls=1,
                                  content_gateway=content_gateway(calls, timed_out=True))
    assert timed_out['status'] == 'NEEDS_REVIEW' and len(calls) == 2
    # Use the legacy archive and approval keys from a run that already spent its first confirmation.
    control = RuntimeControl(run_dir, create=False)
    key = 'content_model_retry:' + first_decision
    approval = json.loads(control.setting(key))
    with control.db() as db:
        db.execute("UPDATE models SET id='content-retry-original:extract' WHERE id=?", (approval['archived_request'],))
        db.execute("UPDATE settings SET key='content_model_retry:extract',value=? WHERE key=?",
                   (json.dumps({'request_id': first_decision, 'previous_failure': approval['previous_failure']}), key))
    with pytest.raises(Conflict, match='confirmation has already been used'):
        control.allow_unknown_content_model_retry('extract', first_decision, expected_model_calls=2)
    with pytest.raises(Conflict, match='stopped model request has changed'):
        control.allow_unknown_content_model_retry('extract', str(uuid.uuid4()), expected_model_calls=1)

    finished, _ = resume_workflow(run_dir, expected_version=timed_out['version'], expected_checkpoint=timed_out['checkpoint_id'],
                                  retry_unknown_model=str(uuid.uuid4()), expected_model_calls=2,
                                  content_gateway=content_gateway(calls))
    assert finished['status'] == 'SUCCEEDED' and finished['run_id'] == stopped['run_id']
    assert {node: finished['outputs'][node] for node in stopped['outputs']} == stopped['outputs']
    assert len(calls) == 3 and calls[0] == calls[1] == calls[2]
    materials = json.loads(calls[2]['input'][1]['content'][0]['text'])['materials']
    assert {name: item['kind'] for name, item in materials.items()} == {'notes': 'text', 'inventory': 'json', 'quantities': 'table'}
    events = [json.loads(line) for line in (run_dir / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
    started = [event['node'] for event in events if event['kind'] == 'node_started']
    assert started.count('notes') == started.count('inventory') == started.count('publish') == 1
    assert started.count('extract') == 3
    assert json.loads((workspace / 'catalog-summary.json').read_bytes()) == RESULT


@pytest.mark.parametrize('request_started', [False, True])
def test_cold_queued_content_retry_distinguishes_reserved_and_dispatched_attempts(tmp_path, request_started):
    workspace, calls = tmp_path / 'workspace', []
    workspace.mkdir()
    spec = PurposeWorkflowSpec.model_validate(document(workspace))
    report, run_dir = run_workflow(spec, workspace, tmp_path / 'runs', content_authorized=True,
                                   content_gateway=content_gateway(calls, timed_out=True))
    assert report['status'] == 'NEEDS_REVIEW' and len(calls) == 1
    control = RuntimeControl(run_dir, create=False)
    control.allow_unknown_content_model_retry('extract', str(uuid.uuid4()), expected_model_calls=1)
    if request_started:
        control.begin_model('extract', 200, retry_not_sent=True)
    (run_dir / 'report.json').write_text(json.dumps({**report, 'status': 'QUEUED'}), encoding='utf-8')
    recovered = workflow_status(run_dir)
    if request_started:
        assert recovered['status'] == 'NEEDS_REVIEW'
        with pytest.raises(ReplayBlocked):
            resume_workflow(run_dir, content_gateway=content_gateway(calls))
        assert len(calls) == 1
    else:
        assert recovered['status'] == 'INTERRUPTED' and 'model_failure' not in recovered
        result, _ = resume_workflow(run_dir, expected_checkpoint=recovered['checkpoint_id'],
                                     content_gateway=content_gateway(calls))
        assert result['status'] == 'SUCCEEDED' and len(calls) == 2


def test_cli_reports_authorization_and_does_not_dispatch_without_it(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    graph = document(workspace)
    spec = tmp_path / 'workflow.json'
    spec.write_text(json.dumps(graph), encoding='utf-8')
    monkeypatch.setenv('OPENAI_CONTENT_MODEL', MODEL)
    # Avoid pytest's captured stdout reconfigure workaround changing the caller stream.
    monkeypatch.setattr(sys.stdout, 'reconfigure', lambda **_: None, raising=False)
    args = [str(spec), '--workspace', str(workspace)]
    assert main(['--project-root', str(tmp_path), 'workflow-validate', *args]) == 0
    assert json.loads(capsys.readouterr().out)['content_processing']['model'] == MODEL
    assert main(['--project-root', str(tmp_path), 'workflow-run', *args]) == 2
    denied = capsys.readouterr()
    assert json.loads(denied.out)['code'] == 'MODEL_CONTENT_AUTHORIZATION'
    assert not (tmp_path / '.runtime' / 'workflows').exists()
    calls = []
    monkeypatch.setattr('flowcraft.cli.OpenAIGateway', lambda settings: content_gateway(calls, model=settings.model))
    assert main(['--project-root', str(tmp_path), 'workflow-run', *args, '--allow-model-content']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['report']['content_processing']['model'] == MODEL
    assert result['report']['runtime']['model_calls'] == len(calls) == 1
