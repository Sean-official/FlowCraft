"""Operator-selected launch identity. Never part of a model's task/action schema."""
import hashlib
from pathlib import Path
import struct

from pydantic import Field

from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.computer.session import safe
from flowcraft.records import json_digest as digest
from flowcraft.execution.failures import tagged
from flowcraft.models.schema import FrozenModel
from flowcraft.computer import installed_apps as system_apps


class ApplicationSelection(FrozenModel):
    id: str = Field(pattern=r'^[0-9a-f]{64}$')


class WindowModuleBinding(FrozenModel):
    """Identity for an observed window owner. This field never launches a process."""
    executable: str
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class ApplicationBinding(FrozenModel):
    id: str = Field(pattern=r'^[0-9a-f]{64}$')
    name: str = Field(min_length=1, max_length=200)
    executable: str
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')

    @property
    def digest(self):
        return digest(self.model_dump(mode='json'))

    def public(self):
        return {**self.model_dump(mode='json'), 'digest': self.digest,
                'arguments': ['{document}'], 'scope': 'new_text_document'}


def _image_identity(path, subsystems):
    path = Path(path)
    if not path.is_absolute() or str(path).startswith('\\\\') or path.suffix.lower() != '.exe':
        raise Unsupported('当前只支持本机直接启动的 Win32 图形 EXE')
    path = safe(path)
    if not path.is_file(): raise Unsupported('应用启动文件不存在')
    try:
        with path.open('rb') as source:
            if source.read(2) != b'MZ': raise ValueError()
            source.seek(0x3c); offset = struct.unpack('<I', source.read(4))[0]
            source.seek(offset)
            if source.read(4) != b'PE\0\0': raise ValueError()
            source.seek(offset + 24)
            if struct.unpack('<H', source.read(2))[0] not in {0x10b, 0x20b}: raise ValueError()
            source.seek(offset + 24 + 68)
            if struct.unpack('<H', source.read(2))[0] not in subsystems: raise ValueError()
            source.seek(0)
            sha = hashlib.file_digest(source, 'sha256').hexdigest()
    except (ValueError, struct.error):
        raise Unsupported('该入口不是可直接运行的 Win32 图形应用') from None
    return path, sha


def executable_identity(path):
    """Require a direct local GUI PE image; CreateProcess never asks Shell to elevate."""
    return _image_identity(path, {2})


def verify_window_module(module, launcher):
    """Console-subsystem images may own windows as children of an admitted GUI launcher."""
    path, sha = _image_identity(module.executable, {2, 3})
    if str(path) != module.executable or sha != module.sha256 or path == launcher:
        raise tagged(Conflict('Registered window module differs from the reviewed image'), 'RESOURCE_CHANGED')
    return path


def resolve_application(selection: ApplicationSelection):
    # A menu shortcut found during degraded AppsFolder discovery is bound by its
    # exact observed entry; no label-based search or activation is performed.
    shortcut = next((path for key, path in system_apps.shortcut_files() if key == selection.id), None)
    if shortcut:
        import pythoncom
        from win32com.shell import shell
        pythoncom.CoInitialize()
        try:
            link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                              shell.IID_IShellLink)
            link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(shortcut))
            if link.GetArguments().strip():
                raise Unsupported('该快捷方式带预设参数，当前不自动继承')
            target = link.GetPath(shell.SLGP_RAWPATH)[0]
        except pythoncom.com_error:
            raise Unsupported('当前无法读取所选应用快捷方式') from None
        finally:
            pythoncom.CoUninitialize()
        executable, sha = executable_identity(target)
        return ApplicationBinding(id=selection.id, name=shortcut.stem, executable=str(executable), sha256=sha)
    rows = system_apps._start_apps()
    selected = [r for r in rows if isinstance(r.get('AppID'), str)
                and hashlib.sha256(r['AppID'].strip().encode()).hexdigest() == selection.id]
    if not selected: raise Denied('所选应用已不在当前开始菜单清单中')
    app_id = selected[0]['AppID'].strip()
    names = {r['Name'].strip() for r in selected}
    shortcuts = system_apps.start_shortcuts()
    matches = [r for r in shortcuts if r.get('AppID') == app_id]
    if not matches:
        # Implicit Win32 AppIDs may be absent from shortcut properties. Only a
        # unique inventory name and a unique target are eligible for review.
        if len(names) != 1: raise Unsupported('应用名称有歧义，无法绑定启动文件')
        name = next(iter(names))
        ids = {r['AppID'] for r in rows if r['Name'].strip() == name}
        matches = [r for r in shortcuts if r['Name'] == name and not r.get('AppID')] if len(ids) == 1 else []
    identities = {(r['Target'], r.get('Arguments') or '') for r in matches}
    if len(identities) != 1:
        raise Unsupported('当前无法唯一解析该应用；商店或 Shell 激活入口尚不支持')
    target, arguments = identities.pop()
    if arguments.strip(): raise Unsupported('该快捷方式带预设参数，当前不自动继承')
    executable, sha = executable_identity(target)
    return ApplicationBinding(id=selection.id, name=sorted(names)[0], executable=str(executable), sha256=sha)


def verify_binding(binding):
    path, sha = executable_identity(binding.executable)
    if str(path) != binding.executable or sha != binding.sha256:
        raise tagged(Conflict('启动文件在授权后发生变化，请重新选择并授权'), 'RESOURCE_CHANGED')
    return path


def running_instances(executable):
    import psutil
    matches = []
    for process in psutil.process_iter(['name', 'exe', 'create_time']):
        module = process.info['exe']
        if ((module and Path(module) == executable)
                or (module is None and (process.info['name'] or '').casefold() == executable.name.casefold())):
            matches.append({'pid': process.pid, 'created': process.info['create_time']})
    return matches


def require_idle(executable):
    if running_instances(executable):
        raise tagged(Conflict('该应用已有运行实例；通用入口暂不复用会话，请先自行关闭或使用专用隔离入口'), 'APPLICATION_IN_USE')
