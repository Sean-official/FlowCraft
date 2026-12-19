"""Exercise the real ledger, visual agent and scripted controls without a model or personal app."""
from dataclasses import replace
from io import BytesIO
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from flowcraft.computer import agent, task as task_module
from flowcraft.computer.artifact_task import InterfaceCheck, VisualArtifactTask, run_visual_artifact
from flowcraft.computer.protocol import Capture, ComputerAction, Control, PreparedAction
from flowcraft.computer.session import ComputerSession
from flowcraft.computer.task import Target, TaskExpectation, expectation_result, run_background_task
from flowcraft.computer.transitions import ClickTransition
from flowcraft.execution.file_policy import Conflict


LEFT = Control('left', 'list', '收件箱', (0, 0, 60, 64))
RIGHT = Control('right', 'list', '已处理', (60, 0, 60, 64))
ROW = Control('a', 'listitem', '周报', (0, 0, 30, 20), selected=False, capabilities=('click',),
              container_id='left', signature='row-a')
OTHER = replace(ROW, id='b', bounds=(60, 0, 30, 20), container_id='right')
SELECTOR = dict(role='listitem', label='周报', container={'role': 'list', 'label': '收件箱'})
CHECK = TaskExpectation(target=Target(**SELECTOR), selected=True)
TASK = {'steps': [{'action': 'click', 'target': SELECTOR, 'ensure': {'selected': True}}],
        'expect': [{'target': SELECTOR, 'selected': True}], 'settle_seconds': 2}


def frame(*controls, **private):
    stream = BytesIO()
    Image.new('RGB', (120, 64), 'white').save(stream, format='PNG')
    return Capture(stream.getvalue(), 120, 64, 'main', {'pid': 1, 'created': 22, 'desktop': 'test'},
                   controls, (0, 0, 120, 64), private=private)


class Window:
    def __init__(self):
        self.frames = []
        self.dispatched = []
        self.captures = 0

    def capture(self):
        self.captures += 1
        return self.frames.pop(0) if len(self.frames)>1 else self.frames[0]

    def check(self):
        pass

    def prepare(self, action, observation):
        target = next(item for item in observation.capture.controls if item.id == action.target)
        return PreparedAction('fixture', 'interaction', target, lambda: self.dispatched.append(target.id),
                              lambda after: True)

    def close(self):
        return {'confirmed': True}


@pytest.fixture
def session(tmp_path):
    window = Window()
    active = ComputerSession(window, tmp_path / 'session', synthetic=True, policy=lambda *_:'allow')
    try:
        yield active
    finally:
        active.close()


@pytest.mark.parametrize('already_done', [True, False])
def test_visual_terminal_does_not_save_a_document(session, monkeypatch, already_done):
    from flowcraft.workflows.nodes.computer_artifact import _confirmed_interface

    done = frame(LEFT, replace(ROW, selected=True))
    idle = frame(LEFT, ROW)
    session.backend.frames = [done] if already_done else [idle, idle, idle, done]

    class Decisions:
        def __init__(self, *args, **kwargs):
            assert kwargs.get('staged_output') is None

        def decide(self, session, observation, goal, history, *, step):
            assert 'Save the result' not in goal and '周报' in goal
            assert step == 1
            return ComputerAction(action='click', frame_id=observation.frame_id, target='a')

    monkeypatch.setattr(agent, 'ComputerDecider', Decisions)
    task = VisualArtifactTask(goal='选择周报', model='fixture',
                              interface_check=InterfaceCheck(label='周报', state='selected'))
    exchange = {'application': {'allow_synthetic_frames': True}, 'readback_only': True}
    host = SimpleNamespace(synthetic=True, artifact_ready=None)
    terminal = run_visual_artifact(session, host, session.directory, exchange, task, lambda: None, gateway=object())
    assert terminal['state'] == 'SUCCEEDED', terminal
    assert session.backend.dispatched == ([] if already_done else ['a'])
    receipt = dict(state='SUCCEEDED', artifact_state='PASSED', cleanup={'confirmed': True},
                   desktop_released=True, worker_released=True, task=terminal,
                   session_ledger={'verified_count': len(session.backend.dispatched)})
    assert _confirmed_interface(receipt, task)
    assert not _confirmed_interface({**receipt, 'desktop_released': False}, task)
    assert not _confirmed_interface({**receipt, 'session_ledger': {'verified_count': 99}}, task)
    assert not _confirmed_interface({**receipt, 'task': {**terminal, 'latest_frame_id': 'other'}}, task)
    terminal['checks'][0]['target_digest'] = '0' * 64
    assert not _confirmed_interface(receipt, task)


