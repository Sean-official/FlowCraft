from dataclasses import asdict, replace
import hashlib
import sys
from types import SimpleNamespace

import pytest

from flowcraft.computer.hosts.artifact_window import TaskWindow
from flowcraft.computer.protocol import Capture, ComputerAction, Control, PreparedAction, VerificationEvidence
from flowcraft.computer.window_messages import WindowBinding
from flowcraft.diagnostics.archive_chains import ArchiveChain, ArchiveFacts, _ArchiveBackend, _activate, run_archive_chain
from flowcraft.diagnostics.archive_probe import ARCHIVES, MEMBER
from flowcraft.diagnostics.archive_test_window import ArchiveTestWindow
from flowcraft.execution.file_policy import Conflict


ROOT = WindowBinding(100, 20, 5.0, 'FlowCraft-00000000000000000000000000000001')
MODAL = replace(ROOT, hwnd=102)
FACTS = ArchiveFacts(MEMBER, 22, 2, 34)
TEST_MESSAGE = f'名称: {MEMBER}\n大小: 22 字节\n\n未发现错误'
FRAME_ID = '00000000-0000-4000-8000-000000000001'


def control(id, role, label='', bounds=(0, 0, 50, 20), **kwargs):
    return Control(id, role, label, bounds, capabilities=('click',) if role == 'button' else (), **kwargs)


def capture(binding, controls, entries=()):
    private = {'root_info': {'hwnd': binding.hwnd, 'class_name': '#32770'},
               'entries': {id: {'info': info} for id, info in entries}, 'scope_complete': True}
    return Capture(b'', 500, 400, str(binding.hwnd), asdict(binding), tuple(controls), (0, 0, 500, 400), private)


def root_frame(label='测试', selected=False):
    command = control('command', 'button', label)
    archive = control('archive', 'list', bounds=(0, 30, 400, 300))
    item = control('member', 'listitem', MEMBER, (10, 45, 100, 20), selected=selected, container_id=archive.id)
    toolbar = {'hwnd': 150, 'role': 'toolbar', 'pid': ROOT.pid}
    return capture(ROOT, [command, archive, item], [(command.id, {'ancestors': [toolbar]})])


def result_frame(message=TEST_MESSAGE, binding=MODAL):
    text = control('outcome', 'text', message)
    ok = control('ok', 'button', '确定', (100, 70, 80, 30))
    return capture(binding, [text, ok], [(ok.id, {'hwnd': 170, 'class_name': 'Button', 'pid': ROOT.pid})])


def test_archive_probe_registers_both_fixed_chains():
    assert ARCHIVES['7zip_test'] == ARCHIVES['7zip_read']
    assert ARCHIVES['winrar_info'] == ARCHIVES['winrar_read']
    assert ARCHIVES['winrar_open'] == ARCHIVES['winrar_read']
    assert ARCHIVES['bandizip_open'] == ARCHIVES['bandizip_read'] == ARCHIVES['bandizip_select']


@pytest.mark.parametrize('kind,refresh_count', [('open', 0), ('click', 1)])
def test_diagnostic_only_adds_a_refresh_for_button_routes(kind, refresh_count):
    refreshed = []
    session = SimpleNamespace(current=SimpleNamespace(frame_id='after'))
    session.refresh = lambda action: refreshed.append(action) or action
    session.act = lambda _: {'state': 'VERIFIED', 'after_frame_id': 'after'}
    _activate(session, SimpleNamespace(frame_id=FRAME_ID), SimpleNamespace(id='control'), kind)
    assert len(refreshed) == refresh_count


@pytest.mark.parametrize('case', ['winrar_open', 'bandizip_open'])
def test_open_probe_requires_own_file_dialog_and_only_allows_cancel(case):
    chain = ArchiveChain(case, ROOT, FACTS)
    root = root_frame()
    menu = replace(control('open-menu', 'menuitem', '打开压缩文件'), capabilities=('open',))
    root.private['file_open_target'] = menu
    chain.stage = 'command'
    prepared = SimpleNamespace(backend='native_file_open_menu', target=menu)
    action = ComputerAction(action='open', target=menu.id, frame_id=FRAME_ID)
    assert chain.policy(None, action, SimpleNamespace(capture=root), prepared) == 'allow'
    assert chain.policy(None, action, SimpleNamespace(capture=root_frame()), prepared) == 'deny'
    cancel = control('cancel', 'button', '取消', automation_id='2')
    confirm = control('open', 'button', '打开', automation_id='1')
    field = replace(control('filename', 'edit', value='', automation_id='1001'), capabilities=('type_text.replace',))
    window = control('dialog', 'window', '查找压缩文件')
    dialog = capture(MODAL, [window, field, confirm, cancel],
                     [('cancel', {'hwnd': 170, 'class_name': 'Button', 'pid': ROOT.pid})])
    chain.dialog = dialog.binding
    assert chain.dismissal(dialog) is None
    dialog.private['private_shell_namespace'] = True
    assert chain.information(dialog) == {'open_dialog_verified': True}
    assert chain.dismissal(dialog) == cancel
    assert chain.dismissal(replace(dialog, controls=(window, field, confirm))) is None
    assert chain.information(replace(dialog, binding=asdict(replace(MODAL, pid=999)))) is None
    assert chain.information(replace(dialog, controls=(replace(window, label='另存为'), field, confirm, cancel))) is None


