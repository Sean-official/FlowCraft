"""Read-only compatibility checks against installed archive managers, with a fresh local ZIP."""

from collections import Counter
from dataclasses import asdict, replace
import hashlib
from io import BytesIO
from pathlib import Path
import time
from zipfile import ZipFile

from flowcraft.computer.application_binding import ApplicationSelection, resolve_application
from flowcraft.computer.artifact_handoff import ArtifactApplication
from flowcraft.computer.hosts.artifact_application import open_artifact_application_host
from flowcraft.computer.hosts.session_host import open_background_session
from flowcraft.computer.installed_apps import shortcut_files
from flowcraft.computer.records import read_record
from flowcraft.computer.session import write_new
from flowcraft.computer.task import run_background_task
from flowcraft.execution.file_policy import Unsupported


ARCHIVES = {
    '7zip_read': ('7-Zip File Manager', '7-Zip/7zFM.exe'),
    'winrar_read': ('WinRAR', 'WinRAR/WinRAR.exe'),
}
ARCHIVES.update({key.replace('_read', '_select'): value for key, value in ARCHIVES.items()})
MEMBER = 'FlowCraft-中文-2026.txt'


def _resolve(case):
    from win32com.shell import shell

    title, relative = ARCHIVES[case]
    expected = Path(shell.SHGetKnownFolderPath(shell.FOLDERID_ProgramFiles, 0, 0)) / relative
    for key, link in shortcut_files():
        if link.stem.casefold() == title.casefold():
            try:
                binding = resolve_application(ApplicationSelection(id=key))
            except Unsupported:
                continue
            if Path(binding.executable) == expected:
                return binding
    raise Unsupported('没有找到匹配的标准安装和开始菜单入口')


def _sample(*, selection=False):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        if selection:
            archive.writestr('A-Example.txt', 'Another item')
        archive.writestr(MEMBER, 'FlowCraft 合成材料')
    return stream.getvalue()


def _read_member(session, check):
    deadline = time.monotonic() + 3
    while True:
        check()
        frame = session.observe().capture
        visible = any(MEMBER in (c.label, c.value) for c in frame.controls)
        if visible or time.monotonic() >= deadline:
            return {'captured': True, 'member_visible': visible, 'render_method': frame.render_method,
                    'control_roles': dict(Counter(c.role for c in frame.controls))}
        time.sleep(.15)


def _selection_policy(binding):
    def policy(action, observation, prepared):
        target = prepared.target
        if (action.action == 'select_item' and prepared.backend == 'native_uia_selection'
                and observation.capture.binding == asdict(binding) and target and target.id == action.target
                and target.role == 'listitem' and target.label == MEMBER and target.selected is False):
            return 'allow'
        return 'deny'
    return policy


def _select_member(session):
    target = {'role': 'listitem', 'label': MEMBER, 'container': {'role': 'list'}}
    outcome = run_background_task(session, {'steps': [{'action': 'select_item', 'target': target}],
                                            'expect': [{'target': target, 'selected': True}]})
    return {'selection_state': outcome['state'], 'verified_actions': outcome['verified_actions'],
            'selection_verified': outcome['state'] == 'SUCCEEDED' and outcome['verified_actions'] == 1}


def probe_archive(directory, request, check, result):
    # The only optional action selects a fixed entry. Never extract or open it.
    binding = _resolve(request['case'])
    selecting = request['case'].endswith('_select')
    raw = _sample(selection=selecting)
    work = directory / 'archive'
    work.mkdir()
    with (work / 'input.zip').open('xb') as stream:
        stream.write(raw)
    handoff = {
        'application': ArtifactApplication(binding=binding).model_dump(mode='json'),
        'source_sha256': hashlib.sha256(raw).hexdigest(), 'input_suffix': '.zip',
        'output_suffix': '.json', 'max_bytes': 4096, 'readback_only': True,
        'resource_key': binding.digest,
    }
    write_new(work / 'request.json', {'artifact_handoff': handoff})
    result.update(captured=False, member_visible=False)
    try:
        with open_artifact_application_host(work, request['desktop'], check) as host:
            test_host = replace(host, policy=_selection_policy(host.binding)) if selecting else host
            session = open_background_session(test_host, work / 'session', check=check)
            try:
                result.update(_read_member(session, check))
                if selecting and result['member_visible']:
                    result.update(_select_member(session))
            finally:
                session.close()
            result['input_unchanged'] = host.verify_result()
    finally:
        if (work / 'application-cleanup.json').exists():
            cleanup = read_record(work / 'application-cleanup.json')
            result.update(target_closed=cleanup.get('window_released') is True,
                          target_process_exited=cleanup.get('processes_released') is True,
                          cleanup_confirmed=cleanup.get('confirmed') is True)
    result['capability_passed'] = (result['member_visible'] and result['input_unchanged']
                                   and (not selecting or result.get('selection_verified') is True))