def test_terminal_target_can_disambiguate_a_list_entry_and_its_edit_child():
    from flowcraft.computer.task import terminal_checks
    selected = replace(ROW, selected=True)
    observation = SimpleNamespace(frame_id='test', capture=frame(LEFT, selected, replace(ROW, id='edit', role='edit')))
    def passes(**options):
        check = InterfaceCheck(label='周报',state='present', **options)
        return terminal_checks(observation, [check.expectation()])[0]['passed']
    assert not passes()
    assert passes(role='listitem')
    observation.capture = frame(LEFT, selected, OTHER)
    assert not passes(role='listitem')


@pytest.mark.parametrize('recover', [True,False])
def test_first_decision_render_can_settle_but_retries_are_bounded(session, monkeypatch, recover):
    from flowcraft.computer.window_messages import WindowRenderUnavailable

    attempts = []
    def render():
        attempts.append(True)
        if not recover or len(attempts) < 3:
            raise WindowRenderUnavailable('printwindow_full', 'no_usable_render')
        return frame(LEFT, ROW)

    monkeypatch.setattr(session.backend,'capture',render)
    result = agent.run_computer_agent(session, None, '检查列表', lambda obs: True)
    assert result['state'] == ('SUCCEEDED' if recover else 'CONFLICT')
    assert len(attempts)==3 and not session.backend.dispatched


def test_render_failure_after_input_never_restarts_decision_loop(session, monkeypatch):
    from flowcraft.computer.window_messages import WindowRenderUnavailable
    def render():
        if session.backend.dispatched:
            raise WindowRenderUnavailable('printwindow_full','no_usable_render')
        return frame(LEFT, ROW)
    class Choose:
        def decide(self, session, observation, goal, history, *, step):
            return ComputerAction(action='click',frame_id=observation.frame_id,target='a')

    monkeypatch.setattr(session.backend,'capture',render)
    result = agent.run_computer_agent(session,Choose(),'选择列表',lambda obs: False)
    assert result['state']=='UNKNOWN'
    assert session.backend.dispatched==['a']


@pytest.mark.parametrize('corrected', [True,False])
def test_premature_finish_gets_one_fresh_decision_without_redispatch(session, monkeypatch, corrected):
    from flowcraft.computer.artifact_task import _InterfaceVerifier
    from flowcraft.execution.control import RunOptions,Budget,RuntimeControl

    (session.directory/'budget-test').mkdir()
    session.control = RuntimeControl(session.directory/'budget-test', RunOptions(
        budget=Budget(max_model_calls=3,max_tokens=100000)))
    idle = frame(LEFT, ROW)
    done = frame(LEFT,replace(ROW,selected=True))
    monkeypatch.setattr(session.backend,'capture',lambda: done if session.backend.dispatched else idle)
    monkeypatch.setattr(_InterfaceVerifier,'on_finish',lambda self,obs:self(obs))
    prompts=[]
    class LocalGateway:
        def complete_json(self,prompt,*,schema,**_):
            data=json.loads(prompt)
            prompts.append(data)
            reply=dict.fromkeys(schema['required'])
            reply.update(action='finish',frame_id=data['observation']['frame_id'])
            if corrected and len(prompts)==2:
                reply.update(action='click',target='a')
            return reply, {'usage':{'input_tokens':10,'output_tokens':5,'total_tokens':15}}

    task=VisualArtifactTask(goal='选择周报',model='fixture',interface_check=InterfaceCheck(label='周报',state='selected'))
    result=run_visual_artifact(session,SimpleNamespace(synthetic=True,artifact_ready=None),session.directory,
        {'application':{'allow_synthetic_frames':True},'readback_only':True},task,lambda:None,gateway=LocalGateway())
    assert result['state']==('SUCCEEDED' if corrected else 'CONFLICT'),result
    assert len(prompts)==2
    assert prompts[0]['observation']['frame_id'] != prompts[1]['observation']['frame_id']
    assert prompts[1]['route_feedback'][0]['status']=='condition_not_met'
    assert session.backend.dispatched==(['a'] if corrected else [])
    assert result['verified_actions']==int(corrected)


