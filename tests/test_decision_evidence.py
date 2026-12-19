"""Offline tests of routing, independent readback and the real input/model ledgers."""
from dataclasses import asdict, replace
from io import BytesIO
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from flowcraft.computer.agent import ComputerDecider, run_computer_agent
from flowcraft.computer.artifact_task import InterfaceCheck, VisualArtifactTask, run_visual_artifact
from flowcraft.computer.hosts.artifact_application import artifact_policy
from flowcraft.computer.interface_actions import propose_state_change
from flowcraft.computer.protocol import Capture, Control, PreparedAction, VerificationEvidence
from flowcraft.computer.session import ComputerSession
from flowcraft.computer.window_messages import WindowBinding
from flowcraft.execution.control import Budget, RunOptions, RuntimeControl
from flowcraft.models.gateway import ModelError


BINDING = WindowBinding(50, 60, 100., 'test-desktop')
CHECKBOX = Control('c1', 'checkbox', '预览', (5, 4, 80, 20), capabilities=('click',),
                   toggle_state='off', signature='original')
TREE = replace(CHECKBOX, role='treeitem', intents=('expand',), capabilities=('press_key',),
               selected=True, toggle_state=None, expand_state='collapsed')


class Window:
    def __init__(self):
        self.item = CHECKBOX
        self.scope = 'main'
        self.dispatches = []
        self.flags = {}
        self.duplicates = 0
        self.captures = 0

    def check(self):
        pass

    def capture(self):
        self.captures += 1
        c = self.item
        buf = BytesIO()
        Image.new('RGB', (100, 50), 'white').save(buf, format='PNG')
        info = dict(pid=BINDING.pid, runtime_id=(55,), sensitive_ancestor=False, ancestors=[asdict(BINDING)])
        root = {'state_target_counts': {(c.role, c.label): 1 + self.duplicates}}
        private = {'scope_complete': True, 'entries': {c.id: {'info': info}}, 'root_info': root, **self.flags}
        return Capture(buf.getvalue(), 100, 50, self.scope, asdict(BINDING), (c,), (0, 0, 100, 50), private=private)

    def prepare(self, action, observation):
        assert action.target == self.item.id
        def perform():
            self.dispatches.append(action.action)
            if self.item.role == 'checkbox':
                self.item = replace(self.item, toggle_state='on' if self.item.toggle_state == 'off' else 'off', signature='done')
            else:
                self.item = replace(self.item, expand_state='expanded' if action.key == 'ArrowRight' else 'collapsed',
                                    signature='done')
        proof = (VerificationEvidence.TOGGLE_CHANGED if self.item.role == 'checkbox'
                 else VerificationEvidence.EXPANSION_CHANGED)
        return PreparedAction('fixture', 'unknown', self.item, perform, lambda after: proof)

    def can_reuse_frame(self, capture):
        return capture.scope == self.scope

    def close(self):
        return {'confirmed': True}


class Gateway:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def complete_json(self, prompt, *, image_data_url, schema, **options):
        frame = json.loads(prompt)['observation']
        self.calls.append((frame['mode'], bool(image_data_url), frame['frame_id']))
        response = self.answers.pop(0)
        if callable(response):
            response = response()
        reply = dict.fromkeys(schema['required'])
        reply.update(frame_id=frame['frame_id'], **response)
        return reply, {'usage': {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120}}


@pytest.fixture
def make_session(tmp_path):
    opened = []

    def make(*, limit=4, synthetic=True, policy=None):
        directory = tmp_path / str(len(opened))
        directory.mkdir()
        control = RuntimeControl(directory, RunOptions(budget=Budget(max_model_calls=limit, max_tokens=64000)))
        session = ComputerSession(Window(), directory / 'session', control=control, synthetic=synthetic,
                                  policy=policy or (lambda *_: 'allow'))
        opened.append(session)
        return session

    yield make
    for s in opened:
        s.close()