def test_info_click_requires_the_exact_selected_member_and_its_bound_toolbar():
    chain = ArchiveChain('winrar_info', ROOT, FACTS)
    chain.stage = 'command'
    frame = root_frame('信息', selected=True)
    command = chain.command(frame)
    action = ComputerAction(action='click', frame_id=FRAME_ID, target=command.id)

    def policy(frame, backend='native_window_messages'):
        prepared = SimpleNamespace(target=command, backend=backend)
        return chain.policy(None, action, SimpleNamespace(capture=frame), prepared)

    assert policy(frame) == 'allow'
    assert policy(frame, 'screenshot_click') == 'deny'
    assert policy(root_frame('信息 (其他命令)', selected=True)) == 'deny'
    assert policy(root_frame('信息', selected=False)) == 'deny'
    assert policy(replace(frame, binding=asdict(MODAL))) == 'deny'
    copy = replace(command, id='other', enabled=False)
    frame.private['entries'][copy.id] = frame.private['entries'][command.id]
    assert policy(replace(frame, controls=(*frame.controls, copy))) == 'deny'


@pytest.mark.parametrize('message', [
    '未发现错误',
    TEST_MESSAGE.replace('22 字节', '21 字节'),
    TEST_MESSAGE.replace(MEMBER, MEMBER + '.bak'),
    TEST_MESSAGE.replace('未发现错误', '未发现错误，但无法完成测试'),
    '正在测试',
])
def test_7zip_checks_the_reported_member_and_size_as_well_as_success(message):
    chain = ArchiveChain('7zip_test', ROOT, FACTS)
    assert chain.information(result_frame(message)) is None
    assert chain.information(result_frame()) == {'archive_test_no_errors': True, 'archive_test_member_bytes': 22}
    assert chain.information(result_frame(binding=replace(MODAL, pid=999))) is None


def test_winrar_pairs_the_named_counts_with_expected_fixture_values():
    chain = ArchiveChain('winrar_info', ROOT, FACTS)
    page = [
        control('files', 'text', '总文件', (10, 70, 80, 20)),
        control('file-count', 'text', '2', (100, 70, 60, 20)),
        control('size', 'text', '总大小', (10, 100, 80, 20)),
        control('uncompressed-bytes', 'text', '34 字节', (100, 100, 60, 20)),
    ]
    frame = capture(MODAL, page)
    assert chain.information(frame) == {
        'information_scope': 'archive', 'information_file_count': 2, 'information_total_bytes': 34,
    }
    wrong = [*page[:3], replace(page[3], label='22 字节')]
    assert chain.information(capture(MODAL, wrong)) is None
    ambiguous = [*page, replace(page[1], id='wrong-count', label='5')]
    assert chain.information(capture(MODAL, ambiguous)) is None
    frame.private['scope_complete'] = False
    assert chain.information(frame) is None


def test_dismissal_stays_bound_to_the_same_verified_dialog():
    chain = ArchiveChain('7zip_test', ROOT, FACTS)
    safe = result_frame()
    chain.dialog = safe.binding
    fake = control('title-close', 'button', '关闭', (390, 0, 30, 30))
    assert chain.dismissal(replace(safe, controls=(*safe.controls, fake))).id == 'ok'
    assert chain.dismissal(result_frame(binding=replace(MODAL, hwnd=600))) is None
    assert chain.dismissal(result_frame(message='正在测试')) is None
    chain.root_scope, chain.member_id = str(ROOT.hwnd), 'member'
    assert chain.returned(root_frame())
    assert not chain.returned(replace(root_frame(), scope='other'))


