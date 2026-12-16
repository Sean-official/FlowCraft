import json
import weakref

import pytest

from flowcraft.applications.office import private_worker as office
from flowcraft.execution.file_policy import Conflict


class Document:
    Name = 'output.xlsx'

    def __init__(self, app):
        self.app = app
        self.FullName = app.output
        app.proxies.append(weakref.ref(self))

    def Close(self, save_changes):
        assert save_changes is False
        self.app.events.append('close')
        self.app.document_count -= 1


class Workbooks:
    def __init__(self, app):
        self.app = app
        app.proxies.append(weakref.ref(self))

    @property
    def Count(self):
        return self.app.document_count

    def Item(self, index):
        assert index == 1
        return Document(self.app)


class Excel:
    def __init__(self, output):
        self.output = output
        self.events = []
        self.proxies = []
        self.document_count = 1

    @property
    def Workbooks(self):
        return Workbooks(self)

    def Quit(self):
        assert all(proxy() is None for proxy in self.proxies)
        assert self.document_count == 0
        self.events.append('quit')


@pytest.mark.parametrize('bound_document', [True, False])
def test_office_releases_document_and_collection_proxies_before_quit(tmp_path, monkeypatch, bound_document):
    source, output = tmp_path / 'input.csv', tmp_path / 'output.xlsx'
    request = {'source': source, 'output': output}
    identity = {'kind': 'excel', 'document_name': 'output.xlsx'}
    app = Excel(str(output))
    held_document = [Document(app)] if bound_document else []
    monkeypatch.setattr(office, 'DesktopAPI', object)
    monkeypatch.setattr(office, '_owned_identity',
                        lambda identity, api, check_window=True: app.events.append(('identity', check_window)))

    assert office._normal_close(
        tmp_path, app, identity, request, take_document=held_document.pop if bound_document else None,
        release_reference=lambda: app.events.append('release_marshal'),
    )
    assert app.events == [('identity', True), 'close', ('identity', False), 'release_marshal', 'quit']
    assert office._normal_close_recorded(tmp_path, identity)

    assert office._normal_close(tmp_path, app, identity, request)
    assert app.events.count('quit') == 1


@pytest.mark.parametrize('process_exited', [False, True])
def test_cleanup_checks_process_exit_without_reattaching_after_normal_close(tmp_path, monkeypatch, process_exited):
    identity = {'kind': 'excel', 'pid': 123, 'created': 321, 'desktop': 'private'}
    request = {'desktop': 'private', 'protected_pids': []}
    office.atomic_json(tmp_path / 'office-owned.json', identity)
    office.atomic_json(tmp_path / 'office-normal-close.json', {
        'identity': identity, 'document_closed': True, 'remaining_documents': 0, 'quit_returned': True,
    })

    class Desktop:
        def thread_name(self):
            return 'private'

        def input_name(self):
            return 'host'

    def reject_com_retry(*args, **kwargs):
        pytest.fail('Normal close is recorded. Cleanup must only check process exit.')

    monkeypatch.setattr(office, 'DesktopAPI', Desktop)
    monkeypatch.setattr(office, '_request', lambda directory: request)
    monkeypatch.setattr(office, '_owned_identity', reject_com_retry)
    monkeypatch.setattr(office, '_office_gone', lambda directory, current: process_exited)

    assert office.cleanup_cache(tmp_path) is process_exited
    result_path, = tmp_path.glob('office-cleanup-result-*.json')
    result = json.loads(result_path.read_text(encoding='utf-8'))
    assert result['phase'] == 'normal_close_recorded'
    assert result['close_quit_returned'] is True
    assert result['application_already_exited'] is process_exited

    request['protected_pids'].append(identity['pid'])
    with pytest.raises(Conflict, match='identity is protected'):
        office.cleanup_cache(tmp_path)
