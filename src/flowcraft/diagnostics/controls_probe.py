"""Exercise fixed Win32 controls on a generated, owned private Desktop."""

from dataclasses import asdict, replace
import ctypes
from ctypes import wintypes
import time
import uuid

from flowcraft.computer.control_query import scope_complete
from flowcraft.computer.hosts.session_host import open_background_session
from flowcraft.computer.protocol import ComputerAction, VerificationEvidence
from flowcraft.computer.records import read_record
from flowcraft.computer.window_messages import BackgroundWindow, NativeWindow
from flowcraft.diagnostics.controls_fixture import (
    CB_GETCOUNT, CB_GETCURSEL, CB_GETDROPPEDSTATE, CB_SETCURSEL, CB_SHOWDROPDOWN,
    CHOICES, COMBO_ID, MODAL_TITLE, OPEN_MODAL_LABEL, WM_RELAYOUT,
)
from flowcraft.execution.file_policy import Conflict


class ComboBoxInfo(ctypes.Structure):
    _fields_ = [
        ('size', wintypes.DWORD), ('item', wintypes.RECT), ('button', wintypes.RECT),
        ('button_state', wintypes.DWORD), ('combo', wintypes.HWND), ('edit', wintypes.HWND),
        ('list', wintypes.HWND),
    ]


class ChoiceWindow(BackgroundWindow):
    """Diagnostic-only messages for a single preregistered ComboBox child."""

    def __init__(self, binding, directory, hwnd, check):
        super().__init__(binding, directory, check=check)
        self.hwnd = hwnd

    def _check_combo(self):
        import win32gui

        self.native.check(self.hwnd)
        if (win32gui.GetParent(self.hwnd) != self.binding.hwnd
                or win32gui.GetDlgItem(self.binding.hwnd, COMBO_ID) != self.hwnd
                or win32gui.GetClassName(self.hwnd).casefold() != 'combobox'
                or win32gui.GetWindowLong(self.hwnd, -16) & 3 != 3  # CBS_DROPDOWNLIST
                or self.native.send(self.hwnd, CB_GETCOUNT) != len(CHOICES)):
            raise Conflict('The fixture ComboBox identity changed')

    def state(self):
        self._check_combo()
        return {
            'selected_index': self.native.send(self.hwnd, CB_GETCURSEL),
            'expanded': bool(self.native.send(self.hwnd, CB_GETDROPPEDSTATE)),
        }

    def list_observation(self):
        import win32gui
        import win32process

        self._check_combo()
        query = self.native.user.GetComboBoxInfo
        query.argtypes, query.restype = [wintypes.HWND, ctypes.POINTER(ComboBoxInfo)], wintypes.BOOL
        info = ComboBoxInfo(size=ctypes.sizeof(ComboBoxInfo))
        if (not query(self.hwnd, ctypes.byref(info)) or info.combo != self.hwnd
                or not info.list or not win32gui.IsWindow(info.list)):
            return {'status': 'list_handle_unavailable'}
        combo_thread, combo_pid = win32process.GetWindowThreadProcessId(self.hwnd)
        list_thread, list_pid = win32process.GetWindowThreadProcessId(info.list)
        if list_pid != combo_pid:
            return {'status': 'list_process_not_proven'}
        if list_thread != combo_thread:
            return {'status': 'list_thread_not_proven'}
        self.native.check(self.hwnd)
        return {'status': 'verified_combo_thread', 'visible': bool(win32gui.IsWindowVisible(info.list))}

    def change(self, before, *, step, expected_before, expected_after):
        frame = self._fresh(before['frame_id'])
        self._target(frame, self.hwnd)
        if self.state() != expected_before:
            raise Conflict('The native dropdown no longer has the observed state')
        message, argument, method = {
            'expand': (CB_SHOWDROPDOWN, 1, 'CB_SHOWDROPDOWN'),
            'select_review': (CB_SETCURSEL, CHOICES.index('Review'), 'CB_SETCURSEL'),
            'collapse': (CB_SHOWDROPDOWN, 0, 'CB_SHOWDROPDOWN'),
        }[step]

        def operation():
            if self.state() != expected_before:
                raise Conflict('The native dropdown changed before dispatch')
            self.native.send(self.hwnd, message, argument, 0)

        return self._act(frame['frame_id'], str(uuid.uuid4()), step,
                         {'hwnd': self.hwnd, 'method': method}, operation,
                         lambda: self.state() == expected_after)


def _transition(selected_index, expanded):
    return {'selected_index': selected_index, 'expanded': expanded}


