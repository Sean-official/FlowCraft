"""Bind explicit CU steps to the trusted, per-run application grants."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, StrictBool, StrictStr, ValidationError, field_validator

from flowcraft.execution.file_policy import Denied
from flowcraft.computer.application_binding import (
    ApplicationBinding, ApplicationSelection, WindowModuleBinding, resolve_application, verify_binding,
    verify_window_module,
)
from flowcraft.computer.artifact_handoff import ArtifactApplication, DisplayCompatibility, ScreenshotKey
from flowcraft.computer.session import safe
from flowcraft.computer.hosts.registry import ARTIFACT_APPLICATION_HOST
from flowcraft.computer.task import BackgroundTask
from flowcraft.computer.video_observation import VideoFrameCheck
from flowcraft.execution.failures import tagged
from flowcraft.artifacts.formats import verify_format as _check_format
from flowcraft.artifacts.formats import ContentKind, OUTPUT_FORMATS
from flowcraft.models.schema import FrozenModel
from flowcraft.records import json_digest
from flowcraft.workflows.definition import WorkflowInvalid, WorkspaceFileInput
from flowcraft.workflows.nodes.computer_artifact import BackgroundArtifactTask, PreferredArtifactTask
from flowcraft.computer.artifact_task import InterfaceCheck, VisualArtifactTask

if TYPE_CHECKING:
    from flowcraft.workflows.purpose.definition import ComputerNodeSpec


_CONFIG_BYTES = 64 * 1024
_Suffix = Annotated[StrictStr, Field(pattern=r'^\.[a-z0-9]{1,12}$')]
_Sha256 = Annotated[StrictStr, Field(pattern=r'^[0-9a-f]{64}$')]
_Model = Annotated[StrictStr, Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$')]


class _LauncherRegistration(FrozenModel):
    launcher: ApplicationBinding
    window_module: WindowModuleBinding


class _CapabilityEntry(FrozenModel):
    id: Annotated[StrictStr, Field(pattern=r'^[A-Za-z][A-Za-z0-9_.-]{0,79}$')]
    application: ApplicationSelection | _LauncherRegistration
    dpi_compatibility: DisplayCompatibility | None = Field(default=None, exclude_if=lambda value: value is None)
    input_suffix: _Suffix
    output_kind: ContentKind
    output_suffix: _Suffix
    video_frame_check: VideoFrameCheck | None = Field(default=None, exclude_if=lambda value: value is None)


class _ScriptedCapabilityEntry(_CapabilityEntry):
    allow_local_visual: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    task: Annotated[StrictStr, Field(min_length=1, max_length=4000, pattern=r'\S')]
    script: BackgroundTask
    verify: Literal['terminal', 'same_bytes']

    def script_for(self, task):
        return self.script if task == self.task else None


class _VisualRegistration(FrozenModel):
    allow_synthetic_frames: StrictBool
    working_copy: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    screenshot_only: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    screenshot_keys: tuple[ScreenshotKey, ...] = Field(default=(), max_length=1, exclude_if=lambda value: not value)
    drag_reorder: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    synthetic_input_sha256: tuple[_Sha256, ...] = Field(min_length=1, max_length=32)
    model: _Model | None = None
    max_steps: int = Field(default=8, ge=1, le=32, strict=True)
    reasoning_effort: Literal['low', 'medium', 'high'] = 'medium'

    @field_validator('allow_synthetic_frames')
    @classmethod
    def explicitly_allowed(cls, value):
        if not value:
            raise ValueError('Visual registration needs explicit synthetic frame authorization')
        return value

    @field_validator('synthetic_input_sha256')
    @classmethod
    def unique_inputs(cls, value):
        if len(set(value)) != len(value):
            raise ValueError('Synthetic input fingerprints must be unique')
        return value


class _ExpectedDigest(FrozenModel):
    kind: Literal['expected_sha256']
    sha256: _Sha256

    def verify(self, _source, output):
        return sha256(output).hexdigest() == self.sha256


class _VisualCapabilityEntry(_CapabilityEntry):
    visual: _VisualRegistration
    verify: Literal['same_bytes', 'format'] | _ExpectedDigest | InterfaceCheck


class _CapabilityConfig(FrozenModel):
    capabilities: tuple[_ScriptedCapabilityEntry | _VisualCapabilityEntry, ...] = Field(max_length=32)


@dataclass(frozen=True)
class VisualComputerCapability:
    model: str
    admit_task: Callable[[str], bool]
    admit_input: Callable[[bytes], bool]
    max_steps: int = 8
    reasoning_effort: Literal['low', 'medium', 'high'] = 'high'
    registration_sha256: str | None = None
    reviewed_sources: tuple[WorkspaceFileInput, ...] = ()
    interface_check: InterfaceCheck | None = None


@dataclass(frozen=True)
class ComputerCapability:
    application: ArtifactApplication
    input_suffix: str
    output_suffix: str
    output_kind: ContentKind
    verify: Callable[[bytes, bytes], bool] | None
    script: Callable[[str], BackgroundTask | None] | None = None
    visual: VisualComputerCapability | None = None
    preferred: PreferredArtifactTask | None = None
    video_frame_check: VideoFrameCheck | None = None

    def __post_init__(self):
        if (self.script is None) == (self.visual is None):
            raise ValueError('A computer capability needs exactly one execution strategy')
        if self.visual and (self.visual.interface_check is not None) != (self.verify is None):
            raise ValueError('A visual task needs exactly one file or interface verifier')
        if self.verify is None and (self.output_kind != 'json' or self.output_suffix != '.json'
                                    or self.application.screenshot_only or self.video_frame_check is not None):
            raise ValueError('Terminal readback requires readable controls and a JSON receipt')
        if self.verify is None and self.preferred is not None:
            raise ValueError('A preferred application operation needs a shared artifact verifier')
        if self.visual is not None and not self.application.allow_synthetic_frames:
            raise ValueError('Visual execution requires an application grant for synthetic frames')
        if self.application.working_copy and (self.visual is None or self.input_suffix != self.output_suffix):
            raise ValueError('A working copy requires a visual file editor with matching extensions')
        allowed = OUTPUT_FORMATS.get(self.output_kind)
        if allowed and self.output_format not in allowed:
            raise ValueError('Computer capability output format does not match its content kind')

    @property
    def output_format(self):
        suffix = self.output_suffix.removeprefix('.')
        return 'jpeg' if suffix == 'jpg' else suffix

    def verify_output(self, source, output):
        if self.verify(source, output) is not True:
            return False
        try:
            _check_format(output, self.output_format)
        except (ValueError, OSError, RuntimeError, KeyError):
            return False
        return True


def bind_computer_tasks(
    steps: Mapping[str, 'ComputerNodeSpec'],
    capabilities: Mapping[str, ComputerCapability],
) -> dict[str, BackgroundArtifactTask]:
    """Resolve the authored capability IDs using only this run's trusted grants."""
    tasks = {}
    for node_id, step in steps.items():
        capability = capabilities.get(step.capability)
        if capability is None:
            raise tagged(Denied('This run has no grant for the selected computer capability'),
                         'APPLICATION_APPROVAL_REQUIRED', node_id=node_id, field='capability')
        if (step.output.kind != capability.output_kind or
                step.output.format not in (None, capability.output_format)):
            raise tagged(WorkflowInvalid('The computer capability cannot produce this output'),
                         'INVALID_WORKFLOW', node_id=node_id, field='output')
        visual = capability.visual
        if visual is None:
            task = capability.script(step.task)
            if not isinstance(task, BackgroundTask):
                raise tagged(Denied('The admitted application cannot execute this task'),
                             'GOAL_OPERATION_DENIED', node_id=node_id, field='task')
        else:
            if len(step.task) > 750 or visual.admit_task(step.task) is not True:
                raise tagged(Denied('This task is outside the authorized synthetic visual scope'),
                             'GOAL_MODEL_AUTHORIZATION', node_id=node_id, field='task')
            task = VisualArtifactTask(goal=step.task, model=visual.model, max_steps=visual.max_steps,
                                      interface_check=visual.interface_check,
                                      reasoning_effort=visual.reasoning_effort)
        tasks[node_id] = BackgroundArtifactTask(
            ARTIFACT_APPLICATION_HOST, task.model_copy(deep=True), capability.input_suffix, capability.output_suffix,
            capability.verify_output if capability.verify is not None else None,
            admit_visual_input=visual.admit_input if visual is not None else None,
            preferred=None if step.verify_observation else capability.preferred,
            application=capability.application,
            registration_sha256=visual.registration_sha256 if visual is not None else None,
            verify_observation=step.verify_observation,
            video_frame_check=capability.video_frame_check if step.verify_observation else None,
            reviewed_sources=visual.reviewed_sources if visual is not None else (),
        )
    return tasks


