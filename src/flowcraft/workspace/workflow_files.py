"""Workflow definition documents opened and saved under the active workspace root."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import secrets
import sqlite3
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, ValidationError

from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy
from flowcraft.workflows.canvas_layout import CanvasLayout, checked_layout, rebase_layout
from flowcraft.workflows.legacy.v3_editor import EditorSpec, checked_editor
from flowcraft.records import json_digest
from flowcraft.execution.failures import tagged
from flowcraft.workflows.definition import (
    BACKGROUND_ARTIFACT,
    BACKGROUND_ARTIFACT_TOOL,
    TOOLS,
    GoalNodeSpec,
    WorkflowInvalid,
    WorkflowSpec,
    workflow_format_error,
)
from flowcraft.models.schema import FrozenModel
from flowcraft.workflows.purpose.definition import (
    AUTHORED_WORKFLOW_VERSION, ComputerNodeSpec, ContentNodeSpec, PurposeNodeSpec, PurposeWorkflowSpec,
    WorkspaceFileInput, validate_purpose_editor,
)
from flowcraft.workspace.paths import (
    WORKFLOW_SUFFIX, path_metadata, workflow_stem, workspace_file_path, workspace_path_parts,
)


MAX_DOCUMENT_BYTES = 65536
NEW_WORKFLOW_NAME = '新建工作流'
EditableWorkflow = Annotated[EditorSpec | PurposeWorkflowSpec, Field(discriminator='schema_version')]


class WorkflowDocument(FrozenModel):
    workflow: EditableWorkflow
    layout: CanvasLayout
    filename: str = Field(min_length=1, max_length=255)


class OpenWorkflowFile(FrozenModel):
    path: str = Field(min_length=1, max_length=4096)


class WorkflowFileRef(OpenWorkflowFile):
    workflow_id: uuid.UUID
    revision: str = Field(pattern=r'^[0-9a-f]{64}$')


class EditorWrite(FrozenModel):
    request_id: uuid.UUID | None = None
    suggestion_id: uuid.UUID | None = None
    layout: CanvasLayout = Field(default_factory=CanvasLayout)


class SaveWorkflowFile(OpenWorkflowFile, EditorWrite):
    workflow: EditableWorkflow


class CreateWorkflowFile(EditorWrite):
    directory: str = Field(max_length=4096)
    name: str = Field(min_length=1, max_length=120)
    workflow: EditableWorkflow | None = None


class UpdateWorkflowFile(WorkflowFileRef, EditorWrite):
    workflow: EditableWorkflow
    layout_base: CanvasLayout | None = Field(default=None, exclude_if=lambda value: value is None)


@dataclass(frozen=True)
class OpenedWorkflow:
    reference: WorkflowFileRef
    document: WorkflowDocument
    native_key: str
    data: bytes
    info: os.stat_result

    def response(self) -> dict:
        return {
            **self.reference.model_dump(mode='json'),
            **self.document.model_dump(mode='json'),
            'version': self.document.workflow.digest,
        }


class _PurposeSuggestionBase(FrozenModel):
    workflow_file: WorkflowFileRef | None
    version: str | None
    node_id: str | None


@dataclass(frozen=True)
class _SavedSuggestion:
    base: str | None
    candidate: str
    purpose: _PurposeSuggestionBase | None

    def verify(self, previous: OpenedWorkflow | None, workflow: EditableWorkflow) -> None:
        current = previous.reference if previous else None
        if self.purpose is None:
            if self.base != (current.model_dump_json() if current else None):
                raise _revision_conflict()
            return

        reference = self.purpose.workflow_file
        if (reference.workflow_id if reference else None) != (current.workflow_id if current else None):
            raise _revision_conflict()
        if previous is not None and previous.document.workflow.digest != self.purpose.version:
            raise purpose_suggestion_stale()
        if not isinstance(workflow, PurposeWorkflowSpec):
            raise WorkflowInvalid('A purpose suggestion requires the current authoring format')
        if self.purpose.node_id is not None:
            self._verify_card_scope(workflow, self.purpose.node_id)

    def _verify_card_scope(self, workflow: PurposeWorkflowSpec, node_id: str) -> None:
        edited = next((node for node in workflow.nodes if node.id == node_id), None)
        if not isinstance(edited, PurposeNodeSpec):
            raise WorkflowInvalid('A purpose suggestion must keep its selected purpose card')
        original = PurposeWorkflowSpec.model_validate_json(self.candidate)
        nodes = tuple(node.model_copy(update={'subflow': edited.subflow}) if node.id == node_id else node
                      for node in original.nodes)
        if original.model_copy(update={'nodes': nodes}).canonical_json != workflow.canonical_json:
            raise WorkflowInvalid('A purpose suggestion can only edit the steps of its selected purpose card')


class _WorkflowWriteRace(Conflict):
    """The compare-and-replace check failed before the staged write was published."""


def _read_document(stream) -> bytes:
    data = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise tagged(WorkflowInvalid('Workflow document exceeds file size limit'), 'INPUT_TOO_LARGE')
    return data


def _decode_json(data: bytes, validate_json, *, workspace=False):
    try:
        return validate_json(data.decode('utf-8-sig'))
    except ValidationError as error:
        if workspace and any(detail['loc'] == ('workflow',) and detail['type'] in {'union_tag_invalid','union_tag_not_found'}
                             for detail in error.errors(include_input=False)):
            issue = WorkflowInvalid('Workflow authoring format is retired')
            issue.format_detail = '工作流格式已更新，请用当前版本重新创建。'
            raise tagged(issue, 'WORKFLOW_VERSION_RETIRED') from None
        if workspace and any(len(detail['loc']) == 1 and detail['type'] in {'missing', 'extra_forbidden'}
               for detail in error.errors(include_input=False, include_context=False, include_url=False)):
            raise tagged(WorkflowInvalid('Workspace workflow document requires workflow, layout and filename'),
                         'WORKFLOW_DOCUMENT_FORMAT') from None
        raise workflow_format_error(error) from None
    except UnicodeDecodeError:
        error = WorkflowInvalid('Workflow JSON must use UTF-8')
        error.format_detail = '工作流 JSON 必须使用 UTF-8 编码。'
        raise error from None


def load_cli_workflow(path: Path, *, required_version=None) -> WorkflowSpec | PurposeWorkflowSpec:
    """CLI accepts a workspace document or a standalone execution spec."""
    with path.open('rb') as stream:
        data = _read_document(stream)
    try:
        payload = json.loads(data.decode('utf-8-sig'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _decode_json(data, WorkflowSpec.model_validate_json)
    if isinstance(payload, dict) and 'workflow' in payload:
        workflow = _decode_json(data, WorkflowDocument.model_validate_json, workspace=True).workflow
    elif isinstance(payload, dict) and payload.get('schema_version') in (4, AUTHORED_WORKFLOW_VERSION):
        workflow = _decode_json(data, PurposeWorkflowSpec.model_validate_json)
    else:
        workflow = _decode_json(data, WorkflowSpec.model_validate_json)
    return require_version(workflow, required_version)


def require_version(workflow, expected):
    if expected is not None and workflow.schema_version != expected:
        error = WorkflowInvalid('Workflow authoring format is retired')
        error.format_detail = '工作流格式已更新，请用当前版本重新创建。'
        raise tagged(error, 'WORKFLOW_VERSION_RETIRED')
    return workflow


def _purpose_path_check(policy, spec):
    def check_path(value):
        if isinstance(value, WorkspaceFileInput):
            value = value.path
        if isinstance(value, str) and value:
            policy.scoped('/'.join(workspace_path_parts(value)))

    steps = []
    for node in spec.nodes:
        if isinstance(node, PurposeNodeSpec):
            for port in node.inputs.values():
                if isinstance(port.value, WorkspaceFileInput) or port.kind in {'file', 'path', 'table', 'image', 'directory'}:
                    check_path(port.value)
            if node.subflow:
                steps.extend(node.subflow.nodes)
        else:
            steps.append(node)
    for node in steps:
        if isinstance(node, ContentNodeSpec):
            for material in node.inputs.values():
                check_path(material.value)
            continue
        if isinstance(node, ComputerNodeSpec):
            definition = BACKGROUND_ARTIFACT_TOOL
        else:
            definition = TOOLS.get(node.tool)
        if definition is None:
            continue
        for key, kind in definition.input_types.items():
            value = node.inputs.get(key)
            if kind in {'path', 'directory'}:
                check_path(value)


def _checked_document(policy: FilePolicy, workflow: EditableWorkflow, layout: CanvasLayout,
                      filename: str) -> WorkflowDocument:
    if isinstance(workflow, PurposeWorkflowSpec):
        spec = validate_purpose_editor(workflow)
        try:
            canvas = checked_layout(layout, spec)
        except (ValidationError, ValueError):
            raise WorkflowInvalid('Invalid purpose canvas layout') from None
        _purpose_path_check(policy, spec)
        return WorkflowDocument(workflow=spec, layout=canvas, filename=filename)
    try:
        spec = checked_editor(workflow, allow_missing_inputs=True)
        if not spec.name.strip():
            raise ValueError('A workflow needs a name')
        if not spec.nodes and spec.edges:
            raise ValueError('An empty workflow cannot have dependencies')
        canvas = checked_layout(layout, spec)
    except ValidationError as error:
        raise workflow_format_error(error) from None
    except WorkflowInvalid:
        raise
    except ValueError:
        raise WorkflowInvalid('Invalid canvas workflow') from None
    for node in spec.nodes:
        if isinstance(node, GoalNodeSpec):
            paths = (output.publish_path for output in node.outputs.values())
        else:
            definition = BACKGROUND_ARTIFACT_TOOL if node.tool == BACKGROUND_ARTIFACT else TOOLS[node.tool]
            paths = (node.inputs.get(key) for key, kind in definition.input_types.items() if kind in {'path', 'directory'})
        for path in paths:
            if isinstance(path, str) and path:
                policy.scoped('/'.join(workspace_path_parts(path)))
    return WorkflowDocument(workflow=spec, layout=canvas, filename=filename)


def _encode_document(document: WorkflowDocument) -> bytes:
    encoded = (document.model_dump_json(indent=2) + '\n').encode('utf-8')
    if len(encoded) > MAX_DOCUMENT_BYTES:
        raise tagged(WorkflowInvalid('Workflow document exceeds file size limit'), 'INPUT_TOO_LARGE')
    return encoded


def _workspace_title(filename: str) -> str:
    title = workflow_stem(filename)
    if title == filename:  # Historical API clients could save a document under a plain JSON name.
        title = Path(filename).stem
    return title.strip()[:120] or NEW_WORKFLOW_NAME


def _definition_path(policy: FilePolicy, relative: str, *, create: bool = False):
    if not policy.root.is_dir():
        raise tagged(FileNotFoundError('Fixed workspace is unavailable'), 'WORKSPACE_UNAVAILABLE')
    parts = workspace_path_parts(relative)
    if any(PureWindowsPath(part).is_reserved() or any(c in part for c in '<>"|?*') for part in parts):
        raise Denied('Windows device names and invalid filename characters are not permitted')
    if not parts or relative.endswith(('/', '\\')) or Path(parts[-1]).suffix.casefold() not in {WORKFLOW_SUFFIX, '.json'}:
        raise tagged(WorkflowInvalid('Expected a workflow document filename'), 'INVALID_REQUEST', field='path')
    return '/'.join(parts), workspace_file_path(policy, parts, create=create)


def _read_workspace_file(path: Path) -> tuple[bytes, os.stat_result]:
    with path.open('rb') as stream:
        opened = os.fstat(stream.fileno())
        data = _read_document(stream)
        current = path_metadata(path, reject_reparse=True)
        if (not os.path.samestat(opened, current) or opened.st_size != current.st_size
                or len(data) != current.st_size or opened.st_mtime_ns != current.st_mtime_ns):
            raise Conflict('Workflow file changed while it was being read')
    return data, current


def _opened_document(policy: FilePolicy, path: Path, data: bytes) -> WorkflowDocument:
    document = _decode_json(data, WorkflowDocument.model_validate_json, workspace=True)
    filename = path.resolve(strict=True).name
    workflow = document.workflow
    # The stored filename distinguishes a filesystem rename from an edited title.
    if document.filename != filename:
        workflow = workflow.model_copy(update={'name': _workspace_title(filename)})
    return _checked_document(policy, workflow, document.layout, filename)


def _native_file_key(info: os.stat_result) -> str | None:
    # On Python 3.11 Windows, path stat reports creation time via st_ctime_ns.
    birth = getattr(info, 'st_birthtime_ns', info.st_ctime_ns if os.name == 'nt' else None)
    if not info.st_ino or info.st_nlink != 1 or not birth:
        return None
    # Windows volume and file IDs can exceed SQLite's signed integer range.
    return f'{info.st_dev}:{info.st_ino}:{birth}'


class WorkspaceWorkflowIdentities:
    """Project-scoped file identities, save acknowledgments, and AI candidate provenance."""

    def __init__(self, root: Path, policy: FilePolicy, *, required_version=None):
        self.path = root / '.runtime/workflow-files.sqlite3'
        self.policy = policy
        self.project = os.path.normcase(str(policy.root))
        self.required_version = required_version

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS workflow_files (
                    project TEXT NOT NULL, file_key TEXT NOT NULL, workflow_id TEXT NOT NULL,
                    PRIMARY KEY (project, file_key)
                );
                CREATE TABLE IF NOT EXISTS workflow_file_writes (
                    project TEXT NOT NULL, request_id TEXT NOT NULL, payload TEXT NOT NULL,
                    path TEXT NOT NULL, file_key TEXT NOT NULL, revision TEXT NOT NULL, suggestion_id TEXT,
                    PRIMARY KEY (project, request_id), UNIQUE (project, file_key)
                );
                CREATE TABLE IF NOT EXISTS workflow_file_suggestions (
                    project TEXT NOT NULL, suggestion_id TEXT NOT NULL, base TEXT, candidate TEXT NOT NULL,
                    PRIMARY KEY (project, suggestion_id)
                );
                CREATE INDEX IF NOT EXISTS workflow_file_writes_suggestion
                    ON workflow_file_writes (project, suggestion_id);
            ''')
            yield db

    def _lookup_file(self, info: os.stat_result) -> str | None:
        file_key = _native_file_key(info)
        if file_key is None or not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute('SELECT workflow_id FROM workflow_files WHERE project = ? AND file_key = ?',
                             (self.project, file_key)).fetchone()
        return row[0] if row else None

    def _register(self, file_key: str, workflow_id: str | None, *, write: tuple | None = None) -> str:
        workflow_id = workflow_id or str(uuid.uuid4())
        # A generation's identity and acknowledged request must both survive a
        # crash after installing the staged file and before replying.
        with self._db() as db:
            db.execute('INSERT INTO workflow_files VALUES (?, ?, ?)', (self.project, file_key, workflow_id))
            if write is not None:
                request_id, payload, path, revision, suggestion_id = write
                db.execute('INSERT INTO workflow_file_writes VALUES (?, ?, ?, ?, ?, ?, ?)',
                           (self.project, request_id, payload, path, file_key, revision, suggestion_id))
        return workflow_id

    def open(self, relative: str, expected: WorkflowFileRef | None = None, *, check_revision: bool = True) -> OpenedWorkflow:
        try:
            _, path = _definition_path(self.policy, relative)
            data, info = _read_workspace_file(path)
            path = path.resolve(strict=True)
            relative = path.relative_to(self.policy.root).as_posix()
        except FileNotFoundError as error:
            if expected is not None and getattr(error, 'user_failure_code', None) != 'WORKSPACE_UNAVAILABLE':
                raise _revision_conflict() from None
            raise
        revision, key = sha256(data).hexdigest(), _native_file_key(info)
        workflow_id = self._lookup_file(info)
        if expected is not None and (relative != expected.path or workflow_id != str(expected.workflow_id)
                                     or (check_revision and revision != expected.revision)):
            raise _revision_conflict()
        if key is None:
            raise Denied('Workflow requires an ordinary file with a verifiable native identity')
        document = _opened_document(self.policy, path, data)
        require_version(document.workflow, self.required_version)
        workflow_id = workflow_id or self._register(key, None)
        reference = WorkflowFileRef(path=relative, workflow_id=workflow_id, revision=revision)
        return OpenedWorkflow(reference, document, key, data, info)

    def saved_request(self, request_id: str, payload: str) -> dict | None:
        if not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute('''SELECT w.payload, w.path, w.file_key, w.revision, f.workflow_id
                FROM workflow_file_writes w JOIN workflow_files f USING (project, file_key)
                WHERE w.project = ? AND w.request_id = ?''', (self.project, request_id)).fetchone()
        if row is None:
            return None
        saved_payload, path, key, revision, workflow_id = row
        if saved_payload != payload:
            raise Conflict('Workflow save request is already bound to different content')
        saved = self.open(path, WorkflowFileRef(path=path, workflow_id=workflow_id, revision=revision))
        if saved.native_key != key:
            raise _revision_conflict()
        return saved.response()

    def write_request(self, body: EditorWrite):
        request_id = str(body.request_id or uuid.uuid4())
        payload = json_digest(body.model_dump(mode='json'))
        return request_id, payload, self.saved_request(request_id, payload)

    def save_as(self, body: SaveWorkflowFile) -> dict:
        """Publish a distinct workspace file while the caller holds the workspace lock."""
        request_id, payload, saved = self.write_request(body)
        if saved is not None:
            return saved
        return _save_document(self, body.path, body.workflow, body, request_id, payload)

    def discard_unpublished_write(self, request_id: str, file_key: str) -> None:
        with self._db() as db:
            db.execute('DELETE FROM workflow_file_writes WHERE project = ? AND request_id = ? AND file_key = ?',
                       (self.project, request_id, file_key))
            db.execute('DELETE FROM workflow_files WHERE project = ? AND file_key = ?', (self.project, file_key))

    def remember_suggestion(self, base: WorkflowFileRef | None, candidate: EditableWorkflow) -> str:
        return self._remember_suggestion(base.model_dump_json() if base else None, candidate)

    def remember_purpose_suggestion(self, base: WorkflowFileRef | None, candidate: PurposeWorkflowSpec, *,
                                    version: str | None, node_id: str | None) -> str:
        intent = _PurposeSuggestionBase(workflow_file=base, version=version, node_id=node_id)
        return self._remember_suggestion(intent.model_dump_json(), candidate)

    def _remember_suggestion(self, base: str | None, candidate: EditableWorkflow) -> str:
        suggestion_id = str(uuid.uuid4())
        with self._db() as db:
            db.execute('INSERT INTO workflow_file_suggestions VALUES (?, ?, ?, ?)',
                       (self.project, suggestion_id, base, candidate.canonical_json))
        return suggestion_id

    def suggestion(self, suggestion_id: uuid.UUID) -> _SavedSuggestion:
        with self._db() as db:
            row = db.execute('''SELECT s.base, s.candidate, EXISTS (
                    SELECT 1 FROM workflow_file_writes w WHERE w.project = s.project AND w.suggestion_id = s.suggestion_id
                ) FROM workflow_file_suggestions s WHERE s.project = ? AND s.suggestion_id = ?''',
                (self.project, str(suggestion_id))).fetchone()
        if row is None:
            raise _revision_conflict()
        base, candidate, used = row
        # Old rows store a plain WorkflowFileRef or NULL for an unsaved draft.
        value = json.loads(base) if base is not None else None
        purpose = _PurposeSuggestionBase.model_validate(value) if value is not None and 'version' in value else None
        if purpose is not None and used:
            raise _revision_conflict()
        return _SavedSuggestion(base, candidate, purpose)

    def candidate(self, file: OpenedWorkflow) -> tuple[str | None, dict | None]:
        with self._db() as db:
            row = db.execute('''SELECT s.suggestion_id, s.candidate FROM workflow_file_writes w
                JOIN workflow_file_suggestions s USING (project, suggestion_id)
                WHERE w.project = ? AND w.file_key = ?''', (self.project, file.native_key)).fetchone()
        return (row[0], json.loads(row[1])) if row else (None, None)

    def lookup(self, relative: str, *, version: str | None = None) -> str | None:
        """Check the current workspace file before trusting any client assertion."""
        _, path = _definition_path(self.policy, relative)
        data, info = _read_workspace_file(path)
        workflow_id = self._lookup_file(info)
        if workflow_id is None:
            return None
        document = _opened_document(self.policy, path, data)
        if version is not None and document.workflow.digest != version:
            return None
        return workflow_id


def _revision_conflict() -> Conflict:
    return tagged(Conflict('Workflow file changed since it was opened'), 'WORKFLOW_FILE_CHANGED')


def purpose_suggestion_stale() -> Conflict:
    return tagged(Conflict('The authored workflow changed since planning'), 'WORKFLOW_SUGGESTION_STALE')


def _purpose_adoption_layout(body: UpdateWorkflowFile, previous: OpenedWorkflow,
                             base: WorkflowFileRef) -> CanvasLayout:
    current = previous.document.layout
    if body.layout_base is not None:
        return rebase_layout(body.layout_base, body.layout, current)
    if 'layout' not in body.model_fields_set:
        return current
    if body.revision == previous.reference.revision == base.revision:
        return body.layout

    # Older editors cannot distinguish their own moves from their stale view of the canvas.
    nodes = {node.id: node for node in previous.document.workflow.nodes}
    positions = current.positions | {name: point for name, point in body.layout.positions.items() if name not in nodes}
    subflows = dict(current.subflows)
    for name, group in body.layout.subflows.items():
        node = nodes.get(name)
        graph = node.subflow if isinstance(node, PurposeNodeSpec) else None
        existing_steps = {step.id for step in graph.nodes} if graph else set()
        added = {name: point for name, point in group.positions.items() if name not in existing_steps}
        saved = subflows.get(name)
        if saved is not None:
            subflows[name] = saved.model_copy(update={'positions': saved.positions | added})
        elif graph is None or added:
            subflows[name] = group.model_copy(update={'positions': added})
    return current.model_copy(update={'positions': positions, 'subflows': subflows})


def _save_document(identities: WorkspaceWorkflowIdentities, relative: str, workflow: EditableWorkflow, body: EditorWrite,
                   request_id: str, payload: str, *, previous: OpenedWorkflow | None = None,
                   suggestion: _SavedSuggestion | None = None) -> dict:
    policy = identities.policy
    create = previous is None
    relative, path = _definition_path(policy, relative, create=create)
    if create and path.exists():
        raise tagged(Conflict('Workflow file already exists'), 'WORKFLOW_FILE_EXISTS')
    relative = (path.parent.resolve(strict=True) / path.name).relative_to(policy.root).as_posix()
    filename = path.name if create else previous.document.filename
    layout = body.layout
    if body.suggestion_id is not None:
        suggestion = suggestion or identities.suggestion(body.suggestion_id)
        suggestion.verify(previous, workflow)
        suggestion_id = str(body.suggestion_id)
        if (isinstance(body, UpdateWorkflowFile) and previous is not None
                and suggestion.purpose is not None and suggestion.purpose.workflow_file is not None):
            layout = _purpose_adoption_layout(body, previous, suggestion.purpose.workflow_file)
    else:
        suggestion_id = identities.candidate(previous)[0] if previous else None
    document = _checked_document(policy, require_version(workflow, identities.required_version), layout, filename)
    encoded = _encode_document(document)
    revision = sha256(encoded).hexdigest()
    workflow_id = str(previous.reference.workflow_id) if previous else None
    staged = path.with_name(f'.flowcraft-workflow-{uuid.uuid4().hex}.tmp')
    opened = file_key = None
    try:
        with staged.open('xb') as stream:
            opened = os.fstat(stream.fileno())
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
            staged_info = path_metadata(staged, visible=False, reject_reparse=True)
            if not os.path.samestat(opened, staged_info):
                raise Conflict('Staged workflow file changed while it was being written')
        file_key = _native_file_key(staged_info)
        if file_key is None:
            raise Conflict('Staged workflow file has no verifiable identity')
        saved_id = identities._register(file_key, workflow_id, write=(request_id, payload, relative, revision, suggestion_id))
        try:
            if not os.path.samestat(staged_info, path_metadata(staged, visible=False, reject_reparse=True)):
                raise Conflict('Staged workflow file changed before publication')
            _, current = _definition_path(policy, relative, create=create)
            if previous is not None:
                try:
                    recent_data, recent = _read_workspace_file(current)
                except Conflict as error:
                    raise _WorkflowWriteRace() from error
                if _native_file_key(recent) != previous.native_key or recent_data != previous.data:
                    raise _WorkflowWriteRace() from _revision_conflict()
                os.replace(staged, current)
            elif os.name == 'nt':
                staged.rename(current)
            else:
                os.link(staged, current)
        except FileExistsError:
            identities.discard_unpublished_write(request_id, file_key)
            raise tagged(Conflict('Workflow file already exists'), 'WORKFLOW_FILE_EXISTS') from None
        except (Conflict, Denied):
            identities.discard_unpublished_write(request_id, file_key)
            raise
        except OSError:
            # A still-owned staged file proves Windows replacement did not
            # consume it. On POSIX a successful link leaves two names.
            try:
                unpublished = _native_file_key(staged.lstat()) == file_key
            except OSError:
                unpublished = False
            if unpublished:
                identities.discard_unpublished_write(request_id, file_key)
            raise
    finally:
        if opened is not None and staged.parent.resolve() == staged.parent:
            try:
                if os.path.samestat(opened, staged.lstat()):
                    staged.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
    return {
        'path': relative, 'workflow_id': saved_id, 'revision': revision,
        'version': document.workflow.digest, **document.model_dump(mode='json'),
    }


def workspace_workflow_router(policy: FilePolicy, session_token: str, problem, write_lock,
                              *, identities: WorkspaceWorkflowIdentities, active_run=lambda _: None) -> APIRouter:
    def require_session(request: Request):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '工作流文件需要当前本地操作者会话')

    router = APIRouter(prefix='/api/workspace/workflows', dependencies=[Depends(require_session)])

    @contextmanager
    def file_operation():
        try:
            with write_lock():
                yield
        except Denied as error:
            raise problem(403, tagged(error, 'ACCESS_DENIED')) from None
        except Conflict as error:
            raise problem(409, error) from None
        except WorkflowInvalid as error:
            raise problem(422, error, error.format_detail) from None

    def doc_response(saved):
        return {**saved, 'active_run': active_run(saved['workflow_id'])}

    @router.get('')
    def open_definition(query: Annotated[OpenWorkflowFile, Query()]):
        with file_operation():
            return doc_response(identities.open(query.path).response())

    @router.post('', status_code=201)
    def save_definition(body: SaveWorkflowFile):
        with file_operation():
            return doc_response(identities.save_as(body))

    @router.post('/create', status_code=201)
    def create_definition(body: CreateWorkflowFile):
        with file_operation():
            request_id, payload, saved = identities.write_request(body)
            if saved is not None:
                return doc_response(saved)
            directory = '/'.join(workspace_path_parts(body.directory))
            name = workflow_stem(body.name.strip()).strip()
            if not name or name[-1] == '.' or any(c in name for c in '/\\:'):
                raise tagged(WorkflowInvalid('Expected a workflow name'), 'INVALID_REQUEST', field='path')
            last = 1000 if name == NEW_WORKFLOW_NAME else 1
            for index in range(1, last + 1):
                title = name if index == 1 else f'{name} ({index})'
                path = '/'.join(filter(None, (directory, f'{title}{WORKFLOW_SUFFIX}')))
                try:
                    workflow = body.workflow
                    if workflow is None:
                        workflow = (PurposeWorkflowSpec(schema_version=AUTHORED_WORKFLOW_VERSION, name=title)
                                    if identities.required_version == AUTHORED_WORKFLOW_VERSION
                                    else EditorSpec(schema_version=3, name=title))
                    return doc_response(_save_document(identities, path, workflow, body, request_id, payload))
                except Conflict as error:
                    if index == last or getattr(error, 'user_failure_code', None) != 'WORKFLOW_FILE_EXISTS':
                        raise

    @router.post('/update')
    def update_definition(body: UpdateWorkflowFile):
        with file_operation():
            request_id, payload, saved = identities.write_request(body)
            if saved is not None:
                return doc_response(saved)
            suggestion = identities.suggestion(body.suggestion_id) if body.suggestion_id else None
            purpose = suggestion is not None and suggestion.purpose is not None
            if body.layout_base is not None and not purpose:
                raise tagged(WorkflowInvalid('Layout base requires a purpose suggestion'), 'INVALID_REQUEST')
            reference = WorkflowFileRef(path=body.path, revision=body.revision, workflow_id=body.workflow_id)
            attempts = 3 if purpose else 1
            for attempt in range(attempts):
                current = identities.open(body.path, reference, check_revision=not purpose)
                if active_run(str(current.reference.workflow_id)):
                    raise workflow_locked()
                try:
                    return doc_response(_save_document(identities, body.path, body.workflow, body, request_id,
                                                       payload, previous=current, suggestion=suggestion))
                except _WorkflowWriteRace as error:
                    if attempt + 1 == attempts:
                        raise error.__cause__ from None

    return router


def workflow_locked() -> Conflict:
    return tagged(Conflict('Workflow already has an active or interrupted run'), 'WORKFLOW_FILE_BUSY')
