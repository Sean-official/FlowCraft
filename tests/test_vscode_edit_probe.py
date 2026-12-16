import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from PIL import Image
import pytest

from flowcraft.diagnostics import vscode_probe
from flowcraft.execution.file_policy import Conflict


@pytest.fixture
def synthetic_document(tmp_path, monkeypatch):
    monkeypatch.setattr(vscode_probe, 'BASE', tmp_path)
    monkeypatch.setattr(vscode_probe, 'executable', lambda: Path('Code.exe'))
    return tmp_path / str(uuid.uuid4())


@pytest.mark.parametrize('method, original', [
    ('native-edit', b'preserve this header\nstatus: X!\npreserve this footer\n'),
    ('native-menu', b'preserve this header\nstatus: X!\npreserve this footer\n'),
    ('native-char', b''),
])
def test_native_probe_prepares_only_its_isolated_document(synthetic_document, method, original):
    args, _, document = vscode_probe.prepare(synthetic_document, method, False)

    assert document.read_bytes() == original
    assert document.parent == synthetic_document / 'workspace'
    assert args[-1] == str(document)
    assert '--disable-extensions' in args
    assert not any(arg.startswith('--remote-debugging') for arg in args)


@pytest.mark.parametrize('method', ['native-edit', 'native-menu'])
@pytest.mark.parametrize('observe_effect', [True, False])
def test_native_probe_verifies_each_gui_effect(synthetic_document, monkeypatch, method, observe_effect):
    _, _, document = vscode_probe.prepare(synthetic_document, method, False)
    state = SimpleNamespace(text=document.read_text(encoding='utf-8'), cursor=0,
                            menu=False, focused=False, dispatched=[])
    editor = {'rect': [100, 120, 400, 380]}
    file_menu = {'name': 'File', 'role': 50011, 'rect': [10, 10, 50, 40]}
    save_item = {'name': 'Save', 'role': 50011, 'rect': [10, 45, 50, 75]}

    class Accessibility:
        def __init__(self, identity):
            pass

        def items(self):
            return [(None, item) for item in [file_menu, save_item] if item != save_item or state.menu]

        def editor(self):
            return SimpleNamespace(CurrentHasKeyboardFocus=state.focused), editor

        def text(self, element):
            return state.text.rstrip('\n').replace('\n', '\r\n')

    class NativeWindow:
        def __init__(self, binding, directory, *, check):
            self.check_run = check

        def check(self, hwnd=None):
            assert hwnd in (None, 10)
            self.check_run()

        def controls(self):
            return [{'hwnd': 10, 'enabled': True}]

        def geometry(self):
            return [0, 0, 400, 400]

        def pixels(self, method):
            return Image.new('RGB', (400, 400))

        def hit(self, x, y):
            return 10, (x, y)

        def click(self, hwnd, point, method):
            _, y = point
            if y >= 120:
                state.focused = True
                state.dispatched.append('focus')
            elif y < 40:
                state.menu = not state.menu and (method == 'native-edit' or observe_effect)
                state.focused = False
                state.dispatched.append('File')
            else:
                document.write_bytes(state.text.encode('utf-8'))
                state.dispatched.append('Save')

        def key(self, hwnd, key, method):
            assert method == 'send'
            state.dispatched.append(key)
            if key == 'ArrowDown':
                state.cursor = state.text.index('\n', state.cursor) + 1
            elif key == 'End':
                state.cursor = state.text.index('\n', state.cursor)
            elif key == 'ArrowLeft':
                state.cursor -= 1
            elif observe_effect:
                state.text = state.text[:state.cursor] + state.text[state.cursor + 1:]

        def text(self, hwnd, text, method):
            state.dispatched.append(method)
            state.text = state.text[:state.cursor] + text + state.text[state.cursor:]

    monkeypatch.setattr(vscode_probe, 'Accessibility', Accessibility)
    monkeypatch.setattr(vscode_probe, 'CodeWindow', NativeWindow)
    identity = {'hwnd': 10, 'pid': 20, 'created': 1.0, 'desktop': 'FlowCraft-' + 'a' * 32}
    request = {'method': method, 'document': str(document)}
    result = {}
    navigation = ['focus', 'ArrowDown', 'End', 'ArrowLeft', 'ArrowLeft', 'Delete']

    if observe_effect:
        vscode_probe.native_actions(synthetic_document, request, identity, lambda: None, result)

    if method == 'native-menu' and observe_effect:
        assert state.dispatched == ['File', 'File', 'focus']
        assert result['menu_passed'] and result['editor_focus_restored']
        assert result['menu_opened_verified'] and result['menu_closed_verified']
        assert document.read_bytes() == b'preserve this header\nstatus: X!\npreserve this footer\n'
    elif observe_effect:
        assert state.dispatched == [*navigation, 'wm_char', 'File', 'Save']
        assert result['in_document_edit_verified'] and result['save_passed']
        assert document.read_bytes() == 'preserve this header\nstatus: 中文🙂!\npreserve this footer\n'.encode('utf-8')
    else:
        with pytest.raises(Conflict, match='Dispatched input was not confirmed'):
            vscode_probe.native_actions(synthetic_document, request, identity, lambda: None, result)

        assert state.dispatched == (['File'] if method == 'native-menu' else navigation)
        assert document.read_bytes() == b'preserve this header\nstatus: X!\npreserve this footer\n'
        receipts = [json.loads(path.read_bytes()) for path in (synthetic_document / 'actions').glob('*.action.json')]
        expected_receipts = ({'click': 'UNKNOWN'} if method == 'native-menu' else
                             {'click': 'VERIFIED', 'navigation': 'UNKNOWN'})
        assert {receipt['kind']: receipt['state'] for receipt in receipts} == expected_receipts
