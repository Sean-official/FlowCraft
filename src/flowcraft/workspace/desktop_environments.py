"""Operator-approved application bindings for one local project."""
from hashlib import sha256
import json
from pathlib import Path
import os
import re
from typing import Literal
from uuid import uuid4

from pydantic import Field, StrictBool, TypeAdapter, ValidationError, model_validator

from flowcraft.artifacts.store import describe_file
from flowcraft.computer.artifact_task import InterfaceCheck
from flowcraft.computer.application_binding import (
    ApplicationBinding, ApplicationSelection, require_idle, resolve_application, verify_binding,
)
from flowcraft.computer.installed_apps import AppDiscoveryError
from flowcraft.computer.private_desktop import native_runtime_available
from flowcraft.computer.session import safe
from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.execution.failures import tagged
from flowcraft.models.gateway import ModelError, ModelSettings
from flowcraft.models.schema import FrozenModel
from flowcraft.records import durable_json
from flowcraft.workspace.paths import workspace_file_path, workspace_path_parts
from flowcraft.workflows.definition import WorkspaceFileInput
from flowcraft.workflows.purpose.computer_steps import visual_application_capability


_FORMATS = {'txt': 'text', 'csv': 'table', 'xlsx': 'table', 'png': 'image', 'jpeg': 'image',
            'json': 'json', 'pdf': 'file', 'docx': 'file', 'zip': 'file'}
_OFFICE = frozenset({'excel', 'winword', 'powerpnt', 'outlook', 'msaccess', 'visio'})
_MAX_STORE_BYTES = 65536


class CheckApplication(FrozenModel):
    application: ApplicationSelection


class CheckEnvironment(FrozenModel):
    environment_id: str = Field(pattern=r'^app_[a-f0-9]{32}$')


class _ResultChoice(FrozenModel):
    output_format: Literal['txt', 'csv', 'xlsx', 'png', 'jpeg', 'json', 'pdf', 'docx', 'zip']
    interface_check: InterfaceCheck | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def check_receipt_format(self):
        if self.interface_check and self.output_format != 'json':
            raise ValueError('Interface checks return a JSON receipt')
        return self


class DesktopEnvironmentRequest(_ResultChoice):
    application: ApplicationSelection
    application_digest: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    sources: tuple[WorkspaceFileInput, ...] = Field(min_length=1, max_length=8)
    allow_synthetic_frames: StrictBool


class DesktopEnvironment(_ResultChoice):
    id: str = Field(pattern=r'^app_[a-f0-9]{32}$')
    binding: ApplicationBinding
    sources: tuple[WorkspaceFileInput, ...] = Field(min_length=1, max_length=8)
    source_suffix: str = Field(pattern=r'^\.[a-z0-9]{1,12}$')
    model: str
    reasoning_effort: Literal['low', 'medium', 'high']

    def capability(self):
        hashes = sorted({source.sha256 for source in self.sources})
        return visual_application_capability(
            id=self.id, binding=self.binding, reviewed_sources=self.sources, input_suffix=self.source_suffix,
            output_suffix='.' + self.output_format, output_kind=_FORMATS[self.output_format],
            verify=self.interface_check or 'format',
            visual={'allow_synthetic_frames': True, 'synthetic_input_sha256': hashes, 'model': self.model,
                    'reasoning_effort': self.reasoning_effort},
        )


_STORE = TypeAdapter(list[DesktopEnvironment])


