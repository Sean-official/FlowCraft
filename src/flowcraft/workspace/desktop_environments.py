"""Operator-approved application bindings for one local project."""
from hashlib import sha256
from pathlib import Path
import os
import re
from typing import Literal
from uuid import uuid4

from pydantic import Field, StrictBool, TypeAdapter, ValidationError

from flowcraft.artifacts.store import describe_file
from flowcraft.computer.application_binding import ApplicationBinding, ApplicationSelection, require_idle, resolve_application
from flowcraft.computer.session import safe
from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.models.gateway import ModelSettings
from flowcraft.models.schema import FrozenModel
from flowcraft.records import durable_json
from flowcraft.workspace.paths import workspace_file_path, workspace_path_parts
from flowcraft.workflows.definition import WorkspaceFileInput
from flowcraft.workflows.purpose.computer_steps import visual_application_capability


_FORMATS = {'txt': 'text', 'csv': 'table', 'xlsx': 'table', 'png': 'image', 'jpeg': 'image',
            'json': 'json', 'pdf': 'file', 'docx': 'file', 'zip': 'file'}
_OFFICE = frozenset({'excel', 'winword', 'powerpnt', 'outlook', 'msaccess', 'visio'})


class DesktopEnvironmentRequest(FrozenModel):
    application: ApplicationSelection
    sources: tuple[WorkspaceFileInput, ...] = Field(min_length=1, max_length=8)
    output_format: Literal['txt', 'csv', 'xlsx', 'png', 'jpeg', 'json', 'pdf', 'docx', 'zip']
    allow_synthetic_frames: StrictBool


class DesktopEnvironment(FrozenModel):
    id: str = Field(pattern=r'^app_[a-f0-9]{32}$')
    binding: ApplicationBinding
    sources: tuple[WorkspaceFileInput, ...] = Field(min_length=1, max_length=8)
    source_suffix: str = Field(pattern=r'^\.[a-z0-9]{1,12}$')
    output_format: Literal['txt', 'csv', 'xlsx', 'png', 'jpeg', 'json', 'pdf', 'docx', 'zip']
    model: str
    reasoning_effort: Literal['low', 'medium', 'high']

    def capability(self):
        hashes = sorted({source.sha256 for source in self.sources})
        return visual_application_capability(
            id=self.id, binding=self.binding, input_suffix=self.source_suffix,
            output_suffix='.' + self.output_format, output_kind=_FORMATS[self.output_format], verify='format',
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
        if not path.is_file() or path.stat().st_size > 65536:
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
        path.parent.mkdir(parents=True, exist_ok=True)
        durable_json(path, _STORE.dump_python(entries, mode='json'))

    def register(self, request: DesktopEnvironmentRequest):
        if not request.allow_synthetic_frames:
            raise Denied('Authorize the reviewed synthetic material and window before registering')
        entries = self.entries()
        if len(entries) >= 32:
            raise Denied('This project has reached its desktop environment limit')
        suffixes = set()
        inputs = []
        for source in request.sources:
            relative = workspace_path_parts(source.path)
            path = workspace_file_path(self.policy, relative)
            suffixes.add(path.suffix.lower())
            current = describe_file(self.policy, path, bound=True)
            if current['sha256'] != source.sha256:
                raise Conflict('An approved input changed since it was selected')
            inputs.append(WorkspaceFileInput(path='/'.join(relative), sha256=current['sha256']))
        if len(suffixes) != 1 or not re.fullmatch(r'\.[a-z0-9]{1,12}', next(iter(suffixes))):
            raise Denied('Each environment accepts one kind of reviewed input file')
        binding = resolve_application(request.application)
        if Path(binding.executable).stem.casefold() in _OFFICE:
            raise Unsupported('Use the dedicated Office operation for this application')
        require_idle(Path(binding.executable))
        settings = ModelSettings.load(self.root, role='computer')
        entry = DesktopEnvironment(id='app_' + uuid4().hex, binding=binding, sources=tuple(inputs),
                                   source_suffix=suffixes.pop(), output_format=request.output_format,
                                   model=settings.model, reasoning_effort=settings.reasoning_effort)
        entry.capability()
        self._write([*entries, entry])
        return entry

    def revoke(self, environment_id):
        entries = self.entries()
        remaining = [item for item in entries if item.id != environment_id]
        if len(remaining) == len(entries):
            raise FileNotFoundError('Desktop environment not found')
        self._write(remaining)
