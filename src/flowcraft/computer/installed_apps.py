"""Read the current Windows user's Start menu application inventory."""
from datetime import datetime, timezone
from collections import Counter
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
from threading import Lock
from time import monotonic

from flowcraft.execution.process_environment import helper_environment
from flowcraft.computer.start_menu import open_formats, shortcut_files


class AppDiscoveryError(RuntimeError):
    pass


# No app name, path or other request data is interpolated into this command.
_SCAN = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Import-Module (Join-Path $PSHOME 'Modules/StartLayout/StartLayout.psd1')
$apps = @(Get-StartApps | Select-Object Name, AppID)
ConvertTo-Json -InputObject $apps -Compress
"""


def _powershell(script):
    if os.name != "nt":
        raise AppDiscoveryError("系统应用探测需要 Windows。")
    windows_directory = os.environ.get("SystemRoot")
    if not windows_directory:
        raise AppDiscoveryError("无法定位 Windows 系统目录。")
    powershell = Path(windows_directory) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=helper_environment(), creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=8 if script == _SCAN else 20, check=True,
        )
        return json.loads(result.stdout.decode("utf-8-sig"))
    except (OSError, subprocess.SubprocessError, ValueError):
        raise AppDiscoveryError("未能读取 Windows 开始菜单应用清单。") from None


def _start_apps():
    return _powershell(_SCAN)


def start_shortcuts():
    """Read shortcut metadata only. Request text never enters PowerShell."""
    return _powershell(r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$shell = New-Object -ComObject WScript.Shell
$catalog = New-Object -ComObject Shell.Application
$roots = @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('CommonPrograms'))
$rows = @(foreach ($root in $roots) {
  Get-ChildItem -LiteralPath $root -Filter *.lnk -Recurse -File | ForEach-Object {
    $link = $shell.CreateShortcut($_.FullName)
    $item = $catalog.Namespace($_.DirectoryName).ParseName($_.Name)
    [PSCustomObject]@{Name=$_.BaseName; AppID=$item.ExtendedProperty('System.AppUserModel.ID');
      Target=$link.TargetPath; Arguments=$link.Arguments}
  }
})
ConvertTo-Json -InputObject $rows -Compress
""")


def discover_system_apps() -> dict:
    """Scan on every call. Return display names and stable opaque IDs, never launch strings."""
    source = 'windows_start_menu'
    try:
        rows = _start_apps()
    except AppDiscoveryError:
        if os.name != 'nt':
            raise
        shortcuts = [{'name': path.stem, 'id': key} for key, path in shortcut_files()]
        if not shortcuts:
            raise
        source = 'windows_start_shortcuts'
        rows = []
    if not isinstance(rows, list):
        raise AppDiscoveryError("Windows 应用清单格式异常。")
    by_id = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("Name"), str) or not isinstance(row.get("AppID"), str):
            raise AppDiscoveryError("Windows 应用条目格式异常。")
        name, app_id = row["Name"].strip(), row["AppID"].strip()
        if not name or not app_id:
            continue
        key = hashlib.sha256(app_id.encode("utf-8")).hexdigest()
        if key not in by_id or name < by_id[key]:
            by_id[key] = name
    apps = ([{"id": key, "name": name} for key, name in by_id.items()]
            if source == 'windows_start_menu' else shortcuts)
    formats = open_formats()
    names = Counter(item['name'].casefold() for item in apps)
    for item in apps:
        label = item['name'].casefold()
        if names[label] == 1 and (opened := formats.get(label)):
            item['open_formats'] = sorted(opened)
    apps.sort(key=lambda app: (app["name"].casefold(), app["name"], app["id"]))
    return {"source": source, "scanned_at": datetime.now(timezone.utc).isoformat(), "apps": apps}


class ApplicationInventory:
    """Share a recent observation. A failed refresh must not erase known applications."""

    def __init__(self, provider, ttl=120):
        self.provider = provider
        self.ttl = ttl
        self._lock = Lock()
        self._until = 0.0
        self._snapshot = None

    def __call__(self, *, refresh=False):
        with self._lock:
            if refresh or self._snapshot is None or monotonic() >= self._until:
                try:
                    observed = self.provider()
                except AppDiscoveryError:
                    self._snapshot = {**(self._snapshot or {'apps': [], 'scanned_at': None}),
                                      'status': 'stale' if self._snapshot and self._snapshot.get('scanned_at') else 'unavailable'}
                    self._until = monotonic() + min(10, self.ttl)
                else:
                    self._snapshot = {'scanned_at': datetime.now(timezone.utc).isoformat(), **observed,
                                      'status': 'restricted' if observed.get('source') == 'project_budget' else 'ready'}
                    self._until = monotonic() + self.ttl
            return self._snapshot


@lru_cache(maxsize=8)
def planning_inventory(provider):
    return ApplicationInventory(provider)