MORE = {'action': 'blocked', 'text': 'evidence_insufficient'}
CLICK = {'action': 'click', 'target': CHECKBOX.id}


def run(session, gateway, steps=4):
    return run_computer_agent(session, ComputerDecider(gateway, synthetic=True), '勾选预览',
                              lambda o: o.capture.controls[0].toggle_state == 'on', max_steps=steps)


@pytest.mark.parametrize('opaque', [False, True])
def test_control_first_or_combined_for_unlabelled_surface(make_session, opaque):
    session = make_session()
    if opaque:
        session.backend.item = replace(CHECKBOX, label='', role='custom', toggle_state=None)
    gateway = Gateway(CLICK)
    if opaque:
        answer = ComputerDecider(gateway, synthetic=True).decide(session, session.observe(), '打开预览')
        assert answer.target == CHECKBOX.id
    else:
        assert run(session, gateway)['state'] == 'SUCCEEDED'
    assert [call[:2] for call in gateway.calls] == [('combined', True) if opaque else ('controls', False)]


def test_visual_supplement_is_a_fresh_budgeted_decision_before_input(make_session):
    session = make_session()
    gateway = Gateway(MORE, CLICK)
    result = run(session, gateway)
    assert result['state'] == 'SUCCEEDED' and result['steps'] == 2
    assert [call[:2] for call in gateway.calls] == [('controls', False), ('combined', True)]
    assert gateway.calls[0][2] != gateway.calls[1][2]
    assert session.control.summary()['model_calls'] == 2
    assert session.backend.dispatches == ['click']


def test_window_title_and_system_buttons_are_not_model_targets(make_session):
    from flowcraft.computer.agent import _public
    from flowcraft.computer.native_driver import ROLES

    frame = make_session().observe()
    chrome = [replace(CHECKBOX, id=role, role=role, label='Private label', value='Private value')
              for role in ('window', ROLES[50037], 'button')]
    frame.capture.private['entries']['button'] = {'info': {'ancestors': [{'role': ROLES[50037]}]}}
    capture = replace(frame.capture, controls=(*chrome, CHECKBOX))
    public = _public(replace(frame, capture=capture), synthetic=True)
    assert [item['id'] for item in public['controls']] == [CHECKBOX.id]
    assert 'Private' not in json.dumps(public)


def test_controls_schema_matches_the_current_page_only(make_session):
    from flowcraft.computer.agent import _public
    from flowcraft.computer.decision_evidence import control_schema

    observation = make_session().observe()
    page = _public(observation, synthetic=True)
    schema = control_schema(page)
    props = schema['properties']
    assert set(props) == set(schema['required']) == {'frame_id','action','target','text','condition'}
    assert props['frame_id']['enum'] == [observation.frame_id]
    assert props['target']['anyOf'][0]['enum'] == [CHECKBOX.id]
    assert set(props['action']['enum']) == {'click','wait','wait_for','blocked','finish','find_controls'}
    page['controls'][0].update(capabilities=['type_text.insert', 'key_combo.undo', 'press_key', 'drag'])
    fields = control_schema(page)['properties']
    assert {'mode','shortcut','key','destination'} <= set(fields)
    assert 'click' not in fields['action']['enum']


def test_malformed_action_records_only_the_validation_rule(make_session):
    session = make_session()
    result = run(session, Gateway(dict(action='click', target='not-an-id-private')))
    assert result['state'] == 'DENIED' and not session.backend.dispatches
    with session.db() as db:
        rejection = db.execute("SELECT record FROM events WHERE kind='agent_decision_rejected'").fetchone()
    assert json.loads(rejection['record'])['rule'] == 'target'
    assert 'not-an-id-private' not in rejection['record']


@pytest.mark.parametrize('why', ['blocked_again', 'untrusted', 'no_budget', 'last_step', 'method', 'stale',
                                 'sensitive', 'unconfirmed', 'coordinates', 'incomplete'])
