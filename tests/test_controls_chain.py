"""The fixed controls diagnostic rejects stale states and unproven targets."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from flowcraft.computer.protocol import Control
from flowcraft.diagnostics.controls_fixture import CB_SETCURSEL
from flowcraft.diagnostics.controls_probe import ChoiceWindow, _control, _transition
from flowcraft.execution.file_policy import Conflict


def test_combo_change_rechecks_state_after_intent_and_never_retries():
    before = _transition(0, True)
    after = _transition(1, True)
    sent = []
    checked = []
    state = before

    def send(*args):
        nonlocal state
        sent.append(args)
        state = after

    def act(frame_id, action_id, kind, metadata, operation, verify):
        checked.append((frame_id, kind, metadata))
        operation()
        assert verify()
        return {'state': 'VERIFIED'}

    frame = {'frame_id': 'owned'}
    window = SimpleNamespace(hwnd=42, native=SimpleNamespace(send=send), state=lambda: state,
                             _fresh=lambda _: frame, _target=lambda *_: None, _act=act)
    result = ChoiceWindow.change(window, frame, step='select_review', expected_before=before, expected_after=after)
    assert result['state'] == 'VERIFIED'
    assert sent == [(42, CB_SETCURSEL, 1, 0)]
    assert checked == [('owned', 'select_review', {'hwnd': 42, 'method': 'CB_SETCURSEL'})]

    state = before

    def changed_after_intent(*args):
        nonlocal state
        state = _transition(0, False)
        return act(*args)

    window._act = changed_after_intent
    with pytest.raises(Conflict):
        ChoiceWindow.change(window, frame, step='select_review', expected_before=before, expected_after=after)
    assert sent == [(42, CB_SETCURSEL, 1, 0)]


def test_control_selection_requires_verified_identity_and_complete_tree():
    check = Control('check', 'checkbox', 'Enable option', (0, 0, 120, 28), capabilities=('click',))
    other = replace(check, id='other')
    capture = SimpleNamespace(controls=(check, other), private={
        'scope_complete': True,
        'entries': {'check': {'info': {'hwnd': 42}}, 'other': {'info': {'hwnd': 73}}},
    })
    observation = SimpleNamespace(capture=capture)
    assert _control(observation, 42, 'checkbox', 'Enable option') == check
    capture.private['entries']['other']['info']['hwnd'] = 42
    with pytest.raises(Conflict):
        _control(observation, 42, 'checkbox', 'Enable option')
    capture.controls = (check,)
    capture.private['scope_complete'] = False
    with pytest.raises(Conflict):
        _control(observation, 42, 'checkbox', 'Enable option')
