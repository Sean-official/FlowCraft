"""Loopback service for a trusted registry of fixed workspace roots."""

from asyncio import Lock
from collections.abc import Callable, Collection, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, closing
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from flowcraft.execution.file_policy import Denied
from flowcraft.execution.failures import failure_for
from flowcraft.web.folder_picker import PickerBusy, PickerUnavailable
from flowcraft.web.server import create_app, local_access_error, problem_response
from flowcraft.workspace.paths import workspace_path_parts


_REGISTRY_SCHEMA = 'CREATE TABLE IF NOT EXISTS projects (key TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL)'


@dataclass(frozen=True, slots=True)
class WorkspaceProject:
    name: str
    path: Path
    budget_directory: Path | None = None
    budget_trial: str | None = None


def _workspace(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise NotADirectoryError(resolved)
    return resolved


def _selected_workspace(path: Path, known_roots: Collection[Path] = ()) -> Path:
    if not path.is_absolute():
        raise Denied('An absolute native folder selection is required')
    resolved = _workspace(path)
    if resolved not in known_roots:
        workspace_path_parts('/'.join(resolved.parts[1:]))
    return resolved


def _saved_projects(registry_path: Path) -> list[WorkspaceProject]:
    if not registry_path.exists():
        return []
    try:
        with closing(sqlite3.connect(registry_path, timeout=3)) as db, db:
            db.execute(_REGISTRY_SCHEMA)
            return [WorkspaceProject(name, Path(path)) for name, path in db.execute(
                'SELECT name, path FROM projects ORDER BY rowid')]
    except sqlite3.Error:
        raise RuntimeError('Could not read the local project registry') from None


def _save_project(registry_path: Path, project: WorkspaceProject) -> None:
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(registry_path, timeout=3)) as db, db:
        db.execute(_REGISTRY_SCHEMA)
        db.execute('INSERT INTO projects (key, name, path) VALUES (?, ?, ?) ON CONFLICT(key) DO NOTHING',
                   (os.path.normcase(str(project.path)), project.name, str(project.path)))


def _project_id(path: Path) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, str(path)))


def _project_problem(status: int, code: str) -> HTTPException:
    failure = failure_for(code=code)
    error = HTTPException(status, failure['message'])
    error.failure = failure
    return error