def describe_computer_tasks(steps, tasks):
    """Persist admitted application, configuration and prepared child task identities."""
    return {
        node_id: {
            'capability': step.capability,
            'application': tasks[node_id].application.model_dump(mode='json'),
            'input_suffix': tasks[node_id].input_suffix,
            'output_suffix': tasks[node_id].output_suffix,
            'readback_only': tasks[node_id].readback_only,
            'task_sha256': tasks[node_id].task_sha256,
            **tasks[node_id].observation_grant,
            **({'preferred_backend': tasks[node_id].preferred.backend} if tasks[node_id].preferred is not None else {}),
            **({'registration_sha256': tasks[node_id].registration_sha256}
               if tasks[node_id].registration_sha256 is not None else {}),
        }
        for node_id, step in steps.items()
    }


def _admit_authored_task(task):
    try:
        task.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return bool(task.strip()) and not any(ord(char) < 32 and char not in '\t\n\r' for char in task)


def _load_visual(entry, reviewed_sources):
    registration = entry.visual
    model = registration.model
    if model is None:
        from flowcraft.models.gateway import ModelSettings
        from flowcraft.paths import PROJECT_ROOT

        model = ModelSettings.load(PROJECT_ROOT, role='computer').model
        try:
            registration = _VisualRegistration.model_validate({**registration.model_dump(), 'model': model})
        except ValidationError:
            raise Denied('Computer role model is invalid for the visual capability') from None
    allowed = frozenset(registration.synthetic_input_sha256)
    identity = entry.model_dump(mode='json')
    identity['visual'] = registration.model_dump(mode='json')
    identity['visual']['synthetic_input_sha256'] = sorted(allowed)
    if reviewed_sources:
        identity['reviewed_sources'] = sorted((source.path, source.sha256) for source in reviewed_sources)
        identity['require_explicit_finish'] = True

    def admit_input(content):
        return sha256(content).hexdigest() in allowed

    return VisualComputerCapability(model, _admit_authored_task, admit_input, registration.max_steps,
                                    registration.reasoning_effort, json_digest(identity),
                                    reviewed_sources=reviewed_sources,
                                    interface_check=entry.verify if isinstance(entry.verify, InterfaceCheck) else None)


