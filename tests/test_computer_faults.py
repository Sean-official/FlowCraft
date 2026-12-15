"""Inject failures through the private-window host without opening any desktop or application."""

import json
import sys
from types import SimpleNamespace
import uuid

from PIL import Image
import pytest

from flowcraft.computer import session as session_module
from flowcraft.computer import task_service
from flowcraft.computer.hosts import session_host
from flowcraft.computer.native_driver import OwnedWindowTransition
from flowcraft.computer.screenshot_surface import ScreenshotAccess
from flowcraft.computer.window_messages import NativeWindow, PixelClickDispatch, WindowBinding, WindowRenderUnavailable
from flowcraft.execution.control import RunCancelled, RuntimeControl
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked


ROOT, POPUP, PID = 100, 200, 300
CLICK_MESSAGES = [(ROOT, 0x200), (ROOT, 0x201), (ROOT, 0x202)]
DOCUMENT = b'checked synthetic document\n'


class WorkerInterrupted(BaseException):
    """Simulate loss of the process before the normal error handler runs."""


@pytest.fixture
def private_window(tmp_path, monkeypatch):
    desktop = 'FlowCraft-' + 'a' * 32
    output = tmp_path / 'document.txt'
    state = SimpleNamespace(messages=[], owner_queries=[], popup=None, root_pid=PID, exited=False,
                            rendered_error=None, after_post=None, cleanup=True, closed=0)

    def window_pid(hwnd):
        return state.root_pid if hwnd == ROOT else PID

    def active_popup(hwnd, _api):
        state.owner_queries.append(hwnd)
        return state.popup or hwnd

    api = SimpleNamespace(thread_name=lambda _thread=None: desktop, input_name=lambda: 'Default',
                          thread_handle=lambda: desktop, windows=lambda _handle: [ROOT, POPUP])
    gui = SimpleNamespace(IsWindowVisible=lambda hwnd: hwnd == ROOT or hwnd == state.popup,
                          IsWindowEnabled=lambda hwnd: hwnd != ROOT or state.popup is None,
                          GetWindow=lambda hwnd, _how: ROOT if hwnd == POPUP else None)
    monkeypatch.setitem(sys.modules, 'win32gui', gui)
    monkeypatch.setitem(sys.modules, 'win32process', SimpleNamespace(
        GetWindowThreadProcessId=lambda hwnd: (10, window_pid(hwnd))))
    monkeypatch.setattr(session_host, 'DesktopAPI', lambda: api)
    monkeypatch.setattr(session_host, '_active_popup', active_popup)
    monkeypatch.setattr(task_service, 'BASE', tmp_path)

    def post(hwnd, message, _flags, _value):
        state.messages.append((hwnd, message))
        if message == 0x202:
            with output.open('xb') as stream:
                stream.write(DOCUMENT)
        if state.after_post:
            state.after_post(message)
        return True

    class Window(NativeWindow):
        def __init__(self, binding, *, check):
            self.binding = binding
            self.check_run = check
            self.user = SimpleNamespace(PostMessageW=post)
            self.check()

        def check_owner(self, hwnd=None):
            owner = self.binding.hwnd
            if state.exited:
                raise Conflict('The registered application exited')
            if hwnd not in (None, owner) or any(window_pid(receiver) != PID for receiver in (ROOT, owner)):
                raise Denied('The registered private-window ownership changed')

        def geometry(self):
            self.check()
            return (0, 0, 96, 64)

        def dpi(self, hwnd=None):
            self.check(hwnd)
            return 96

        def pixels(self, method):
            self.check()
            if state.rendered_error:
                raise state.rendered_error
            return Image.new('RGB', (96, 64), 'green' if output.exists() else 'black')

        def screenshot_hit(self, x, y):
            self.check()
            return self.binding.hwnd, (x, y)

        def pixel_receiver_class(self, hwnd):
            self.check(hwnd)
            return 'standard'

        def popup_owners(self):
            self.check()
            return (ROOT,) if self.binding.hwnd == POPUP else ()

        def private_shell_namespace(self):
            return False

    def close():
        state.closed += 1
        return {'confirmed': state.cleanup}

    def metadata():
        return {'saved': output.is_file() and output.read_bytes() == DOCUMENT}

    def verified_save(before, _, after):
        return not before.private['host_metadata']['saved'] and after.private['host_metadata']['saved']

    host = session_host.OwnedBackgroundWindow(WindowBinding(ROOT, PID, 3.0, desktop), 'task-document',
        lambda: None, close, policy=lambda *_: 'allow', native_factory=Window,
        click_verifier=verified_save, metadata=metadata, screenshot_access=ScreenshotAccess())

    def start():
        run_id = str(uuid.uuid4())
        budget = tmp_path / 'runs' / run_id / 'budget'
        budget.mkdir(parents=True)
        control = RuntimeControl(budget)
        return session_host.open_background_session(host, tmp_path / 'sessions' / run_id,
                                                     control=control, check=control.check)

    return SimpleNamespace(start=start, host=host, state=state, output=output)


