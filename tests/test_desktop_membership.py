"""Fault injection for private Desktop membership without starting Windows UI."""
import sys
from types import SimpleNamespace

import pytest

from flowcraft.computer.hosts import session_host
from flowcraft.computer.private_desktop import ForeignThreadDesktopDenied, window_thread_matches_desktop
from flowcraft.computer.window_messages import WindowBinding
from flowcraft.execution.file_policy import Denied


DESKTOP = 'FlowCraft-' + 'a' * 32
ROOT, EDIT, MODAL, MENU, SIBLING = 100, 101, 200, 300, 400
THREAD, PID, HANDLE = 17, 23, 37


@pytest.fixture
def windows(monkeypatch):
    state = SimpleNamespace(
        members=[ROOT, MODAL, MENU],
        roots={ROOT: ROOT, EDIT: ROOT, MODAL: MODAL, MENU: MENU, SIBLING: SIBLING},
        identities={hwnd: (THREAD, PID) for hwnd in (ROOT, EDIT, MODAL, MENU, SIBLING)},
        owners={MODAL: ROOT, MENU: ROOT},
        enabled={ROOT, EDIT, MODAL, MENU, SIBLING},
        input='Default', handle=HANDLE, on_enumerate=lambda: None,
    )

    def thread_name(thread=None):
        if thread is None:
            return DESKTOP
        raise ForeignThreadDesktopDenied()

    def enumerate_windows(handle):
        assert handle == HANDLE
        state.on_enumerate()
        return state.members

    state.api = SimpleNamespace(thread_name=thread_name, thread_handle=lambda: state.handle,
                                object_name=lambda _: DESKTOP, input_name=lambda: state.input,
                                windows=enumerate_windows)
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(
        IsWindow=lambda hwnd: hwnd in state.roots,
        IsWindowVisible=lambda hwnd: hwnd in state.roots,
        IsWindowEnabled=lambda hwnd: hwnd in state.enabled,
        GetAncestor=lambda hwnd, _: state.roots[hwnd],
        GetWindow=lambda hwnd, _: state.owners.get(hwnd, 0),
        GetWindowLong=lambda *_: 0x80000000,
        GetClassName=lambda hwnd: '#32768' if hwnd == MENU else '#32770',
    ))
    monkeypatch.setitem(sys.modules, 'win32process', SimpleNamespace(
        GetWindowThreadProcessId=lambda hwnd: state.identities[hwnd],
    ))
    return state


def test_access_denied_uses_an_enumerated_same_thread_root(windows):
    assert window_thread_matches_desktop(windows.api, ROOT, THREAD, PID, DESKTOP)
    assert window_thread_matches_desktop(windows.api, EDIT, THREAD, PID, DESKTOP)
    assert not window_thread_matches_desktop(windows.api, SIBLING, THREAD, PID, DESKTOP)


@pytest.mark.parametrize('root_identity', [(THREAD + 1, PID), (THREAD, PID + 1)])
def test_child_fallback_requires_same_thread_and_process_as_root(windows, root_identity):
    windows.identities[ROOT] = root_identity
    assert not window_thread_matches_desktop(windows.api, EDIT, THREAD, PID, DESKTOP)


@pytest.mark.parametrize('change', ['child_thread', 'root_thread', 'ancestor', 'input_desktop', 'private_handle'])
def test_rejects_membership_that_changes_during_enumeration(windows, change):
    def mutate():
        if change == 'child_thread':
            windows.identities[EDIT] = THREAD + 1, PID
        elif change == 'root_thread':
            windows.identities[ROOT] = THREAD + 1, PID
        elif change == 'ancestor':
            windows.roots[EDIT] = MODAL
        elif change == 'input_desktop':
            windows.input = DESKTOP
        else:
            windows.handle = HANDLE + 1

    windows.on_enumerate = mutate
    assert not window_thread_matches_desktop(windows.api, EDIT, THREAD, PID, DESKTOP)


def test_observed_foreign_desktop_takes_precedence_over_enumeration(windows):
    windows.api.thread_name = lambda _: 'Default'
    windows.on_enumerate = lambda: pytest.fail('A foreign desktop must never use the access-denied fallback')
    assert not window_thread_matches_desktop(windows.api, EDIT, THREAD, PID, DESKTOP)


@pytest.mark.parametrize('active', [None, MODAL])
def test_owned_modal_uses_the_same_proof_after_access_denied(windows, monkeypatch, active):
    monkeypatch.setattr(session_host, '_active_popup', lambda *_: active)
    windows.enabled.discard(ROOT)
    windows.members.remove(MENU)
    binding = WindowBinding(ROOT, PID, 1.0, DESKTOP)
    assert session_host.active_owned_binding(binding, windows.api).hwnd == MODAL


def test_owned_menu_uses_the_same_proof_after_access_denied(windows, monkeypatch):
    monkeypatch.setattr(session_host, '_active_popup', lambda *_: None)
    windows.members.remove(MODAL)
    binding = WindowBinding(ROOT, PID, 1.0, DESKTOP)
    assert session_host.active_owned_binding(binding, windows.api, ignore_independent_windows=True,
                                             pixels_only=True).hwnd == MENU


def test_top_level_popup_on_a_different_desktop_is_rejected(windows, monkeypatch):
    monkeypatch.setattr(session_host, '_active_popup', lambda *_: MODAL)
    windows.members.remove(MODAL)
    binding = WindowBinding(ROOT, PID, 1.0, DESKTOP)
    with pytest.raises(Denied, match='outside the owned process or Desktop'):
        session_host.active_owned_binding(binding, windows.api)
