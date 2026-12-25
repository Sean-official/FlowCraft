"""Loopback-only local UI API; the server owns a fixed file workspace."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import sqlite3
from threading import Lock, RLock
import uuid
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy, ReplayBlocked, Unsupported
from flowcraft.artifacts.store import describe_file
from flowcraft.models.gateway import ModelError, ModelSettings, OpenAIGateway
from flowcraft.models.deepseek import load_planner_gateway
from flowcraft.models.metering import append_model_call, append_planning_outcome
from flowcraft.browser.url_policy import PUBLIC_SITE_POLICY_VERSION
from flowcraft.workflows.purpose.catalog import PlanningCatalog
from flowcraft.workflows.nodes.content import (describe_image_content_requests, describes_only_web_content,
                                              optional_content_authorization, read_selected_image)
from flowcraft.workflows.planner import PlanningFailed
from flowcraft.workflows.definition import (
    BACKGROUND_ARTIFACT,
    BROWSER_CU_TOOLS,
    CONTENT_PROCESS,
    GoalNodeSpec,
    GoalOutputSpec,
    NodeSpec,
    TOOLS,
    WorkflowInvalid,
    validate_workflow,
)
from flowcraft.workflows.runner import (
    active_workflow_run, browser_collection_steps, cancel_workflow, content_step_ids, decide_workflow,
    has_live_executor, pause_workflow, prepare_workflow, public_browser_grant, requires_workflow_route_review,
    resumable_unknown_model, resumable_unsent_model, resume_workflow, run_workflow, saved_run, uses_public_browser,
    workflow_status, workspace_file_lock, write_json,
)
from flowcraft.workflows.run_history import report_matches_manifest, workspace_manifests
from flowcraft.execution.control import (
    DEFAULT_GOAL_BUDGET, RequestStore, RuntimeControl, RunCancelled, BudgetExceeded, control_directory,
)
from flowcraft.workflows.legacy.v3_authoring import AuthoringRequest, suggest_workflow
from flowcraft.workflows.purpose.definition import (
    AUTHORED_WORKFLOW_VERSION, PurposeNodeSpec, PurposeWorkflowInvalid, PurposeWorkflowSpec, WorkspaceFileInput,
)
from flowcraft.workflows.purpose.planning import (
    purpose_operations, suggest_purpose_draft, suggest_purpose_steps,
)
from flowcraft.workflows.purpose.execution_plan import prepare_purpose, purpose_progress, read_purpose_snapshot
from flowcraft.workflows.purpose.task_progress import task_progress
from flowcraft.workflows.purpose.business_agents import agent_progress
from flowcraft.workflows.canvas_layout import CanvasLayout, checked_layout
from flowcraft.workflows.legacy.v3_editor import EditorSpec
from flowcraft.records import json_digest
from flowcraft.workflows.web_collection import BrowserCollection, collection_authorization
from flowcraft.workspace.desktop_environments import (
    CheckApplication, CheckEnvironment, DesktopEnvironmentRequest, ProjectDesktopEnvironments,
)
from flowcraft.workflows.legacy.goal_executor import validate_goal_authorization
from flowcraft.workflows.legacy.browser_operations import public_browser
from flowcraft.workspace.listing import list_workspace
from flowcraft.workspace.paths import workspace_file_path, workspace_path_parts
from flowcraft.workspace.entries import workspace_entry_router
from flowcraft.workspace.workflow_files import (NEW_WORKFLOW_NAME, WorkflowFileRef, WorkspaceWorkflowIdentities,
                                   purpose_suggestion_stale, workflow_locked, workspace_workflow_router)
from flowcraft.computer.installed_apps import AppDiscoveryError, discover_system_apps, planning_inventory
from flowcraft.computer.protocol import CLOSED_WINDOW_STOPS
from flowcraft.execution.failures import failure_for,http_failure,tagged
from flowcraft.web.api_models import (
    ApprovalRequest, BackgroundApprovalRequest, CancelRequest, PauseRequest, PausedEditPreviewRequest, PausedEditRequest,
    PausedSuggestionRequest, ProjectCreateRequest, PurposeAuthoringRequest, PurposeAuthoringResult, PurposeRouteAlternative,
    ResumeRequest, RunRequest, SavedAuthoringRequest, WorkflowSelection,
)
from flowcraft.web.purpose_validation import project_purpose_failure
from flowcraft.web.workspace_tables import WorkspaceTableColumns, WorkspaceTableRequest, read_workspace_table_columns

IMAGE_TYPES = {'png':'image/png','jpeg':'image/jpeg','webp':'image/webp','gif':'image/gif','bmp':'image/bmp'}
EXECUTING_RUN_STATES = {'QUEUED', 'RUNNING', 'PAUSING', 'CANCELLING'}


def saved_execution_routes(run_dir, node_ids):
    """Recover display metadata only; persisted event bodies are not API output."""
    backend_name = re.compile(r'[a-z][a-z0-9_.-]{0,63}')
    reasons=('preferred','not_covered','unavailable_before_dispatch','no_side_effect','verified_cache')
    node_ids=tuple(node_ids)
    routes=[]
    path=run_dir/'events.jsonl'
    if not path.is_file():return routes
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            try:event=json.loads(line)
            except json.JSONDecodeError:continue  # A crashed writer may leave an incomplete tail.
            if (not isinstance(event,dict) or event.get('kind')!='execution_route'
                    or event.get('node') not in node_ids or not isinstance(event.get('backend'),str)
                    or not backend_name.fullmatch(event['backend'])):continue
            route={key:event[key] for key in ('kind','node','backend')}
            if isinstance(event.get('previous_backend'),str) and backend_name.fullmatch(event['previous_backend']):
                route['previous_backend']=event['previous_backend']
            if event.get('reason') in reasons:route['reason']=event['reason']
            routes.append(route)
    return routes


def history_review_kind(job: dict) -> str | None:
    """Give the history list the next action, without copying options or evidence."""
    status = job.get('status')
    if job.get('format_retired') or status not in {'NEEDS_REVIEW', 'FAILED', 'INTERRUPTED', 'PAUSED'}:
        return None
    if status == 'PAUSED' and job.get('goal_review'):
        return 'goal_review'
    decision = job.get('plan_decision')
    if decision:
        if decision.get('kind') == 'column_binding':
            return 'column_choice'
        if decision.get('kind') == 'browser_page':
            return 'page_choice'
        if decision.get('kind') == 'chart_type':
            return 'chart_choice'
        if decision.get('kind') != 'browser_archive' and len(decision.get('options') or []) > 1:
            return 'plan_choice'
        return 'plan_review'
    if (status == 'NEEDS_REVIEW' or job.get('error_type') == 'ReplayBlocked'
            or (job.get('failure') or {}).get('code') == 'NEEDS_REVIEW'):
        return 'result_review'
    return None


def local_access_error(request: Request, port: int) -> str | None:
    if request.headers.get('host') not in {f'127.0.0.1:{port}', f'localhost:{port}'}:
        return '仅允许本机地址访问'
    origin = request.headers.get('origin')
    if origin and origin not in {f'http://127.0.0.1:{port}', f'http://localhost:{port}'}:
        return '拒绝跨站请求'
    return None


def problem_response(status,detail,failure=None):
    return JSONResponse({'detail':detail,'failure':failure or http_failure(status,detail)},status_code=status,
                        headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})


def create_app(project_root: Path, workspace: Path, *, gateway=None, port=8765,background_factory=None,
               desktop_service=None,desktop_gateway=None,artifact_tasks=None,
               artifact_budget=None,project_id: str | None = None,projects=(),project_creator=None,
               project_location=None, goal_environments=(), purpose_mode=False, computer_capabilities=None,
               content_gateway=None, browser_collection=None, model_budget=None):
    root = project_root.resolve()
    policy = FilePolicy(workspace)
    if project_id is not None and policy.root != workspace:
        raise Denied('Registered workspace root redirected')
    artifact_tasks = dict(artifact_tasks or {})
    startup_capabilities = dict(computer_capabilities or {})
    desktop_environments = ProjectDesktopEnvironments(root, policy)
    scan_applications = model_budget.inventory if model_budget else discover_system_apps
    application_snapshot = planning_inventory(scan_applications)

    def current_capabilities():
        return {**desktop_environments.capabilities(), **startup_capabilities}
    goal_environments = (public_browser, *goal_environments)
    settings = ModelSettings.load(root)
    # Keep planning separate from execution, desktop vision and content grants.
    authoring_gateway = gateway or load_planner_gateway(root, timeout_s=60)
    planner_configured = gateway is not None or bool(authoring_gateway.settings.api_key)
    planner_provider = getattr(authoring_gateway, 'provider', 'openai')
    execution_gateway = gateway or OpenAIGateway(replace(settings, timeout_s=60))
    content_gateway = content_gateway or OpenAIGateway(ModelSettings.load(root, role='content'))
    browser_collection = browser_collection or BrowserCollection(OpenAIGateway(ModelSettings.load(root, role='computer')))
    if model_budget:
        authoring_gateway = model_budget.wrap(authoring_gateway, 'planner')
        execution_gateway = model_budget.wrap(execution_gateway, 'default')
        content_gateway = model_budget.wrap(content_gateway, 'content')
        browser_collection = replace(browser_collection, gateway=model_budget.wrap(browser_collection.gateway, 'computer'))
        desktop_gateway = OpenAIGateway(ModelSettings(api_key='', role='computer'))
    def current_operations(capabilities=None):
        capabilities = current_capabilities() if capabilities is None else capabilities
        operations = purpose_operations(
            {'id': name, 'name': capability.application.binding.name, 'output_kind': capability.output_kind,
             'format': capability.output_format, 'input_format': capability.input_suffix.lstrip('.'),
             'terminal_only': capability.verify is None, 'visual': capability.visual is not None,
             **({'screenshot_only': True} if capability.application.screenshot_only else {}),
             **({'working_copy': True} if capability.application.working_copy else {}),
             **({'video_content_check': True, 'video_reference_ms': capability.video_frame_check.at_ms}
                if capability.video_frame_check is not None else {}),
             **({'local_visual': True} if capability.application.allow_local_visual else {})}
            for name, capability in capabilities.items()
        )
        from flowcraft.workflows.nodes.calendar import calendar_readiness
        calendar = calendar_readiness(policy.root)
        for tool in ('calendar.query', 'calendar.submit'):
            operations['tools'][tool]['backend'] = calendar
        for tool in BROWSER_CU_TOOLS:
            operations['tools'][tool]['environment'] = ('isolated_fixture' if browser_collection.fixtures is not None
                                                       else 'public_interactive')
        return model_budget.operations(operations) if model_budget else operations

    def planning_catalog(capabilities):
        managed = environment_snapshot()['managed'] if capabilities and not model_budget else ()
        return PlanningCatalog(application_snapshot, {name: item.application.binding.id
                                                      for name, item in capabilities.items()},
                               {item['id']: item['status'] for item in managed})
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='flowcraft-workflow')
    from flowcraft.desktop.service import DesktopWorkflowService
    desktop_service = desktop_service or DesktopWorkflowService(root, policy.root,
        desktop_gateway or OpenAIGateway(replace(ModelSettings.load(root, role='planner'), timeout_s=60)), pool.submit,
        require_application=purpose_mode)
    jobs = {}
    runs_root = root / '.runtime/workflows'
    requests = RequestStore(runs_root)
    planning_metrics_path = control_directory(runs_root) / 'planning-models.sqlite3'
    planning_project_id = project_id if project_id and re.fullmatch(
        r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', project_id) else None

    workflow_identities = WorkspaceWorkflowIdentities(
        root, policy, required_version=AUTHORED_WORKFLOW_VERSION if purpose_mode else None)
    session_token = secrets.token_urlsafe(32)  # Local browser session; never sent to the model or persisted.
    lock, planning_lock = RLock(), Lock()

    @contextmanager
    def workspace_write_lock():
        with lock, workspace_file_lock(runs_root):
            yield

    def active_run(workflow_id, *, exclude=None):
        return active_workflow_run(runs_root, policy.root, workflow_id, exclude=exclude)

    def guard_workspace_move(path, info):
        if path.suffix.casefold() == '.json':
            workflow_id = workflow_identities._lookup_file(info)
            if workflow_id and active_run(workflow_id):
                raise workflow_locked()

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            pool.shutdown(wait=True)
    app = FastAPI(title='FlowCraft Local', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def problem(status,error,detail=None,*,workflow=None,compiled=None):
        failure=failure_for(error)
        if isinstance(error, PurposeWorkflowInvalid) or workflow is not None:
            project_purpose_failure(failure, error, workflow, compiled)
        exception=HTTPException(status,detail or failure['message']);exception.failure=failure
        return exception

    def bound_workflow(reference: WorkflowFileRef, *, check_revision: bool = True):
        try:
            return workflow_identities.open(reference.path, reference, check_revision=check_revision)
        except Denied as error:
            raise problem(403, error) from None
        except WorkflowInvalid as error:
            raise problem(422, error) from None

    @app.middleware('http')
    async def local_boundary(request: Request, call_next):
        access_error = local_access_error(request,port)
        if access_error:
            return problem_response(403,access_error)
        path = request.scope['path']
        root_path = request.scope.get('root_path','')
        if root_path and path.startswith(root_path + '/'):
            path = path[len(root_path):]
        if model_budget and (path == '/api/desktop-workflows' or path.startswith('/api/desktop-workflows/')
                             or request.method != 'GET' and path.startswith('/api/desktop/environments')
                             or path.endswith('/background/approval')):
            return problem_response(403, '此项目的预算未覆盖桌面界面操作。')
        supplied_session = request.headers.get('x-flowcraft-session', '')
        if (supplied_session and path.startswith('/api/') and path != '/api/bootstrap'
                and not secrets.compare_digest(supplied_session, session_token)):
            return problem_response(403,'本地确认会话已失效，请刷新页面')
        if request.method not in {'GET', 'HEAD'} and request.headers.get('x-flowcraft-local') != '1':
            return problem_response(403,'缺少本地操作标记')
        if request.method == 'POST' and (path.endswith(('/approval', '/resume', '/cancel', '/pause',
                                                       '/paused-edit', '/paused-edit/preview', '/paused-edit/suggest'))
                                       or path in {'/api/authoring/suggest', '/api/authoring/purposes', '/api/validate',
                                                   '/api/runs', '/api/workspace/table-columns'}
                                       or (project_creator is not None and path == '/api/projects/create')):
            if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
                return problem_response(403,'本地确认会话已失效，请刷新页面')
        if path.startswith('/api/desktop-workflows'):
            if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
                return problem_response(403,'桌面工作流需要当前本地操作者会话')
        try:
            length = int(request.headers.get('content-length', '0'))
        except ValueError:
            return problem_response(400,'请求长度无效')
        if length > 65536:
            return problem_response(413,'请求内容过大')
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'")
        response.headers['Cache-Control'] = 'no-store' if path.startswith('/api') else 'no-cache'
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        if any(
            item.get('loc', ())[-1:] == ('schema_version',) and item['type'] in {'literal_error', 'missing'}
            or item.get('loc', ()) == ('body', 'workflow') and item['type'] in {'union_tag_invalid','union_tag_not_found'}
            for item in error.errors()
        ):
            failure = failure_for(code='WORKFLOW_VERSION_RETIRED')
            return problem_response(422,'工作流格式已更新，请用当前版本重新创建。',failure)
        fields={'source','path','target','url','expected_sha256','nodes','edges','goal','inputs','name','deliverables'}
        field=next((value for item in error.errors() for value in reversed(item.get('loc',())) if value in fields),None)
        return problem_response(422,'请求字段或类型不正确',failure_for(error,code='INVALID_REQUEST',field=field))

    @app.exception_handler(StarletteHTTPException)
    async def http_problem(request,error):
        detail=error.detail if isinstance(error.detail,str) else '请求未完成'
        return problem_response(error.status_code,detail,getattr(error,'failure',None))

    @app.exception_handler(OSError)
    async def file_problem(request,error):
        failure=failure_for(error)
        return problem_response(409 if failure['code']=='WORKSPACE_UNAVAILABLE' else 404 if isinstance(error,FileNotFoundError) else 409,
                                failure['message'],failure)

    @app.exception_handler(Conflict)
    async def workflow_conflict(request, error):
        failure = failure_for(error)
        return problem_response(409, failure['message'], failure)

    @app.exception_handler(Exception)
    async def unexpected_problem(request,error):
        failure=failure_for(error,code='INTERNAL_ERROR')
        return problem_response(500,failure['message'],failure)

    def checked(spec, capabilities=None):
        compiled = None
        try:
            if isinstance(spec, PurposeWorkflowSpec):
                compiled, tasks = prepare_purpose(spec, current_capabilities() if capabilities is None else capabilities)
                validated = validate_workflow(compiled.execution, policy, artifact_tasks=tasks, allow_content=True)
            else:
                validated = validate_workflow(spec, policy, artifact_tasks=artifact_tasks)
            if model_budget:
                model_budget.admit(validated)
            return validated, compiled
        except (WorkflowInvalid, Denied) as error:
            workflow = spec if isinstance(spec, PurposeWorkflowSpec) else None
            raise problem(422, error, workflow=workflow, compiled=compiled) from None

    from flowcraft.desktop.routes import attach_desktop_routes
    attach_desktop_routes(app, desktop_service, problem)

    if project_creator is not None:
        @app.post('/api/projects/create')
        async def create_project(body: ProjectCreateRequest, request: Request):
            if request.query_params:
                raise HTTPException(422, '新建项目由文件夹选择器确认')
            return {'project': await project_creator()}

    if project_location is not None:
        @app.get('/api/projects/{registered_id}/location')
        def registered_project_location(registered_id: str, request: Request):
            if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
                raise HTTPException(403, '查看项目路径需要当前本地操作者会话')
            path = project_location(registered_id)
            if path is None:
                raise HTTPException(404, '项目不存在')
            return {'path': path}

    @app.get('/api/bootstrap')
    def bootstrap():
        if not policy.root.is_dir():
            raise tagged(FileNotFoundError('Fixed workspace is unavailable'),'WORKSPACE_UNAVAILABLE')
        files = []
        for path in sorted(policy.root.iterdir()):
            if len(files) >= 40:
                break
            if not path.name.startswith('.') and path.suffix.lower() in {'.txt', '.md', '.csv'}:
                try:
                    scoped = policy.scoped(path)
                    if scoped.is_file() and scoped.stat().st_size <= policy.max_bytes:
                        files.append({'name': path.name, 'size': scoped.stat().st_size})
                except Denied:
                    pass
        project = {'project_id':project_id,'projects':projects() if callable(projects) else projects} if project_id is not None else {}
        if project_creator is not None:
            project['project_creation_available'] = True
        available = current_operations() if purpose_mode else None
        purpose = {'workflow_schema_version': AUTHORED_WORKFLOW_VERSION,
                   'purpose_operations': available} if purpose_mode else {}
        tools = ({name: {'inputs': entry['inputs'], 'outputs': entry['outputs']}
                  for name, entry in available['tools'].items()} if purpose_mode else
                 {name: {'inputs': definition.input_types, 'outputs': dict(definition.outputs)}
                  for name, definition in TOOLS.items()})
        return {'workspace': str(policy.root), 'files': files, 'model': settings.model,
                **project,
                **purpose,
                'workspace_key':str(uuid.uuid5(uuid.NAMESPACE_URL,str(policy.root))),
                'workspace_entry_actions':True,
                'session_token': session_token,
                'model_configured': bool(settings.api_key) or gateway is not None,
                'planner_configured': planner_configured, 'planner_provider': planner_provider,
                'tools': tools}

    @app.get('/api/system-apps')
    def system_apps(request: Request):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '查看系统应用需要当前本地操作者会话')
        try:
            snapshot = application_snapshot(refresh=True)
            if snapshot['status'] in ('unavailable', 'stale'):
                raise AppDiscoveryError('未能读取系统应用清单。')
            return snapshot
        except AppDiscoveryError as error:
            raise problem(503, tagged(error, 'APP_DISCOVERY_UNAVAILABLE')) from None

    @app.get('/api/authoring/catalog')
    def authoring_catalog(request: Request, query: str = Query(default='', max_length=2000),
                          after: str = Query(default='', max_length=64), limit: int = Query(default=12, ge=1, le=32),
                          app_after: str = Query(default='', max_length=64)):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '检索规划目录需要当前本地操作者会话')
        capabilities = current_capabilities()
        try:
            return planning_catalog(capabilities).search(current_operations(capabilities), query, after=after,
                                                         limit=limit, app_after=app_after)
        except Conflict as error:
            raise problem(409, error) from None

    def require_environment_session(request):
        if not purpose_mode or not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '管理项目应用需要当前本地操作者会话')

    def environment_snapshot():
        entries = desktop_environments.entries()
        capabilities = {**{entry.id: entry.capability() for entry in entries}, **startup_capabilities}
        unverified = {entry.id: capabilities[entry.id].visual.registration_sha256 for entry in entries}
        verified = {}
        if unverified:
            for directory, manifest in workspace_manifests(runs_root, policy.root):
                admissions = manifest.get('purpose_workflow', {}).get('computer_admissions', {})
                matched = {node: grant['capability'] for node, grant in admissions.items()
                           if grant.get('capability') in unverified
                           and grant.get('registration_sha256') == unverified[grant['capability']]}
                if not matched:
                    continue
                try:
                    report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                if report.get('status') != 'SUCCEEDED':
                    continue
                for node, name in matched.items():
                    if report.get('outputs', {}).get(node):
                        verified[name] = directory.name
                        unverified.pop(name, None)
                if not unverified:
                    break
        return {'computer': current_operations(capabilities)['computer'],
                'managed': [{'id': entry.id, 'name': entry.binding.name, 'inputs': [source.path for source in entry.sources],
                             'format': entry.output_format,
                             **({'interface_check': entry.interface_check.model_dump()} if entry.interface_check else {}),
                             'status': ('missing' if not Path(entry.binding.executable).is_file() else
                                        'verified' if entry.id in verified else 'authorized')}
                            for entry in entries]}

    @app.get('/api/desktop/environments')
    def registered_environments(request: Request):
        require_environment_session(request)
        return environment_snapshot()

    @app.post('/api/desktop/environments/check')
    def check_environment(body: CheckApplication | CheckEnvironment, request: Request):
        require_environment_session(request)
        return desktop_environments.check(body)

    @app.post('/api/desktop/environments', status_code=201)
    def register_environment(body: DesktopEnvironmentRequest, request: Request):
        require_environment_session(request)
        try:
            with workspace_write_lock():
                ensure_idle()
                entry = desktop_environments.register(body)
                return {'selected': entry.id, 'sources': entry.sources, **environment_snapshot()}
        except Unsupported as error:
            raise problem(422, tagged(error, 'APPLICATION_UNSUPPORTED')) from None
        except Denied as error:
            raise problem(403, tagged(error, 'APPLICATION_APPROVAL_REQUIRED')) from None

    @app.post('/api/desktop/environments/{environment_id}/revoke')
    def revoke_environment(environment_id: str, request: Request):
        require_environment_session(request)
        with workspace_write_lock():
            ensure_idle()
            for directory, manifest in workspace_manifests(runs_root, policy.root, for_lock=True):
                admissions = manifest.get('purpose_workflow', {}).get('computer_admissions', {})
                if (any(item['capability'] == environment_id for item in admissions.values())
                        and (has_live_executor(directory) or get_job(directory.name)['status'] == 'WAITING_APPROVAL')):
                    raise HTTPException(409, '该应用仍用于正在执行或待审批的任务')
            desktop_environments.revoke(environment_id)
            return environment_snapshot()

    app.include_router(workspace_entry_router(policy, session_token, problem, workspace_write_lock,
                                              guard=guard_workspace_move))
    app.include_router(workspace_workflow_router(policy, session_token, problem, workspace_write_lock,
                                                 identities=workflow_identities, active_run=active_run))

    @app.get('/api/workspace/file-reference')
    def file_reference(request: Request, path: str = Query(min_length=1, max_length=4096),
                       kind: Literal['image'] | None = None) -> WorkspaceFileInput:
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '选择项目文件需要当前本地操作者会话')
        try:
            parts = workspace_path_parts(path)
            result = describe_file(policy, workspace_file_path(policy, parts), bound=True)
            selection = WorkspaceFileInput(path='/'.join(parts), sha256=result['sha256'])
            if kind == 'image':
                read_selected_image(policy, selection.model_dump())
            return selection
        except (FileNotFoundError, NotADirectoryError) as error:
            raise problem(404, error) from None
        except Denied as error:
            raise problem(422 if getattr(error, 'user_failure_code', None) == 'CONTENT_IMAGE_FORMAT' else 403, error) from None
        except (Conflict, OSError) as error:
            raise problem(409, error) from None

    @app.get('/api/workspace/image-preview')
    def workspace_image_preview(request: Request, path: str = Query(min_length=1, max_length=4096),
                                sha256: str = Query(pattern=r'^[0-9a-f]{64}$')):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '预览项目图片需要当前本地操作者会话')
        try:
            mime, raw = read_selected_image(policy, {'path': path, 'sha256': sha256})
        except (FileNotFoundError, NotADirectoryError) as error:
            raise problem(404, error) from None
        except Denied as error:
            raise problem(422 if getattr(error, 'user_failure_code', None) == 'CONTENT_IMAGE_FORMAT' else 403, error) from None
        except (Conflict, OSError) as error:
            raise problem(409, error) from None
        return Response(raw, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @app.post('/api/workspace/table-columns')
    def workspace_table_columns(body: WorkspaceTableRequest) -> WorkspaceTableColumns:
        try:
            return read_workspace_table_columns(policy, body)
        except (FileNotFoundError, NotADirectoryError) as error:
            raise problem(404, tagged(error, 'INPUT_MISSING', field='path')) from None
        except Denied as error:
            code = getattr(error, 'user_failure_code', None)
            if code == 'DATA_INPUT_INVALID':
                raise problem(422, error, '请选择可读取的 CSV、XLSX、JSON 表格，或字段一致的多组 JSON 记录。') from None
            if code == 'INPUT_TOO_LARGE':
                raise problem(413, error) from None
            raise problem(403, tagged(error, 'ACCESS_DENIED', field='path')) from None
        except (Conflict, OSError) as error:
            raise problem(409, error) from None

    @app.get('/api/workspace')
    def workspace_contents(request:Request,path:str='',name:str=Query('',max_length=255),
                           suffix:str=Query('',max_length=255),kind:Literal['all','file','directory']='all',
                           after:str=Query('',max_length=265),workflows_only:bool=False):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session',''),session_token):
            raise HTTPException(403,'浏览工作空间需要当前本地操作者会话')
        try:
            if not policy.root.is_dir():
                raise tagged(FileNotFoundError('Fixed workspace is unavailable'),'WORKSPACE_UNAVAILABLE')
            return {'root':str(policy.root),**list_workspace(policy,path,name=name,suffix=suffix,kind=kind,
                                                           after=after,workflows_only=workflows_only)}
        except Denied as error:raise problem(403,tagged(error,'ACCESS_DENIED')) from None
        except FileNotFoundError as error:
            if getattr(error,'user_failure_code',None)!='WORKSPACE_UNAVAILABLE':error=tagged(error,'DIRECTORY_MISSING')
            raise problem(409 if getattr(error,'user_failure_code',None)=='WORKSPACE_UNAVAILABLE' else 404,error,
                          failure_for(error)['message']) from None
        except NotADirectoryError as error:raise problem(409,error,failure_for(error)['message']) from None
        except PermissionError as error:raise problem(409,error,failure_for(error)['message']) from None
        except ValueError as error:raise problem(400,error,failure_for(error)['message']) from None

    @app.post('/api/validate')
    def validate(body: WorkflowSelection):
        with workspace_write_lock():
            selected = bound_workflow(body.workflow_file)
            capabilities = current_capabilities()
            result, compiled = checked(selected.document.workflow, capabilities)
            ai_planned = compiled and workflow_identities.candidate(selected)[0]
        sites = public_browser_grant(result)
        trace = ({'purpose_trace': compiled.trace, 'execution_version': result.spec.digest,
                  'browser_urls': [entry['url'] for entry in sites],
                  'computer_steps': [{'task': step.task, 'capability': step.capability,
                                      'name': capabilities[step.capability].application.binding.name,
                                      'visual': capabilities[step.capability].visual is not None}
                                     for step in compiled.computer_steps.values()]}
                 if compiled else {})
        if ai_planned:
            trace['ai_planned'] = True
        if sites:
            trace['browser_sites'] = sites
        if steps := content_step_ids(result.spec):
            trace['content_processing'] = content_authorization_description(result, steps)
        if steps := browser_collection_steps(result.spec):
            trace['browser_collection'] = collection_authorization(browser_collection, result, steps)
        if trace.get('browser_urls'):
            trace['web_model_consent'] = {'collection': bool(trace.get('browser_collection')),
                                         'content': describes_only_web_content(result)}
        return {'version': selected.document.workflow.digest, 'schedule': list(result.order), **trace,
                'workflow_file': selected.reference.model_dump(mode='json')}

    def content_authorization_description(result, steps):
        grant = {'model': content_gateway.settings.model, 'steps': list(steps)}
        if optional_content_authorization(result, steps):
            grant.update(optional=True, configured=bool(content_gateway.settings.api_key))
        if requests := describe_image_content_requests(result, include_all=bool(model_budget) or uses_public_browser(result.spec)):
            grant['requests'] = requests
            grant['scope'] = json_digest({'workspace': str(policy.root), 'version': result.spec.digest, **grant})
        return grant

    @app.post('/api/authoring/suggest')
    def authoring_suggestion(body: SavedAuthoringRequest):
        if purpose_mode:
            raise HTTPException(404, '请使用当前工作流的目的卡创作入口')
        def verify_revision():
            if body.workflow_file is None:
                return None
            selected = bound_workflow(body.workflow_file)
            if active_run(str(selected.reference.workflow_id)):
                raise workflow_locked()
            return selected

        with workspace_write_lock():
            selected = verify_revision()
        if not planning_lock.acquire(blocking=False):
            raise HTTPException(409, '已有规划请求正在处理')
        try:
            base = selected.document.workflow if selected else EditorSpec(schema_version=3, name=NEW_WORKFLOW_NAME)
            candidate = suggest_workflow(authoring_gateway, AuthoringRequest(
                instruction=body.instruction, scope=body.scope, spec=base), policy, artifact_tasks=artifact_tasks)
            with workspace_write_lock():
                current = verify_revision()
                reference = current.reference if current else None
                candidate['suggestion_id'] = workflow_identities.remember_suggestion(
                    reference, EditorSpec.model_validate(candidate['spec']))
                candidate['workflow_file'] = reference.model_dump(mode='json') if reference else None
            return candidate
        except (WorkflowInvalid, Denied) as error:
            raise problem(422, error) from None
        except (PlanningFailed, ModelError) as error:
            raise problem(502, error) from None
        finally:
            planning_lock.release()

    @app.post('/api/authoring/purposes', responses={
        503: {'description': 'Model service unavailable'},
        504: {'description': 'Model request timed out'},
    })
    def purpose_suggestion(body: PurposeAuthoringRequest) -> PurposeAuthoringResult:
        def verify_selection(reference: WorkflowFileRef | None, version: str | None):
            if reference is None:
                if body.node_id:
                    raise HTTPException(422, '请先保存目的卡')
                if version is not None:
                    raise HTTPException(422, '请先保存工作流')
                return None
            selected = bound_workflow(reference, check_revision=version is None)
            if not isinstance(selected.document.workflow, PurposeWorkflowSpec):
                raise HTTPException(422, '目的卡需要当前工作流格式')
            if version is not None and selected.document.workflow.digest != version:
                raise purpose_suggestion_stale()
            if active_run(str(selected.reference.workflow_id)):
                raise workflow_locked()
            return selected

        with workspace_write_lock():
            selected = verify_selection(body.workflow_file, body.version)
        request_id = str(uuid.uuid4())
        mode = 'expansion' if body.node_id else 'draft'
        gateway_result = response_shape = None
        outcome = stage = rule = issue = None
        full_candidate = None
        optional_steps = ()

        def record_alternative(candidate, steps):
            nonlocal full_candidate, optional_steps
            full_candidate, optional_steps = candidate, tuple(steps)

        def record_planning_model(receipt):
            nonlocal gateway_result
            gateway_result = receipt['result']
            append_model_call(planning_metrics_path, request_id, receipt)

        def record_response_shape(shape):
            nonlocal response_shape
            response_shape = shape

        if not planning_lock.acquire(blocking=False):
            raise HTTPException(409, '已有规划请求正在处理')
        try:
            capabilities = current_capabilities()
            available = current_operations(capabilities)
            if any(name not in available['tools'] for name in body.catalog_tools):
                raise HTTPException(422, '所选规划工具不在当前目录中')
            catalog = planning_catalog(capabilities)
            base = selected.document.workflow if selected else None
            version = base.digest if base is not None else None
            if body.node_id:
                card = next((node for node in base.nodes
                             if isinstance(node, PurposeNodeSpec) and node.id == body.node_id), None)
                if card is None:
                    raise HTTPException(422, '所选目的卡已改变')
                if not card.purpose.strip():
                    raise HTTPException(422, '请填写预期结果')
                candidate, issue = suggest_purpose_steps(
                    authoring_gateway, base, card, instruction=body.instruction, available=available,
                    computer_capabilities=capabilities, record_model_call=record_planning_model,
                    record_response_shape=record_response_shape, record_alternative=record_alternative,
                    catalog=catalog, catalog_tools=body.catalog_tools,
                )
                proposal = (base.model_copy(update={'nodes': tuple(candidate if node.id == card.id else node
                                                                   for node in base.nodes)}) if candidate else None)
            else:
                if (base and base.nodes) or len(body.instruction.strip()) < 2:
                    raise HTTPException(422, '请在空画布上填写要完成的工作')
                proposal, issue = suggest_purpose_draft(authoring_gateway, body.instruction, available,
                                                        record_model_call=record_planning_model,
                                                        record_response_shape=record_response_shape, record_alternative=record_alternative,
                                                        catalog=catalog, catalog_tools=body.catalog_tools)
            if issue and issue.code == 'invalid_candidate':
                outcome = 'validation_failed'
            elif response_shape == 'empty':
                outcome = 'model_returned_null'
            else:
                outcome = 'candidate_completed' if proposal is not None else 'candidate_blocked'
            if issue:
                # These codes are assigned by the planner's host-side checks. Its text and locations are omitted.
                stage = issue.stage or ('parameters' if outcome == 'candidate_blocked' else 'response')
                rule = issue.rule or {
                    'no_plan': 'NO_REASON', 'missing_material': 'INPUT_UNBOUND',
                    'unsupported_capability': 'OUTPUT_UNAVAILABLE',
                }.get(issue.code)
            with workspace_write_lock():
                current = verify_selection(selected.reference if selected else None, version)
                reference = current.reference if current else None
                suggestion_id = (workflow_identities.remember_purpose_suggestion(
                    body.workflow_file, proposal, version=version, node_id=body.node_id or None) if proposal else None)
                alternative = None
                if full_candidate is not None and proposal is not None:
                    full = (base.model_copy(update={'nodes': tuple(full_candidate if node.id == body.node_id else node
                                                                  for node in base.nodes)})
                            if body.node_id else full_candidate)
                    full_id = workflow_identities.remember_purpose_suggestion(
                        body.workflow_file, full, version=version, node_id=body.node_id or None)
                    alternative = PurposeRouteAlternative(workflow=full, suggestion_id=full_id, steps=optional_steps)
            return PurposeAuthoringResult(workflow=proposal, workflow_file=reference, version=version,
                                          suggestion_id=suggestion_id, node_id=body.node_id, issue=issue,
                                          alternative=alternative)
        except (WorkflowInvalid, Denied) as error:
            raise problem(422, error) from None
        except (PlanningFailed, ModelError) as error:
            rule = failure_for(error)['code']
            diagnostic = error.diagnostic if isinstance(error, ModelError) else None
            stage = diagnostic.stage if diagnostic and diagnostic.stage in {'connect', 'request', 'response'} else 'request'
            outcome = 'model_request_failed'
            status = {'MODEL_TIMEOUT': 504, 'MODEL_SERVICE_UNAVAILABLE': 503}.get(rule, 502)
            raise problem(status, error) from None
        finally:
            try:
                if gateway_result is not None:
                    # Keep gateway completion and candidate validation independently observable.
                    if outcome is None and gateway_result != 'completed':
                        outcome, stage, rule = 'model_request_failed', 'request', 'MODEL_FAILED'
                    if outcome is not None:
                        append_planning_outcome(planning_metrics_path, request_id, project_id=planning_project_id,
                                                mode=mode, result=outcome, response_shape=response_shape,
                                                issue_code=issue.code if issue else None, stage=stage, rule=rule)
            finally:
                planning_lock.release()

    from flowcraft.workflows.deliveries import DeliveryStore, deliveries_router
    deliveries = DeliveryStore(runs_root, policy.root)
    app.include_router(deliveries_router(deliveries, session_token, problem))

    def get_job(run_id):
        if run_id in jobs:
            return jobs[run_id]
        run_dir = runs_root / str(uuid.UUID(run_id))
        try:
            try:
                manifest, spec = saved_run(run_dir)
            except WorkflowInvalid as error:
                if getattr(error, 'user_failure_code', None) != 'WORKFLOW_VERSION_RETIRED':
                    raise
                manifest = json.loads((run_dir / 'manifest.json').read_text(encoding='utf-8'))
                if (manifest['run_id'] != run_id or Path(manifest['workspace']).resolve() != policy.root
                        or sha256((run_dir / 'workflow.json').read_bytes()).hexdigest() != manifest['version']):
                    raise HTTPException(404, '未找到有效的持久化执行记录')
                job = json.loads((run_dir / 'report.json').read_text(encoding='utf-8'))
                if not report_matches_manifest(job, manifest):
                    raise HTTPException(404, '运行报告与冻结清单不一致')
                job.pop('workflow', None)
                job.update(format_retired=True, failure=failure_for(code='WORKFLOW_VERSION_RETIRED'))
                return job
            if Path(manifest['workspace']).resolve() != policy.root:
                raise HTTPException(404, '该运行不属于当前工作目录')
            job = workflow_status(run_dir)
            if not report_matches_manifest(job, manifest):
                raise HTTPException(404, '运行报告与冻结清单不一致')
            if job['status'] in {'QUEUED', 'RUNNING','CANCELLING','INTERRUPTED'}:
                if has_live_executor(run_dir):
                    if job['status'] != 'CANCELLING':
                        job['status'] = 'RUNNING'
                else:
                    job['status'] = 'NEEDS_REVIEW' if requires_workflow_route_review(run_dir, spec) else 'INTERRUPTED'
            if (job['status'] not in {'RUNNING', 'PAUSING', 'CANCELLING', 'NEEDS_REVIEW'} and (run_dir/'runtime.sqlite3').is_file()
                    and RuntimeControl(run_dir, create=False).setting('cancelled')):
                job['status']='CANCELLED'
            for key in ('workflow_id', 'workflow_file', 'editing'):
                if key in manifest:
                    job[key] = manifest[key]
            job['workflow'] = spec.model_dump(mode='json')
            authored = None
            if 'purpose_workflow' in manifest:
                authored = read_purpose_snapshot(run_dir, manifest, spec)
                job['purpose_document'] = authored.model_dump(mode='json')
            elif purpose_mode:
                job['format_retired'] = True
            if job.get('editing'):
                try:
                    layout_path = run_dir / 'canvas-layout.json'
                    with layout_path.open('rb') as stream:
                        layout = CanvasLayout.model_validate_json(stream.read(16385)).model_dump(mode='json')
                    if job.get('workflow_file') or json_digest(layout) == job['editing'].get('layout_version'):
                        job['editing_layout'] = checked_layout(layout, authored or spec).model_dump(mode='json')
                except (OSError, ValueError):
                    pass  # Historical runs without a readable layout can still be viewed.
            if authored is not None:
                from flowcraft.workflows.paused_edit import project_edited_run
                project_edited_run(run_dir, job)
            job['events'] = saved_execution_routes(run_dir, {node['id'] for node in job['workflow']['nodes']})
            return job
        except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error):
            raise HTTPException(404, '未找到有效的持久化执行记录') from None

    def ensure_idle():
        if any(j['status'] in EXECUTING_RUN_STATES for j in jobs.values()):
            raise HTTPException(409, '当前已有工作流在执行')

    def require_current_run(job):
        if job.get('format_retired'):
            raise problem(409, tagged(Conflict('Run uses a retired workflow format'), 'WORKFLOW_VERSION_RETIRED'),
                          '此运行属于已退役格式，请用原版本核对待决效果。')

    def execute(run_id, spec, *, resume=False, paused_resume=False, checkpoint_id=None, retry_unsent_model=False,
                retry_unknown_model=None, expected_model_calls=None, plan_choice=None, plan_revision=None):
        def on_event(kind, **details):
            with lock:
                job = jobs[run_id]
                if kind == 'node_checkpoint':
                    job['outputs'][details['node']] = details['output']
                    return
                job['events'].append({'kind': kind, **details})
                if kind == 'run_resumed' and job['status'] == 'QUEUED':
                    job['status'] = 'RUNNING'
                    job.pop('paused_before', None)
                    job.pop('edit_waits_for_review', None)
                if kind == 'plan_revised':
                    revision = details['revision']
                    job['schedule'] = details['schedule']
                    for step in revision['added_steps']:
                        job['nodes'].setdefault(step, 'PENDING')
                    history = job.setdefault('plan_revisions', [])
                    if all(item['revision'] != revision['revision'] for item in history):
                        history.append(revision)
                    job.pop('plan_decision', None)
                if kind == 'plan_decision':
                    job['plan_decision'] = details['decision']
                node_id = details.get('node')
                if node_id:
                    state = {'node_started': 'RUNNING', 'node_completed': 'SUCCEEDED', 'node_failed': 'FAILED',
                             'dispatch_review_required': 'WAITING_CHOICE'}.get(kind)
                    if state:
                        job['nodes'][node_id]=state
                        job.pop('content_model_progress', None)
                    if kind == 'node_completed' and details.get('reused_from'):
                        job.setdefault('reused_outputs', {})[node_id] = details['reused_from']
                    if kind=='node_failed' and details.get('failure'):job['failure']=details['failure']
                if kind=='desktop_progress':
                    job['current_action']={**details,'node':node_id}
                if kind == 'content_model_progress':
                    job['content_model_progress'] = details['phase']
                if kind == 'browser_collection_progress':
                    collection = job.setdefault('browser_collection_progress', {}).setdefault(node_id, {})
                    collection.update({key: details[key] for key in ('collected', 'limit', 'landed_url', 'last_observed',
                                      'search_offered', 'search_filled', 'search_submitted_url', 'search_result_url',
                                      'search_detail', 'network') if key in details})
        with lock:
            job = jobs[run_id]
            if job['status'] == 'CANCELLED':
                return
            if job['status'] == 'QUEUED' and not paused_resume:
                job['status'] = 'RUNNING'
            job.pop('content_model_progress', None)
        try:
            capabilities = current_capabilities()
            if resume:
                report, _ = resume_workflow(runs_root / run_id, expected_version=jobs[run_id]['version'],
                                            expected_checkpoint=checkpoint_id, event_callback=on_event,
                                            gateway=execution_gateway,background_factory=background_factory,
                                            artifact_tasks=artifact_tasks, goal_environments=goal_environments,
                                            computer_capabilities=capabilities, content_gateway=content_gateway,
                                            browser_collection=browser_collection,
                                            retry_unsent_model=retry_unsent_model, retry_unknown_model=retry_unknown_model,
                                            expected_model_calls=expected_model_calls,
                                            **({'plan_choice': plan_choice, 'expected_plan_revision': plan_revision}
                                               if plan_choice is not None else {}))
                # Resume preserves trusted run options and persisted budgets.
            else:
                report, _ = run_workflow(spec, policy.root, runs_root, run_id=run_id, event_callback=on_event,
                                         gateway=execution_gateway,background_factory=background_factory,prepared=True,
                                         artifact_tasks=artifact_tasks, goal_environments=goal_environments,
                                         computer_capabilities=capabilities, content_gateway=content_gateway,
                                         browser_collection=browser_collection)
            with lock:
                if report['status'] == 'PAUSED':
                    # Read the durable state on the next request, including any cancellation that raced with this pause.
                    jobs.pop(run_id, None)
                    return
                jobs[run_id].pop('edit_waits_for_review', None)
                jobs[run_id].pop('goal_review', None)
                current_action=jobs[run_id].get('current_action')
                if 'plan_decision' not in report:
                    jobs[run_id].pop('plan_decision', None)
                jobs[run_id].update(report)
                if current_action:
                    jobs[run_id]['current_action']=current_action
        except Exception as error:
            with lock:
                if paused_resume:
                    # The worker may have failed before claiming the paused checkpoint.
                    jobs.pop(run_id, None)
                    try:
                        persisted = get_job(run_id)
                    except HTTPException:
                        return
                    if persisted['status'] == 'PAUSED':
                        persisted.update(failure=failure_for(error), error_type=type(error).__name__)
                        jobs[run_id] = persisted
                    return
                jobs[run_id]['status'] = ('NEEDS_REVIEW' if isinstance(error, ReplayBlocked) else
                                          'CANCELLED' if isinstance(error,RunCancelled) else
                                          'BUDGET_EXCEEDED' if isinstance(error,BudgetExceeded) else
                                          'CONFLICT' if isinstance(error, Conflict) else
                                          'REJECTED' if isinstance(error, Denied) else 'FAILED')
                jobs[run_id]['error_type'] = type(error).__name__
                jobs[run_id]['failure']=failure_for(error)
                jobs[run_id]['pending_approval'] = None
                if (runs_root / run_id / 'report.json').is_file():
                    write_json(runs_root / run_id / 'report.json', jobs[run_id])

    @app.post('/api/runs', status_code=202)
    def run(body: RunRequest):
        request_id = str(body.request_id)
        payload = {**body.model_dump(mode='json', exclude_unset=True), 'workspace': str(policy.root)}
        with workspace_write_lock():
            existing = requests.lookup('start', request_id, payload)
            if existing:
                if not all((runs_root / existing / name).is_file() for name in ('manifest.json', 'workflow.json', 'report.json')):
                    raise HTTPException(409, '启动请求已记录，但运行准备未完成；请核对记录')
                return {'run_id': existing, 'version': get_job(existing)['version']}
            selected = bound_workflow(body.workflow_file)
            authored = selected.document.workflow
            if authored.digest != body.version:
                raise HTTPException(409, '图已变更，请重新校验后执行')
            capabilities = current_capabilities()
            validated, compiled = checked(authored, capabilities)
            if body.review_plan_changes and not compiled:
                raise HTTPException(422, '只有当前工作流格式支持计划变更确认')
            if body.pause_before and (not compiled or authored.schema_version != 5
                                      or len(set(body.pause_before)) != len(body.pause_before)
                                      or not set(body.pause_before).issubset(validated.order)):
                raise HTTPException(422, '暂停位置已改变，请重新查看计划并选择有效步骤。')
            if active_run(str(selected.reference.workflow_id)):
                raise workflow_locked()
            ensure_idle()
            has_goal = any(isinstance(node, GoalNodeSpec) for node in validated.spec.nodes)
            needs_browser = uses_public_browser(validated.spec)
            if body.browser_site_policy is not None and (
                    not needs_browser or body.browser_site_policy != PUBLIC_SITE_POLICY_VERSION):
                raise problem(409, tagged(Conflict('Revalidate the public site grant'), 'PUBLIC_WEB_AUTHORIZATION'))
            if compiled and bool(compiled.computer_steps) != body.computer_authorized:
                raise HTTPException(403, '请确认本次运行绑定的后台应用操作')
            if needs_browser and not body.browser_authorized:
                raise problem(403, tagged(Denied('The operator must approve public page access'), 'PUBLIC_WEB_AUTHORIZATION'))
            collection_steps = browser_collection_steps(validated.spec)
            if collection_steps and body.browser_collection_model != browser_collection.binding()['model']:
                raise problem(403, tagged(Denied('The operator must approve this browser collection model'),
                                          'BROWSER_COLLECTION_AUTHORIZATION'))
            if collection_steps and not browser_collection.configured:
                raise problem(422, ModelError('The computer model gateway is not configured'))
            selected_collection = browser_collection
            if collection_steps:
                default = 'isolated_fixture' if browser_collection.fixtures is not None else 'public_snapshot'
                mode = body.browser_collection_mode or default
                grant = collection_authorization(browser_collection, validated, collection_steps)
                if mode not in grant['available_modes'] or body.browser_collection_policy != browser_collection.select(mode).binding().get('policy'):
                    raise problem(403, tagged(Denied('The operator must approve an available browser collection mode'),
                                              'BROWSER_COLLECTION_AUTHORIZATION'))
                selected_collection = browser_collection.select(mode)
            elif body.browser_collection_mode is not None or body.browser_collection_policy is not None:
                raise problem(403, tagged(Denied('This workflow has no browser collection step'),
                                          'BROWSER_COLLECTION_AUTHORIZATION'))
            content_authorized = body.allow_model_content
            if content_steps := content_step_ids(validated.spec):
                content_grant = content_authorization_description(validated, content_steps)
                if needs_browser and body.browser_authorized and describes_only_web_content(validated):
                    content_authorized = True
                local_only = content_grant.get('optional') and not content_authorized
                if local_only and (body.content_model is not None or body.content_scope is not None):
                    raise problem(403, tagged(Denied('A local run cannot carry a model grant'),
                                               'MODEL_CONTENT_AUTHORIZATION'))
                if not local_only and (not content_authorized or body.content_model != content_grant['model']
                                       or body.content_scope != content_grant.get('scope')):
                    raise problem(403, tagged(Denied('The operator must approve this OpenAI content model'),
                                              'MODEL_CONTENT_AUTHORIZATION'))
                if not local_only and not content_gateway.settings.api_key:
                    raise problem(422, ModelError('The content model gateway is not configured'))
            authorization = body.goal_authorization
            if has_goal and (authorization is None or not authorization.model):
                raise problem(422, tagged(Denied('Model processing must be explicitly approved'), 'GOAL_MODEL_AUTHORIZATION'))
            if authorization is not None and not has_goal:
                raise HTTPException(422, '目标运行授权只用于包含目标节点的工作流')
            if authorization is not None:
                try:
                    authorization = validate_goal_authorization(authorization, policy)
                except (WorkflowInvalid, Denied, ValueError) as error:
                    raise problem(422, error) from None
            options = body.options
            if (artifact_budget is not None and 'budget' not in options.model_fields_set
                    and any(isinstance(node, NodeSpec) and node.tool == BACKGROUND_ARTIFACT for node in validated.spec.nodes)):
                options = options.model_copy(update={'budget': artifact_budget})
            elif has_goal and 'budget' not in options.model_fields_set:
                options = options.model_copy(update={'budget': DEFAULT_GOAL_BUDGET})
            suggestion_id, original = workflow_identities.candidate(selected)
            snapshot = {
                'workflow_file': {
                    **selected.reference.model_dump(mode='json'), 'filename': selected.document.filename,
                },
                'version': validated.spec.digest,
                'layout': selected.document.layout.model_dump(mode='json'),
                'source': 'ai' if suggestion_id else 'manual',
                'metrics': {**body.metrics.model_dump(), 'timing_source': 'browser_active_estimate'},
            }
            if original is not None:
                snapshot.update(suggestion_id=suggestion_id, candidate=original, candidate_version=json_digest(original))
            run_id, fresh = requests.bind('start', request_id, payload)
            if not fresh:
                return {'run_id': run_id, 'version': body.version}
            try:
                prepare_workflow(authored if compiled else validated.spec, policy.root, runs_root, run_id=run_id, options=options,
                                 review_plan_changes=body.review_plan_changes,
                                 pause_before=body.pause_before,
                                 exact_browser_host=body.browser_site_policy is None,
                                 editor_snapshot=snapshot, artifact_tasks=artifact_tasks,
                                 goal_authorization=authorization, browser_authorized=body.browser_authorized,
                                 computer_authorized=body.computer_authorized,
                                 computer_capabilities=capabilities,
                                 content_authorized=content_authorized, content_gateway=content_gateway,
                                 browser_collection=selected_collection, browser_collection_authorized=bool(collection_steps))
            except (Conflict, Denied, FileNotFoundError) as error:
                raise problem(409, error) from None
            report = json.loads((runs_root / run_id / 'report.json').read_text(encoding='utf-8'))
            jobs[run_id] = {**report, 'workflow': validated.spec.model_dump(mode='json'), 'events': [],
                           'editing_layout': snapshot['layout']}
            if compiled:
                jobs[run_id]['purpose_document'] = authored.model_dump(mode='json')
            pool.submit(execute, run_id, authored if compiled else validated.spec)
        return {'run_id': run_id, 'version': validated.spec.digest}

    def unconfirmed_content_step(job, control=None):
        if job['status'] != 'NEEDS_REVIEW' or job.get('format_retired') or 'content_processing' not in job:
            return None
        if control is None:
            directory = runs_root / job['run_id']
            if not (directory / 'runtime.sqlite3').is_file():
                return None
            control = RuntimeControl(directory, create=False)
        return next((node['id'] for node in job['workflow']['nodes']
                     if node.get('tool') == CONTENT_PROCESS and job['nodes'].get(node['id']) == 'NEEDS_REVIEW'
                     and control.has_unconfirmed_model_request(node['id'])), None)

    def model_steps_with_current_grant(job, control):
        binding = job.get('content_processing') or {}
        settings = getattr(content_gateway, 'settings', None)
        if (not job.get('format_retired') and control is not None and bool(getattr(settings, 'api_key', None))
                and getattr(settings, 'model', None) == binding.get('model')):
            return binding.get('steps', ())
        return ()

    def can_continue_model(job, control):
        steps = model_steps_with_current_grant(job, control)
        return job['status'] == 'FAILED' and steps and resumable_unsent_model(job, control, steps) is not None

    def can_retry_unknown_model(job, control):
        steps = model_steps_with_current_grant(job, control)
        return job['status'] == 'NEEDS_REVIEW' and steps and resumable_unknown_model(job, control, steps) is not None

    @app.get('/api/runs/{run_id}')
    def status(run_id: uuid.UUID, request: Request,
               known_preview: Annotated[str | None, Header(alias='X-FlowCraft-Preview-Cursor', max_length=64)] = None):
        with lock:
            job = get_job(str(run_id))
            if (job.get('goal_authorization') is not None or job.get('purpose_document')) and not secrets.compare_digest(
                    request.headers.get('x-flowcraft-session', ''), session_token):
                raise HTTPException(403, '查看目标运行结果需要当前本地操作者会话')
            directory=runs_root/str(run_id)
            live = None
            if (job['status'] in {'RUNNING', 'PAUSING'} and (directory / 'artifact-handoffs').is_dir()
                    and secrets.compare_digest(request.headers.get('x-flowcraft-session',''),session_token)):
                from flowcraft.computer.task_service import BASE
                from flowcraft.computer.artifact_task import live_approval
                live = live_approval(directory, BASE)
            control = None
            if job.get('format_retired'):
                job['runtime'] = {**(job.get('runtime') or {}), 'execution':'legacy'}
            elif (directory/'runtime.sqlite3').exists():
                control = RuntimeControl(directory, create=False)
                job['runtime'] = control.summary()
            elif isinstance(job.get('runtime'), dict):
                job['runtime']={**job['runtime'],'execution':'legacy'}
            from flowcraft.artifacts.preview_frames import latest_preview
            response = {**job, 'live_approval': live}
            if response.get('workflow') and response.get('plan_revisions'):
                from flowcraft.workflows.replanning.column_routes import project_column_revisions
                response['plan_revisions'] = project_column_revisions(response['workflow'], response['plan_revisions'])
            if response.get('browser_collection_progress'):
                from flowcraft.workflows.web_collection import partial_sample_available
                response['partial_sample_nodes'] = [
                    node['id'] for node in (response.get('workflow') or {}).get('nodes', [])
                    if node.get('tool') == 'browser.collect' and partial_sample_available(response, node['id'])
                ]
            try:
                if known_preview is None:
                    response['desktop_preview'] = latest_preview(directory)
                else:
                    from flowcraft.artifacts.preview_frames import preview_update
                    frame, cursor = preview_update(directory, known_preview)
                    response['preview_cursor'] = cursor
                    if cursor and cursor == known_preview:
                        response.pop('desktop_preview', None)
                        response['preview_unchanged'] = True
                    else:
                        response['desktop_preview'] = frame
            except (ValueError,OSError):
                response['desktop_preview'] = None
            if job['status'] in EXECUTING_RUN_STATES:
                response.pop('plan_decision', None)
                # Keep the recovery report intact until the attempt settles, but don't display its old failure as live progress.
                stopped_states = {'FAILED', 'NEEDS_REVIEW', 'CONFLICT', 'REJECTED', 'BUDGET_EXCEEDED', 'CANCELLED'}
                response.update(failure=None, error_type=None, nodes={
                    node: 'PENDING' if state in stopped_states else state for node, state in job['nodes'].items()
                })
            if job['status'] != 'PAUSED':
                response.pop('goal_review', None)
            if job['status'] not in {'RUNNING', 'PAUSING'}:
                response.pop('content_model_progress', None)
            response.pop('review', None)
            response.pop('can_continue_model', None)
            response.pop('can_retry_unknown_model', None)
            if job['status'] not in {'FAILED', 'NEEDS_REVIEW'}:
                response.pop('model_failure', None)
            if node_id := unconfirmed_content_step(job, control):
                response['review'] = {'kind': 'content_request_unconfirmed', 'node_id': node_id}
            if can_continue_model(job, control):
                response['can_continue_model'] = True
            if can_retry_unknown_model(job, control):
                response['can_retry_unknown_model'] = True
            if frozen := response.pop('purpose_workflow', None):
                if frozen.get('review_plan_changes'):
                    response['review_plan_changes'] = True
                response['purpose_trace'] = frozen['trace']
                response['purpose_progress'] = purpose_progress(frozen['trace'], response)
                if 'requirements' in frozen:
                    state = None
                    if response['status'] == 'SUCCEEDED' and response.get('delivery_archive'):
                        try:
                            state = deliveries.snapshot(str(run_id))['state']
                        except (Conflict, Denied, OSError, ValueError, sqlite3.Error):
                            state = 'unavailable'
                    response['task_progress'] = task_progress(frozen['requirements'], response, archive_state=state)
                if 'agents' in frozen:
                    response['agent_contracts'] = frozen['agents']
                    response['business_agents'] = agent_progress(frozen, response, control=control)
                response['authored_version'] = frozen['version']
            return json.loads(json.dumps(response))

    @app.get('/api/runs/{run_id}/preview/{frame_id}')
    def preview(run_id:uuid.UUID,frame_id:uuid.UUID,request:Request):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session',''),session_token):
            raise HTTPException(403,'预览需要当前本地操作者会话')
        with lock:
            get_job(str(run_id))  # Includes the server's fixed-workspace check.
            directory=runs_root/str(run_id)
        from flowcraft.artifacts.preview_frames import read_frame
        try:
            raw=read_frame(directory,str(frame_id))
        except FileNotFoundError:
            raise HTTPException(404,'预览帧尚未生成或已不可用') from None
        except (ValueError,OSError):
            raise HTTPException(409,'预览帧校验失败，无法显示') from None
        return Response(raw,media_type='image/png')

    def evidence_job(run_id):
        with lock:
            job = get_job(run_id)
            return {**job, 'nodes': job['nodes'].copy()}

    from flowcraft.web.background_evidence import attach_workflow_evidence
    attach_workflow_evidence(app, runs_root, policy, session_token, evidence_job)
    from flowcraft.web.browser_history import attach_browser_history
    attach_browser_history(app, runs_root, policy.root, session_token)

    @app.post('/api/runs/{run_id}/pause', status_code=202)
    def pause(run_id: uuid.UUID, body: PauseRequest):
        run_id = str(run_id)
        with workspace_write_lock():
            job = get_job(run_id)
            require_current_run(job)
            if job['version'] != body.version:
                raise HTTPException(409, '运行版本已改变')
            try:
                report = pause_workflow(runs_root / run_id, expected_version=body.version, request_id=str(body.request_id))
            except (Conflict, Denied) as error:
                raise problem(409, error) from None
            if report['status'] == 'PAUSING' and run_id in jobs:
                job['status'] = 'PAUSING'
            return {'run_id': run_id, 'status': report['status']}

    def paused_edit_inputs(body):
        capabilities = current_capabilities()
        if model_budget:
            checked(body.workflow, capabilities)
        return dict(expected_version=body.version, expected_checkpoint=body.checkpoint_id,
                    workflow=body.workflow, layout=body.layout, computer_capabilities=capabilities)

    def paused_edit_problem(error):
        # PausedEditConflict carries a fixed, operator-facing message.
        detail = str(error)
        exception = problem(409, error, detail)
        exception.failure.update(title='暂时无法修改运行计划', message=detail,
                                 next_step='核对当前暂停位置和已完成步骤。')
        return exception

    @app.post('/api/runs/{run_id}/paused-edit/preview')
    def preview_paused_workflow(run_id: uuid.UUID, body: PausedEditPreviewRequest):
        from flowcraft.workflows.paused_edit import PausedEditConflict, preview_paused_edit

        run_id = str(run_id)
        with workspace_write_lock():
            job = get_job(run_id)
            require_current_run(job)
            if job['status'] != 'PAUSED':
                raise HTTPException(409, '请在运行到达暂停检查点后编辑。')
            try:
                return preview_paused_edit(runs_root / run_id, **paused_edit_inputs(body))
            except PausedEditConflict as error:
                raise paused_edit_problem(error) from None
            except (Conflict, Denied, ReplayBlocked) as error:
                raise problem(409, error) from None
            except WorkflowInvalid as error:
                raise problem(422, error, workflow=body.workflow) from None

    @app.post('/api/runs/{run_id}/paused-edit/suggest')
    def suggest_paused_workflow(run_id: uuid.UUID, body: PausedSuggestionRequest):
        """Propose a scoped edit. Only the existing preview/commit path may adopt it."""
        from flowcraft.workflows.paused_edit import PausedEditConflict, preview_paused_edit
        from flowcraft.workflows.purpose.paused_planning import (
            SuggestionUnavailable, selected_operation, suggest_local_change, offline_change,
        )

        run_id, request_id = str(run_id), str(body.request_id)
        directory = runs_root / run_id
        instruction = body.instruction.strip()
        if not instruction or not purpose_mode:
            raise HTTPException(422, '请先选中节点并说明要修改什么。')

        def require_pause():
            job = get_job(run_id)
            require_current_run(job)
            if (job['status'] != 'PAUSED' or job['version'] != body.version
                    or job.get('checkpoint_id') != body.checkpoint_id):
                raise PausedEditConflict('运行已经改变，请回到最新的暂停位置再修改。')

        def record(receipt):
            append_model_call(planning_metrics_path, request_id, receipt)

        if not planning_lock.acquire(blocking=False):
            raise HTTPException(409, '已有规划请求正在处理')
        outcome = None
        try:
            with workspace_write_lock():
                require_pause()
                node = selected_operation(body.workflow, body.node_id)
                inputs = paused_edit_inputs(body)
                # Validate the draft, including any earlier manual edits, before a model call.
                baseline = preview_paused_edit(directory, **inputs)
                if body.local_only:
                    candidate = offline_change(body.workflow, node, instruction)
                    preview = preview_paused_edit(directory, **{**inputs, 'workflow': candidate})
                    return {'workflow': candidate.model_dump(mode='json'),
                            'layout': checked_layout(body.layout, candidate).model_dump(mode='json'),
                            'preview': preview, 'previous_changes': baseline['changes']}
                if not planner_configured:
                    raise problem(422, ModelError('Planner is not configured'))
                capabilities = inputs['computer_capabilities']
                grouped = isinstance(node, PurposeNodeSpec)
                available = current_operations(capabilities) if grouped else None
                catalog = planning_catalog(capabilities) if grouped else None
                # Reserve the attempt before dispatch. Only the digest is persisted.
                _, fresh = requests.bind('paused-suggestion', request_id, {
                    'run_id': run_id, 'draft': baseline['preview_digest'],
                    'node': body.node_id, 'instruction': instruction,
                }, run_id)
                if not fresh:
                    raise PausedEditConflict('此建议请求已提交，未重复调用模型。请核对当前草稿。')
            # Do not hold a workspace, run or executor lock while awaiting the planner.
            outcome = 'model_request_failed'
            candidate = suggest_local_change(
                authoring_gateway, body.workflow, node, instruction=instruction,
                available=available, capabilities=capabilities, catalog=catalog, record=record)
            outcome = 'validation_failed'
            with workspace_write_lock():
                require_pause()
                layout = checked_layout(body.layout, candidate)
                capabilities = current_capabilities()
                if model_budget:
                    checked(candidate, capabilities)
                preview = preview_paused_edit(directory, **{
                    **inputs, 'workflow': candidate, 'layout': layout, 'computer_capabilities': capabilities,
                })
                if not preview['changes']:
                    raise SuggestionUnavailable('本次建议没有改变可执行步骤，请更具体地说明要求。')
            outcome = 'candidate_completed'
            return {'workflow': candidate.model_dump(mode='json'), 'layout': layout.model_dump(mode='json'),
                    'preview': preview, 'previous_changes': baseline['changes']}
        except SuggestionUnavailable as error:
            if outcome:
                outcome = 'candidate_blocked'
            exception = problem(422, error)
            exception.failure.update(title='未生成可用的修改', message=str(error),
                                     next_step='原运行仍保持暂停，可以修改要求或手动编辑。')
            raise exception from None
        except PausedEditConflict as error:
            raise paused_edit_problem(error) from None
        except (Conflict, Denied, ReplayBlocked) as error:
            raise problem(409, error) from None
        except (WorkflowInvalid, ValueError) as error:
            raise problem(422, error) from None
        except (PlanningFailed, ModelError) as error:
            code = failure_for(error)['code']
            status = {'MODEL_TIMEOUT': 504, 'MODEL_SERVICE_UNAVAILABLE': 503}.get(code, 502)
            raise problem(status, error) from None
        finally:
            try:
                if outcome:
                    append_planning_outcome(planning_metrics_path, request_id, project_id=planning_project_id,
                                            mode='paused_edit', result=outcome)
            finally:
                planning_lock.release()

    @app.post('/api/runs/{run_id}/paused-edit')
    def commit_paused_workflow(run_id: uuid.UUID, body: PausedEditRequest):
        from flowcraft.workflows.paused_edit import PausedEditConflict, edit_paused_workflow

        run_id, request_id = str(run_id), str(body.request_id)
        payload = {'run_id': run_id, **body.model_dump(mode='json', exclude={'request_id'})}
        with workspace_write_lock():
            job = get_job(run_id)
            require_current_run(job)
            try:
                previous = requests.lookup('paused-edit', request_id, payload)
                if not previous and job['status'] in EXECUTING_RUN_STATES:
                    raise HTTPException(409, '请在运行到达暂停检查点后编辑。')
                report = edit_paused_workflow(runs_root / run_id, **paused_edit_inputs(body),
                                              request_id=request_id, preview_digest=body.preview_digest)
                if job['status'] == 'PAUSED':
                    jobs.pop(run_id, None)
                requests.bind('paused-edit', request_id, payload, run_id)
                return report
            except PausedEditConflict as error:
                raise paused_edit_problem(error) from None
            except (Conflict, Denied, ReplayBlocked) as error:
                raise problem(409, error) from None
            except WorkflowInvalid as error:
                raise problem(422, error, workflow=body.workflow) from None

    @app.post('/api/runs/{run_id}/cancel')
    def cancel(run_id:uuid.UUID,body:CancelRequest):
        with workspace_write_lock():
            job=get_job(str(run_id))
            require_current_run(job)
            if job['version']!=body.version:
                raise HTTPException(409,'运行版本已改变')
            try:
                report=cancel_workflow(runs_root/str(run_id))
            except Conflict as error:
                raise problem(409,error) from None
            if report['status'] == 'CANCELLING':
                job['status'] = 'CANCELLING'
            else:
                job.update(report)
            return {'run_id':str(run_id),'status':job['status'],
                    'cancel_requested':bool(report.get('runtime',{}).get('cancel_requested'))}

    @app.get('/api/runs')
    def history(workflow_id: uuid.UUID | None = None):
        with lock:
            candidates = sorted(
                workspace_manifests(runs_root, policy.root, workflow_id=str(workflow_id) if workflow_id else None),
                key=lambda item: str(item[1].get('started_utc', '')),
                reverse=True,
            )
            result = []
            for directory, manifest in candidates:
                try:
                    job = get_job(directory.name)
                except HTTPException:
                    continue
                if not report_matches_manifest(job, manifest):
                    continue
                entry = {
                    **{key: job.get(key) for key in ('run_id', 'status', 'version', 'started_utc', 'format_retired',
                                                     'workflow_id', 'workflow_file')},
                    'workflow_name': job.get('workflow', {}).get('name'),
                }
                if not job.get('format_retired') and job['status'] in {'FAILED', 'NEEDS_REVIEW'}:
                    if diagnostic := job.get('model_failure'):
                        entry['model_failure_kind'] = diagnostic['kind']
                    elif unconfirmed_content_step(job):
                        entry['model_failure_kind'] = 'outcome_unknown'
                if 'model_failure_kind' not in entry and (kind := history_review_kind(job)):
                    entry['review_kind'] = kind
                result.append(entry)
            return result

    @app.post('/api/runs/{run_id}/approval', status_code=202)
    def approval(run_id: uuid.UUID, body: ApprovalRequest):
        run_id = str(run_id)
        with workspace_write_lock():
            job = get_job(run_id)
            require_current_run(job)
            payload = (run_id, body.version, body.action_digest, body.allowed)
            try:
                previous=requests.lookup('approval',str(body.decision_id),payload)
            except Conflict as error:
                raise HTTPException(409,str(error)) from None
            if previous:
                return {'run_id':previous}
            ensure_idle()
            if body.allowed and (workflow_id := job.get('workflow_id')) and active_run(workflow_id, exclude=run_id):
                raise workflow_locked()
            try:
                decide_workflow(runs_root / run_id, version=body.version, action_digest=body.action_digest,
                                allowed=body.allowed, decision_id=str(body.decision_id))
            except (Conflict, Denied) as error:
                raise problem(409,error,str(error)) from None
            requests.bind('approval',str(body.decision_id),payload,run_id)
            if body.allowed:
                job['status'] = 'QUEUED'
                jobs[run_id] = job
                pool.submit(execute, run_id, None, resume=True)
            else:
                report = json.loads((runs_root / run_id / 'report.json').read_text(encoding='utf-8'))
                job.update(report)
            return {'run_id': run_id}

    @app.post('/api/runs/{run_id}/background/approval', status_code=202)
    def background_approval(run_id: uuid.UUID, body: BackgroundApprovalRequest):
        from flowcraft.computer.task_service import BASE
        from flowcraft.computer.artifact_task import decide_live_approval

        with lock:
            job = get_job(str(run_id))
            require_current_run(job)
            if job['status'] not in {'RUNNING', 'PAUSING'} or job['version'] != body.version:
                raise HTTPException(409, '原后台界面会话已结束或工作流版本已改变')
            try:
                decide_live_approval(runs_root / str(run_id), BASE, body.model_dump(mode='json'))
            except (Conflict, Denied, OSError, ValueError, KeyError) as error:
                raise problem(409, error, '原后台操作已失效或已确认') from None
            return {'run_id': str(run_id)}

    @app.post('/api/runs/{run_id}/resume', status_code=202)
    def resume(run_id: uuid.UUID, body: ResumeRequest):
        if (body.plan_choice is None) != (body.plan_revision is None):
            raise HTTPException(422, '选择调整方式时需要绑定当前计划修订')
        if body.plan_choice is not None and (body.retry_unsent_model or body.retry_unknown_model):
            raise HTTPException(422, '请分别提交计划选择和模型恢复请求')
        if body.retry_unsent_model and body.retry_unknown_model:
            raise HTTPException(422, '请选择一种模型恢复方式')
        if body.retry_unknown_model != (body.expected_model_calls is not None):
            raise HTTPException(422, '重新生成时需要绑定当前停止的模型请求')
        run_id = str(run_id)
        with workspace_write_lock():
            job = get_job(run_id)
            require_current_run(job)
            saved_payload={'run_id':run_id,'version':body.version,'checkpoint':body.checkpoint_id}
            if body.plan_choice is not None:
                saved_payload.update(plan_choice=body.plan_choice, plan_revision=body.plan_revision)
            if body.retry_unsent_model:
                saved_payload['retry_unsent_model'] = True
            if body.retry_unknown_model:
                saved_payload['retry_unknown_model'] = True
                saved_payload['expected_model_calls'] = body.expected_model_calls
            try:
                existing=requests.lookup('resume',str(body.request_id),saved_payload)
            except Conflict as error:
                raise HTTPException(409,str(error)) from None
            if existing:
                return {'run_id':existing}
            ensure_idle()
            if (workflow_id := job.get('workflow_id')) and active_run(workflow_id, exclude=run_id):
                raise workflow_locked()
            decision = job.get('plan_decision') or {}
            if body.plan_choice is not None:
                from flowcraft.workflows.replanning.revisions import accepts_choice
                revisions = job.get('plan_revisions') or []
                current_revision = revisions[-1]['revision'] if revisions else 0
                if (body.checkpoint_id != job.get('checkpoint_id') or body.plan_revision != current_revision
                        or not accepts_choice(decision, body.plan_choice)
                        or job['status'] not in {'FAILED', 'NEEDS_REVIEW', 'INTERRUPTED'}):
                    raise HTTPException(409, '此调整方式已失效，请刷新运行记录')
            elif decision.get('options'):
                raise HTTPException(409, '请选择本次运行的调整方式')
            paused_resume = job['status'] == 'PAUSED'
            if paused_resume and job.get('goal_review'):
                raise HTTPException(409, '请先核对业务要求，预览并确认调整后的计划。')
            if not (body.plan_choice is not None or body.retry_unsent_model or body.retry_unknown_model):
                if job['status'] not in {'FAILED', 'WAITING_APPROVAL', 'INTERRUPTED', 'PAUSED'}:
                    raise HTTPException(409, '此状态不允许从检查点恢复')
                if job.get('model_failure'):
                    raise HTTPException(409, '此运行没有可用于继续执行的模型结果')
                stop_code = (job.get('failure') or {}).get('code')
                if stop_code in CLOSED_WINDOW_STOPS:
                    raise problem(409, tagged(Conflict('The private window associated with this input is closed'), stop_code))
            expected_checkpoints = {body.checkpoint_id} if paused_resume else {body.checkpoint_id, None}
            if job['version'] != body.version or job.get('checkpoint_id') not in expected_checkpoints:
                raise HTTPException(409, '版本或检查点已改变，请刷新记录')
            try:
                control = RuntimeControl.for_execution(runs_root / run_id)
            except (Conflict, Denied) as error:
                raise problem(409,error) from None
            if body.retry_unsent_model and not can_continue_model(job, control):
                raise problem(409, tagged(Conflict('No confirmed unsent model request is eligible to continue'),
                                          'MODEL_CONTINUATION_UNAVAILABLE'))
            if body.retry_unknown_model and (not can_retry_unknown_model(job, control)
                    or control.summary()['model_calls'] != body.expected_model_calls):
                raise problem(409, tagged(Conflict('No unconfirmed content request is eligible for an extra attempt'),
                                          'MODEL_CONTINUATION_UNAVAILABLE'))
            try:
                _,fresh=requests.bind('resume',str(body.request_id),saved_payload,run_id)
            except Conflict as error:
                raise HTTPException(409,str(error)) from None
            if not fresh:
                return {'run_id':run_id}
            job['status'] = 'QUEUED'
            if not paused_resume:
                report_path = runs_root / run_id / 'report.json'
                report = json.loads(report_path.read_text(encoding='utf-8'))
                write_json(report_path, {**report, 'status': 'QUEUED'})
            job.pop('model_failure', None)
            jobs[run_id] = job
            pool.submit(execute, run_id, None, resume=True, paused_resume=paused_resume, checkpoint_id=body.checkpoint_id,
                        retry_unsent_model=body.retry_unsent_model,
                        retry_unknown_model=str(body.request_id) if body.retry_unknown_model else None,
                        expected_model_calls=body.expected_model_calls, plan_choice=body.plan_choice,
                        plan_revision=body.plan_revision)
            return {'run_id': run_id}

    def file_result(content, filename, *, inline=False, media_type='application/octet-stream'):
        disposition = 'inline' if inline else 'attachment'
        return Response(content, media_type=media_type,
                        headers={'Content-Disposition': disposition + "; filename*=UTF-8''" + quote(filename, safe='')})

    def archived_result(run_id, node, name, *, inline=False):
        try:
            result = deliveries.read_output(str(run_id), node, name, optional=True)
        except (Conflict, Denied, OSError) as error:
            raise problem(409, error) from None
        if result is None:
            return None
        content, kind, file = result
        image_type = IMAGE_TYPES.get(file.get('format')) if inline and kind == 'image' else None
        return file_result(content, file['name'], inline=bool(image_type), media_type=image_type or 'application/octet-stream')

    def artifact_response(output):
        from flowcraft.artifacts.store import read_verified_artifact
        try:
            path = policy.bound(output['path'])
            content = read_verified_artifact(policy, output)
        except (Conflict, FileNotFoundError):
            raise HTTPException(409, '产物路径已发生变化，不能作为已验证结果下载') from None
        except Denied:
            raise HTTPException(403, '产物超出授权目录或类型发生变化') from None
        return file_result(content, path.name)

    @app.get('/api/artifacts/{run_id}/{node_id}')
    def artifact(run_id: uuid.UUID, node_id: str, request: Request):
        with lock:
            job = get_job(str(run_id))
            output = job.get('outputs', {}).get(node_id)
            node = next((n for n in job.get('workflow', {}).get('nodes', []) if n['id'] == node_id), None)
            if (not output or job.get('nodes', {}).get(node_id) != 'SUCCEEDED'
                    or not node or node.get('kind') == 'goal'):
                raise HTTPException(404, '产物尚未验证成功')
            declared = any(item['source'] == {'node': node_id, 'output': 'path'}
                           for item in job['workflow'].get('deliverables', ()))
            if (declared or job.get('goal_authorization') is not None or job.get('content_processing')) and not secrets.compare_digest(
                    request.headers.get('x-flowcraft-session', ''), session_token):
                raise HTTPException(403, '下载该运行的产物需要当前本地操作者会话')
        if declared:
            archived = archived_result(run_id, node_id, 'path')
            if archived is not None:
                return archived
        return artifact_response(output)

    @app.get('/api/artifacts/{run_id}/{node_id}/{output_name}')
    def named_artifact(run_id: uuid.UUID, node_id: str, output_name: str, request: Request, inline: bool=False):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '下载目标产物需要当前本地操作者会话')
        with lock:
            job = get_job(str(run_id))
            node = next((n for n in job.get('workflow', {}).get('nodes', [])
                         if n['id'] == node_id and n.get('kind') == 'goal'), None)
            if (not node or output_name not in node['outputs']
                    or job.get('nodes', {}).get(node_id) != 'SUCCEEDED'):
                raise HTTPException(404, '产物尚未验证成功')
            definition = GoalOutputSpec.model_validate(node['outputs'][output_name])
            output = job.get('outputs', {}).get(node_id, {}).get(output_name)
            if not definition.file_backed or not output:
                raise HTTPException(404, '产物尚未验证成功')
        archived = archived_result(run_id, node_id, output_name, inline=inline)
        if archived is not None:
            return archived
        from flowcraft.artifacts.store import managed_output_path, read_verified_artifact
        try:
            content = deliveries.read_temporary(str(run_id), output)
            if content is None:
                managed_output_path(policy, str(run_id), node_id, output_name, output)
                content = read_verified_artifact(policy, output)
        except (Conflict, Denied, FileNotFoundError) as error:
            raise problem(409, error, '运行托管的产物已变化或已清理') from None
        image_type = IMAGE_TYPES.get(output['format']) if inline and definition.kind == 'image' else None
        return file_result(content, Path(output['path']).name, inline=bool(image_type), media_type=image_type or 'application/octet-stream')

    if model_budget:
        @app.get('/api/model-budget')
        def project_model_budget(request: Request):
            if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
                raise HTTPException(403, '查看预算需要当前项目会话')
            return model_budget.status()

    dist = root / 'frontend/dist'
    if dist.is_dir():
        app.mount('/', StaticFiles(directory=dist, html=True), name='ui')
    else:
        @app.get('/')
        def missing_ui():
            return JSONResponse({'detail': '请先在 frontend 目录运行 npm ci 和 npm run build'}, status_code=503)
    return app
