"""Exercise scripted selectors, native routing and the live session ledger without a GUI."""

import json
from types import SimpleNamespace

from PIL import Image
from pydantic import ValidationError
import pytest

from flowcraft.computer import agent
from flowcraft.computer.native_driver import GenericNativeBackend, NativeContext, _UIAProvider
from flowcraft.computer.protocol import ComputerAction, action_schema
from flowcraft.computer.session import ComputerSession
from flowcraft.computer.task import BackgroundTask, resume_background_task, run_background_task
from flowcraft.computer.window_messages import EditState, NativeWindow, WindowBinding
from flowcraft.execution.file_policy import Denied, ReplayBlocked


ITEM = {'role': 'listitem', 'label': 'Target', 'container': {'role': 'list', 'label': 'Inbox'}}
EDIT = {'role': 'edit', 'label': 'Subject'}


def locate(*, maximum=3, direction='down'):
    return {'action': 'scroll_into_view', 'target': ITEM, 'direction': direction, 'max_scrolls': maximum}


def select_item():
    return {'action': 'select_item', 'target': ITEM}


def task(*steps, **expectation):
    return {'steps': list(steps), 'expect': [expectation or {'target': ITEM, 'present': True}]}


class WindowFixture:
    def __init__(self):
        self.binding = WindowBinding(700, 800, 27.0, 'test-private')
        self.pages = [[(11, 'First')], [(12, 'Second')], [(13, 'Target')]]
        self.offscreen = []
        self.position = 0
        self.page = 0
        self.hold_page = False
        self.scope_complete = True
        self.supports_selection = True
        self.selected = set()
        self.scope = 'main'
        self.inputs = []
        self.scroll_error = None
        self.text = 'A😀bc'
        self.selection = (0, 0)

    def check(self, hwnd=None):
        assert hwnd in {None, 700, 701}

    def geometry(self):
        return 0, 0, 160, 110

    def pixels(self, method):
        assert method == 'printwindow_full'
        return Image.new('RGB', (160, 110), 'white')

    def dpi(self):
        return 96

    def focused(self, hwnd):
        assert hwnd == 701
        return True

    def edit_state(self, hwnd):
        assert hwnd == 701
        length = len(self.text.encode('utf-16-le')) // 2
        return EditState(self.text, length, self.selection, False)

    def _entry(self, role, label, identity, rect, ancestors=(), **info):
        return {'info': {'role': role, 'name': label, 'runtime_id': (identity,), 'screen_rect': rect,
                         'pid': self.binding.pid, 'hwnd': 0, 'ancestors': list(ancestors), **info}}

    def snapshot(self):
        root = self._entry('window', 'Task', 1, (0, 0, 160, 110), hwnd=self.binding.hwnd)
        left = self._entry('list', 'Inbox', 2, (0, 0, 75, 80), [root['info']],
                           scroll=(-1, self.position), scrollable=(False, True))
        right = self._entry('list', 'Archive', 3, (80, 0, 75, 80), [root['info']])

        def row(identity, label, parent, x, y, *, offscreen=False):
            return self._entry('listitem', label, identity, (x, y, 64, 18), [parent['info'], root['info']],
                               offscreen=offscreen, selected=identity in self.selected,
                               supports_selection=self.supports_selection)

        edit = self._entry('edit', 'Subject', 5, (5, 85, 135, 20), [root['info']], hwnd=701,
                           class_name='Edit', value=self.text)
        return [root, left, right, edit, row(50, 'Target', right, 85, 5),
                *(row(identity, label, left, 5, 5 + index * 20)
                  for index, (identity, label) in enumerate(self.pages[self.page])),
                *(row(identity, label, left, 5, 95, offscreen=True) for identity, label in self.offscreen)]

    def scroll(self, entry, direction, amount):
        assert entry['control'].label == 'Inbox' and amount == 1
        self.inputs.append(('scroll', direction, amount))
        movement = 1 if direction == 'down' else -1
        self.position += 20 * movement
        if not self.hold_page:
            self.page += movement
        if self.scroll_error:
            raise self.scroll_error

    def select(self, entry):
        assert entry['control'].label == 'Target'
        identity, = entry['info']['runtime_id']
        self.inputs.append(('select_item', identity))
        self.selected = {identity}

    def edit_select_range(self, hwnd, start, end):
        assert hwnd == 701
        self.inputs.append(('select_text', start, end))
        self.selection = (start, end)


