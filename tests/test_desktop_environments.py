"""Exercise operator application checks without launching apps or calling a model."""
from contextlib import contextmanager
from hashlib import sha256
import struct

from fastapi.testclient import TestClient
import pytest

from flowcraft.computer import application_binding, installed_apps
from flowcraft.execution.file_policy import FilePolicy
from flowcraft.models.gateway import ModelError, ModelSettings, OpenAIGateway
from flowcraft.web.server import create_app
from flowcraft.workspace import desktop_environments


ENVIRONMENTS = '/api/desktop/environments'
CHECK = ENVIRONMENTS + '/check'
MENU_ID = 'FlowCraft.Test.Editor'
APPLICATION = {'id': sha256(MENU_ID.encode()).hexdigest()}
MATERIAL = b'Synthetic document contents'
FAKE_KEY = 'test-only-model-credential'


def write_launcher(path, *, subsystem=2, revision=b''):
    """Write the fields used by the PE verifier without providing runnable code."""
    image = bytearray(160)
    image[:2] = b'MZ'
    struct.pack_into('<I', image, 0x3c, 64)
    image[64:68] = b'PE\0\0'
    struct.pack_into('<H', image, 88, 0x10b)
    struct.pack_into('<H', image, 156, subsystem)
    path.write_bytes(image + revision)


def write_material(workspace, name, data=MATERIAL):
    (workspace / name).write_bytes(data)
    return {'path': name, 'sha256': sha256(data).hexdigest()}


def unexpected(*args, **kwargs):
    pytest.fail('Readiness and authorization must stay local and read only outside the registry')


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_environments, 'native_runtime_available', lambda: True)
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    registry = desktop_environments.ProjectDesktopEnvironments(tmp_path / 'server', FilePolicy(workspace))
    launch = tmp_path / 'Editor.exe'
    write_launcher(launch)
    shortcut = {'Name': 'Test Editor', 'AppID': MENU_ID, 'Target': str(launch)}
    monkeypatch.setattr(installed_apps, 'shortcut_files', lambda: ())
    monkeypatch.setattr(installed_apps, '_start_apps', lambda: [shortcut])
    monkeypatch.setattr(installed_apps, 'start_shortcuts', lambda: [shortcut])
    monkeypatch.setattr(application_binding, 'running_instances', lambda _: [])

    model = {'api_key': FAKE_KEY}

    def load_settings(_root, *, role='default'):
        return ModelSettings(api_key=model['api_key'] if role == 'computer' else '', role=role)

    monkeypatch.setattr(ModelSettings, 'load', staticmethod(load_settings))
    monkeypatch.setattr(OpenAIGateway, 'complete_json', unexpected)
    monkeypatch.setattr('flowcraft.workflows.nodes.calendar.calendar_readiness', lambda _: {
        'name': 'CalDAV', 'status': 'unavailable',
    })
    return registry, launch, shortcut, model


@contextmanager
def local_client(root, workspace):
    gateway = OpenAIGateway(ModelSettings(api_key=''))
    app = create_app(root, workspace, purpose_mode=True, gateway=gateway)
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        session = client.get('/api/bootstrap').json()['session_token']
        client.headers.update({'X-FlowCraft-Local': '1', 'X-FlowCraft-Session': session})
        yield client


@pytest.fixture
def client(project):
    registry, *_ = project
    with local_client(registry.root, registry.policy.root) as client:
        yield client