def create_project_hub(project_root: Path, projects: Sequence[WorkspaceProject], *, port=8765, gateway=None,
                       folder_picker: Callable[[], Path | None] | None = None, registry_path: Path | None = None,
                       legacy_root: bool = False, purpose_mode=False, computer_capabilities=None,
                       budget_projects: Sequence[WorkspaceProject] = ()) -> FastAPI:
    if not projects:
        raise ValueError('At least one workspace project is required')

    seeds = {}
    # The trusted startup binding also applies when the same project is opened by folder.
    budget_bindings = {entry.path.resolve(): entry for entry in (*projects, *budget_projects)
                       if entry.budget_directory is not None}
    for project in projects:
        name = project.name.strip()
        if not name:
            raise ValueError('Workspace project names must be nonempty')
        path = _workspace(Path(project.path))
        if path in seeds:
            raise ValueError(f'Duplicate workspace project root: {path}')
        seeds[path] = name

    if registry_path is not None:
        for project in _saved_projects(registry_path):
            try:
                path = _selected_workspace(project.path)
            except (OSError, Denied, ValueError):
                continue
            if path == project.path:
                # A local startup seed still supplies the name for the same root.
                seeds.setdefault(path, project.name)

    project_root = project_root.resolve()
    catalog = {}
    children = {}
    roots = {}
    locations = {}
    enrollment = Lock()
    lifespans = None

    def project_catalog():
        return list(catalog.values())

    def build_child(path, project_id):
        budget = None
        if binding := budget_bindings.get(path):
            from flowcraft.execution.study_budget import StudyBudget
            from flowcraft.web.project_budget import ProjectModelBudget
            if not binding.budget_trial:
                raise ValueError('A metered project requires its trial identifier')
            budget = ProjectModelBudget(StudyBudget(binding.budget_directory, existing=True), binding.budget_trial)
        return create_app(project_root, path, port=port, gateway=gateway, project_id=project_id,
                          projects=project_catalog, project_location=locations.get,
                          project_creator=enroll_project if folder_picker is not None else None,
                          purpose_mode=purpose_mode, computer_capabilities=computer_capabilities, model_budget=budget)

    def publish(path, project_id, name, child):
        entry = {'id': project_id, 'name': name}
        children[project_id] = child
        roots[path] = project_id
        locations[project_id] = str(path)
        catalog[project_id] = entry
        return entry

    async def enroll_project():
        if lifespans is None:
            raise _project_problem(503, 'PROJECT_REGISTRY_UNAVAILABLE')
        if enrollment.locked():
            raise _project_problem(409, 'PROJECT_PICKER_BUSY')
        async with enrollment:
            try:
                selected = await run_in_threadpool(folder_picker)
            except PickerBusy:
                raise _project_problem(409, 'PROJECT_PICKER_BUSY') from None
            except TimeoutError:
                raise _project_problem(408, 'PROJECT_PICKER_TIMEOUT') from None
            except PickerUnavailable:
                raise _project_problem(503, 'PROJECT_PICKER_UNAVAILABLE') from None
            if selected is None:
                return None
            try:
                path = await run_in_threadpool(_selected_workspace, selected, roots)
            except Denied:
                raise _project_problem(403, 'PROJECT_FOLDER_PROTECTED') from None
            except (OSError, ValueError):
                raise _project_problem(409, 'PROJECT_FOLDER_UNAVAILABLE') from None
            if path in roots:
                return catalog[roots[path]]

            project = WorkspaceProject(path.name or str(path), path)
            project_id = _project_id(path)
            try:
                child = build_child(path, project_id)
                async with AsyncExitStack() as pending:
                    await pending.enter_async_context(child.router.lifespan_context(child))
                    if registry_path is not None:
                        _save_project(registry_path, project)
                    lifespans.push_async_callback(pending.pop_all().aclose)
            except (OSError, sqlite3.Error, Denied):
                raise _project_problem(409, 'PROJECT_REGISTRY_UNAVAILABLE') from None
            return publish(path, project_id, project.name, child)

    for path, name in seeds.items():
        project_id = _project_id(path)
        publish(path, project_id, name, build_child(path, project_id))
    first = next(iter(children))

    @asynccontextmanager
    async def lifespan(_hub):
        nonlocal lifespans
        async with AsyncExitStack() as stack:
            for child in children.values():
                # Starlette does not enter mounted application lifespans.
                await stack.enter_async_context(child.router.lifespan_context(child))
            lifespans = stack
            try:
                yield
            finally:
                lifespans = None

    hub = FastAPI(title='FlowCraft Projects', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @hub.middleware('http')
    async def local_boundary(request: Request, call_next):
        error = local_access_error(request, port)
        if error:
            return problem_response(403, error)
        response = await call_next(request)
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        return response

    if not legacy_root:
        @hub.api_route('/', methods=['GET', 'HEAD'])
        def home():
            return RedirectResponse(f'/projects/{first}/', headers={'Cache-Control': 'no-store'})

    @hub.get('/api/projects')
    def list_projects():
        return JSONResponse({'projects': project_catalog()}, headers={'Cache-Control': 'no-store'})

    async def dispatch_project(scope, receive, send):
        child = children.get(scope['path_params']['project_id'])
        if child is None:
            child = problem_response(404, '项目不存在')
        await child(scope, receive, send)

    # The Vite build links assets from the origin root even in mounted projects.
    assets = project_root / 'frontend/dist/assets'
    if assets.is_dir():
        hub.mount('/assets', StaticFiles(directory=assets), name='assets')
    hub.mount('/projects/{project_id}', dispatch_project)
    if legacy_root:
        hub.mount('/', children[first], name='legacy-workspace')
    return hub
