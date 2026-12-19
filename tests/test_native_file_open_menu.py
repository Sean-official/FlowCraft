"""Exercise the observed native File > Open route without running a Windows app."""

from dataclasses import replace
import json
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image
import pytest

from flowcraft.computer.file_menu import OpenMenu
from flowcraft.computer.agent import ComputerDecider
from flowcraft.computer.hosts.artifact_application import artifact_policy
from flowcraft.computer.native_driver import GenericNativeBackend, NativeContext
from flowcraft.computer.protocol import ComputerAction, Observation, VerificationEvidence
from flowcraft.computer.screenshot_surface import ScreenshotAccess
from flowcraft.computer.session import ComputerSession, NeedsApproval, ObservationChanged
from flowcraft.computer.shell_dialog import staged_file_action
from flowcraft.computer.window_messages import NativeWindow, WindowBinding
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked, Unsupported
from flowcraft.execution.control import Budget, RunOptions, RuntimeControl


class Window:
    def __init__(self):
        self.binding = WindowBinding(10, 100, 2.0, 'private')
        self.menu = OpenMenu(17, 21, 1, 50, '打开压缩文件', (24, 37, 42, 15))
        self.scope = 'main'
        self.title = '查找压缩文件'
        self.owners = (10,)
        self.posts = []

    def check(self):
        pass

    def geometry(self):
        return (20, 30, 220, 150)

    def dpi(self):
        return 96

    def pixels(self, method):
        return Image.new('RGB', (200, 120), 'white')

    def private_shell_namespace(self):
        return self.scope == 'dialog'

    def file_open_menu(self):
        return self.menu if self.scope == 'main' else None

    def popup_owners(self):
        return self.owners

    def post_file_open_menu(self, menu):
        assert menu == self.menu
        self.posts.append(menu)
        self.scope = 'dialog'
        self.binding = replace(self.binding, hwnd=11)

    def snapshot(self):
        root = {'role': 'window', 'hwnd': self.binding.hwnd, 'pid': self.binding.pid,
                'screen_rect': (20, 30, 200, 120), 'runtime_id': (1,),
                'class_name': '#32770' if self.scope == 'dialog' else 'App',
                'name': self.title if self.scope == 'dialog' else 'App'}
        if self.scope != 'dialog':
            return [{'info': root}]
        field = {'role': 'edit', 'name': '文件名(N)', 'automation_id': '1001',
                 'screen_rect': (24, 75, 120, 20), 'pid': self.binding.pid, 'value': '',
                 'supports_value': True, 'ancestors': [root], 'runtime_id': (2,)}
        button = {'role': 'button', 'name': '打开(O)', 'automation_id': '1',
                  'screen_rect': (145, 75, 60, 20), 'pid': self.binding.pid,
                  'ancestors': [root], 'runtime_id': (3,)}
        return [{'info': item} for item in (root, field, button)]


def fixture_backend(window, screenshot=True):
    access = ScreenshotAccess() if screenshot else None
    return GenericNativeBackend(lambda: NativeContext(window.binding, window, window.check,
        window.scope, screenshot_access=access), uia_factory=lambda _: window)


def observe(backend):
    return Observation('test', str(uuid4()), None, '', 0, backend.capture())


def open_action(observation):
    target = observation.capture.private['file_open_target']
    assert target is not None
    return ComputerAction(action='open', frame_id=observation.frame_id, target=target.id)


@pytest.mark.parametrize('verified,button,cancel,expected', [
    (True, '打开(O)', '取消', True),
    (False, '打开(O)', '取消', False),
    (True, '保存(S)', '取消', False),
    (True, '打开(O)', None, False),
    (True, '打开(O)', '关闭', False),
])
def test_application_caption_requires_owned_standard_open_dialog(verified, button, cancel, expected):
    window = Window()
    window.title = 'ArchiveManager'
    window.application_named_dialog = lambda title: verified and title == window.title
    original = window.snapshot

    def snapshot():
        rows = original()
        if window.scope == 'dialog':
            primary = rows[-1]['info']
            primary['name'] = button
            if cancel:
                rows.append({'info': {**primary, 'runtime_id': (4,), 'name': cancel,
                                      'automation_id': '2', 'screen_rect': (145, 100, 60, 20)}})
        return rows

    window.snapshot = snapshot
    backend = fixture_backend(window)
    first = observe(backend)
    prepared = backend.prepare(open_action(first), first)
    prepared.perform()
    verified_picker = prepared.verify(backend.capture())
    assert verified_picker is (VerificationEvidence.OPEN_DIALOG if expected else False)


