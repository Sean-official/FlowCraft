"""Native folder selection for an explicit local project enrollment request."""
import base64
import json
import os
from pathlib import Path
import subprocess
from threading import Lock

from flowcraft.execution.process_environment import helper_environment


class PickerUnavailable(RuntimeError):
    pass


class PickerBusy(RuntimeError):
    pass


_DIALOG_LOCK = Lock()

# The command is constant. No browser data or filesystem path becomes shell input.
_PICK_FOLDER = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$owner = New-Object System.Windows.Forms.Form
$picker = New-Object System.Windows.Forms.FolderBrowserDialog
try {
    $owner.ShowInTaskbar = $false
    $owner.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
    $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
    $owner.Size = [System.Drawing.Size]::new(1, 1)
    $owner.Opacity = 0
    $owner.TopMost = $true
    $owner.Show()
    $owner.Activate()
    $picker.Description = '为 FlowCraft 项目选择或新建文件夹。'
    $picker.ShowNewFolderButton = $true
    if ($picker.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine((ConvertTo-Json -InputObject $picker.SelectedPath -Compress))
    } else {
        [Console]::WriteLine('null')
    }
} finally {
    $picker.Dispose()
    $owner.Dispose()
}
"""


def select_project_folder() -> Path | None:
    system_root = os.environ.get('SystemRoot')
    if os.name != 'nt' or not system_root:
        raise PickerUnavailable('Windows folder picker unavailable')
    powershell = Path(system_root) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    command = base64.b64encode(_PICK_FOLDER.encode('utf-16-le')).decode('ascii')
    if not _DIALOG_LOCK.acquire(blocking=False):
        raise PickerBusy('Windows folder picker already open')
    try:
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-STA', '-EncodedCommand', command],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=helper_environment(), creationflags=subprocess.CREATE_NO_WINDOW, timeout=300, check=True,
        )
        selected = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise TimeoutError('Windows folder picker timed out') from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise PickerUnavailable('Windows folder picker failed') from None
    finally:
        _DIALOG_LOCK.release()
    if selected is None:
        return None
    if not isinstance(selected, str) or not Path(selected).is_absolute():
        raise PickerUnavailable('Windows folder picker returned an invalid selection')
    return Path(selected)
