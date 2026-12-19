import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from PIL import Image
import pytest

from flowcraft.diagnostics import vscode_probe
from flowcraft.execution.file_policy import Conflict


@pytest.mark.parametrize('failure', [None, 'unbound_focus', 'search', 'ambiguous_result', 'layout', 'buffer'])
def test_native_palette_verifies_search_and_command_without_document_changes(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(vscode_probe, 'BASE', tmp_path)
    monkeypatch.setattr(vscode_probe, 'executable', lambda: Path('Code.exe'))
    directory = tmp_path / str(uuid.uuid4())
    args, _, document = vscode_probe.prepare(directory, 'native-palette', False)
    original = vscode_probe.EDIT_ORIGINAL.encode('utf-8')
    assert document.read_bytes() == original
    assert args[-1] == str(document)
    assert '--disable-extensions' in args
    assert not any(arg.startswith('--remote-debugging') for arg in args)
    settings = json.loads((directory / 'user-data/User/settings.json').read_bytes())
    assert settings['workbench.commandPalette.experimental.enableNaturalLanguageSearch'] is False
    assert settings['workbench.commandPalette.showAskInChat'] is False

    command = vscode_probe.PALETTE_COMMAND
    query = vscode_probe.PALETTE_QUERY
    state = SimpleNamespace(surface='editor', query='', text=vscode_probe.EDIT_ORIGINAL,
                            statusbar=True, editor_bottom=370, dispatched=[])

    def item(name, role, class_name, rect, *, focused=False):
        return {'name': name, 'role': role, 'class': class_name, 'rect': rect,
                'enabled': True, 'focused': focused}

    editor = item('Editor content', 50004, 'native-edit-context', [70, 100, 350, 240])
    view = item('View', 50011, 'menubar-menu-button', [20, 10, 80, 30])
    palette = item('Command Palette... Ctrl+Shift+P', 50011, 'action-menu-item', [20, 35, 180, 58])
    search = item(vscode_probe.PALETTE_PROMPT, 50004, 'input', [110, 40, 360, 70])
    search_list = item(vscode_probe.PALETTE_PROMPT, 50008, 'monaco-list element-focused', [105, 72, 366, 124])
    entry = item(command + ', other commands', 50007, 'monaco-list-row focused', [110, 75, 360, 97], focused=True)

    class Accessibility:
        def __init__(self, identity):
            pass

        def items(self):
            workbench = item('', 50026, 'part editor editor-tabs', [0, 31, 400, state.editor_bottom])
            entries = [('editor', editor), ('workbench', workbench), ('View', view)]
            if state.statusbar:
                entries.append(('status', item('', 50017, 'part statusbar status-border-top', [0, 370, 400, 400])))
            if state.surface == 'menu':
                entries.append(('menu', palette))
            if state.surface == 'palette':
                entries.extend([('search', search), ('search list', search_list)])
                if state.query == '>' + query:
                    entries.append(('entry', entry))
                    if failure == 'ambiguous_result':
                        entries.append(('duplicate', {**entry, 'rect': [110, 97, 360, 119]}))
                else:
                    focused = {**entry, 'name': 'Accounts: Manage Accounts'}
                    if failure == 'unbound_focus':
                        focused['rect'] = [110, 300, 360, 320]
                    entries.append(('first result', focused))
            return entries

        def editor(self):
            return 'editor', editor

        def text(self, element):
            if element == 'editor':
                return state.text.rstrip('\n').replace('\n', '\r\n')
            assert element == 'search'
            return state.query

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
            assert method == 'messages'
            x, y = point
            if state.surface == 'editor':
                assert 20 < x < 80 and 10 < y < 30
                state.dispatched.append('View')
                state.surface = 'menu'
            elif state.surface == 'menu':
                assert 20 < x < 180 and 35 < y < 58
                state.dispatched.append('Command Palette')
                state.surface = 'palette'
                state.query = '>'
            else:
                assert state.query == '>' + query and 110 < x < 360 and 75 < y < 97
                state.dispatched.append(command)
                state.surface = 'editor'
                state.statusbar = False
                if failure != 'layout':
                    state.editor_bottom = 400
                if failure == 'buffer':
                    state.text += 'unexpected document edit'

        def text(self, hwnd, text, method):
            assert state.surface == 'palette' and state.query == '>' and method == 'wm_char' and text == query
            state.dispatched.append(text)
            state.query += text if failure != 'search' else text[:-1]

    monkeypatch.setattr(vscode_probe, 'Accessibility', Accessibility)
    monkeypatch.setattr(vscode_probe, 'CodeWindow', NativeWindow)
    identity = {'hwnd': 10, 'pid': 20, 'created': 1.0, 'desktop': 'FlowCraft-' + 'a' * 32}
    request = {'method': 'native-palette', 'document': str(document)}
    result = {}

    if failure is None:
        vscode_probe.native_actions(directory, request, identity, lambda: None, result)
        assert result['palette_passed'] and result['editor_text_unchanged']
        assert result['palette_opened_verified'] and result['palette_search_verified']
        assert result['palette_command_verified'] and result['palette_command'] == command
    else:
        with pytest.raises(Conflict, match='Dispatched input was not confirmed'):
            vscode_probe.native_actions(directory, request, identity, lambda: None, result)
        assert not result.get('palette_passed')

    expected = ['View', 'Command Palette']
    if failure != 'unbound_focus':
        expected.append(query)
    if failure not in {'unbound_focus', 'search', 'ambiguous_result'}:
        expected.append(command)
    assert state.dispatched == expected
    assert document.read_bytes() == original

    receipts = [json.loads(path.read_bytes()) for path in (directory / 'actions').glob('*.action.json')]
    assert len(receipts) == len(expected)
    assert sum(entry['state'] == 'UNKNOWN' for entry in receipts) == int(failure is not None)
    assert all(not entry.get('private_focus') for entry in receipts)