def test_wait_is_observation_not_a_dispatched_input(session):
    idle=frame(LEFT,ROW)
    done=frame(LEFT,replace(ROW,selected=True))
    session.backend.frames=[idle,idle,done]
    class Wait:
        def decide(self, session, observation, goal, history, *, step):
            return ComputerAction(action='wait',frame_id=observation.frame_id)
    result=agent.run_computer_agent(session,Wait(),'等待选中',lambda obs:obs.capture.controls[1].selected)
    assert result['state']=='SUCCEEDED'
    assert result['verified_actions']==0 and not session.backend.dispatched


def test_budget_stop_only_when_no_input_model_or_cleanup_uncertainty():
    from flowcraft.workflows.nodes.computer_artifact import _interface_stopped_before_input
    receipt = dict(state='BUDGET_EXCEEDED', artifact_state='PASSED', cleanup={'confirmed':True},
                   runtime={'model_calls':0, 'limits':{'max_model_calls':0}},
                   task={'state':'BUDGET_EXCEEDED','verified_actions':0,'history':[],'steps':0},
                   worker_released=True, desktop_released=True, worker_exit_code=0,
                   session_ledger={'state':'CLEAR','verified_count':0,'errors':[],'unconfirmed_action_ids':[]})
    assert _interface_stopped_before_input(receipt)
    for field, update in [('task', {'steps':1}),('runtime',{'model_calls':1}),('session_ledger',{'state':'UNKNOWN'}),
                          ('session_ledger',{'verified_count':1}), ('cleanup',{'confirmed':False})]:
        assert not _interface_stopped_before_input({**receipt, field:{**receipt[field], **update}})
    assert not _interface_stopped_before_input({**receipt,'desktop_released':False})


def test_terminal_wait_only_reads_the_same_complete_window(session):
    from flowcraft.computer.artifact_task import _InterfaceVerifier

    selected = replace(ROW, selected=True)
    done = frame(LEFT, selected)
    verify = _InterfaceVerifier(session, [InterfaceCheck(label='周报', state='selected').expectation()], lambda: None)
    session.backend.frames = [frame(LEFT, selected, OTHER), frame(LEFT, selected, scope_complete=False),
                              frame(LEFT, replace(selected, sensitive=True)), frame(LEFT, ROW), done]
    assert not verify(session.observe())
    assert not verify(session.observe())
    assert not verify(session.observe())
    assert verify.on_finish(session.observe())
    session.backend.frames = [frame(LEFT, ROW), replace(done, scope='modal')]
    with pytest.raises(Conflict):
        verify.on_finish(session.observe())
    assert not session.backend.dispatched


def test_wait_for_disabled_row_and_delayed_value_dispatches_once(session):
    enabled = frame(LEFT, RIGHT, ROW, OTHER)
    done = frame(LEFT, RIGHT, replace(ROW, selected=True), OTHER)
    session.backend.frames = [frame(LEFT, RIGHT, replace(ROW, enabled=False), OTHER), enabled,
                              enabled, enabled, done]
    result = run_background_task(session, TASK)
    assert result['state']=='SUCCEEDED' and result['verified_actions']==1
    assert session.backend.dispatched == ['a']
    assert result['history'][0]['field_readback_frame_id'] != result['history'][0]['after_frame_id']
    assert len(session.observations)==1
    assert len(list((session.directory/'frames').glob('*.png'))) >= 6
    assert ClickTransition(Target(**SELECTOR), CHECK)(enabled, ROW, done)
    assert not ClickTransition(Target(**SELECTOR), CHECK)(enabled, OTHER, done)


@pytest.mark.parametrize('first,second,reason', [
    (frame(LEFT, ROW, replace(ROW,id='x',enabled=False)), None, 'target_ambiguous'),
    (frame(LEFT, ROW, replace(LEFT,id='x')), None, 'target_ambiguous'),
    (frame(LEFT, replace(ROW,sensitive=True)), None, 'target_unavailable'),
    (frame(LEFT, replace(ROW,enabled=False)), frame(LEFT,replace(ROW,id='new')), 'target_changed'),
    (frame(LEFT), replace(frame(LEFT,ROW),scope='popup'), 'target_changed'),
    (frame(replace(LEFT,enabled=False)), frame(replace(LEFT,id='new'),replace(ROW,container_id='new')), 'target_changed'),
])
def test_ambiguous_sensitive_or_replaced_controls_never_receive_input(session,first,second,reason):
    session.backend.frames=[first,second or frame(LEFT,ROW)]
    result=run_background_task(session,TASK)
    assert result['state']=='CONFLICT'
    assert result['failures'][0]['reason']==reason
    assert result['failures'][0]['dispatch']=='not_started'
    assert session.backend.dispatched==[]
    assert session.backend.captures==(2 if second else 1)