def _click(session):
    return session.backend.run(lambda: session.click(session.observe().frame_id, x=13, y=16))


def _action_rows(session):
    with session.db() as local, session.db(registry=True) as index:
        row = local.execute('SELECT state,record FROM actions').fetchone()
        record = json.loads(row['record'])
        indexed = index.execute('SELECT state FROM actions WHERE session=? AND id=?',
                                (session.session_id, record['action_id'])).fetchone()
        return row['state'], indexed['state'], record


def _message_states(record):
    return [item['state'] for item in record['dispatch_receipt']['messages']]


def _assert_new_session_blocks(window):
    before = list(window.state.messages)
    following = window.start()
    with pytest.raises(ReplayBlocked):
        _click(following)
    assert window.state.messages == before
    following.close()


def _can_publish(audit, *, cleanup=True):
    return task_service._passed({'task': {'state': 'SUCCEEDED'}, 'artifact_state': 'PASSED',
        'cleanup': {'confirmed': cleanup}, 'desktop_released': True, 'worker_released': True,
        'worker_exit_code': 0, 'session_ledger': audit})


def test_owned_popup_stops_the_rest_of_a_mouse_batch(private_window):
    window = private_window
    session = window.start()

    def show_popup(message):
        if message == 0x201:
            window.state.popup = POPUP

    window.state.after_post = show_popup
    with pytest.raises(OwnedWindowTransition):
        _click(session)
    assert window.state.messages == CLICK_MESSAGES[:2]
    assert not window.output.exists()
    assert session.observe().capture.binding['hwnd'] == POPUP
    local, indexed, record = _action_rows(session)
    assert (local, indexed) == ('UNKNOWN', 'UNKNOWN')
    assert _message_states(record) == ['queued', 'queued', 'not_attempted']
    assert record['failure_diagnostic'] == {'stage': 'dispatch', 'point': 'window_selection'}
    assert session.close() == {'confirmed': True}
    _assert_new_session_blocks(window)


def test_replaced_root_is_rejected_before_reading_its_popup(private_window):
    window = private_window
    context = window.host.context()
    assert window.state.owner_queries
    window.state.owner_queries.clear()
    window.state.root_pid += 1
    with pytest.raises(Denied):
        context.native.post_pixel_click(ROOT, (13, 16), 'left')
    assert window.state.owner_queries == []
    assert window.state.messages == []


