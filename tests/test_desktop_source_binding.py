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


def test_terminal_workflow_preserves_reviewed_grant_and_delivers_only_verified_receipt(registered, tmp_path, monkeypatch):
    from flowcraft.computer import task_service
    from flowcraft.computer.artifact_handoff import admit_artifact_application
    from flowcraft.computer.session import write_new
    from flowcraft.computer.task import terminal_checks
    from flowcraft.computer.protocol import Control
    from flowcraft.workflows.purpose.definition import validate_purpose_editor
    from flowcraft.workflows.runner import run_workflow

    store, policy, original = registered
    body = {'application': {'id': original.binding.id}, 'sources': original.sources, 'output_format': 'json',
            'interface_check': {'label': '月报', 'state': 'selected'}, 'allow_synthetic_frames': True}
    grant = store.register(desktop_environments.DesktopEnvironmentRequest.model_validate(body))
    step = {'id':'select', 'kind':'computer', 'capability':grant.id, 'task':'选中月报',
            'inputs':{'source':{'path':SOURCE, 'sha256':FINGERPRINT}}, 'output':{'kind':'json','format':'json'}}
    spec = validate_purpose_editor(dict(schema_version=5, name='核对选中状态', nodes=[step], order=[], bindings=[],
                                       deliverables=[{'name':'核验记录', 'source':{'node':'select','output':'path'}}]))
    seen = []

    def supervisor(path, sha, provider, *, run_id, parent_control, handoff):
        seen.append(handoff)
        assert handoff['mode']=='vision' and handoff['readback_only'] is True and handoff['target'] is None
        write_new(path.parent / 'request.json', {'artifact_handoff': handoff})
        application, _ = admit_artifact_application(path.parent)
        assert application.binding == original.binding
        _, actual, task = task_service._task(path, visual=True)
        assert actual == sha and task.interface_check == grant.interface_check
        item = Control('row', 'listitem', '月报', (2, 2, 30, 20), selected=True)
        frame = SimpleNamespace(frame_id=str(uuid4()), capture=SimpleNamespace(controls=[item], private={}))
        return dict(state='SUCCEEDED', passed=True, artifact_state='PASSED', cleanup={'confirmed':True},
                    worker_released=True, desktop_released=True, session_ledger={'state':'CLEAR','verified_count':1},
                    task=dict(state='SUCCEEDED', verified_actions=1, latest_frame_id=frame.frame_id,
                              checks=terminal_checks(frame,task.expect)))

    monkeypatch.setattr(task_service, '_directory', lambda uid: tmp_path / uid)
    monkeypatch.setattr(task_service, '_run', supervisor)
    report, directory = run_workflow(spec, policy.root, tmp_path / 'runs', computer_authorized=True,
                                     computer_capabilities=store.capabilities())
    assert report['status']=='SUCCEEDED', (report.get('failure'),len(seen))
    assert len(seen)==1 and seen[0]['registration_sha256']==grant.capability().visual.registration_sha256
    receipt = policy.bound(report['outputs']['select']['path'])
    assert receipt.is_relative_to(policy.root / '.flowcraft-artifacts' / directory.name)
    assert json.loads(receipt.read_bytes())['checks'][0]['conditions']=={'selected':True}
    assert (policy.root / SOURCE).read_bytes()==CONTENT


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
