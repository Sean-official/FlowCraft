"""Stable workbench ownership is independent of path and document bytes."""
from pathlib import Path
from shutil import copyfile
from threading import Lock
import os
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from flowcraft.execution.file_policy import Denied, FilePolicy
from flowcraft.workflows.file_moves import _rel
from flowcraft.workspace.listing import list_workspace
from flowcraft.workspace.entries import workspace_entry_router
from flowcraft.workspace.workflow_files import WorkspaceWorkflowIdentities, workspace_workflow_router


FILES = '/api/workspace/workflows'
HEADERS = {'X-FlowCraft-Session': 'test-session'}


def _service(root: Path, workspace: Path):
    policy = FilePolicy(workspace)
    identities = WorkspaceWorkflowIdentities(root, policy)
    app = FastAPI()
    write_lock = Lock()

    def problem(status, error, detail=None):
        return HTTPException(status, detail or str(error))

    app.include_router(workspace_workflow_router(policy, 'test-session', problem, lambda: write_lock, identities=identities))
    app.include_router(workspace_entry_router(policy, 'test-session', problem, lambda: write_lock))
    return TestClient(app, headers=HEADERS), identities


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / 'project'
    path.mkdir()
    if os.name != 'nt' and not getattr(path.stat(), 'st_birthtime_ns', None):
        pytest.skip('The test filesystem does not expose native creation timestamps')
    return path


def _create(client, *, name='Report', directory=''):
    response = client.post(FILES + '/create', json={'directory': directory, 'name': name})
    assert response.status_code == 201, response.text
    document = response.json()
    assert uuid.UUID(document['workflow_id']).version == 4
    return document


def _open(client, path):
    response = client.get(FILES, params={'path': path})
    assert response.status_code == 200, response.text
    return response.json()


def test_workflow_extension_and_explorer_filter(tmp_path, workspace):
    folder = workspace / '周报'
    folder.mkdir()
    client, _ = _service(tmp_path, workspace)
    with client:
        created = _create(client, name='地区汇总.workflow', directory='周报')
        assert created['path'] == '周报/地区汇总.workflow'
        assert created['workflow']['name'] == '地区汇总'
        assert _open(client, created['path'])['workflow_id'] == created['workflow_id']
        (folder / '列表.JSON').write_text('{}')
        (folder / '样例.workflow.bak').write_text('')
        (folder / '归档').mkdir()
        copyfile(workspace / created['path'], folder / '上周.WORKFLOW.JSON')
        assert _open(client, '周报/上周.WORKFLOW.JSON')['workflow']['name'] == '上周'
        entries = list_workspace(FilePolicy(workspace), '周报', workflows_only=True)['entries']
        assert [row['name'] for row in entries] == ['归档', '上周.WORKFLOW.JSON', '地区汇总.workflow']
        for name in ('计划.workflow', '计划.WORKFLOW', '旧版.workflow.json'):
            with pytest.raises(Denied):
                _rel('周报/' + name)
        assert _rel('周报/列表.JSON') == '周报/列表.JSON'


def test_identity_survives_native_file_rename_workbench_folder_rename_and_save(tmp_path, workspace):
    (workspace / 'old').mkdir()
    client, identities = _service(tmp_path, workspace)
    with client:
        created = _create(client, directory='old')
        native = workspace / created['path']
        original = native.read_bytes()
        native.rename(native.with_name('Renamed.workflow.json'))
        renamed_path = 'old/Renamed.workflow.json'
        opened = _open(client, renamed_path)
        assert opened['workflow_id'] == created['workflow_id']
        assert opened['workflow']['name'] == 'Renamed'
        assert (workspace / renamed_path).read_bytes() == original
        assert identities.lookup(renamed_path, version=opened['version']) == created['workflow_id']

        changed = client.post(FILES + '/update', json={
            'path': renamed_path, 'workflow_id': opened['workflow_id'], 'revision': opened['revision'],
            'workflow': {**opened['workflow'], 'name': 'Custom title'}, 'layout': opened['layout'],
        })
        assert changed.status_code == 200, changed.text
        assert changed.json()['workflow_id'] == created['workflow_id']
        assert changed.json()['revision'] != opened['revision']
        assert identities.lookup(renamed_path, version=opened['version']) is None
        renamed = client.post('/api/workspace/entries/rename', json={'path': 'old', 'name': 'new'})
        assert renamed.status_code == 200, renamed.text
    restarted, restarted_identities = _service(tmp_path, workspace)
    with restarted:
        reopened = _open(restarted, 'new/Renamed.workflow.json')
    assert reopened['workflow_id'] == created['workflow_id']
    assert reopened['workflow']['name'] == 'Custom title'
    assert reopened['revision'] == changed.json()['revision']
    assert restarted_identities.lookup(reopened['path']) == created['workflow_id']