def test_missing_container_or_partial_tree_cannot_prove_absence():
    absent = TaskExpectation(target=Target(**SELECTOR),present=False)
    assert expectation_result(frame(RIGHT,OTHER),absent) is None
    assert expectation_result(frame(LEFT,RIGHT,OTHER),absent) is True
    assert expectation_result(frame(LEFT,controls_truncated=True),absent) is None
    assert 'container' not in Target(role='edit').model_dump()


def test_final_check_cannot_succeed_in_a_different_window(session):
    session.backend.frames = [frame(LEFT,ROW),replace(frame(LEFT,replace(ROW,selected=True)),scope='popup')]
    result = run_background_task(session,{**TASK,'steps':[]})
    assert result['state']=='CONFLICT'
    assert result['failures'][0]['reason']=='target_changed'
    assert session.backend.dispatched==[]


def test_delayed_readback_rejects_replaced_control_without_a_second_click(session):
    enabled = frame(LEFT,ROW)
    session.backend.frames = [enabled, enabled, enabled, frame(LEFT,replace(ROW,id='replacement',selected=True))]
    result = run_background_task(session,TASK)
    assert result['state']=='CONFLICT'
    assert result['failures'][0]['reason']=='target_changed'
    assert session.backend.dispatched==['a']


def test_no_wait_by_default_and_no_retry_after_cancellation(session,monkeypatch):
    session.backend.frames=[frame(LEFT,replace(ROW,enabled=False)),frame(LEFT,ROW)]
    result=run_background_task(session,{**TASK,'settle_seconds':0})
    assert result['state']=='CONFLICT' and session.backend.captures==1
    session.backend.frames=[frame(LEFT),frame(LEFT,ROW)]
    monkeypatch.setattr(task_module,'time',SimpleNamespace(monotonic=lambda:0,sleep=lambda _:session.cancel()))
    result=run_background_task(session,TASK)
    assert result['state']=='CANCELLED'
    assert session.backend.dispatched==[]


def test_wait_for_requires_complete_tree_and_original_window(session):
    session.backend.frames=[frame(LEFT,ROW,uia_readback={'status':'incomplete'}),frame(LEFT,ROW)]
    current=session.observe()
    def wait(obs):
        return session.act(ComputerAction(action='wait_for',frame_id=obs.frame_id,text='周报',condition='enabled'))
    assert wait(current)['verification']=='condition_met'
    assert session.backend.captures==2
    session.backend.frames=[frame(LEFT),replace(frame(LEFT,ROW),scope='another')]
    with pytest.raises(Conflict):
        wait(session.observe())
    assert session.current is None and not session.backend.dispatched


@pytest.mark.parametrize('actions,expected', [
    (['save','edit','finish'],'SUCCEEDED'),
    (['finish'],'CONFLICT'),
    (['save','blocked'],'NO_PROGRESS'),
])
def test_project_output_is_not_final_just_because_it_was_saved(session, monkeypatch, actions, expected):
    save=replace(ROW,id='save',label='另存为')
    edit=replace(ROW,id='edit',label='修改并保存')
    session.backend.frames=[frame(LEFT,save,edit)]
    verifications=[]
    def verify(_):
        verifications.append(list(session.backend.dispatched))
        return bool(session.backend.dispatched)
    class Decisions:
        def __init__(self,*args,**kwargs):
            pass
        def decide(self, session, observation, goal, history, *, step):
            choice=actions[step-1]
            if choice=='blocked':
                return ComputerAction(action=choice,frame_id=observation.frame_id,text='evidence_insufficient')
            if choice=='finish':
                return ComputerAction(action=choice,frame_id=observation.frame_id)
            return ComputerAction(action='click',frame_id=observation.frame_id,target=choice)
    monkeypatch.setattr(agent,'ComputerDecider',Decisions)
    host=SimpleNamespace(synthetic=True,artifact_ready=verify,wait_for_artifact=verify)
    exchange={'application':{'require_explicit_finish':True},'input_suffix':'.txt','output_suffix':'.txt','max_bytes':8192}
    result=run_visual_artifact(session,host,session.directory,exchange,
        VisualArtifactTask(goal='另存副本后修改并保存',model='fixture'),lambda:None,gateway=object())
    assert result['state']==expected,result
    assert verifications==([['save','edit']] if expected=='SUCCEEDED' else [])
    assert session.backend.dispatched==[act for act in actions if act in ('save','edit')]