def check(client, *, selected=None):
    payload = {'environment_id': selected} if selected else {'application': APPLICATION}
    response = client.post(CHECK, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def registration(client, *sources):
    return {
        'application': APPLICATION, 'application_digest': check(client)['application_digest'],
        'sources': list(sources), 'output_format': 'txt', 'allow_synthetic_frames': True,
    }


def register(client, payload):
    response = client.post(ENVIRONMENTS, json=payload)
    assert response.status_code == 201, response.text
    return response.json()['selected']


def test_missing_drivers_dont_attempt_resolution_or_mutate_grants(client, project, monkeypatch):
    registry, *_ = project
    monkeypatch.setattr(desktop_environments, 'native_runtime_available', lambda: False)
    monkeypatch.setattr(desktop_environments, 'resolve_application', unexpected)
    response = client.post(CHECK, json={'application': APPLICATION})
    assert response.status_code == 200
    assert response.json()['state'] == 'runtime_missing'
    assert not registry.path.exists()


def test_native_probe_distinguishes_missing_driver_dll_from_installed_package(monkeypatch):
    from flowcraft.computer import private_desktop

    def missing(name):
        raise ImportError('driver DLL unavailable')

    monkeypatch.setattr(private_desktop, 'sys', type('Host', (), {'platform':'win32'}))
    monkeypatch.setattr(private_desktop, 'importlib', type('Imports', (), {'import_module': staticmethod(missing)}))
    assert not private_desktop.native_runtime_available()


def test_check_reports_local_model_configuration_without_recording_authorization(client, project):
    registry, launch, _, model = project
    model['api_key'] = ''
    first = check(client)
    assert first['state'] == 'ready'
    assert first['name'] == 'Test Editor'
    assert first['executable'] == str(launch)
    assert len(first['application_digest']) == 64
    assert first['model_configured'] is False
    assert first['sources'] == []

    model['api_key'] = FAKE_KEY
    response = client.post(CHECK, json={'application': APPLICATION})
    assert response.status_code == 200, response.text
    assert response.json() == {**first, 'model_configured': True}
    assert response.headers['Cache-Control'] == 'no-store'
    assert FAKE_KEY not in response.text
    assert client.headers['X-FlowCraft-Session'] not in response.text
    assert client.get(ENVIRONMENTS).json()['managed'] == []
    assert not registry.path.exists()


def test_invalid_model_configuration_does_not_hide_application_readiness(client, monkeypatch):
    marker = 'mock-private-model-configuration'

    def invalid_settings(_root, *, role='default'):
        assert role == 'computer'
        raise ModelError(marker)

    monkeypatch.setattr(ModelSettings, 'load', staticmethod(invalid_settings))
    response = client.post(CHECK, json={'application': APPLICATION})
    assert response.status_code == 200, response.text
    assert response.json()['state'] == 'ready'
    assert response.json()['model_configured'] is False
    assert marker not in response.text


@pytest.mark.parametrize('state', ['office', 'in_use', 'unsupported', 'unavailable'])
def test_check_reports_why_application_cannot_be_used(client, project, monkeypatch, state):
    registry, launch, shortcut, _ = project
    if state == 'office':
        office = launch.with_name('EXCEL.exe')
        write_launcher(office)
        shortcut['Target'] = str(office)
        monkeypatch.setattr(application_binding, 'running_instances', unexpected)
    elif state == 'in_use':
        monkeypatch.setattr(application_binding, 'running_instances', lambda _: [{'pid': 100}])
    elif state == 'unsupported':
        write_launcher(launch, subsystem=3)
    else:
        def unreadable_process(_):
            raise OSError('mock-private-process')
        monkeypatch.setattr(application_binding, 'running_instances', unreadable_process)

    response = client.post(CHECK, json={'application': APPLICATION})
    assert response.status_code == 200, response.text
    assert response.json()['state'] == state
    assert 'application_digest' not in response.json()
    assert 'mock-private-process' not in response.text
    assert not registry.path.exists()


def test_repeating_authorization_reuses_id_and_distinguishes_source_paths(client, project, monkeypatch):
    registry, *_ = project
    source = write_material(registry.policy.root, 'reviewed.txt')
    body = registration(client, source)
    first = register(client, body)
    before = registry.path.read_bytes()

    with monkeypatch.context() as patch:
        patch.setattr(desktop_environments.ProjectDesktopEnvironments, '_write', unexpected)
        assert register(client, body) == first
    assert registry.path.read_bytes() == before

    other = write_material(registry.policy.root, 'copy.txt')
    assert other['sha256'] == source['sha256']
    second = register(client, {**body, 'sources': [other]})
    assert second != first
    assert [entry['id'] for entry in client.get(ENVIRONMENTS).json()['managed']] == [first, second]


def test_interface_grants_are_distinct_and_keep_the_control_label_local(client, project):
    registry, *_ = project
    source = write_material(registry.policy.root, 'tasks.txt')
    payload = {**registration(client, source), 'output_format': 'json'}
    plain = register(client, payload)
    condition = {'state': 'selected', 'label': '周报.txt'}
    body = {**payload, 'interface_check': condition}
    selected = register(client, body)
    assert selected != plain and register(client, body) == selected
    other = register(client, {**body, 'interface_check': {**condition, 'state': 'present'}})
    assert other != selected
    targeted = {**condition, 'role':'listitem'}
    check_only = register(client, {**body, 'interface_check':targeted})
    automatic = register(client, {**body, 'interface_check':{**targeted,'select_if_needed':True}})
    assert check_only != automatic
    assert registry.capabilities()[automatic].visual.interface_check.select_if_needed
    assert not registry.capabilities()[check_only].visual.interface_check.select_if_needed
    for invalid in ({**condition,'select_if_needed':True}, {**targeted,'state':'present','select_if_needed':True}):
        assert client.post(ENVIRONMENTS,json={**body,'interface_check':invalid}).status_code == 422
    catalog = client.get(ENVIRONMENTS).json()
    assert catalog['managed'][1]['interface_check'] == condition
    operation = next(item for item in catalog['computer'] if item['id'] == selected)
    assert operation['terminal_only'] and 'target' not in operation['inputs'] and not operation['managed_target']
    assert '周报.txt' not in str(catalog['computer'])
    assert client.post(ENVIRONMENTS, json={**body, 'output_format': 'txt'}).status_code == 422
    assert client.post(ENVIRONMENTS, json={**body, 'interface_check': {**condition, 'label':' '}}).status_code == 422


def test_reordering_the_same_sources_reuses_the_original_authorization(client, project):
    registry, *_ = project
    sources = [write_material(registry.policy.root, name) for name in ('first.txt', 'second.txt')]
    body = registration(client, *sources)
    selected = register(client, body)

    response = client.post(ENVIRONMENTS, json={**body, 'sources': sources[::-1]})
    assert response.status_code == 201, response.text
    assert response.json()['selected'] == selected
    assert response.json()['sources'] == sources
    assert [entry.id for entry in registry.entries()] == [selected]


def test_launcher_change_requires_fresh_review_and_invalidates_saved_binding(client, project):
    registry, launch, *_ = project
    source = write_material(registry.policy.root, 'reviewed.txt')
    stale = registration(client, source)
    write_launcher(launch, revision=b'second revision')

    assert client.post(ENVIRONMENTS, json=stale).status_code == 409
    assert not registry.path.exists()
    current = registration(client, source)
    assert current['application_digest'] != stale['application_digest']
    selected = register(client, current)
    assert check(client, selected=selected)['state'] == 'ready'

    write_launcher(launch, revision=b'third revision')
    saved = check(client, selected=selected)
    assert saved['state'] == 'changed'
    assert 'application_digest' not in saved


def test_saved_sources_are_checked_against_reviewed_content(client, project):
    registry, *_ = project
    workspace = registry.policy.root
    source = write_material(workspace, 'reviewed.txt')
    stable = write_material(workspace, 'retained.txt', b'Stable contents')
    body = registration(client, source, stable)
    selected = register(client, body)
    before = registry.path.read_bytes()
    updated = write_material(workspace, source['path'], b'Replacement document contents')

    result = check(client, selected=selected)
    assert result['sources'] == [
        {'path': source['path'], 'state': 'unavailable'},
        {'path': stable['path'], 'state': 'ready', 'source': stable},
    ]
    assert updated['sha256'] not in str(result)
    assert client.post(ENVIRONMENTS, json=body).status_code == 409
    assert client.post(ENVIRONMENTS, json={**body, 'sources': [stable, stable]}).status_code == 409
    assert registry.path.read_bytes() == before


def test_oversized_registry_update_preserves_existing_authorization(client, project, monkeypatch):
    registry, *_ = project
    workspace = registry.policy.root
    body = registration(client, write_material(workspace, 'reviewed.txt'))
    selected = register(client, body)
    before = registry.path.read_bytes()
    monkeypatch.setattr(desktop_environments, '_MAX_STORE_BYTES', len(before))

    extra = write_material(workspace, '新增材料.txt')
    response = client.post(ENVIRONMENTS, json={**body, 'sources': [extra]})
    assert response.status_code == 409, response.text
    assert registry.path.read_bytes() == before
    assert register(client, body) == selected
    assert [entry.id for entry in registry.entries()] == [selected]


def test_check_requires_current_local_session_and_disallows_raw_paths(client, monkeypatch):
    monkeypatch.setattr(desktop_environments, 'resolve_application', unexpected)
    body = {'application': APPLICATION}
    for headers in (
        {'X-FlowCraft-Session': ''}, {'X-FlowCraft-Session': 'outdated'}, {'X-FlowCraft-Local': ''},
        {'Origin': 'https://outside.invalid'}, {'Host': 'outside.invalid'},
    ):
        assert client.post(CHECK, json=body, headers=headers).status_code == 403

    marker = 'private-user-path-marker'
    response = client.post(CHECK, json={'application': {**APPLICATION, 'executable': marker}})
    assert response.status_code == 422
    assert marker not in response.text


def test_saved_authorization_cannot_be_checked_from_another_project(client, project, tmp_path):
    registry, *_ = project
    source = write_material(registry.policy.root, 'reviewed.txt')
    selected = register(client, registration(client, source))
    second_workspace = tmp_path / 'another-workspace'
    second_workspace.mkdir()
    with local_client(registry.root, second_workspace) as other:
        response = other.post(CHECK, json={'environment_id': selected})
        assert response.status_code == 409, response.text
        assert source['path'] not in response.text
        assert source['sha256'] not in response.text