def test_visual_supplement_cannot_replay_or_escape_scope(make_session, why):
    session = make_session(limit=1 if why == 'no_budget' else 4, synthetic=why != 'untrusted')

    def answer():
        if why == 'method':
            return {'action': 'blocked', 'text': 'method_unavailable'}
        if why == 'coordinates':
            return {'action': 'click', 'x': 10, 'y': 10}
        if why == 'stale':
            session.backend.scope = 'new-dialog'
        if why == 'sensitive':
            session.backend.flags['sensitive_observed'] = True
        if why == 'incomplete':
            session.backend.flags['uia_readback'] = {'status': 'incomplete'}
        if why == 'unconfirmed':
            raise ModelError('network')
        return MORE

    gateway = Gateway(answer, MORE, CLICK)
    result = run(session, gateway, steps=1 if why == 'last_step' else 4)
    expected = {'stale': 'CONFLICT', 'sensitive': 'DENIED', 'incomplete': 'DENIED',
                'unconfirmed': 'MODEL_UNCONFIRMED', 'coordinates': 'DENIED'}
    assert result['state'] == expected.get(why, 'NO_PROGRESS'), result
    assert len(gateway.calls) == (2 if why == 'blocked_again' else 1)
    assert not gateway.calls[0][1] and not session.backend.dispatches


def local(session, item, state):
    session.backend.item = item
    condition = InterfaceCheck(role=item.role, label=item.label, state=state)
    task = VisualArtifactTask(goal='核对控件状态', model='fixture', interface_check=condition)
    host = SimpleNamespace(synthetic=True, binding=BINDING, artifact_ready=None)
    return run_visual_artifact(session, host, session.directory, {'readback_only': True, 'application': {'test': True}},
                               task, lambda: None, gateway=Gateway())


@pytest.mark.parametrize('item,state', [(CHECKBOX, 'checked'), (replace(CHECKBOX, toggle_state='on'), 'unchecked'),
                                        (TREE, 'expanded'), (replace(TREE, intents=('collapse',), expand_state='expanded'), 'collapsed')])
def test_local_proposal_keeps_host_approval_and_proof(make_session, monkeypatch, item, state, tmp_path):
    from flowcraft.computer import artifact_task
    session = make_session(limit=0, policy=artifact_policy(tmp_path / 'input.txt', None))
    approvals = []

    def approve(current, _directory, _handoff, key, _check):
        approvals.append(key)
        assert current is session and not current.backend.dispatches
        current.approve(key, True)
        return True

    monkeypatch.setattr(artifact_task, '_await_approval', approve)
    result = local(session, item, state)
    assert result['state'] == 'SUCCEEDED', result
    assert session.control.summary()['model_calls'] == 0
    assert len(approvals) == result['verified_actions'] == len(session.backend.dispatches) == 1
    assert result['checks'][0]['frame_id'] == result['history'][0]['after_frame_id']


def test_local_proposal_never_turns_denial_into_another_route(make_session, monkeypatch):
    from flowcraft.computer import artifact_task
    session = make_session(policy=lambda *_: 'approve')

    def decline(current, _directory, _handoff, key, _check):
        current.approve(key, False)
        return False

    monkeypatch.setattr(artifact_task, '_await_approval', decline)
    result = local(session, CHECKBOX, 'checked')
    assert result['state'] == 'DENIED' and result['operator_rejected']
    assert not session.backend.dispatches and not session.control.summary()['model_calls']


def test_new_duplicate_invalidates_a_pending_proposal(make_session, monkeypatch):
    from flowcraft.computer import artifact_task
    session = make_session(limit=0, policy=lambda *_: 'approve')

    def changed(current, _directory, _handoff, key, _check):
        current.approve(key, True)
        session.backend.duplicates = 1
        return True

    monkeypatch.setattr(artifact_task, '_await_approval', changed)
    result = local(session, CHECKBOX, 'checked')
    assert result['state'] != 'SUCCEEDED'
    assert not session.backend.dispatches and not session.control.summary()['model_calls']