@pytest.mark.parametrize('screenshot', [False, True])
def test_menu_open_uses_approval_and_owned_picker(tmp_path, screenshot):
    window = Window()
    source = tmp_path / 'source.zip'
    source.write_bytes(b'staged')
    checked = []
    host = artifact_policy(source, None, screenshot_only=screenshot,
                           verify_picker_input=lambda: checked.append(True))
    session = ComputerSession(fixture_backend(window, screenshot), tmp_path / 'session', policy=host)
    try:
        first = session.observe()
        action = open_action(first)
        menu_target = first.capture.private['file_open_target']
        assert menu_target.bounds == (4, 7, 42, 15)
        assert menu_target.capabilities == ('open',)
        assert menu_target in first.capture.controls
        with pytest.raises(NeedsApproval) as pending:
            session.act(action)
        assert checked and not window.posts
        session.approve(pending.value.action_digest, True)
        result = session.act(action)
        assert result['verification'] == VerificationEvidence.OPEN_DIALOG.value
        assert len(window.posts) == 1
        followup = staged_file_action(session.current, source, None)
        assert followup.action == 'type_text' and followup.text == str(source)
    finally:
        session.close()


def test_missing_or_changed_menu_never_dispatches():
    window = Window()
    backend = fixture_backend(window)
    frame = observe(backend)
    action = open_action(frame)
    with pytest.raises(Unsupported):
        backend.prepare(action.model_copy(update={'action': 'click'}), frame)
    prepared = backend.prepare(action, frame)
    window.menu = replace(window.menu, command=51)
    with pytest.raises(ObservationChanged):
        prepared.perform()
    window.menu = None
    with pytest.raises(ObservationChanged):
        backend.prepare(action, frame)
    assert backend.capture().private['file_open_target'] is None
    assert not window.posts


@pytest.mark.parametrize('title,owners', [('Save As', (10,)), ('查找压缩文件', (9,))])
def test_other_popup_is_not_open_evidence(title, owners):
    window = Window()
    backend = fixture_backend(window)
    first = observe(backend)
    prepared = backend.prepare(open_action(first), first)
    window.title = title
    window.owners = owners
    prepared.perform()
    assert prepared.verify(backend.capture()) is False


def test_unverified_picker_remains_unknown_without_replay(tmp_path):
    window = Window()
    window.owners = (9,)
    session = ComputerSession(fixture_backend(window), tmp_path / 'session', policy=lambda *_: 'allow')
    try:
        action = open_action(session.observe())
        with pytest.raises(Conflict):
            session.act(action)
        assert session.status['state'] == 'UNKNOWN' and len(window.posts) == 1
        frame = session.observe()
        with pytest.raises(ReplayBlocked):
            session.wait(frame.frame_id)
        assert len(window.posts) == 1
    finally:
        session.close()


def test_artifact_host_without_picker_permission_cannot_open(tmp_path):
    window = Window()
    backend = fixture_backend(window)
    session = ComputerSession(backend, tmp_path / 'session',
                              policy=artifact_policy(tmp_path / 'source.zip', None, screenshot_only=True))
    try:
        with pytest.raises(Denied):
            session.act(open_action(session.observe()))
        assert not window.posts
    finally:
        session.close()


def test_native_post_re_resolves_the_menu_and_uses_only_owned_command():
    window = Window()
    messages = []
    native = SimpleNamespace(binding=window.binding, check=window.check,
        file_open_menu=window.file_open_menu,
        user=SimpleNamespace(PostMessageW=lambda *args: messages.append(args) or True))
    with pytest.raises(Conflict):
        NativeWindow.post_file_open_menu(native, replace(window.menu, command=88))
    assert not messages
    NativeWindow.post_file_open_menu(native, window.menu)
    assert messages == [(10, 0x0111, 50, 0)]


@pytest.mark.parametrize('menu_available', [True, False])
def test_screenshot_model_only_sees_the_observed_file_menu(tmp_path, menu_available):
    window = Window()
    if not menu_available:
        window.menu = None
    reviews = []

    class LocalGateway:
        def complete_json(self, prompt, *, schema, **_):
            assert reviews, 'The frame is reviewed before any model decision'
            public = json.loads(prompt)['observation']
            reply = dict.fromkeys(schema['required'])
            reply['frame_id'] = public['frame_id']
            if menu_available:
                target, = public['controls']
                assert target['capabilities'] == ['open']
                assert window.menu.command not in target.values()
                assert 'open' in schema['properties']['action']['enum']
                reply.update(action='open', target=target['id'], intent='Open a file')
            else:
                assert not public['controls'] and 'target' not in schema['properties']
                assert 'open' not in schema['properties']['action']['enum']
                reply.update(action='blocked', text='target_unavailable')
            return reply, {'usage': {'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15}}

    directory = tmp_path / 'session'
    budget_directory = tmp_path / 'budget'
    budget_directory.mkdir()
    control = RuntimeControl(budget_directory, RunOptions(budget=Budget(max_model_calls=1, max_tokens=100000)))
    session = ComputerSession(fixture_backend(window), directory, control=control, synthetic=True)
    try:
        first = session.observe()
        decider = ComputerDecider(LocalGateway(), synthetic=True, review_screenshot=lambda _: reviews.append(True) or True)
        action = decider.decide(session, first, 'Open the admitted file')
        assert action.action == ('open' if menu_available else 'blocked')
        assert not window.posts
    finally:
        session.close()