def _choose_review(host, directory, check, result):
    window = ChoiceWindow(host.binding, directory / 'dropdown', host.resources['controls']['combo'], check)
    expected = _transition(0, False)
    result['dropdown_actions'] = []
    for step, next_state in (
        ('expand', _transition(0, True)),
        ('select_review', _transition(1, True)),
        ('collapse', _transition(1, False)),
    ):
        result['stage'] = 'dropdown_' + step
        frame = window.observe()
        result['dropdown_before'] = window.state()
        receipt = window.change(frame, step=step, expected_before=expected, expected_after=next_state)
        readback = window.state()
        if receipt['state'] != 'VERIFIED' or readback != next_state:
            raise Conflict('The native dropdown transition was not verified')
        result['dropdown_actions'].append({'step': step, 'method': receipt['method'],
                                           'action_id': receipt['action_id'], 'readback': readback,
                                           'list_window': window.list_observation()})
        expected = next_state
    result['dropdown_frame_id'] = window.observe()['frame_id']


def _control(observation, hwnd, role, label=None):
    capture = observation.capture
    if not scope_complete(capture):
        raise Conflict('Fixture control capture is incomplete')
    entries = capture.private['entries']
    controls = [control for control in capture.controls if control.role == role and control.enabled
                and not control.sensitive and 'click' in control.capabilities
                and (label is None or control.label == label)
                and entries[control.id]['info'].get('hwnd') == hwnd]
    if len(controls) != 1:
        raise Conflict('Fixture control identity could not be resolved uniquely')
    return controls[0]


def _dialog_button(host, observation):
    import win32gui

    binding = replace(host.binding, hwnd=observation.capture.binding['hwnd'])
    native = NativeWindow(binding, check=host.check_owner)
    native.check()
    if (observation.capture.binding != asdict(binding) or binding.hwnd == host.binding.hwnd
            or win32gui.IsWindowEnabled(host.binding.hwnd)
            or win32gui.GetWindow(binding.hwnd, 4) != host.binding.hwnd
            or win32gui.GetClassName(binding.hwnd) != '#32770'
            or win32gui.GetWindowText(binding.hwnd) != MODAL_TITLE):
        raise Conflict('The confirmed scope must be the fixture-owned modal')
    button = win32gui.GetDlgItem(binding.hwnd, 1)  # IDOK, regardless of system language.
    native.check(button)
    if win32gui.GetParent(button) != binding.hwnd or win32gui.GetClassName(button).casefold() != 'button':
        raise Conflict('The modal confirmation button changed')
    return _control(observation, button, 'button')


def _local_checkbox(session, host, result):
    """Exercise the actual zero-model decision loop with the fixture's narrow click policy."""
    from flowcraft.computer.agent import run_computer_agent
    from flowcraft.computer.artifact_task import InterfaceCheck, _InterfaceVerifier

    goal = InterfaceCheck(role='checkbox', label='Enable option', state='checked')
    verify = _InterfaceVerifier(session, (goal.expectation(),), session.backend.check, binding=host.binding)
    outcome = session.backend.run(lambda: run_computer_agent(
        session, None, 'Enable the fixture option', verify, max_steps=1))
    result['checkbox_model_calls'] = session.control.summary()['model_calls']
    if (outcome['state'] != 'SUCCEEDED' or outcome['verified_actions'] != 1
            or result['checkbox_model_calls'] != 0):
        raise Conflict('Expected one local checkbox change')
    receipt, = outcome['history']
    if (receipt['verification'] != VerificationEvidence.TOGGLE_CHANGED.value
            or receipt['after_frame_id'] != session.current.frame_id):
        raise Conflict('The checkbox was not confirmed on its own readback')
    result['control_actions'].append({key: receipt[key] for key in (
        'action_id', 'backend', 'verification', 'before_frame_id', 'after_frame_id',
    )} | {'step': 'checkbox'})
    return session.current


def _button_view(observation, button):
    """Verify that a real control view can locate the button without including window chrome."""
    from flowcraft.computer.agent import _public
    from flowcraft.computer.decision_evidence import DecisionEvidence

    page = _public(observation, synthetic=True)
    mode = DecisionEvidence().choose(page, trusted=True, screenshot_only=False)
    if (mode != 'controls'
            or not any(c['id'] == button.id and c['label'] == OPEN_MODAL_LABEL for c in page['controls'])
            or any(c['role'] in {'window', 'titlebar'} for c in page['controls'])):
        raise Conflict('The local control view did not isolate the fixture button')
    return mode


def _verified_click(session, observation, target, expected, result, step):
    action = ComputerAction(action='click', frame_id=observation.frame_id, target=target.id)
    receipt = session.act(session.refresh(action))
    if receipt['state'] != 'VERIFIED' or receipt.get('verification') != expected.value:
        raise Conflict('The expected checkbox change or modal transition was unconfirmed')
    result['control_actions'].append({key: receipt[key] for key in (
        'action_id', 'backend', 'verification', 'before_frame_id', 'after_frame_id',
    )} | {'step': step})
    return session.current


