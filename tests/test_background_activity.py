from contextlib import ExitStack, closing
from hashlib import sha256
import json
import os
import sqlite3
from time import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from flowcraft.computer import task_service
from flowcraft.execution.file_policy import CopyProposal, FilePolicy
from flowcraft.records import json_digest
from flowcraft.web.background_evidence import attach_workflow_evidence
from flowcraft.workflows.definition import BACKGROUND_ARTIFACT
from flowcraft.workflows.nodes.computer_artifact import staged_computer_artifact


def write_record(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf-8')


@pytest.fixture
def evidence_run(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    policy = FilePolicy(workspace)
    base = tmp_path / 'computer-use'
    monkeypatch.setattr(task_service, 'BASE', base)

    def build(*, readback=False, visual=True, name='应用 Editor++', publish=False, requested=True):
        parent = tmp_path / 'workflows' / str(uuid4())
        child = base / 'runs' / str(uuid4())
        session = base / 'sessions' / child.name
        version = 'a' * 64
        node = 'inspect'
        app = {'binding': {'id': 'b' * 64, 'executable': str(tmp_path / 'editor.exe'), 'sha256': 'c' * 64},
               'allow_synthetic_frames': True}
        if name is not None:
            app['binding']['name'] = name
        target = workspace / 'result.json' if publish else None
        resource = target or (tmp_path / 'editor.exe' if readback else
                              staged_computer_artifact(policy, parent.name, node, '.json'))
        if visual:
            task = {'goal': 'Verify the requested surface', 'model': 'fixture-model'}
            if readback:
                task['interface_check'] = {'label': 'Reviewed item', 'state': 'present'}
        else:
            task = {'steps': [], 'expect': [{'target': {'label': 'Reviewed item'}, 'present': True}]}
        raw = json.dumps(task).encode()
        admission = {'application': app, 'input_suffix': '.txt', 'output_suffix': '.json',
                     'task_sha256': sha256(raw).hexdigest()}
        association = {'run_id': parent.name, 'node_id': node, 'version': version, 'child_run_id': child.name}
        binding = {**admission, **{key: association[key] for key in ('run_id', 'version', 'node_id')},
                   'target': str(target) if target else None, 'provider': 'artifact-application',
                   'resource_key': os.path.normcase(str(resource))}
        if visual:
            binding['mode'] = 'vision'
        if readback:
            binding['readback_only'] = True
        handoff = {**binding, 'child_run_id': child.name}
        write_record(parent / 'artifact-handoffs' / f'{node}.json', handoff)
        request = {'artifact_handoff': handoff, 'parent_directory': str(parent),
                   'provider': handoff['provider'], 'task_sha256': handoff['task_sha256']}
        if requested:
            write_record(child / 'request.json', request)
            (child / 'task.json').write_bytes(raw)
        write_record(parent / 'manifest.json', {
            'run_id': parent.name, 'version': version, 'workspace': str(workspace), 'schedule': [node],
            'purpose_workflow': {'computer_steps': {}, 'computer_admissions': {
                node: {**admission, 'readback_only': readback}}},
        })
        route = {'state': 'IN_FLIGHT', 'backend': 'background_cu', 'binding': {
            'run_id': parent.name, 'node_id': node, 'workflow_version': version,
            'resource': json_digest({'resource_key': handoff['resource_key']}),
            'operation_digest': json_digest(binding),
        }}
        route_path = parent / 'capability-routes' / f'{json_digest(node)}.json'
        write_record(route_path, route)
        job = {'run_id': parent.name, 'version': version, 'status': 'RUNNING', 'nodes': {node: 'RUNNING'},
               'workflow': {'nodes': [{'id': node, 'tool': BACKGROUND_ARTIFACT,
                                       'inputs': {'target': target.name} if target else {}}]}}
        app_api = FastAPI()
        attach_workflow_evidence(app_api, parent.parent, policy, 'local-fixture', lambda _: job)
        client = clients.enter_context(TestClient(app_api))

        def response():
            return client.get(f'/api/runs/{parent.name}/background-evidence/{node}',
                              headers={'X-FlowCraft-Session': 'local-fixture'})

        def evidence():
            result = response()
            assert result.status_code == 200, result.text
            return result.json()

        return SimpleNamespace(evidence=evidence, response=response, parent=parent, child=child,
                               session=session, route=route, route_path=route_path, job=job,
                               association=association, target=target, resource_key=handoff['resource_key'])

    with ExitStack() as clients:
        yield build


def open_session(run):
    write_record(run.session / 'session.json', {'session_id': str(uuid4()), 'resource_key': run.resource_key})
    db = sqlite3.connect(run.session / 'computer.sqlite3')
    db.executescript('''CREATE TABLE events(id INTEGER PRIMARY KEY, kind TEXT, record TEXT);
                        CREATE TABLE actions(id TEXT PRIMARY KEY, state TEXT, record TEXT);''')
    return db


def event(db, kind, **record):
    with db:
        db.execute('INSERT INTO events(kind,record) VALUES (?,?)', (kind, json.dumps(record)))


def action(db, state, record):
    with db:
        db.execute('INSERT OR REPLACE INTO actions VALUES (?,?,?)', (record['action_id'], state, json.dumps(record)))


def report(run, *, state='SUCCEEDED', ledger='CLEAR', **cleanup):
    write_record(run.child / 'report.json', {
        'run_id': run.child.name, 'state': state, 'session_ledger': {'state': ledger},
        'worker_released': True, 'desktop_released': True, 'cleanup': {'confirmed': True, **cleanup},
    })


def verify_route(run):
    output = {'path': str(run.parent / 'staged.json'), 'sha256': 'd' * 64, 'size': 24}
    run.route.update(state='VERIFIED', output=output,
                     evidence={'child_run_id': run.child.name, 'artifact_verified': True})
    write_record(run.route_path, run.route)
    return output


@pytest.mark.parametrize('visual', [True, False])
def test_readback_requires_the_admitted_task(evidence_run, visual):
    run = evidence_run(readback=True, visual=visual)
    evidence = run.evidence()
    assert evidence['application_name'] == '应用 Editor++'
    assert evidence['readback_only'] is True
    assert ('interface_check' in evidence) is visual
    assert evidence['activity'] == 'launch'
    assert 'observation_count' not in evidence
    task = run.child / 'task.json'
    task.write_bytes(task.read_bytes() + b' ')
    assert run.response().status_code == 409


def test_preparing_readback_does_not_claim_task_admission(evidence_run):
    run = evidence_run(readback=True, requested=False)
    evidence = run.evidence()
    assert evidence['state'] == 'PREPARING'
    assert evidence['application_name'] == '应用 Editor++'
    assert 'readback_only' not in evidence


@pytest.mark.parametrize('name', [None, r'C:\private\editor.exe', 'd' * 64, 'Editor\nPrivate title', 'editor.exe'])
def test_managed_file_omits_unsafe_application_label(evidence_run, name):
    run = evidence_run(name=name)
    evidence = run.evidence()
    assert evidence['publication']['target'] is None
    assert evidence['readback_only'] is False
    assert 'application_name' not in evidence


def test_decision_source_is_derived_from_confirmed_events_only(evidence_run):
    run = evidence_run(readback=True)
    with closing(open_session(run)) as db:
        event(db, 'agent_model_reserved', input_mode='combined')
        assert 'decision_source' not in run.evidence()
        for mode in ('controls', 'combined', 'screenshot'):
            event(db, 'agent_decision_validated', action='click', input_mode=mode)
            assert run.evidence()['decision_source'] == mode
        event(db, 'agent_decision_validated', action='wait', input_mode='Private label')
        assert 'decision_source' not in run.evidence()
        assert 'Private label' not in json.dumps(run.evidence())
        event(db, 'host_state_change_proposed')
        assert run.evidence()['decision_source'] == 'local'


def test_activity_tracks_observation_recovery_and_action_ledger(evidence_run):
    run = evidence_run(readback=True)
    first, second, post_action = (str(uuid4()) for _ in range(3))
    row = {'action_id': str(uuid4()), 'workflow': run.association, 'before_frame_id': second,
           'action': {'action': 'click', 'x': 6, 'y': 7}, 'backend': 'screenshot_click'}
    with closing(open_session(run)) as db:
        event(db, 'observed', frame_id=first, caption='Private window title', scope='Private task path')
        result = run.evidence()
        assert result['activity'] == 'observe'
        assert result['observation_count'] == 1
        assert 'Private' not in json.dumps(result)
        event(db, 'agent_model_reserved')
        assert run.evidence()['activity'] == 'decide'
        event(db, 'agent_decision_validated', action='wait_for')
        assert run.evidence()['activity'] == 'wait'
        event(db, 'agent_observation_changed')
        assert run.evidence()['recovery_count'] == 0
        event(db, 'observed', frame_id=second)
        result = run.evidence()
        assert (result['activity'], result['observation_count'], result['recovery_count']) == ('observe', 2, 1)

        event(db, 'approval_required')
        event(db, 'agent_stopped', state='NEEDS_APPROVAL')
        assert run.evidence()['activity'] == 'approval'
        event(db, 'approval_decided', allowed=True)
        action(db, 'IN_FLIGHT', row)
        event(db, 'action_started', action_id=row['action_id'])
        assert run.evidence()['activity'] == 'act'
        row['dispatch_receipt'] = {
            'kind': 'window_message_click', 'receiver_kind': 'root', 'receiver_class': 'standard',
            'image_point': [6, 7], 'client_point': [6, 7],
            'messages': [{'message': item, 'state': 'queued'}
                         for item in ('WM_MOUSEMOVE', 'WM_LBUTTONDOWN', 'WM_LBUTTONUP')],
        }
        action(db, 'IN_FLIGHT', row)
        result = run.evidence()
        assert result['activity'] == 'verify'
        assert result['actions'][0]['state'] == 'IN_FLIGHT'
        row['dispatch_receipt']['messages'][-1]['state'] = 'unknown'
        action(db, 'IN_FLIGHT', row)
        assert run.evidence()['activity'] == 'review'
        event(db, 'observed', frame_id=post_action)
        row.pop('dispatch_receipt')
        action(db, 'IN_FLIGHT', row)
        assert run.evidence()['activity'] == 'verify'
        action(db, 'UNKNOWN', row)
        event(db, 'approval_required')
        assert run.evidence()['activity'] == 'review'


def test_frame_sharing_approval_uses_the_live_receipt(evidence_run):
    run = evidence_run()
    with closing(open_session(run)) as db:
        event(db, 'agent_model_reserved')
        digest = 'f' * 64
        write_record(run.child / 'pending-approval.json', {
            **run.association, 'expires': time() + 60, 'action_digest': digest, 'frame_id': str(uuid4()),
            'action': {'action': 'share_frame', 'title': 'Private window title'},
        })
        result = run.evidence()
        assert result['activity'] == 'approval'
        assert 'Private window title' not in json.dumps(result)
        event(db, 'closed', confirmed=False)
        assert run.evidence()['activity'] == 'review'


def test_completion_requires_confirmed_release_and_parent_verification(evidence_run):
    run = evidence_run(readback=True)
    with closing(open_session(run)) as db:
        event(db, 'agent_stopped', state='SUCCEEDED')
        event(db, 'closed', confirmed=True)
        assert run.evidence()['activity'] == 'cleanup'
    report(run)
    assert run.evidence()['activity'] == 'verify'
    verify_route(run)
    assert run.evidence()['activity'] == 'complete'
    report(run, window_released=False)
    assert run.evidence()['activity'] == 'review'


def test_clean_stop_and_interrupted_run(evidence_run):
    run = evidence_run()
    run.job['status'] = 'INTERRUPTED'
    assert run.evidence()['activity'] == 'review'
    run.job['status'] = 'FAILED'
    report(run, state='NO_PROGRESS')
    assert run.evidence()['activity'] == 'stopped'


def test_publication_approval_and_uncertain_effects(evidence_run):
    run = evidence_run(publish=True)
    report(run)
    output = verify_route(run)
    proposal = CopyProposal(run_id=run.parent.name, action_id=run.association['node_id'],
                            capability=BACKGROUND_ARTIFACT, source=output['path'], target=str(run.target),
                            source_hash=output['sha256'], target_hash='missing')
    with closing(sqlite3.connect(run.parent / 'actions.sqlite3')) as db:
        db.execute('CREATE TABLE actions(run_id,action_id,digest,state,backend,proposal)')
        with db:
            db.execute('INSERT INTO actions VALUES (?,?,?,?,?,?)', (
                proposal.run_id, proposal.action_id, proposal.digest, 'PREPARED', None, proposal.model_dump_json()))
        run.job.update(status='WAITING_APPROVAL', pending_approval={'digest': proposal.digest})
        assert run.evidence()['activity'] == 'approval'
        report(run, ledger='UNKNOWN')
        assert run.evidence()['activity'] == 'review'
        report(run)
        with db:
            db.execute("UPDATE actions SET state='VERIFIED'")
        assert run.evidence()['activity'] == 'complete'
