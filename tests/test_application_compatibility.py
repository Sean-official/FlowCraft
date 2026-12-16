from io import BytesIO
from pathlib import PureWindowsPath
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from flowcraft.computer.hosts.artifact_application import artifact_policy
from flowcraft.computer.hosts.artifact_window import _caption_names
from flowcraft.diagnostics import archive_probe, background_probe
from flowcraft.diagnostics.acceptance import assess


@pytest.mark.parametrize('title', [
    '周报 (1) [确认] - A.xlsx - Excel', 'Excel — 周报 (1) [确认] - A.xlsx',
    r'工具 [D:\工作\周报 (1) [确认] - A.xlsx]', '*周报 (1) [确认] - a.XLSX',
])
def test_caption_preserves_the_whole_admitted_name(title):
    assert _caption_names(title, PureWindowsPath(r'D:\工作\周报 (1) [确认] - A.xlsx'))


@pytest.mark.parametrize('title', ['oldinput.zip', 'input.zip.bak', r'C:\other\input.zip',
                                  '工作 - output.zip', 'input.zip2 - 7-Zip'])
def test_caption_still_rejects_similar_documents(title):
    assert not _caption_names(title, PureWindowsPath(r'D:\work\input.zip'))


def test_archive_caption_still_matches_a_nested_folder():
    assert _caption_names('input.zip/目录/ - 7-Zip', PureWindowsPath(r'D:\work\input.zip'))


@pytest.mark.parametrize('text, expected', [
    ('项目（试用版）：共 12.5 元。', 'approve'), ('【说明】“待核对”，请确认！', 'approve'),
    ('12.25 kg', 'approve'), (r'D:\private\file.txt', 'deny'), ('../out.txt', 'deny'),
    ('%USERPROFILE%', 'deny'), ('file.exe', 'deny'), ('https://example.org', 'deny'),
    ('CON', 'deny'), ('A & B', 'deny'), ('a\nb', 'deny'),
])
def test_form_text_still_needs_normal_approval(text, expected):
    policy = artifact_policy(PureWindowsPath(r'D:\work\input.zip'), None)
    action = SimpleNamespace(action='type_text', mode='replace', text=text)
    assert policy(action, None, SimpleNamespace(target=object())) == expected


def report():
    return dict(case='notepad_replace', worker={'target_closed': True, 'target_process_exited': True},
                worker_exit_code=0, capability_passed=True, desktop_released=True,
                target_escaped_to_host=False, input_desktop_changed=False,
                host_input_observation={'no_input_changes_observed': True, 'running': False})


@pytest.mark.parametrize('changes', [
    {'capability_passed': False}, {'worker': {'target_closed': True}}, {'worker_exit_code': 1},
    {'host_input_observation': {'no_input_changes_observed': False, 'running': False}},
    {'desktop_released': False}, {'input_desktop_changed': True}, {'target_escaped_to_host': True},
    {'worker_timeout': True}, {'error_type': 'Conflict'},
])
def test_compatibility_fails_for_unverified_task_release_or_isolation(changes):
    assert background_probe.verdict(report())['passed']
    assert not background_probe.verdict({**report(), **changes})['passed']


def test_cancellation_is_a_distinct_positive_outcome():
    data = {**report(), 'case': 'native_cancel', 'capability_passed': False, 'cancellation_passed': True,
            'worker': {'target_closed': True, 'error_type': 'RunCancelled'}}
    assert background_probe.verdict(data)['passed']
    assert not assess({**data, 'case': 'native_messages'}, effect=True, cleanup=True)['passed']


def test_archive_observation_waits_for_exact_member_without_dispatch(monkeypatch):
    with ZipFile(BytesIO(archive_probe._sample())) as archive:
        assert archive.namelist() == [archive_probe.MEMBER]
    values = iter([archive_probe.MEMBER + '.bak', archive_probe.MEMBER])
    checks = []

    def observe():
        control = SimpleNamespace(label=next(values), value=None, role='listitem')
        return SimpleNamespace(capture=SimpleNamespace(controls=(control,), render_method='native'))

    monkeypatch.setattr(archive_probe, 'time', SimpleNamespace(monotonic=lambda: len(checks), sleep=lambda _: None))
    result = archive_probe._read_member(SimpleNamespace(observe=observe), lambda: checks.append(True))
    assert len(checks) == 2 and result['member_visible'] and result['control_roles'] == {'listitem': 1}
