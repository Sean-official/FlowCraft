"""Exercise the real ledger, visual agent and scripted controls without a model or personal app."""
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

from flowcraft.computer import agent, task as task_module
from flowcraft.computer.artifact_task import VisualArtifactTask, run_visual_artifact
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
