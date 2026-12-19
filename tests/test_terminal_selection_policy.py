"""Verify the scoped selection grant without a model or a Windows application."""

from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image
import pytest

from flowcraft.computer.artifact_task import InterfaceCheck, VisualArtifactTask, run_visual_artifact
from flowcraft.computer.hosts.artifact_application import artifact_policy
from flowcraft.computer.hosts.selection_policy import load_terminal_selection_grant
from flowcraft.computer.native_driver import GenericNativeBackend, NativeContext
from flowcraft.computer.protocol import ComputerAction, VerificationEvidence
from flowcraft.computer.session import ComputerSession
from flowcraft.computer.window_messages import WindowBinding
from flowcraft.execution.control import Budget, RunOptions, RuntimeControl


NAME = '周报.txt'
WINDOW = WindowBinding(100, 200, 21.0, 'test-private')


def write_record(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')


@pytest.fixture
def frozen_task(tmp_path):
    def make(*, role='listitem', state='selected', select_if_needed=True):
        task = VisualArtifactTask(goal='核对周报是否选中', model='fixture',
                                  interface_check=InterfaceCheck(label=NAME, role=role, state=state,
                                                                 select_if_needed=select_if_needed))
        parent, child = tmp_path / 'parent-run', tmp_path / 'child-run'
        (parent / 'artifact-handoffs').mkdir(parents=True)
        child.mkdir()
        raw = task.model_dump_json().encode('utf-8')
        child.joinpath('task.json').write_bytes(raw)
        admission = {'task_sha256': sha256(raw).hexdigest(), 'readback_only': True,
                     'application': {'allow_synthetic_frames': True}, 'registration_sha256': 'a' * 64}
        handoff = {**admission, 'mode': 'vision', 'target': None, 'run_id': parent.name, 'version': 'version',
                   'node_id': 'inspect', 'child_run_id': child.name}
        write_record(child / 'request.json', {'task_sha256': admission['task_sha256'],
                                              'artifact_handoff': handoff, 'parent_directory': str(parent)})
        write_record(parent / 'artifact-handoffs' / 'inspect.json', handoff)
        write_record(parent / 'manifest.json', {'run_id': parent.name, 'version': handoff['version'],
                                                'schedule': ['inspect'], 'purpose_workflow': {
                                                    'computer_admissions': {'inspect': admission}}})
        return child, handoff, task

    return make


class ListWindow:
    binding = WINDOW
    scope_complete = True
    geometry = staticmethod(lambda: (0, 0, 80, 80))
    dpi = staticmethod(lambda: 96)

    def __init__(self):
        self.selected = False
        self.effects = []
        self.row_details = {}
        self.duplicate = None

    def check(self, hwnd=None):
        assert hwnd in {None, self.binding.hwnd}

    def pixels(self, _method):
        return Image.new('RGB', (80, 80), 'white')

    def snapshot(self):
        root = {'role': 'window', 'name': 'Archive', 'hwnd': self.binding.hwnd, 'pid': self.binding.pid,
                'class_name': 'ArchiveWindow', 'screen_rect': (0, 0, 80, 80), 'runtime_id': (1,)}
        container = {'role': 'list', 'name': 'Entries', 'pid': self.binding.pid, 'screen_rect': (0, 0, 80, 80),
                     'runtime_id': (2,), 'ancestors': [root]}
        row = {'role': 'listitem', 'name': NAME, 'runtime_id': (3,), 'pid': self.binding.pid,
               'screen_rect': (10, 10, 40, 15), 'ancestors': [container, root], 'selected': self.selected,
               'supports_selection': True, 'sensitive_ancestor': False, **self.row_details}
        rows = [root, container, row]
        if self.duplicate is not None:
            rows.append({**row, 'runtime_id': (4,), 'screen_rect': (10, 30, 40, 15), 'offscreen': self.duplicate})
        return [{'info': item} for item in rows]

    def select(self, entry):
        self.effects.append(entry['control'].id)
        self.selected = True

    def backend(self):
        return GenericNativeBackend(lambda: NativeContext(self.binding, self, self.check, 'window'),
                                    uia_factory=lambda _: self)


def prepare_click(backend):
    observation = SimpleNamespace(capture=backend.capture(), frame_id=str(uuid4()))
    target = next(item for item in observation.capture.controls if 'click' in item.capabilities)
    action = ComputerAction(action='click', frame_id=observation.frame_id, target=target.id)
    return action, observation, backend.prepare(action, observation)


@pytest.mark.parametrize('initial_selection', [False, True])
def test_interface_verification_selects_once_without_a_model_or_approval(frozen_task, initial_selection):
    child, handoff, task = frozen_task()
    grant = load_terminal_selection_grant(child, handoff, WINDOW)
    assert grant.task_sha256 == handoff['task_sha256']
    window = ListWindow()
    window.selected = initial_selection
    policy = artifact_policy(child / 'input.zip', None, terminal_selection=grant)
    control = RuntimeControl(child, RunOptions(budget=Budget(max_model_calls=0, max_tokens=0)))
    session = ComputerSession(window.backend(), child / 'session', policy=policy, synthetic=True, control=control)
    try:
        host = SimpleNamespace(synthetic=True, artifact_ready=None, terminal_selection=grant)
        result = run_visual_artifact(session, host, child, handoff, task, lambda: None, gateway=object())
        assert result['state'] == 'SUCCEEDED', result
        assert result['checks'][0]['conditions'] == {'selected': True}
        assert len(window.effects) == result['verified_actions'] == int(not initial_selection)
        assert control.summary()['model_calls'] == 0
        with session.db() as db:
            assert db.execute('SELECT COUNT(*) FROM approvals').fetchone()[0] == 0
            rows = [json.loads(row['record']) for row in db.execute('SELECT record FROM actions')]
        if not initial_selection:
            assert rows[0]['approval_digest'] is None
            assert rows[0]['backend'] == 'native_uia_selection'
            assert rows[0]['verification'] == 'target_selected'
            assert rows[0]['after_frame_id'] == result['checks'][0]['frame_id']
            # First observation, mandatory decision rebind, verified effect.
            assert len(list((session.directory / 'frames').glob('*.json'))) == 3
    finally:
        session.close()


@pytest.mark.parametrize(('role', 'state'), [('listitem', 'selected'), (None, 'selected'), ('treeitem', 'selected'),
                                            ('listitem', 'present'), ('listitem', 'checked')])
def test_previous_grants_keep_their_serialized_form_and_approval_policy(frozen_task, role, state):
    child, handoff, _ = frozen_task(role=role, state=state, select_if_needed=False)
    check = json.loads((child / 'task.json').read_bytes())['interface_check']
    assert 'select_if_needed' not in check
    assert load_terminal_selection_grant(child, handoff, WINDOW) is None


@pytest.mark.parametrize('altered', ['task_bytes', 'request_digest', 'admitted_digest', 'admitted_app', 'parent_receipt'])
def test_grant_uses_the_frozen_task_and_application(frozen_task, altered):
    child, handoff, _ = frozen_task()
    parent = child.parent / handoff['run_id']
    if altered == 'task_bytes':
        path = child / 'task.json'
        path.write_bytes(path.read_bytes() + b' ')
    elif altered == 'parent_receipt':
        write_record(parent / 'artifact-handoffs' / 'inspect.json', {**handoff, 'version': 'other'})
    else:
        path = child / 'request.json' if altered == 'request_digest' else parent / 'manifest.json'
        record = json.loads(path.read_bytes())
        if altered == 'request_digest':
            record['task_sha256'] = '0' * 64
        else:
            admission = record['purpose_workflow']['computer_admissions']['inspect']
            if altered == 'admitted_digest':
                admission['task_sha256'] = '0' * 64
            else:
                admission['application'] = {'allow_synthetic_frames': False}
        write_record(path, record)
    assert load_terminal_selection_grant(child, handoff, WINDOW) is None


@pytest.mark.parametrize('changes', [
    {'row_details': {'name': '周报.TXT'}}, {'row_details': {'role': 'treeitem'}},
    {'selected': True}, {'selected': None}, {'row_details': {'sensitive_ancestor': True}},
    {'row_details': {'toggle_state': 'off'}}, {'row_details': {'expand_state': 'collapsed'}},
    {'binding': replace(WINDOW, hwnd=101)}, {'scope_complete': False}, {'duplicate': False}, {'duplicate': True},
])
def test_unmatched_ambiguous_or_unavailable_selection_keeps_normal_approval(frozen_task, changes):
    child, handoff, _ = frozen_task()
    grant = load_terminal_selection_grant(child, handoff, WINDOW)
    window = ListWindow()
    for name, value in changes.items():
        setattr(window, name, value)
    backend = window.backend()
    try:
        action, observation, prepared = prepare_click(backend)
        assert grant.action_for(observation) is None
        assert artifact_policy(child / 'input.zip', None, terminal_selection=grant)(action, observation, prepared) == 'approve'
        assert window.effects == []
    finally:
        backend.close()


def test_only_a_semantic_selection_in_readback_uses_the_grant(frozen_task):
    child, handoff, _ = frozen_task()
    grant = load_terminal_selection_grant(child, handoff, WINDOW)
    backend = ListWindow().backend()
    try:
        click, observation, prepared = prepare_click(backend)
        source = child / 'input.zip'
        policy = artifact_policy(source, None, terminal_selection=grant)
        for action in (ComputerAction(action='click', frame_id=click.frame_id, x=10, y=10),
                       ComputerAction(action='open', frame_id=click.frame_id, target=click.target),
                       ComputerAction(action='press_key', frame_id=click.frame_id, target=click.target, key='Enter')):
            assert policy(action, observation, prepared) == 'approve'
        assert policy(click, observation, replace(prepared, effect='commit')) == 'approve'
        assert policy(click, observation, replace(prepared, backend='native_window_messages')) == 'approve'
        assert artifact_policy(source, child / 'output.zip', terminal_selection=grant)(click, observation, prepared) == 'approve'
    finally:
        backend.close()


def test_granted_selection_accepts_only_readback_of_the_same_item_and_window(frozen_task):
    child, handoff, _ = frozen_task()
    grant = load_terminal_selection_grant(child, handoff, WINDOW)
    window = ListWindow()
    backend = window.backend()
    try:
        click, observation, prepared = prepare_click(backend)
        assert grant.action_for(observation) == click
        assert grant.ready(observation.capture, selected=False)
        assert not grant.ready(observation.capture, selected=True)
        policy = artifact_policy(child / 'input.zip', None, terminal_selection=grant)
        other_evidence = replace(prepared, verify=lambda _: VerificationEvidence.OWNED_SCOPE_CHANGED)
        assert policy(click, observation, other_evidence) == 'allow'
        assert policy(click, observation, prepared) == 'allow'
        assert prepared.verify(backend.capture()) is False
        prepared.perform()
        selected = backend.capture()
        assert grant.ready(selected, selected=True)
        assert not grant.ready(selected, selected=False)
        assert prepared.verify(selected) is VerificationEvidence.TARGET_SELECTED
        assert other_evidence.verify(selected) is False
        assert prepared.verify(replace(selected, binding={**selected.binding, 'hwnd': 101})) is False
        assert prepared.verify(replace(selected, private={**selected.private, 'scope_complete': False})) is False
        window.row_details['runtime_id'] = (5,)
        assert prepared.verify(backend.capture()) is False
    finally:
        backend.close()


@pytest.mark.parametrize('offscreen', [False, True])
def test_already_selected_item_does_not_satisfy_a_duplicate_name(frozen_task, offscreen):
    child, handoff, _ = frozen_task()
    grant = load_terminal_selection_grant(child, handoff, WINDOW)
    window = ListWindow()
    window.selected = True
    window.duplicate = offscreen
    backend = window.backend()
    try:
        assert not grant.ready(backend.capture(), selected=True)
        assert window.effects == []
    finally:
        backend.close()
