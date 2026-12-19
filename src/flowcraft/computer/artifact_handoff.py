"""Admission and staging shared by a parent executor and its background worker."""

from dataclasses import dataclass
import hashlib
from pathlib import Path, PureWindowsPath
import re
import stat
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.computer.application_binding import ApplicationBinding, WindowModuleBinding
from flowcraft.computer.session import safe
from flowcraft.execution.control import RuntimeControl
from .records import read_record


DisplayCompatibility = Literal['high_dpi_aware']
ScreenshotKey = Literal['F12']


class ArtifactApplication(BaseModel):
    """Trusted host-supplied executable identity and reviewed operation grants."""

    model_config = ConfigDict(frozen=True, extra='forbid')

    binding: ApplicationBinding
    window_module: WindowModuleBinding | None = Field(default=None, exclude_if=lambda value: value is None)
    dpi_compatibility: DisplayCompatibility | None = Field(default=None, exclude_if=lambda value: value is None)
    allow_synthetic_frames: StrictBool = False
    require_explicit_finish: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    working_copy: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    screenshot_only: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    screenshot_keys: tuple[ScreenshotKey, ...] = Field(default=(), max_length=1, exclude_if=lambda value: not value)
    allow_local_visual: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    # This binary has been verified to accept background reorder gestures.
    drag_reorder: StrictBool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode='after')
    def check_screenshot_grant(self):
        if self.require_explicit_finish and not self.allow_synthetic_frames:
            raise ValueError('Visual completion requires explicit synthetic frame authorization')
        if self.screenshot_keys and not self.screenshot_only:
            raise ValueError('Screenshot keys require a registered screenshot surface')
        if self.screenshot_only and not self.allow_synthetic_frames:
            raise ValueError('Screenshot-only applications require explicitly registered synthetic frames')
        return self


def check_artifact_suffix(value):
    if not re.fullmatch(r'\.[a-z0-9]{1,12}', value):
        raise Denied('Artifact formats require a bounded extension')


def check_application_output_name(name, input_suffix, output_suffix):
    from flowcraft.workspace.paths import workspace_path_parts
    path = PureWindowsPath(name)
    if (workspace_path_parts(name) != (name,) or path.is_reserved() or any(char in name for char in '<>"|?*')
            or path.suffix.casefold() != output_suffix.casefold() or name.casefold() == 'input' + input_suffix.casefold()):
        raise Denied('Application output must be one new ordinary filename of the admitted format')


@dataclass(frozen=True)
class ArtifactExchange:
    source: Path
    output: Path
    max_bytes: int


def exchange_paths(directory, handoff):
    check_artifact_suffix(handoff['input_suffix'])
    check_artifact_suffix(handoff['output_suffix'])
    return ArtifactExchange(safe(directory / ('input' + handoff['input_suffix'])),
                            safe(directory / ('output' + handoff['output_suffix'])),
                            handoff['max_bytes'])


def artifact_exchange(directory):
    """Expose only paths inside the admitted worker's own staging directory."""
    request = safe(directory / 'request.json')
    if not request.exists():
        return None
    handoff = read_record(request).get('artifact_handoff')
    return exchange_paths(directory, handoff) if handoff is not None else None


def admit_artifact_application(directory):
    request = read_record(safe(directory / 'request.json'))
    handoff = request.get('artifact_handoff') or {}
    if handoff.get('application') is None or handoff.get('mode') not in {None, 'vision'}:
        raise Denied('Artifact host requires an admitted application workflow')
    if handoff.get('readback_only') and (handoff.get('output_suffix') != '.json' or handoff.get('target') is not None):
        raise Denied('Terminal readback requires a JSON receipt without a publication target')
    application = ArtifactApplication.model_validate(handoff['application'])
    if handoff.get('readback_only') and application.screenshot_only:
        raise Denied('Terminal checks require readable controls')
    if application.working_copy and (handoff.get('mode') != 'vision' or handoff.get('readback_only')
                                    or handoff.get('input_suffix') != handoff.get('output_suffix')):
        raise Denied('Working-copy edits require a visual file task with matching input and output extensions')
    if handoff.get('mode') == 'vision' and not application.allow_synthetic_frames:
        raise Denied('Visual artifact workflow requires admitted synthetic frames')
    return application, handoff


def read_artifact(path, limit):
    if not stat.S_ISREG(path.stat().st_mode):
        raise Denied('Artifact must be a regular file')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise Denied('Artifact exceeds the workspace file bound')
    return raw


def parent_runtime(request, directory):
    """Reattach to the original workflow budget before admitting the child host."""
    handoff = request['artifact_handoff']
    parent = safe(request['parent_directory'])
    manifest = read_record(safe(parent / 'manifest.json'))
    node = handoff['node_id']
    if (handoff['child_run_id'] != directory.name or handoff['run_id'] != parent.name
            or handoff['run_id'] != manifest['run_id'] or handoff['version'] != manifest['version']
            or node not in manifest['schedule'] or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', node)):
        raise Conflict('Artifact handoff does not match its parent workflow')
    receipt = read_record(safe(parent / 'artifact-handoffs' / (node + '.json')))
    if (receipt != handoff or request['provider'] != handoff['provider']
            or request['task_sha256'] != handoff['task_sha256']
            or not safe(parent / 'runtime.sqlite3').is_file()):
        raise Conflict('Artifact handoff admission or parent budget is missing')
    purpose = manifest.get('purpose_workflow') or {}
    admission = purpose.get('computer_admissions', {}).get(node, {})
    if handoff.get('registration_sha256') != admission.get('registration_sha256'):
        raise Conflict('Visual application registration differs from its frozen grant')
    control = RuntimeControl.for_execution(parent)
    control.check()
    exchange = exchange_paths(directory, handoff)
    raw = read_artifact(exchange.source, exchange.max_bytes)
    if hashlib.sha256(raw).hexdigest() != handoff['source_sha256'] or exchange.output.exists():
        raise Conflict('Staged child input or initial output changed')
    return control