def test_byte_copies_and_replacements_do_not_inherit_identity(tmp_path, workspace):
    client, identities = _service(tmp_path, workspace)
    with client:
        created = _create(client)
        original = workspace / created['path']
        copied = workspace / 'Copy.workflow.json'
        copyfile(original, copied)
        assert identities.lookup(copied.name) is None
        copy = _open(client, copied.name)
        assert copy['workflow_id'] != created['workflow_id']

        body = {
            'path': created['path'], 'workflow_id': created['workflow_id'], 'revision': created['revision'],
            'workflow': created['workflow'], 'layout': created['layout'],
        }
        # Equal revision hash alone cannot prove that the same file is active.
        os.replace(copied, original)
        replacement = _open(client, created['path'])
        assert replacement['workflow_id'] == copy['workflow_id']
        assert client.post(FILES + '/update', json=body).status_code == 409
        del body['workflow_id']
        assert client.post(FILES + '/update', json=body).status_code == 422
        saved = client.post(FILES + '/update', json={**body, 'workflow_id': replacement['workflow_id']})
        assert saved.status_code == 200, saved.text
        assert saved.json()['workflow_id'] != created['workflow_id']
        assert identities.lookup(created['path']) == saved.json()['workflow_id']


def test_hard_link_aliases_do_not_bind_to_managed_history(tmp_path, workspace):
    client, identities = _service(tmp_path, workspace)
    with client:
        created = _create(client)
        alias = workspace / 'Alias.workflow.json'
        os.link(workspace / created['path'], alias)
        assert client.get(FILES, params={'path': alias.name}).status_code == 403
        assert identities.lookup(created['path']) is None
        alias.unlink()
        assert identities.lookup(created['path']) == created['workflow_id']


def test_identity_remains_available_if_save_reply_is_interrupted(tmp_path, workspace, monkeypatch):
    client, _ = _service(tmp_path, workspace)
    replace = os.replace

    def replace_then_interrupt(source, target):
        replace(source, target)
        raise OSError('simulated interruption after publishing the revision')

    with client:
        created = _create(client)
        workflow = {**created['workflow'], 'name': 'Revised report'}
        update = {
            'path': created['path'], 'workflow_id': created['workflow_id'], 'revision': created['revision'],
            'workflow': workflow, 'layout': created['layout'], 'request_id': str(uuid.uuid4()),
        }
        with monkeypatch.context() as context:
            context.setattr(os, 'replace', replace_then_interrupt)
            with pytest.raises(OSError, match='simulated interruption'):
                client.post(FILES + '/update', json=update)

    restarted, identities = _service(tmp_path, workspace)
    with restarted:
        reopened = _open(restarted, created['path'])
        assert reopened['workflow'] == workflow
        assert reopened['workflow_id'] == created['workflow_id']
        assert identities.lookup(created['path']) == created['workflow_id']
        assert restarted.post(FILES + '/update', json=update).json() == reopened
        changed = {**update, 'workflow': {**workflow, 'name': 'Different request'}}
        assert restarted.post(FILES + '/update', json=changed).status_code == 409


def test_save_as_and_other_projects_bind_independently(tmp_path, workspace):
    other = tmp_path / 'other'
    other.mkdir()
    (workspace / 'copies').mkdir()
    client, identities = _service(tmp_path, workspace)
    other_client, other_identities = _service(tmp_path, other)
    workflow = {
        'schema_version': 3, 'name': 'Report',
        'nodes': [{'id': 'inspect', 'tool': 'file.inspect', 'inputs': {'path': 'source.txt'}}],
        'edges': [],
    }
    with client, other_client:
        saved = client.post(FILES, json={'path': 'report.json', 'workflow': workflow})
        assert saved.status_code == 201, saved.text
        record = saved.json()
        copied_path = 'copies/report.json'
        saved_as = client.post(FILES, json={'path': copied_path, 'workflow': workflow})
        assert saved_as.status_code == 201, saved_as.text
        copied = saved_as.json()
        assert copied['workflow_id'] != record['workflow_id']
        assert _open(client, 'report.json')['workflow_id'] == record['workflow_id']
        assert identities.lookup(copied_path) == copied['workflow_id']
        assert (workspace / 'report.json').read_bytes() == (workspace / copied_path).read_bytes()

        unfinished = {**workflow, 'nodes': []}
        updated = client.post(FILES + '/update', json={
            'path': copied_path, 'revision': copied['revision'], 'workflow_id': copied['workflow_id'],
            'workflow': unfinished,
        })
        assert updated.status_code == 200, updated.text
        assert updated.json()['workflow_id'] == copied['workflow_id']
        assert _open(client, copied_path) == updated.json()
        assert _open(client, 'report.json') == record

        native = workspace / 'report.json'
        native.rename(other / native.name)
        assert other_identities.lookup(native.name) is None
        assert _open(other_client, native.name)['workflow_id'] != record['workflow_id']
        (other / 'copies').mkdir()
        saved_again = other_client.post(FILES, json={'path': copied_path, 'workflow': unfinished})
        assert saved_again.status_code == 201, saved_again.text
        assert saved_again.json()['workflow_id'] != copied['workflow_id']
