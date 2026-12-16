"""Private Qt Linguist probes on a single synthetic translation unit."""

import hashlib
from pathlib import Path

from flowcraft.computer.application_binding import ApplicationSelection, resolve_application
from flowcraft.computer.artifact_handoff import ArtifactApplication
from flowcraft.computer.hosts.artifact_application import open_artifact_application_host
from flowcraft.computer.hosts.artifact_output import read_private_file
from flowcraft.computer.hosts.session_host import open_background_session
from flowcraft.computer.installed_apps import shortcut_files
from flowcraft.computer.records import read_record
from flowcraft.computer.session import write_new
from flowcraft.execution.file_policy import Unsupported


CASES = ('linguist_read',)
SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE TS>
<TS version="1.1" language="fr_FR">
<context><name>FlowCraft</name>
<message><source>Ready</source><translation type="unfinished">Pret</translation></message>
</context>
</TS>
"""


def resolve_linguist():
    from win32com.shell import shell

    roots = [Path(shell.SHGetKnownFolderPath(folder, 0, 0))
             for folder in (shell.FOLDERID_ProgramFiles, shell.FOLDERID_ProgramFilesX86)]
    candidates = {}
    for key, link in shortcut_files():
        if link.stem.casefold() != 'qt linguist':
            continue
        try:
            binding = resolve_application(ApplicationSelection(id=key))
        except Unsupported:
            continue
        path = Path(binding.executable)
        if path.name.casefold() == 'linguist.exe' and any(path.is_relative_to(root) for root in roots):
            candidates[path] = binding
    if len(candidates) != 1:
        raise Unsupported('未能从开始菜单定位唯一的 Qt Linguist 安装')
    return next(iter(candidates.values()))


def probe_linguist(directory, request, check, result):
    binding = resolve_linguist()
    work = directory / 'linguist'
    work.mkdir()
    with (work / 'input.ts').open('xb') as stream:
        stream.write(SAMPLE)
    application = ArtifactApplication(binding=binding, dpi_compatibility='high_dpi_aware')
    handoff = {'application': application.model_dump(mode='json'), 'resource_key': binding.digest,
               'source_sha256': hashlib.sha256(SAMPLE).hexdigest(), 'input_suffix': '.ts',
               'output_suffix': '.json', 'max_bytes': 65536, 'readback_only': True}
    write_new(work / 'request.json', {'artifact_handoff': handoff})
    try:
        with open_artifact_application_host(work, request['desktop'], check) as host:
            session = open_background_session(host, work / 'session', check=check)
            try:
                frame = session.observe().capture
                result.update(captured=True, render_method=frame.render_method,
                              controls_observed=len(frame.controls),
                              source_visible=any(c.role == 'edit' and c.value == 'Ready' for c in frame.controls),
                              translation_visible=any(c.role == 'edit' and c.value == 'Pret' for c in frame.controls),
                              menu_visible=any(c.role == 'menuitem' and 'click' in c.capabilities for c in frame.controls))
            finally:
                session.close()
            result['input_unchanged'] = host.verify_result() and read_private_file(work / 'input.ts', 65536) == SAMPLE
    finally:
        if (work / 'application-cleanup.json').exists():
            cleanup = read_record(work / 'application-cleanup.json')
            result.update(target_closed=cleanup.get('window_released') is True,
                          target_process_exited=cleanup.get('processes_released') is True,
                          cleanup_confirmed=cleanup.get('confirmed') is True)
    result['capability_passed'] = all(result[k] for k in
                                      ('captured', 'input_unchanged', 'source_visible', 'translation_visible', 'menu_visible'))