def test_no_proposal_if_already_done_or_duplicate_hidden(make_session):
    session = make_session()
    assert local(session, CHECKBOX, 'unchecked')['state'] == 'SUCCEEDED'
    assert not session.backend.dispatches and not session.control.summary()['model_calls']
    session = make_session()
    goal = InterfaceCheck(role='checkbox', label='预览', state='checked').expectation()
    for field in ('sensitive_observed','private_shell_namespace','screenshot_only','controls_truncated'):
        session.backend.flags = {field: True}
        assert propose_state_change(session.observe(), BINDING, goal) is None
    session.backend.flags = {}
    session.backend.item = replace(CHECKBOX, toggle_state='indeterminate')
    assert propose_state_change(session.observe(), BINDING, goal) is None
    session.backend.item = CHECKBOX
    session.backend.duplicates = 1
    assert propose_state_change(session.observe(), BINDING, goal) is None


BUTTON = replace(CHECKBOX, role='button', toggle_state=None, intents=('invoke',))


class MovingWindow(Window):
    def __init__(self):
        super().__init__()
        self.item = BUTTON
        self.semantic_id = 'same'

    def move(self):
        self.item = replace(self.item, bounds=(7, 4, 80, 20), signature='moved')
        return CLICK

    def capture(self):
        frame = super().capture()
        frame.private['entries'][self.item.id].update(control=self.item, button_identity=self.semantic_id)
        return frame

    def prepare(self, action, observation):
        target = observation.capture.controls[0]
        assert action.target == target.id

        def click():
            self.dispatches.append(target.bounds)
            self.item = replace(target, focused=True, signature='clicked')

        return PreparedAction(
            'native_uia_invoke', 'unknown', target, click, lambda after: VerificationEvidence.TARGET_FOCUSED
        )


def focus_button(observation):
    return observation.capture.controls[0].focused


def events(session, name):
    with session.db() as db:
        return [json.loads(r[0]) for r in db.execute('SELECT record FROM events WHERE kind=?', (name,))]


@pytest.mark.parametrize('early_change', [False, True])
def test_button_motion_reuses_the_decision_but_checks_the_new_frame(make_session, monkeypatch, early_change):
    session = make_session(limit=1)
    session.backend = window = MovingWindow()
    if early_change:
        from flowcraft.computer.session import ObservationChanged

        refresh = session.refresh

        def prepare_changed(action):
            monkeypatch.setattr(session, 'refresh', refresh)
            raise ObservationChanged('The native control moved during preparation')

        monkeypatch.setattr(session, 'refresh', prepare_changed)
    gateway = Gateway(window.move)
    result = run_computer_agent(
        session, ComputerDecider(gateway, synthetic=True), '预览', focus_button, max_steps=2
    )
    assert result['state'] == 'SUCCEEDED', result
    assert len(gateway.calls) == result['verified_actions'] == len(events(session, 'host_button_relocated')) == 1
    assert window.dispatches == [(7, 4, 80, 20)]
    assert result['history'][0]['before_frame_id'] != gateway.calls[0][2]
    assert '预览' not in str(events(session, 'host_button_relocated'))


def test_moving_an_approved_button_requires_a_new_approval(make_session):
    from flowcraft.computer.agent import resume_computer_agent

    session = make_session(limit=1, policy=lambda *_: 'approve')
    session.backend = window = MovingWindow()
    gateway = Gateway(CLICK)
    decider = ComputerDecider(gateway, synthetic=True)
    first = run_computer_agent(session, decider, '预览', focus_button, max_steps=3)
    assert first['state'] == 'NEEDS_APPROVAL'
    old = first['approval_digest']
    window.move()
    session.approve(old, True)
    moved = resume_computer_agent(session, decider, '预览', focus_button, action_digest=old, max_steps=3)
    assert moved['state'] == 'NEEDS_APPROVAL', moved
    new = moved['approval_digest']
    assert new != old and not window.dispatches
    session.approve(new, True)
    done = resume_computer_agent(session, decider, '预览', focus_button, action_digest=new, max_steps=3)
    assert done['state'] == 'SUCCEEDED' and len(gateway.calls) == len(window.dispatches) == 1
    with session.db() as db:
        assert dict(db.execute('SELECT digest,state FROM approvals')) == {old: 'SUPERSEDED', new: 'CONSUMED'}