def _registered_capability(entry, binding, *, reviewed_sources=()):
    visual = _load_visual(entry, reviewed_sources) if isinstance(entry, _VisualCapabilityEntry) else None
    if isinstance(entry.verify, _ExpectedDigest):
        verify = entry.verify.verify
    elif entry.verify == 'same_bytes':
        verify = lambda source, output: source == output
    elif entry.verify == 'format':
        verify = lambda _source, output: bool(output)
    else:
        verify = None
    window_module = entry.application.window_module if isinstance(entry.application, _LauncherRegistration) else None
    application = ArtifactApplication(binding=binding, window_module=window_module, dpi_compatibility=entry.dpi_compatibility,
                                      allow_local_visual=isinstance(entry, _ScriptedCapabilityEntry) and entry.allow_local_visual,
                                      allow_synthetic_frames=visual is not None,
                                      require_explicit_finish=bool(reviewed_sources),
                                      working_copy=visual is not None and entry.visual.working_copy,
                                      screenshot_only=visual is not None and entry.visual.screenshot_only,
                                      screenshot_keys=entry.visual.screenshot_keys if visual is not None else (),
                                      drag_reorder=visual is not None and entry.visual.drag_reorder)
    return ComputerCapability(application, entry.input_suffix, entry.output_suffix, entry.output_kind, verify,
                              script=entry.script_for if visual is None else None, visual=visual,
                              video_frame_check=entry.video_frame_check)


def visual_application_capability(*, binding, reviewed_sources=(), **registration):
    entry = _VisualCapabilityEntry.model_validate({'application': {'id': binding.id}, **registration})
    return _registered_capability(entry, binding, reviewed_sources=reviewed_sources)


def load_computer_capabilities(path: Path) -> dict[str, ComputerCapability]:
    """Load an explicitly selected operator file and resolve its installed applications."""
    path = safe(path)
    if not path.is_file() or str(path).startswith(('\\\\', '//')):
        raise Denied('Computer capability configuration must be a local regular file')
    with path.open('rb') as stream:
        raw = stream.read(_CONFIG_BYTES + 1)
    if len(raw) > _CONFIG_BYTES:
        raise Denied('Computer capability configuration exceeds 64 KiB')
    try:
        config = _CapabilityConfig.model_validate_json(raw)
    except ValidationError:
        raise Denied('Computer capability configuration has invalid fields') from None
    if len({entry.id.casefold() for entry in config.capabilities}) != len(config.capabilities):
        raise Denied('Computer capability IDs must be unique')

    bindings = {}
    capabilities = {}
    for entry in config.capabilities:
        if isinstance(entry.application, _LauncherRegistration):
            binding = entry.application.launcher
            verify_window_module(entry.application.window_module, verify_binding(binding))
        else:
            binding = bindings.get(entry.application.id)
            if binding is None:
                binding = resolve_application(entry.application)
                bindings[entry.application.id] = binding
        capabilities[entry.id] = _registered_capability(entry, binding)
    return capabilities
