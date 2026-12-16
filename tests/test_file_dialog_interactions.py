"""Read-only dialog settling, local path routing, and narrow host approvals."""

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from flowcraft.computer import shell_dialog
from flowcraft.computer.agent import ComputerDecider
from flowcraft.computer.hosts.artifact_application import artifact_policy
from flowcraft.computer.hosts.session_host import settled_owned_binding
from flowcraft.computer.native_driver import OwnedWindowTransition
from flowcraft.computer.protocol import Control
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.purpose.catalog import searchable_tools
from scripts import accept_interactions


def dialog(*, opening=True, value='', scope='one', visible=True):
    bounds = (0, 0, 20, 10)
    title = Control('title', 'window', 'Open' if opening else '另存为', bounds)
    field = Control('field', 'edit', '文件名', bounds, automation_id='1001', value=value,
                    capabilities=('type_text.replace',))
    button = Control('go', 'splitbutton' if opening else 'button', '打开(O)' if opening else '保存(S)',
                     bounds, automation_id='1', capabilities=('click',))
    controls = (title, field, button) if visible else (title,)
    capture = SimpleNamespace(scope=scope, binding={'hwnd': 17}, controls=controls,
                              private={'scope_complete': True, 'private_shell_namespace': True})
    return SimpleNamespace(capture=capture, session_id='test', frame_id=str(uuid4()))


@pytest.mark.parametrize('opening', [True, False])
def test_known_path_is_local_and_commit_needs_approval(tmp_path, opening):
    source = tmp_path / 'input.txt'
    source.write_text('test')
    output = tmp_path / 'result.txt'
    path = source if opening else output
    before = dialog(opening=opening)
    field = before.capture.controls[1]
    checked = []
    host = artifact_policy(source, output, verify_picker_input=lambda: checked.append(True))
    action = shell_dialog.staged_file_action(before, source, output)
    assert action.text == str(path) and action.target == field.id
    route = SimpleNamespace(target=field, effect='interaction')
    assert host(action, before, route) == 'allow'
    assert bool(checked) == opening
    assert host(action.model_copy(update={'text': str(tmp_path / 'other.txt')}), before, route) == 'deny'
    filled = dialog(opening=opening, value=str(path))
    commit = shell_dialog.staged_file_action(filled, source, output)
    assert commit.action == 'click' and commit.target == 'go'
    route = SimpleNamespace(target=filled.capture.controls[2], effect='unknown')
    assert host(commit, filled, route) == 'approve'
    if opening:
        source.unlink()
    else:
        output.write_text('occupied')
    assert host(commit, filled, route) == 'deny'


@pytest.mark.parametrize('changed', ['missing', 'disabled', 'ambiguous', 'wrong_title', 'sensitive', 'partial'])
def test_file_dialog_rejects_unproven_scope(tmp_path, changed):
    current = dialog(opening=False)
    title, field, button = current.capture.controls
    if changed == 'missing':
        field = replace(field, automation_id='other')
    if changed == 'disabled':
        button = replace(button, enabled=False)
    if changed == 'wrong_title':
        title = replace(title, label='Upload')
    if changed == 'sensitive':
        field = replace(field, sensitive=True)
    if changed == 'partial':
        current.capture.private['scope_complete'] = False
    current.capture.controls = (title, field, button) + ((field,) if changed == 'ambiguous' else ())
    assert shell_dialog.staged_save_action(current, tmp_path / 'new.txt') is None


def test_delayed_file_dialog_never_reaches_model_or_another_scope(tmp_path, monkeypatch):
    source = tmp_path / 'input.txt'
    source.write_text('test')
    first = dialog(visible=False)
    events = []
    session = SimpleNamespace(control=SimpleNamespace(check=lambda: None), current=first, synthetic=True,
                              status={'session_id': 'test'}, event=lambda *args: events.append(args))

    def complete():
        session.current = dialog()
        return session.current

    session.observe = complete
    monkeypatch.setattr(shell_dialog, 'time', SimpleNamespace(sleep=lambda _: None, monotonic=lambda: 0))
    decider = ComputerDecider(None, staged_input=source, synthetic=True)
    action = decider.decide(session, first, 'Select the admitted file')
    assert action.frame_id == session.current.frame_id and action.text == str(source)
    assert str(source) not in repr(events)
    session.observe = lambda: dialog(scope='other')
    with pytest.raises(Denied):
        decider.decide(session, first, 'Select the admitted file')


def test_startup_waits_only_on_temporary_modal_transition():
    tried = []

    def select():
        if len(tried) < 2:
            raise OwnedWindowTransition('late')
        return 'owned'

    assert settled_owned_binding(select, lambda: tried.append(1)) == 'owned'
    with pytest.raises(Conflict):
        settled_owned_binding(lambda: (_ for _ in ()).throw(Conflict('identity')), lambda: tried.append(1))
    assert len(tried) == 3


def test_text_selection_permission_does_not_cover_undo(tmp_path):
    policy = artifact_policy(tmp_path/'input.txt', None)
    edit = SimpleNamespace(role='edit', sensitive=False, focused=True)
    prepared = SimpleNamespace(target=edit, backend='native_edit_message', effect='interaction',
                               metadata={'method': 'EM_SETSEL'})
    assert policy(SimpleNamespace(action='select_text'), None, prepared) == 'allow'
    assert policy(SimpleNamespace(action='key_combo', shortcut='undo'), None, prepared) == 'approve'


def test_interaction_matrix_excludes_document_typing_and_stops_on_unconfirmed_cleanup(tmp_path, monkeypatch):
    calls = []

    def run(case):
        calls.append(case)
        return dict(task_verified=True, cleanup_confirmed=False, isolation_observed=True,
                    passed=False, directory='fixture', host_input_observation={})

    monkeypatch.setattr(accept_interactions, 'run_case', run)
    cases = ['vscode_menu', '7zip_select']
    report = accept_interactions.run_matrix(cases, 2, tmp_path / 'matrix.json')
    assert not report['passed'] and calls == ['vscode_menu'] and report['not_run'] == (cases * 2)[1:]
    assert all('edit' not in name and 'type' not in name for name in accept_interactions.CASES)


def test_file_edit_search_prefers_registered_text_tools():
    available = {'tools': {'text.edit': {}, 'text.write': {}, 'file.find': {}}}
    assert searchable_tools(available, '编辑文件并批量替换')[0] == 'text.edit'
    assert searchable_tools(available, '写入文本')[0] == 'text.write'