@pytest.fixture
def private_session(tmp_path):
    window = WindowFixture()
    backend = GenericNativeBackend(lambda: NativeContext(window.binding, window, window.check, window.scope),
                                   uia_factory=lambda _: window)
    session = ComputerSession(backend, tmp_path / 'session', policy=lambda *_: 'allow', synthetic=True)
    try:
        yield window, session
    finally:
        session.close()


def _ledger(session):
    with session.db() as db:
        return [json.loads(row['record']) for row in db.execute('SELECT record FROM actions ORDER BY rowid')]


class SessionReader(_UIAProvider):
    """Model a new set of UIA element references on each read."""

    def __init__(self, context):
        self.client = object()
        self.context = context
        self._begin_read()

    def snapshot(self, element=None):
        rows = self.context.native.snapshot()
        return [dict(row, element=row['info']['runtime_id'], value_pattern=object()) for row in rows
                if element is None or row['info']['runtime_id'] == element]


def test_window_session_keeps_client_but_retires_frame_interfaces(private_session):
    window, session = private_session
    backend = session.backend
    backend.uia_factory = SessionReader
    first = session.observe().capture
    reader = first.private['provider']
    reader.readback['retries'] = 1
    reader.sensitive_observed = True
    count = len(backend._uia_rows)
    window.selected.add(11)
    next_frame = session.observe().capture
    assert next_frame.private['provider'] is reader
    assert reader.context is next_frame.private['context'] and not reader.sensitive_observed
    assert next_frame.private['uia_readback'] == dict(status='complete', retries=0, missing=0, client_reused=True)
    assert all('element' not in row and 'value_pattern' not in row for row in first.private['entries'].values())
    assert len(backend._uia_rows) == count
    assert any(c.label == 'First' and c.selected for c in next_frame.controls)
    assert not any(c.selected for c in first.controls)
    reader._missing('properties')
    new = session.observe().capture.private['provider']
    assert new is not reader and reader.client is None
    window.scope = 'popup'
    popup = session.observe().capture.private['provider']
    assert new.client is None and popup is not new
    session.close()
    assert popup.client is None and not backend._uia_rows


def test_partial_wait_refresh_is_a_hint_and_does_not_retain_elements(private_session):
    window, session = private_session
    backend = session.backend
    backend.uia_factory = SessionReader
    capture = session.observe().capture
    control, = [c for c in capture.controls if c.label == 'First']
    count = len(backend._uia_rows)
    assert backend.unchanged_wait_target(capture, control)
    window.selected.add(11)
    assert not backend.unchanged_wait_target(capture, control)
    window.selected.clear()
    assert len(backend._uia_rows) == count
    for flag in ('sensitive_observed', 'private_shell_namespace', 'controls_truncated'):
        capture.private[flag] = True
        assert not backend.unchanged_wait_target(capture, control)
        capture.private.pop(flag)
    session.observe()
    assert not backend.unchanged_wait_target(capture, control)


