from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from flowcraft.computer.application_binding import ApplicationBinding
from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy
from flowcraft.execution.routing import RouteResult
from flowcraft.workspace import desktop_environments
from flowcraft.workflows.nodes import computer_artifact
from flowcraft.workflows.purpose import computer_steps
from flowcraft.workflows.purpose.definition import ComputerNodeSpec


CONTENT = b'An explicitly reviewed synthetic document.\n'
SOURCE = 'materials/input.txt'
OTHER_PATH = 'materials/copy.txt'
FINGERPRINT = sha256(CONTENT).hexdigest()
MODEL = 'synthetic-computer-test'


@pytest.fixture
def registered(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    (workspace / 'materials').mkdir(parents=True)
    (workspace / SOURCE).write_bytes(CONTENT)
    (workspace / OTHER_PATH).write_bytes(CONTENT)
    binding = ApplicationBinding(id='a' * 64, name='Synthetic editor',
                                 executable=str(tmp_path / 'editor.exe'), sha256='b' * 64)
    monkeypatch.setattr(desktop_environments, 'resolve_application', lambda selection: binding)
    monkeypatch.setattr(desktop_environments, 'require_idle', lambda executable: None)
    monkeypatch.setattr(desktop_environments.ModelSettings, 'load',
                        lambda root, *, role: SimpleNamespace(model=MODEL, reasoning_effort='low'))
    policy = FilePolicy(workspace)
    store = desktop_environments.ProjectDesktopEnvironments(tmp_path, policy)
    request = desktop_environments.DesktopEnvironmentRequest.model_validate({
        'application': {'id': binding.id},
        'application_digest': binding.digest,
        'sources': [{'path': SOURCE, 'sha256': FINGERPRINT}],
        'output_format': 'txt',
        'allow_synthetic_frames': True,
    })
    environment = store.register(request)
    return store, policy, environment


@pytest.fixture
def routes(monkeypatch):
    calls = []

    def fake_execute(context, **kwargs):
        calls.append(context)
        return RouteResult('VERIFIED', 'background_cu', 'test', {'admitted': True}, {})

    monkeypatch.setattr(computer_artifact, 'execute_capability', fake_execute)
    return calls


def artifact_task(capabilities, name):
    step = ComputerNodeSpec.model_validate({
        'id': 'convert', 'kind': 'computer', 'capability': name,
        'task': 'Export the test document', 'output': {'kind': 'text', 'format': 'txt'},
    })
    tasks = computer_steps.bind_computer_tasks({'convert': step}, capabilities)
    return tasks['convert'], computer_steps.describe_computer_tasks({'convert': step}, tasks)['convert']


def admit(policy, task, source, fingerprint=FINGERPRINT):
    tools = SimpleNamespace(policy=policy, run_id=str(uuid4()), workflow_version='a' * 64,
                            control=None, event=None)
    return computer_artifact.run_computer_artifact_node(
        tools, 'convert', {'source': str(source), 'expected_sha256': fingerprint}, None, task,
    )


def test_registered_visual_task_uses_the_reviewed_workspace_path(registered, routes):
    store, policy, environment = registered
    task, admission = artifact_task(store.capabilities(), environment.id)

    assert task.application.require_explicit_finish is True
    assert admit(policy, task, SOURCE) == {'admitted': True}
    assert admit(policy, task, policy.root / SOURCE) == {'admitted': True}

    with pytest.raises(Denied, match='workspace path was not reviewed'):
        admit(policy, task, OTHER_PATH)
    assert len(routes) == 2

    same_content_other_path = environment.model_copy(update={
        'sources': (environment.sources[0].model_copy(update={'path': OTHER_PATH}),),
    })
    _, other_admission = artifact_task({environment.id: same_content_other_path.capability()}, environment.id)
    assert admission['registration_sha256'] != other_admission['registration_sha256']
    assert SOURCE not in json.dumps(admission)
    assert not (policy.root / '.flowcraft-artifacts').exists()


def test_registered_visual_task_rejects_changed_bytes_even_after_the_workflow_rebinds(registered, routes):
    store, policy, environment = registered
    task, _ = artifact_task(store.capabilities(), environment.id)
    changed = b'The file now contains other synthetic material.\n'
    (policy.root / SOURCE).write_bytes(changed)

    with pytest.raises(Conflict, match='changed after its upstream verification'):
        admit(policy, task, SOURCE)
    with pytest.raises(Conflict, match='application input changed after review'):
        admit(policy, task, SOURCE, sha256(changed).hexdigest())
    assert not routes
    assert not (policy.root / '.flowcraft-artifacts').exists()


def test_configuration_file_visual_task_still_authorizes_by_fingerprint(registered, routes, tmp_path, monkeypatch):
    _, policy, environment = registered
    monkeypatch.setattr(computer_steps, 'resolve_application', lambda selection: environment.binding)
    config = tmp_path / 'operator-capabilities.json'
    config.write_text(json.dumps({'capabilities': [{
        'id': 'editor', 'application': {'id': environment.binding.id},
        'input_suffix': '.txt', 'output_suffix': '.txt', 'output_kind': 'text', 'verify': 'format',
        'visual': {'allow_synthetic_frames': True, 'synthetic_input_sha256': [FINGERPRINT], 'model': MODEL},
    }]}), encoding='utf-8')
    task, admission = artifact_task(computer_steps.load_computer_capabilities(config), 'editor')

    assert 'require_explicit_finish' not in admission['application']
    assert admit(policy, task, OTHER_PATH) == {'admitted': True}
    changed = b'Different bytes.\n'
    (policy.root / OTHER_PATH).write_bytes(changed)
    with pytest.raises(Denied, match='outside the authorized synthetic visual inputs'):
        admit(policy, task, OTHER_PATH, sha256(changed).hexdigest())
    assert len(routes) == 1