def _moving_button(session, host, expected, result):
    """The fixture moves its own button after selection and before the first refresh."""
    from flowcraft.computer.agent import run_computer_agent

    class SelectOnce:
        def decide(self, current, observation, goal, history, *, step):
            if current is not session or step != 1 or history:
                raise Conflict('The original choice could not be preserved')
            button = expected(observation)
            result['button_view'] = _button_view(observation, button)
            native = NativeWindow(host.binding, check=host.check_owner)
            if native.send(host.binding.hwnd, WM_RELAYOUT) != 1:
                raise Conflict('The fixture did not confirm the layout change')
            result['layout_changed'] = True
            return ComputerAction(action='click', target=button.id, frame_id=observation.frame_id)

    def modal(frame):
        if frame.capture.binding == asdict(host.binding):
            return False
        _dialog_button(host, frame)
        return True

    outcome = session.backend.run(lambda: run_computer_agent(
        session, SelectOnce(), 'Review options', modal, max_steps=2))
    result['button_run'] = {k: outcome[k] for k in ('state','steps','verified_actions','error_type') if k in outcome}
    with session.db() as db:
        result['relocations'] = db.execute("SELECT count(*) FROM events WHERE kind='host_button_relocated'").fetchone()[0]
    if (outcome['state'] != 'SUCCEEDED' or outcome['steps'] != 2 or outcome['verified_actions'] != 1
            or result['relocations'] != 1 or session.control.summary()['model_calls'] != 0):
        raise Conflict('The moved button was not verified after one local correction')
    receipt, = outcome['history']
    if (receipt['backend'] != 'native_uia_invoke'
            or receipt['verification'] != VerificationEvidence.OWNED_SCOPE_CHANGED.value):
        raise Conflict('An owned modal must be observed following an accessibility invocation')
    result['control_actions'].append({key: receipt[key] for key in (
        'action_id', 'backend', 'verification', 'before_frame_id', 'after_frame_id',
    )} | {'step': 'show_modal'})
    return session.current


def probe_controls(directory, host, check, result):
    fixture = host.resources['test_directory']
    handles = host.resources['controls']
    root = asdict(host.binding)
    stage = 'checkbox'

    def expected_control(observation):
        if stage == 'modal_confirm':
            return _dialog_button(host, observation)
        if observation.capture.binding != root:
            raise Conflict('Root action must stay within the fixture owner scope')
        if stage == 'checkbox':
            return _control(observation, handles['checkbox'], 'checkbox', 'Enable option')
        return _control(observation, handles['button'], 'button', OPEN_MODAL_LABEL)

    def policy(action, observation, prepared):
        target = expected_control(observation)
        return 'allow' if (action.action == 'click' and action.target == target.id and prepared.target == target
                           and (stage != 'checkbox' or target.toggle_state == 'off')) else 'deny'

    moving = result.get('case') == 'picker_relayout'
    if not moving:
        _choose_review(host, directory, check, result)
    session = open_background_session(replace(host, policy=policy), directory / 'session', check=check)
    result['control_actions'] = []
    try:
        if not moving:
            result['stage'] = 'checkbox'
            current = _local_checkbox(session, host, result)
            if (expected_control(current).toggle_state != 'on'
                    or read_record(fixture / 'state.json')['checkbox_checked'] is not True):
                raise Conflict('The native checkbox was not read back as checked')
        stage = 'show_modal'
        result['stage'] = stage
        if moving:
            modal = _moving_button(session, host, expected_control, result)
        else:
            button = expected_control(current)
            result['button_view'] = _button_view(current, button)
            modal = _verified_click(session, current, button, VerificationEvidence.OWNED_SCOPE_CHANGED,
                                    result, 'show_modal')
        stage = 'modal_confirm'
        result['stage'] = stage
        confirm = expected_control(modal)
        result['opened_owned_modal'] = True
        returned = _verified_click(session, modal, confirm, VerificationEvidence.OWNED_SCOPE_CHANGED,
                                   result, 'modal_confirm')
        result['returned_to_owner'] = returned.capture.binding == root
        result['stage'] = 'fixture_oracle'
        result_path = fixture / 'controls-result.json'
        deadline = time.monotonic() + 2
        while not result_path.exists() and time.monotonic() < deadline:
            check()
            time.sleep(.03)
        oracle = read_record(result_path)
        result['fixture_state'] = oracle
        result['capability_passed'] = result['returned_to_owner'] and oracle == {
            'selected_index': CHOICES.index('Standard' if moving else 'Review'), 'checkbox_checked': not moving,
            'dropdown_closed': True, 'confirmed': True,
        }
        if result['capability_passed']:
            result['stage'] = 'verified'
    finally:
        session.close()