def test_expired_frame_has_no_input_or_action_intent(private_window, monkeypatch):
    session = private_window.start()
    clock = SimpleNamespace(now=1)
    monkeypatch.setattr(session_module, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    validate = session._validate_capture

    def stall_before_saving(capture):
        validate(capture)
        clock.now += session.max_frame_age + 1

    monkeypatch.setattr(session, '_validate_capture', stall_before_saving)
    frame = session.observe()
    with pytest.raises(Conflict, match='frame expired'):
        session.click(frame.frame_id, x=13, y=16)
    assert private_window.state.messages == []
    with session.db() as local, session.db(registry=True) as index:
        assert local.execute('SELECT COUNT(*) FROM actions').fetchone()[0] == 0
        assert index.execute('SELECT COUNT(*) FROM actions').fetchone()[0] == 0
    session.close()


@pytest.mark.parametrize('cancel_on', [0x201, 0x202])
def test_cancel_in_flight_preserves_delivery_uncertainty(private_window, cancel_on):
    window = private_window
    session = window.start()
    window.state.after_post = lambda message: session.control.cancel() if message == cancel_on else None
    with pytest.raises(RunCancelled):
        _click(session)
    saved = cancel_on == 0x202
    assert window.state.messages == (CLICK_MESSAGES if saved else CLICK_MESSAGES[:2])
    assert window.output.exists() == saved
    if saved:
        assert window.output.read_bytes() == DOCUMENT
    local, indexed, record = _action_rows(session)
    assert (local, indexed) == ('UNKNOWN', 'UNKNOWN')
    assert _message_states(record) == ['queued', 'queued', 'queued' if saved else 'not_attempted']
    assert task_service._audit_session(session.directory.name)['unconfirmed_action_ids'] == [record['action_id']]
    assert session.close() == {'confirmed': True}
    _assert_new_session_blocks(window)


def test_missing_receipt_uses_independent_effect_observation(private_window, monkeypatch):
    def lose_receipt(_dispatch):
        raise OSError('simulated receipt loss')

    monkeypatch.setattr(PixelClickDispatch, 'snapshot', lose_receipt)
    session = private_window.start()
    record = _click(session)
    assert private_window.state.messages == CLICK_MESSAGES
    assert private_window.output.read_bytes() == DOCUMENT
    assert 'dispatch_receipt' not in record
    assert record['verification'] == 'host_predicate_satisfied'
    assert session.close() == {'confirmed': True}
    assert _can_publish(task_service._audit_session(session.directory.name))


@pytest.mark.parametrize('error,expected', [
    (WindowRenderUnavailable('printwindow_full', 'renderer_timeout'), 'UNKNOWN'),
    (WorkerInterrupted(), 'IN_FLIGHT'),
])
def test_saved_receipt_survives_missing_after_frame(private_window, error, expected):
    window = private_window
    session = window.start()

    def lose_frame(message):
        if message == 0x202:
            window.state.rendered_error = error

    window.state.after_post = lose_frame
    with pytest.raises(type(error)):
        _click(session)
    assert window.state.messages == CLICK_MESSAGES
    assert window.output.read_bytes() == DOCUMENT
    local, indexed, record = _action_rows(session)
    assert (local, indexed) == (expected, expected)
    assert _message_states(record) == ['queued', 'queued', 'queued']
    assert 'after_frame_id' not in record
    audit = task_service._audit_session(session.directory.name)
    assert audit['state'] == 'UNKNOWN'
    assert audit['unconfirmed_action_ids'] == [record['action_id']]
    assert not _can_publish(audit)
    # A fresh supervisor can read the window but still cannot replay the save.
    window.state.rendered_error = None
    _assert_new_session_blocks(window)


def test_application_exit_after_write_leaves_result_unconfirmed(private_window):
    window = private_window
    session = window.start()

    def lose_application(message):
        if message == 0x202:
            window.state.exited = True
            window.state.cleanup = False

    window.state.after_post = lose_application
    with pytest.raises(Conflict, match='application exited'):
        _click(session)
    assert window.state.messages == CLICK_MESSAGES
    assert window.output.read_bytes() == DOCUMENT
    local, indexed, record = _action_rows(session)
    assert (local, indexed) == ('UNKNOWN', 'UNKNOWN')
    assert record['failure_diagnostic']['stage'] == 'effect_observation'
    assert _message_states(record) == ['queued', 'queued', 'queued']
    assert session.close() == {'confirmed': False}
    assert not _can_publish(task_service._audit_session(session.directory.name))
    window.state.exited = False
    _assert_new_session_blocks(window)


@pytest.mark.parametrize('lose_indexed_receipt', [False, True])
def test_one_sided_verified_record_blocks_publication_and_new_sessions(private_window, lose_indexed_receipt):
    window = private_window
    session = window.start()
    record = _click(session)
    assert session.close() == {'confirmed': True}
    assert _can_publish(task_service._audit_session(session.directory.name))
    with session.db(registry=lose_indexed_receipt) as db:
        db.execute('DELETE FROM actions WHERE id=?', (record['action_id'],))
    audit = task_service._audit_session(session.directory.name)
    assert audit['state'] == 'UNKNOWN'
    assert audit['unconfirmed_action_ids'] == [record['action_id']]
    assert 'intent_stores_disagree' in audit['errors']
    assert not _can_publish(audit)
    assert window.output.read_bytes() == DOCUMENT
    _assert_new_session_blocks(window)


def test_successful_effect_requires_confirmed_resource_cleanup(private_window):
    window = private_window
    session = window.start()
    record = _click(session)
    assert record['state'] == 'VERIFIED'
    window.state.cleanup = False
    cleanup = session.close()
    assert cleanup == {'confirmed': False}
    assert window.state.closed == 1
    assert not _can_publish(task_service._audit_session(session.directory.name), cleanup=cleanup['confirmed'])


def test_native_acceptance_requires_effects_receipts_cleanup_and_input_isolation():
    import hashlib
    from scripts.accept_native import SAMPLE, scenario, summarize
    from flowcraft.computer.task import BackgroundTask

    for count in (0, 1, 2):
        assert len(BackgroundTask.model_validate(scenario(count)).steps) == count
    result = dict(passed=True, task={'state': 'SUCCEEDED'}, desktop_released=True, worker_released=True,
                  cleanup={'confirmed': True}, session_ledger={'state': 'CLEAR', 'verified_count': 2})
    evidence = dict(text_sha256=hashlib.sha256(SAMPLE.encode()).hexdigest(),
                    checkbox_checked=True, cleanup_confirmed=True)
    monitor = dict(no_input_changes_observed=True, running=False)
    assert summarize(result, evidence, monitor)['passed']
    assert not summarize(result, dict(evidence, checkbox_checked=False), monitor)['passed']
    assert not summarize(dict(result, session_ledger={'state': 'UNKNOWN'}), evidence, monitor)['passed']
    assert not summarize(dict(result, worker_released=False), evidence, monitor)['passed']
    assert not summarize(result, evidence, dict(monitor, no_input_changes_observed=False))['passed']


def test_diagnostic_monitor_records_relative_motion_only():
    from flowcraft.computer.input_observation import InputSnapshot, InputIsolationMonitor
    from scripts.accept_native import measurements

    position = (50, 60)
    with InputIsolationMonitor(reader=lambda: InputSnapshot(91000, 92000, position)) as monitor:
        position = (53, 64)
    report = measurements(monitor.report())
    assert report['max_cursor_distance_px'] == 5
    assert report['observed_change_counts'] == {'foreground': 0, 'focus': 0, 'cursor': 1}
    assert report['first_change_ms']['cursor'] >= 0
    assert 'baseline' not in report and 'last' not in report
    assert not report['no_input_changes_observed']


def test_diagnostic_does_not_start_another_case_after_failed_verification(monkeypatch, tmp_path):
    from flowcraft.computer.input_observation import InputSnapshot, InputIsolationMonitor
    from scripts import accept_native

    calls = []

    def interrupted(count, seconds):
        calls.append(count)
        return {'task_verified': False, 'input_monitor': {'elapsed_seconds': 0}}

    monkeypatch.setattr(accept_native, 'BASE', tmp_path)
    monkeypatch.setattr(accept_native, 'run_case', interrupted)
    monkeypatch.setattr(accept_native, 'InputIsolationMonitor',
                        lambda: InputIsolationMonitor(reader=lambda: InputSnapshot(1, 2, (0, 0))))
    report = accept_native.diagnose(0)
    assert calls == [0]
    assert not report['passed'] and not report['matched_windows']
