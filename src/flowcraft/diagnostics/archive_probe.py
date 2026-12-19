"""Inspect or test a fresh synthetic ZIP using an installed archive manager."""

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
from flowcraft.diagnostics.archive_chains import ArchiveChain, ArchiveFacts, COMMANDS, open_archive_chain_session, run_archive_chain
from flowcraft.diagnostics.archive_test_window import ArchiveTestWindow
from flowcraft.execution.file_policy import Unsupported


ARCHIVES = {
    '7zip_read': ('7-Zip File Manager', '7-Zip/7zFM.exe'),
    'winrar_read': ('WinRAR', 'WinRAR/WinRAR.exe'),
    'bandizip_read': ('Bandizip', 'Bandizip/Bandizip.exe'),
}
ARCHIVES.update({key.replace('_read', '_select'): value for key, value in ARCHIVES.items()})
ARCHIVES.update({'7zip_test': ARCHIVES['7zip_read'], 'winrar_info': ARCHIVES['winrar_read'],
                 'winrar_open': ARCHIVES['winrar_read'], 'bandizip_open': ARCHIVES['bandizip_read']})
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
        started = time.monotonic()
        frame = session.observe().capture
        elapsed = time.monotonic() - started
        visible = any(MEMBER in (c.label, c.value) for c in frame.controls)
        if visible or time.monotonic() >= deadline:
            return {'captured': True, 'member_visible': visible, 'render_method': frame.render_method,
                    'member_observation_ms': round(elapsed * 1000),
                    'batched_properties': (getattr(frame, 'private', None) or {}).get('uia_readback', {}).get('batched_properties'),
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
                                            'expect': [{'target': target, 'selected': True}]},
                                  initial_frame_id=session.current.frame_id)
    return {'selection_state': outcome['state'], 'verified_actions': outcome['verified_actions'],
            'selection_failures': outcome.get('failures', []),
            'selection_verified': outcome['state'] == 'SUCCEEDED' and outcome['verified_actions'] == 1}


def probe_archive(directory, request, check, result):
    case = request['case']
    binding = _resolve(case)
    selecting = case.endswith('_select') or case == 'winrar_info'
    chaining = case in COMMANDS or case.endswith('_open')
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
    if chaining:
        result.update(chain_verified=False, chain_stage='observe')
        with ZipFile(BytesIO(raw)) as sample:
            facts = ArchiveFacts(MEMBER, sample.getinfo(MEMBER).file_size, len(sample.infolist()),
                                 sum(item.file_size for item in sample.infolist()))
    test_window = None

    def test_window_factory(*args, **kwargs):
        nonlocal test_window
        test_window = ArchiveTestWindow(*args, **kwargs)
        return test_window

    options = {'window_factory': test_window_factory} if case == '7zip_test' else {}
    try:
        with open_artifact_application_host(work, request['desktop'], check, **options) as host:
            selection_policy = _selection_policy(host.binding)
            if chaining:
                chain = ArchiveChain(case, host.binding, facts, test_window)
                session = open_archive_chain_session(host, work / 'session', check, chain, selection_policy)
            else:
                test_host = replace(host, policy=selection_policy) if selecting else host
                session = open_background_session(test_host, work / 'session', check=check)
            try:
                result.update(_read_member(session, check))
                if selecting and result['member_visible']:
                    if chaining:
                        result['chain_stage'] = 'selecting'
                    result.update(_select_member(session))
                if chaining and result['member_visible'] and (not selecting or result.get('selection_verified') is True):
                    run_archive_chain(session, chain, result, initial_frame_id=session.current.frame_id)
            finally:
                session.close()
                result['observation_count'] = sum(1 for _ in (work / 'session' / 'frames').glob('*.json'))
            result['input_unchanged'] = True if host.verify_result() else None
    finally:
        if (work / 'application-cleanup.json').exists():
            cleanup = read_record(work / 'application-cleanup.json')
            if error := cleanup.get('artifact_transfer_error_type'):
                result['input_verification_error'] = error
            result.update(target_closed=cleanup.get('window_released') is True,
                          target_process_exited=cleanup.get('processes_released') is True,
                          cleanup_confirmed=cleanup.get('confirmed') is True)
    result['capability_passed'] = (result['member_visible'] and result['input_unchanged'] is True
                                   and (not selecting or result.get('selection_verified') is True)
                                   and (not chaining or result.get('chain_verified') is True))