@pytest.mark.parametrize('change', ['changed', 'duplicate', 'timeout'])
def test_wait_ends_on_a_complete_frame_after_partial_reads(private_session, monkeypatch, change):
    from flowcraft.computer import session as session_module

    window, session = private_session
    clock = SimpleNamespace(now=10.)
    clock.monotonic = lambda: clock.now
    clock.sleep = lambda delay: setattr(clock, 'now', clock.now + delay)
    monkeypatch.setattr(session_module, 'time', clock)
    session.backend.uia_factory = SessionReader
    before = session.observe()
    poll = session.backend.unchanged_wait_target
    samples = []

    def probe(capture, target):
        samples.append(target.id)
        if len(samples) == 2 and change != 'timeout':
            window.selected.add(11)
            if change == 'duplicate':
                window.pages[0].append((14, 'First'))
        return poll(capture, target)

    monkeypatch.setattr(session.backend, 'unchanged_wait_target', probe)
    receipt = session.act(ComputerAction(action='wait_for', frame_id=before.frame_id,
                                         text='First', condition='selected'))
    assert receipt['unchanged_polls'] >= 1 and len(samples) >= 2
    assert receipt['after_frame_id'] == session.current.frame_id != before.frame_id
    assert receipt['verification'] == {'changed': 'condition_met', 'duplicate': 'condition_ambiguous',
                                       'timeout': 'condition_timeout'}[change]
    assert not window.inputs and not _ledger(session)


def test_wait_reserves_time_for_slow_confirmation(private_session, monkeypatch):
    from flowcraft.computer import session as session_module

    _, session = private_session
    current = session.observe()
    session._last_observation_seconds = 3.9
    start = current.captured_monotonic
    clock = SimpleNamespace(now=start)
    clock.monotonic = lambda: clock.now
    clock.sleep = lambda delay: setattr(clock, 'now', clock.now + delay)
    monkeypatch.setattr(session_module, 'time', clock)
    monkeypatch.setattr(session.backend, 'unchanged_wait_target', lambda *_: pytest.fail('no time for a poll'))
    assert session._poll_wait_target(current, current.capture.controls[0], start + 4) == 0