def test_toolbar_dispatch_uses_one_verified_route_and_reads_the_result(monkeypatch):
    dispatched = []
    window = SimpleNamespace(begin_test=lambda: dispatched.append('test'))
    chain = ArchiveChain('7zip_test', ROOT, FACTS, window)
    chain.stage = 'command'
    frame = root_frame()
    target = chain.command(frame)
    action = ComputerAction(action='click', frame_id=FRAME_ID, target=target.id)
    generic = PreparedAction('native_uia_invoke', 'unknown', target, lambda: pytest.fail('synchronous Invoke'),
                             lambda _: VerificationEvidence.OWNED_SCOPE_CHANGED)
    monkeypatch.setattr('flowcraft.computer.native_driver.GenericNativeBackend.prepare', lambda *_: generic)
    backend = _ArchiveBackend(lambda: None, chain)
    context = object()
    monkeypatch.setattr(backend, '_live', lambda *args, **kwargs: (context, None, {'control': target}))
    monkeypatch.setattr(backend, '_pointer_route', lambda *_: (150, (25, 10), 96))
    monkeypatch.setattr(backend, '_post_click', lambda *args: dispatched.append(args))
    prepared = backend.prepare(action, SimpleNamespace(capture=frame))
    assert dispatched == []
    assert prepared.verify(result_frame(message='正在测试')) is False
    assert prepared.verify(result_frame()) == VerificationEvidence.HOST_PREDICATE
    prepared.perform()
    assert dispatched == ['test', (context, 150, (25, 10))]
    monkeypatch.setattr(backend, '_pointer_route', lambda *_: (150, (26, 10), 96))
    with pytest.raises(Conflict):
        prepared.perform()
    assert len(dispatched) == 2


def test_unverified_open_never_dispatches_dismissal():
    chain = ArchiveChain('7zip_test', ROOT, FACTS)
    initial = SimpleNamespace(frame_id=FRAME_ID, capture=root_frame())
    attempted = []

    def act(action):
        attempted.append(action.target)
        return {'state': 'UNKNOWN'}

    session = SimpleNamespace(observe=lambda: initial, act=act, refresh=lambda action: action)
    with pytest.raises(Conflict):
        run_archive_chain(session, chain, {})
    assert attempted == ['command']


def test_special_7zip_binding_follows_the_hidden_owner_only_after_test_dispatch(monkeypatch, tmp_path):
    source = tmp_path / 'input.zip'
    raw = b'synthetic test fixture'
    source.write_bytes(raw)
    progress = ROOT.hwnd + 1
    unrelated = MODAL.hwnd + 1
    windows = [ROOT.hwnd, progress, MODAL.hwnd, unrelated]
    captions = {ROOT.hwnd: '100% 正在测试 7-Zip', progress: '100% 正在测试',
                MODAL.hwnd: '7-Zip', unrelated: '7-Zip'}
    owners = {progress: ROOT.hwnd, MODAL.hwnd: progress}
    gui = SimpleNamespace(
        GetClassName=lambda hwnd: '7-Zip::FM' if hwnd == ROOT.hwnd else '#32770',
        GetWindow=lambda hwnd, _command: owners.get(hwnd, 0), GetWindowText=captions.__getitem__,
        IsWindowVisible=lambda hwnd: hwnd != progress, IsWindowEnabled=lambda _hwnd: True,
    )
    monkeypatch.setitem(sys.modules, 'win32gui', gui)
    api = SimpleNamespace(thread_handle=lambda: 1, windows=lambda _handle: windows)
    window = ArchiveTestWindow(tmp_path, api, ROOT, {'desktop': ROOT.desktop}, source,
                               hashlib.sha256(raw).hexdigest(), raw, None, lambda: False)
    window.root = TaskWindow(ROOT, 90, 'staged_input_caption')
    monkeypatch.setattr(window, '_thread', lambda hwnd: 90 if hwnd in windows else None)
    monkeypatch.setattr(window, 'check_task_window', lambda: None)
    assert window.result_binding() is None
    assert window._caption(ROOT.hwnd, include_output=False) is None
    window.begin_test()
    assert window.result_binding() == MODAL
    assert window._caption(ROOT.hwnd, include_output=False) == 'staged_archive_test_caption'
    assert window._normal_close_binding(ROOT) == MODAL
    del owners[MODAL.hwnd]
    assert window.result_binding() is None
    assert window._normal_close_binding(ROOT) == ROOT
    with pytest.raises(Conflict):
        window.begin_test()