class ProjectDesktopEnvironments:
    """Caller serializes mutations with the project's workflow write lock."""

    def __init__(self, root: Path, policy):
        self.root = root
        self.policy = policy
        identity = sha256(os.path.normcase(str(policy.root)).encode('utf-8')).hexdigest()
        self.path = root / '.runtime' / 'project-desktop-environments' / (identity + '.json')

    def entries(self):
        path = safe(self.path)
        if not path.exists():
            return []
        if not path.is_file() or path.stat().st_size > _MAX_STORE_BYTES:
            raise Conflict('Saved desktop environments could not be verified')
        try:
            entries = _STORE.validate_json(path.read_bytes())
        except ValidationError as error:
            raise Conflict('Saved desktop environments could not be verified') from error
        if len(entries) > 32 or len({item.id for item in entries}) != len(entries):
            raise Conflict('Saved desktop environments have invalid identities')
        return entries

    def capabilities(self):
        return {item.id: item.capability() for item in self.entries()}

    def _write(self, entries):
        path = safe(self.path)
        data = _STORE.dump_python(entries, mode='json')
        if len(json.dumps(data, ensure_ascii=False).encode('utf-8')) > _MAX_STORE_BYTES:
            raise tagged(Conflict('Project application record size limit'), 'APPLICATION_GRANT_LIMIT')
        path.parent.mkdir(parents=True, exist_ok=True)
        durable_json(path, data)

    def _source(self, source):
        relative = workspace_path_parts(source.path)
        path = workspace_file_path(self.policy, relative)
        current = describe_file(self.policy, path, bound=True)
        if current['sha256'] != source.sha256:
            raise Conflict('An approved input changed since it was selected')
        return WorkspaceFileInput(path='/'.join(relative), sha256=current['sha256'])

    def _check_source(self, source):
        try:
            checked = self._source(source)
        except (OSError, Denied, Conflict, Unsupported, ValueError):
            return {'path': source.path, 'state': 'unavailable'}
        return {'path': checked.path, 'state': 'ready', 'source': checked}

    def check(self, request: CheckApplication | CheckEnvironment):
        """Read local prerequisites only. A check is never a launch or an authorization."""
        saved = None
        if isinstance(request, CheckEnvironment):
            saved = next((entry for entry in self.entries() if entry.id == request.environment_id), None)
            if saved is None:
                raise Conflict('该授权已不存在，请重新读取应用列表')
        try:
            model_configured = bool(ModelSettings.load(self.root, role='computer').api_key)
        except ModelError:
            model_configured = False
        result = {'model_configured': model_configured,
                  'sources': [self._check_source(source) for source in saved.sources] if saved else []}
        if not native_runtime_available():
            return {**result, 'state': 'runtime_missing'}
        from psutil import Error as ProcessError
        try:
            if saved:
                binding = saved.binding
                verify_binding(binding)
            else:
                binding = resolve_application(request.application)
        except (Unsupported, Conflict, Denied):
            return {**result, 'state': 'changed' if saved else 'unsupported'}
        except ImportError:
            return {**result, 'state': 'runtime_missing'}
        except (AppDiscoveryError, ProcessError, OSError, ValueError):
            return {**result, 'state': 'unavailable'}
        executable = Path(binding.executable)
        result.update(name=binding.name, executable=binding.executable)
        if executable.stem.casefold() in _OFFICE:
            return {**result, 'state': 'office'}
        try:
            require_idle(executable)
        except Conflict:
            return {**result, 'state': 'in_use'}
        except (ProcessError, OSError):
            return {**result, 'state': 'unavailable'}
        return {**result, 'state': 'ready', 'application_digest': binding.digest}

    def register(self, request: DesktopEnvironmentRequest):
        if not request.allow_synthetic_frames:
            raise Denied('Authorize the reviewed synthetic material and window before registering')
        entries = self.entries()
        suffixes = set()
        inputs = []
        seen = set()
        for source in request.sources:
            checked = self._source(source)
            if os.path.normcase(checked.path) in seen:
                raise Conflict('同一份材料只需选择一次')
            seen.add(os.path.normcase(checked.path))
            suffixes.add(Path(checked.path).suffix.lower())
            inputs.append(checked)
        if len(suffixes) != 1 or not re.fullmatch(r'\.[a-z0-9]{1,12}', next(iter(suffixes))):
            raise Denied('Each environment accepts one kind of reviewed input file')
        binding = resolve_application(request.application)
        if request.application_digest is not None and request.application_digest != binding.digest:
            raise tagged(Conflict('Reviewed executable changed'), 'APPLICATION_BINDING_CHANGED')
        if Path(binding.executable).stem.casefold() in _OFFICE:
            raise Unsupported('Use the dedicated Office operation for this application')
        require_idle(Path(binding.executable))
        try:
            settings = ModelSettings.load(self.root, role='computer')
        except ModelError:
            raise Conflict('后台执行模型配置无效，请检查本机配置后重试') from None
        entry = DesktopEnvironment(id='app_' + uuid4().hex, binding=binding, sources=tuple(inputs),
                                   source_suffix=suffixes.pop(), output_format=request.output_format,
                                   interface_check=request.interface_check,
                                   model=settings.model, reasoning_effort=settings.reasoning_effort)
        entry.capability()
        for previous in entries:
            if (previous.binding == entry.binding and previous.output_format == entry.output_format
                    and previous.interface_check == entry.interface_check
                    and previous.model == entry.model and previous.reasoning_effort == entry.reasoning_effort
                    and previous.source_suffix == entry.source_suffix
                    and set(previous.sources) == set(entry.sources)):
                return previous
        if len(entries) >= 32:
            raise tagged(Conflict('Project application count limit'), 'APPLICATION_GRANT_LIMIT')
        self._write([*entries, entry])
        return entry

    def revoke(self, environment_id):
        entries = self.entries()
        remaining = [item for item in entries if item.id != environment_id]
        if len(remaining) == len(entries):
            raise FileNotFoundError('Desktop environment not found')
        self._write(remaining)