@pytest.mark.parametrize(
    'different',
    ['duplicate', 'renamed', 'identity', 'owner', 'shell', 'partial', 'sensitive', 'position', 'peer', 'pixel'],
)
def test_changed_context_cannot_relocate_a_button(make_session, different):
    from flowcraft.computer.button_recovery import ButtonRecovery
    from flowcraft.computer.protocol import ComputerAction

    session = make_session()
    session.backend = window = MovingWindow()
    old = session.observe()
    window.move()
    if different == 'duplicate':
        window.duplicates = 1
    if different == 'renamed':
        window.item = replace(window.item, label='删除')
    if different == 'identity':
        window.semantic_id = 'replaced'
    if different == 'owner':
        window.scope = 'dialog'
    if different == 'shell':
        window.flags['private_shell_namespace'] = True
    if different == 'partial':
        window.flags['scope_complete'] = False
    if different == 'sensitive':
        window.flags['sensitive_observed'] = True
    if different == 'position':
        window.item = replace(window.item, bounds=BUTTON.bounds)
    new = session.observe()
    if different == 'peer':
        peers = (*new.capture.controls, replace(BUTTON, id='other'))
        session.current = replace(new, capture=replace(new.capture, controls=peers))
    action = ComputerAction(**CLICK, frame_id=old.frame_id)
    if different == 'pixel':
        action = action.model_copy(update={'x': 9, 'y': 6})
    recovery = ButtonRecovery()
    recovery.after_refresh_change(session, old, action)
    assert not recovery.pending and not window.dispatches


def test_desktop_workflow_recovers_inside_the_original_step(make_session):
    from flowcraft.desktop.workflow import DesktopPlan, run_desktop_plan
    from flowcraft.records import utc

    session = make_session(limit=1)
    session.backend = window = MovingWindow()
    gateway = Gateway(window.move)
    plan = DesktopPlan.model_validate(
        {
            'name': '预览',
            'nodes': [
                {
                    'id': 'review',
                    'title': '检查预览',
                    'goal': '将焦点移到预览按钮',
                    'inputs': [],
                    'outputs': [],
                    'depends_on': [],
                    'files': [],
                    'checks': [{'target': {'role': 'button', 'label': BUTTON.label}, 'focused': True}],
                }
            ],
        }
    )
    result = run_desktop_plan(
        session,
        plan,
        {},
        ComputerDecider(gateway, synthetic=True),
        presented={'version': plan.version, 'at': utc()},
        persist=lambda _: None,
        max_steps=2,
    )
    assert result['state'] == 'SUCCEEDED', result
    assert len(gateway.calls) == len(result['nodes']['review']['actions']) == len(window.dispatches) == 1
    assert [event['node_id'] for event in result['events'] if event['kind'] == 'host_button_relocated'] == [
        'review'
    ]


def test_second_move_stops_before_a_second_local_correction(make_session, monkeypatch):
    session = make_session(limit=1)
    session.backend = window = MovingWindow()
    gateway = Gateway(window.move)
    refresh = session.refresh

    def moving_again(action):
        if session.current.capture.controls[0].signature == 'moved':
            window.item = replace(window.item, signature='third', bounds=(10, 4, 80, 20))
        return refresh(action)

    monkeypatch.setattr(session, 'refresh', moving_again)
    result = run_computer_agent(
        session, ComputerDecider(gateway, synthetic=True), '预览', focus_button, max_steps=2
    )
    assert result['state'] == 'BUDGET_EXCEEDED', result
    assert not window.dispatches and len(gateway.calls) == 1
    assert len(events(session, 'host_button_relocated')) == 1