def test_selection_uses_preflight_and_verified_readback_only(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    before = session.observe()
    result = run_background_task(session, task(select_item(), target=ITEM, selected=True),
                                 initial_frame_id=before.frame_id)
    assert result['state'] == 'SUCCEEDED'
    record, = _ledger(session)
    assert record['before_frame_id'] == before.frame_id
    assert result['checks'][0]['frame_id'] == record['after_frame_id'] != before.frame_id
    assert len(list((session.directory / 'frames').glob('*.json'))) == 2
    assert window.inputs == [('select_item', 13)]


def test_raw_layout_nodes_are_not_targets_but_duplicates_remain_visible_to_policy(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    original = window.snapshot

    def snapshot():
        rows = original()
        source = rows[-1]['info']
        rows.append({'info': {**source, 'runtime_id': (99,)}, 'raw_only': True})
        return rows

    window.snapshot = snapshot
    before = session.observe()
    assert sum(c.role == 'listitem' and c.label == 'Target' for c in before.capture.controls) == 2
    result = run_background_task(session, task(select_item(), target=ITEM, selected=True),
                                 initial_frame_id=before.frame_id)
    assert result['failures'][0]['reason'] == 'target_ambiguous'
    assert not window.inputs and not _ledger(session)


@pytest.mark.parametrize('reason', ['expired', 'superseded', 'incomplete', 'unrelated'])
def test_selection_does_not_trust_an_unusable_preflight(private_session, reason):
    from dataclasses import replace

    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    window.scope_complete = reason != 'incomplete'
    initial = session.observe()
    window.scope_complete = True
    if reason == 'expired':
        old = replace(initial, captured_monotonic=initial.captured_monotonic - 60)
        session.current = session.observations[initial.frame_id] = old
    elif reason == 'superseded':
        session.observe()
    result = run_background_task(session, task(select_item(), target=ITEM, selected=True),
                                 initial_frame_id='other' if reason == 'unrelated' else initial.frame_id)
    assert result['state'] == 'SUCCEEDED'
    assert result['history'][0]['before_frame_id'] != initial.frame_id
    assert len(window.inputs) == 1


@pytest.mark.parametrize('change', ['tampered', 'changed_window', 'replaced_target'])
def test_preflight_never_skips_integrity_or_live_target_checks(private_session, change):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    initial = session.observe()
    if change == 'tampered':
        initial.image.write_bytes(b'changed')
    elif change == 'changed_window':
        window.scope = 'popup'
    else:
        window.pages[0] = [(14, 'Target')]
    result = run_background_task(session, task(select_item(), target=ITEM, selected=True),
                                 initial_frame_id=initial.frame_id)
    assert result['state'] == 'CONFLICT', result
    assert not window.inputs and not _ledger(session)


def test_other_final_conditions_still_observe_a_fresh_frame(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    result = run_background_task(session, task(select_item(), target=EDIT, value=window.text))
    assert result['state'] == 'SUCCEEDED'
    assert result['checks'][0]['frame_id'] != result['history'][0]['after_frame_id']
    assert len(window.inputs) == 1


def test_selection_terminal_check_rejects_new_window_after_dispatch(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]

    def switch(kind, _record):
        if kind == 'action_verified':
            window.scope = 'popup'

    session.callback = switch
    result = run_background_task(session, task(select_item(), target=ITEM, selected=True))
    assert result['state'] == 'CONFLICT' and result['verified_actions'] == 1
    assert window.inputs == [('select_item', 13)]


def test_selection_approval_resume_cannot_reuse_preapproval_frame(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    session.policy = lambda *_: 'approve'
    initial = session.observe()
    plan = task(select_item(), target=ITEM, selected=True)
    pending = run_background_task(session, plan, initial_frame_id=initial.frame_id)
    assert pending['state'] == 'NEEDS_APPROVAL' and not window.inputs
    assert session.reusable_observation(initial.frame_id) is None
    session.approve(pending['approval_digest'], True)
    result = resume_background_task(session, plan, action_digest=pending['approval_digest'])
    assert result['state'] == 'SUCCEEDED'
    assert _ledger(session)[0]['before_frame_id'] != initial.frame_id
    assert window.inputs == [('select_item', 13)]


def test_locate_and_select_only_the_requested_list_item(private_session):
    window, session = private_session
    plan = task(locate(), select_item(), target=ITEM, selected=True)
    result = run_background_task(session, plan)
    assert result['state'] == 'SUCCEEDED', result
    assert result['verified_actions'] == 3
    assert window.inputs == [('scroll', 'down', 1), ('scroll', 'down', 1), ('select_item', 13)]
    assert [row['verification'] for row in result['history']] == [
        'scroll_position_changed', 'scroll_position_changed', 'target_in_view', 'target_selected']
    assert result['history'][-1]['selection_readback_frame_id'] == result['history'][-1]['after_frame_id']
    assert [row['action']['action'] for row in _ledger(session)] == ['scroll', 'scroll', 'select_item']
    with pytest.raises(ReplayBlocked):
        run_background_task(session, plan)


def test_locate_can_scroll_up_and_observe_existing_selection(private_session):
    window, session = private_session
    window.page, window.position = 1, 20
    window.pages = [[(13, 'Target')], [(12, 'Second')]]
    window.selected = {13}
    result = run_background_task(session, task(locate(direction='up'), select_item(), target=ITEM, selected=True))
    assert result['state'] == 'SUCCEEDED', result
    assert [row['verification'] for row in result['history']] == [
        'scroll_position_changed', 'target_in_view', 'selection_already_satisfied']
    assert window.inputs == [('scroll', 'up', 1)]


@pytest.mark.parametrize('failure', ['scroll_no_progress', 'scroll_limit_reached'])
def test_search_stops_before_sending_another_scroll(private_session, failure):
    window, session = private_session
    window.hold_page = failure == 'scroll_no_progress'
    bound = 3 if window.hold_page else 1
    result = run_background_task(session, task(locate(maximum=bound)))
    assert result['state'] == 'CONFLICT'
    assert result['failures'][0]['reason'] == failure
    assert window.inputs == [('scroll', 'down', 1)]
    assert [row['state'] for row in _ledger(session)] == ['VERIFIED']


@pytest.mark.parametrize('failure', ['target_tree_incomplete', 'target_ambiguous'])
def test_incomplete_scope_and_known_offscreen_duplicates_block_scroll(private_session, failure):
    window, session = private_session
    if failure == 'target_tree_incomplete':
        window.scope_complete = False
    else:
        window.offscreen = [(30, 'Target'), (31, 'Target')]
    result = run_background_task(session, task(locate()))
    assert result['state'] == 'CONFLICT'
    assert result['failures'][0]['reason'] == failure
    assert not window.inputs and not _ledger(session)


def test_unknown_scroll_is_never_retried(private_session):
    window, session = private_session
    window.scroll_error = TimeoutError()
    result = run_background_task(session, task(locate(), select_item()))
    assert result['state'] == 'UNKNOWN'
    assert [row['state'] for row in _ledger(session)] == ['UNKNOWN']
    with pytest.raises(ReplayBlocked):
        run_background_task(session, task(locate(maximum=1)))
    assert window.inputs == [('scroll', 'down', 1)]


def test_each_scroll_consumes_its_own_approval(private_session):
    window, session = private_session
    session.policy = lambda *_: 'approve'
    plan = task(locate())
    result = run_background_task(session, plan)
    assert result['state'] == 'NEEDS_APPROVAL' and not window.inputs
    first = result['approval_digest']
    session.approve(first, True)
    result = resume_background_task(session, plan, action_digest=first)
    assert result['state'] == 'NEEDS_APPROVAL' and len(window.inputs) == 1
    second = result['approval_digest']
    assert second != first
    session.approve(second, True)
    result = resume_background_task(session, plan, action_digest=second)
    assert result['state'] == 'SUCCEEDED', result
    assert [row['approval_digest'] for row in _ledger(session)] == [first, second]


def test_approval_does_not_carry_to_a_replaced_viewport(private_session):
    window, session = private_session
    session.policy = lambda *_: 'approve'
    plan = task(locate())
    approval = run_background_task(session, plan)['approval_digest']
    window.pages[0] = [(21, 'Different row')]
    session.approve(approval, True)
    result = resume_background_task(session, plan, action_digest=approval)
    assert result['state'] == 'CONFLICT'
    assert result['failures'][0]['reason'] == 'scroll_target_changed'
    assert not window.inputs and not _ledger(session)


def test_an_item_that_changes_after_location_cannot_inherit_selection(private_session):
    window, session = private_session
    window.pages = [[(11, 'First')], [(13, 'Target')]]

    def replace_after_verified(kind, _record):
        if kind == 'action_verified':
            window.pages[1] = [(80, 'Target')]

    session.callback = replace_after_verified
    result = run_background_task(session, task(locate(), select_item()))
    assert result['state'] == 'CONFLICT'
    assert result['failures'][0]['reason'] == 'target_changed'
    assert window.inputs == [('scroll', 'down', 1)]


def test_unsupported_selection_does_not_fall_back_to_click(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    window.supports_selection = False
    result = run_background_task(session, task(select_item(), target=ITEM, selected=True))
    assert result['state'] == 'CONFLICT'
    assert result['failures'][0]['reason'] == 'selection_state_unavailable'
    assert not window.inputs and not _ledger(session)


def test_direct_item_selection_rejects_a_known_hidden_duplicate(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    window.offscreen = [(30, 'Target')]
    result = run_background_task(session, task(select_item(), target=ITEM, selected=True))
    assert result['state'] == 'CONFLICT'
    assert result['failures'][0]['reason'] == 'target_ambiguous'
    assert not window.inputs and not _ledger(session)


@pytest.mark.parametrize('fields,expected,native,evidence', [
    ({'selection_start': 1, 'selection_end': 3}, [1, 3], (1, 4), 'target_text_range_selected'),
    ({}, [0, 4], (0, 5), 'target_all_text_selected'),
])
def test_select_text_uses_observed_unicode_offsets(private_session, fields, expected, native, evidence):
    window, session = private_session
    step = {'action': 'select_text', 'target': EDIT, **fields}
    result = run_background_task(session, task(step, target=EDIT, text_selection=expected, value=window.text))
    assert result['state'] == 'SUCCEEDED', result
    assert window.inputs == [('select_text', *native)]
    assert result['history'][0]['verification'] == evidence
    assert _ledger(session)[0]['state'] == 'VERIFIED'


def test_selection_outside_the_observed_text_does_not_dispatch(private_session):
    window, session = private_session
    step = {'action': 'select_text', 'target': EDIT, 'selection_start': 0, 'selection_end': 5}
    result = run_background_task(session, task(step, target=EDIT, value=window.text))
    assert result['state'] == 'CONFLICT'
    assert result['failures'][0]['reason'] == 'selection_out_of_bounds'
    assert not window.inputs and not _ledger(session)


def test_native_edit_range_sends_only_scalar_selection_to_the_verified_control():
    calls = []
    native = SimpleNamespace(_editable=lambda hwnd: hwnd == 701, send=lambda *args: calls.append(args))
    NativeWindow.edit_select_range(native, 701, 1, 4)
    with pytest.raises(Denied):
        NativeWindow.edit_select_range(native, 702, 1, 4)
    with pytest.raises(Denied):
        NativeWindow.edit_select_range(native, 701, 0, 2049)
    assert calls == [(701, 0xB1, 1, 4)]


@pytest.mark.parametrize('step', [
    {**locate(), 'max_scrolls': 33},
    {**locate(), 'amount': 2},
    {**locate(), 'target': {'role': 'listitem', 'label': 'Target'}},
    {'action': 'select_text', 'target': EDIT, 'selection_start': 1},
    {'action': 'select_text', 'target': EDIT, 'selection_start': 2, 'selection_end': 1},
    {'action': 'select_item', 'target': EDIT},
])
def test_scripted_selection_and_scroll_have_bounded_arguments(step):
    with pytest.raises(ValidationError):
        BackgroundTask.model_validate(task(step))


def test_model_schema_does_not_gain_scripted_actions(private_session):
    window, session = private_session
    window.pages[0] = [(13, 'Target')]
    controls = agent._public(session.observe(), synthetic=True)['controls']
    shown = {capability for item in controls for capability in item['capabilities']}
    schema = action_schema()
    assert not {'select_item', 'select_text'} & shown
    assert not {'select_item', 'select_text', 'scroll_into_view'} & set(schema['properties']['action']['enum'])
    assert 'selection_start' not in schema['properties'] and 'selection_end' not in schema['properties']


@pytest.mark.parametrize('changed, evidence', [(False, 'previous_value_observed'), (True, 'requested_value_observed')])
def test_provider_failure_observes_once_without_replaying_or_resolving_unknown(private_session, changed, evidence):
    window, session = private_session
    snapshot = window.snapshot

    def with_value():
        rows = snapshot()
        next(row for row in rows if row['info']['role'] == 'edit')['info']['supports_value'] = True
        return rows

    def fail_after_dispatch(entry, text):
        window.inputs.append('replace')
        if changed:
            window.text = text
        raise OSError('provider rejected the request')

    window.snapshot = with_value
    window.replace = fail_after_dispatch
    frame = session.observe()
    edit = next(c for c in frame.capture.controls if c.role == 'edit')
    with pytest.raises(OSError):
        session.type_text(frame.frame_id, edit.id, 'needle', mode='replace')
    assert window.inputs == ['replace']
    record, = _ledger(session)
    assert record['state'] == 'UNKNOWN' and record['failure_readback'] == evidence
    assert 'needle' not in repr(record)
