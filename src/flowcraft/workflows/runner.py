"""Local serial LangGraph runner; checkpoints are separate from action write intent."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import NotRequired, TypedDict
import uuid

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from flowcraft.browser.errors import PublicPageUnavailable
from flowcraft.browser.url_policy import PublicSiteScope, normalize_public_url
from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy, ReplayBlocked, fingerprint
from flowcraft.execution.action_ledger import Ledger
from flowcraft.records import replace_record_file
from flowcraft.execution.routing import requires_route_review
from flowcraft.models.gateway import ModelError
from flowcraft.computer.artifact_task import VisualArtifactTask
from flowcraft.computer.protocol import CLOSED_WINDOW_STOPS
from flowcraft.workflows.definition import (BACKGROUND_ARTIFACT, BROWSER_CU_TOOLS, CONTENT_PROCESS, ArchivedOutputRef, FIXED_FILE_KINDS, GoalNodeSpec, PUBLIC_WEB_TOOLS, REUSE_ARTIFACT,
                       NodeSpec, OutputRef, ValidatedWorkflow, WorkflowSpec, load_spec, resolve_inputs,
                       validate_workflow)
from flowcraft.execution.control import (DEFAULT_BROWSER_CU_BUDGET, DEFAULT_DESKTOP_CU_BUDGET, DEFAULT_GOAL_BUDGET,
                                      BudgetExceeded, RuntimeControl, RunOptions, RunCancelled, executor_lock)
from flowcraft.workflows.tools import TaskTools
from flowcraft.workflows.run_history import manifest_published, report_matches_manifest, workspace_manifests
from flowcraft.execution.failures import failure_for,tagged
from flowcraft.workflows.legacy.goal_executor import GoalAuthorization, GoalExecution, validate_goal_authorization
from flowcraft.workflows.legacy.goal_journal import goal_evidence, goal_run_unconfirmed, pending_goal_action
from flowcraft.workflows.purpose.definition import PurposeWorkflowSpec
from flowcraft.workflows.purpose.business_agents import agent_progress, ready_router
from flowcraft.workflows.purpose.step_receipts import record_tool_call, start_step
from flowcraft.workflows.replanning import revisions
from flowcraft.workflows.purpose.execution_plan import prepare_purpose, purpose_manifest, purpose_progress, restore_computer_tasks, run_deliverables
from flowcraft.workflows.purpose.task_progress import freeze_requirements, task_progress
from flowcraft.workflows.purpose.goal_review import review_step
from flowcraft.workflows.nodes.content import optional_content_authorization
from flowcraft.workflows.nodes import material_dispatch


class RunState(TypedDict):
    run_id: str
    version: str
    outputs: dict
    completed: list[str]
    plan_revision: NotRequired[int]
    revision_version: NotRequired[str]
    plan_blocks: NotRequired[dict]
    reused_outputs: NotRequired[dict[str, dict[str, str]]]


class ManualPause(RuntimeError):
    """The next graph node has made no tool or ledger calls."""

    def __init__(self, before_step=None, *, goal_review=None):
        super().__init__()
        self.before_step = before_step
        self.goal_review = goal_review


def read_artifact(policy, resource):
    path = policy.scoped(resource)
    if not path.is_file():
        raise tagged(Conflict('Artifact is missing or exceeds the size limit'),
                     'INPUT_FORMAT' if path.exists() else 'INPUT_MISSING',field='path')
    if path.stat().st_size > policy.max_bytes:
        raise tagged(Conflict('Artifact is missing or exceeds the size limit'),'INPUT_TOO_LARGE',field='path')
    sha256 = fingerprint(path)
    return {'path': str(path), 'sha256': sha256, 'size': path.stat().st_size}


def write_json(path, data):
    temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        replace_record_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def graph_for(validated, policy, ledger, checkpoint_path, event, *, control=None, gateway=None,
              background_factory=None, artifact_tasks=None, goal_authorization=None, goal_environments=(),
              browser_authorized=False, browser_sites=None, content_authorized=False, content_gateway=None,
              deliveries=None, manifest=None, declarations=(), archive_errors=None, browser_collection=None):
    # Explicitly disable external tracing even if a developer has global LangSmith settings.
    from langsmith import tracing_context
    builder = StateGraph(RunState)
    nodes = {node.id: node for node in validated.spec.nodes}
    material_cache = {}
    frozen = (manifest or {}).get('purpose_workflow', {})
    contracts = frozen.get('agents', {})
    checks = frozen.get('goal_checks', {})
    can_reuse = deliveries is not None and 'purpose_workflow' in manifest and bool(manifest.get('workflow_id'))
    breakpoints = set(control.breakpoint_report()['pause_before']) if control is not None else set()
    for node_id in validated.order:
        def execute(state, current_id=node_id):
            blocks = state.get('plan_blocks', {})
            if current_id in blocks:
                raise revisions.PlanDecisionRequired()
            at_breakpoint = current_id in breakpoints
            if control and (at_breakpoint or (not blocks and control.setting('pause_requested'))):
                # The preceding graph superstep committed with synchronous durability.
                control.check()
                raise ManualPause(current_id if at_breakpoint else None)
            if current_id in checks:
                # Checked steps are gated before even a cached result or an action intent can be adopted.
                issue = review_step(validated, policy, state['outputs'], current_id, frozen, control.check)
                if issue:
                    raise ManualPause(goal_review=issue)
            node = nodes[current_id]
            goal = isinstance(node, GoalNodeSpec)
            reuse_key, reused_from = None, None
            event('node_started', node=current_id, tool='goal' if goal else node.tool)
            try:
                runtime = control or RuntimeControl(checkpoint_path.parent)
                if contracts:
                    start_step(runtime, current_id)
                inputs = validated.inputs[current_id]
                def register_cache(value):
                    try:
                        deliveries.register_tool_cache(manifest, value)
                    except (Conflict, Denied, OSError, sqlite3.Error):
                        event('cleanup_registration_failed', node=current_id)
                tools = TaskTools(policy, ledger, runtime, state['run_id'], gateway=gateway,
                                  background_factory=background_factory, workflow_version=state['version'],
                                  browser_authorized=browser_authorized,
                                  browser_site=browser_sites[inputs.url]
                                  if browser_sites is not None and not goal and node.tool in PUBLIC_WEB_TOOLS else None,
                                  browser_collection=browser_collection,
                                  content_authorized=content_authorized, content_gateway=content_gateway,
                                  material_cache=material_cache,
                                  artifact_revision=(manifest or {}).get('edit_revision'),
                                  register_cache=register_cache if deliveries is not None else None,
                                  event=lambda kind, **data: event(kind, node=current_id, **data))
                if goal:
                    bound_inputs = {name: deliveries.referenced_output(state['run_id'], value.run_id, value.node, value.output,
                                                                         expected_kind=node.input_types.get(name) or ('table' if value.columns else None))
                                    for name, value in node.inputs.items() if isinstance(value, ArchivedOutputRef)}
                    output = GoalExecution(node, nodes, state['outputs'], tools,
                                           authorization=goal_authorization or GoalAuthorization(),
                                           environments=goal_environments, bound_inputs=bound_inputs).execute()
                else:
                    revision = next((row['revision'] for row in reversed((manifest or {}).get('plan_revisions', ()))
                                     if (row['node_id'] == current_id and not row.get('superseded'))
                                     or current_id in row.get('invalidated_steps', ())), None)
                    runtime.action(f'revision:{revision}:{current_id}' if revision else current_id)
                    arguments = resolve_inputs(inputs, state['outputs'], nodes=nodes)
                    on_demand = node.tool == CONTENT_PROCESS and inputs.agent and inputs.agent.dispatch
                    if on_demand:
                        approved = next((row for row in (manifest or {}).get('plan_revisions', ())
                                         if row['node_id'] == current_id and row['method'] == material_dispatch.METHOD
                                         and not row.get('superseded')), None)
                        if approved:
                            arguments['dispatch_confirmation'] = approved
                    verified = set()
                    for key, value in inputs:
                        if not isinstance(value, OutputRef):
                            continue
                        if isinstance(nodes[value.node], GoalNodeSpec):
                            name = value.output.partition('.')[0]
                            if (value.node, name) not in verified:
                                from flowcraft.artifacts.store import verify_managed_output
                                verify_managed_output(policy, state['run_id'], value.node, name, state['outputs'][value.node][name])
                                verified.add((value.node, name))
                        elif value.output == 'path':
                            policy.bound(arguments[key])
                    if node.tool == REUSE_ARTIFACT:
                        if contracts:
                            record_tool_call(runtime, current_id)
                        archived = deliveries.referenced_output(state['run_id'], arguments['run_id'],
                                                                arguments['node'], arguments['output'])
                        if not archived.file_backed:
                            raise tagged(Conflict('This snapshot entry is not a verified file'), 'DELIVERY_UNAVAILABLE')
                        output = archived.value
                        event('archive_input_verified', node=current_id, source_run=arguments['run_id'],
                              source_node=arguments['node'], source_output=arguments['output'])
                    elif node.tool in {'file.inspect', 'file.verify'}:
                        if contracts:
                            record_tool_call(runtime, current_id)
                        output = read_artifact(policy, arguments['path'])
                        if (expected := arguments.get('expected_sha256')) is not None and output['sha256'] != expected:
                            raise tagged(Conflict('Input changed since it was selected'), 'RESOURCE_CHANGED', field='path')
                    else:
                        verified_source, cached = None, None
                        if can_reuse:
                            reuse_key, verified_source = tools.reusable_result_key(node.tool, arguments)
                            if reuse_key is not None:
                                cached = deliveries.reusable_result(manifest, reuse_key)
                        if cached is None:
                            if contracts and not on_demand:
                                record_tool_call(runtime, current_id)
                            output = tools.execute(current_id, node.tool, arguments,
                                                   artifact_task=(artifact_tasks or {}).get(current_id),
                                                   verified_source=verified_source)
                        else:
                            data, suffix, source_run, source_node = cached
                            runtime.check()
                            output = tools.prepared_bytes(current_id, data, suffix)
                            reused_from = {'source_run_id': source_run, 'source_node_id': source_node}
                        if node.tool != 'file.find':
                            metadata = read_artifact(policy, output['path'])
                            checked_output = ({key: output[key] for key in metadata}
                                              if node.tool == CONTENT_PROCESS else output)
                            if metadata != checked_output:
                                raise Conflict('Artifact changed before the node checkpoint')
                    if FIXED_FILE_KINDS.get(node.tool) == 'table':
                        from flowcraft.artifacts.content import OutputFormatError
                        from flowcraft.artifacts.store import table_artifact_metadata
                        try:
                            output.update(table_artifact_metadata(policy, output))
                        except OutputFormatError:
                            pass  # A specialized tool can still have independently verified its own representation.
                runtime.check()
            except material_dispatch.DispatchChoiceRequired:
                event('dispatch_review_required', node=current_id)
                raise
            except Exception as error:
                details={} if type(error).__name__=='ApprovalRequired' else {'failure':failure_for(error,node_id=current_id)}
                event('node_failed', node=current_id, error_type=type(error).__name__,**details)
                raise
            if deliveries is not None:
                try:
                    if goal:
                        for name, definition in node.outputs.items():
                            if definition.file_backed:
                                deliveries.register_temporary(manifest, current_id, name, output[name])
                    deliveries.capture(manifest, declarations, current_id, output)
                except (Conflict, Denied, OSError, sqlite3.Error):
                    archive_errors.add(current_id)
                if reuse_key is not None:
                    try:
                        deliveries.register_reusable_result(manifest, current_id, reuse_key, output)
                    except (Conflict, Denied, OSError, sqlite3.Error):
                        pass  # A cache registration failure leaves the current output usable.
            detail = {'output_names': list(output)} if goal else {'sha256': output['sha256']}
            result = {'outputs': {**state['outputs'], current_id: output},
                      'completed': [*state['completed'], current_id]}
            if reused_from is not None:
                detail['reused_from'] = reused_from
                result['reused_outputs'] = {**state.get('reused_outputs', {}), current_id: reused_from}
            event('node_completed', node=current_id, **detail)
            return result
        builder.add_node(node_id, execute)
    if contracts:
        route = ready_router(validated, policy, contracts, checked_steps=checks)
        destinations = [*validated.order, END]
        for source in [START, *validated.order]:
            builder.add_conditional_edges(source, route, destinations)
    else:
        serial = [START, *validated.order, END]
        for source, target in zip(serial, serial[1:]):
            builder.add_edge(source, target)
    with closing(sqlite3.connect(checkpoint_path, check_same_thread=False)) as connection:
        connection.execute('PRAGMA synchronous=FULL')
        saver = SqliteSaver(connection)
        with tracing_context(enabled=False):
            yield builder.compile(checkpointer=saver)


@contextmanager
def run_lock(run_dir, *, inspect=False, blocking=False):
    """One process may continue a particular checkpoint thread at a time."""
    with (run_dir / '.execution.lock').open('rb' if inspect else 'a+b') as file:
        if not inspect and file.tell() == 0:
            file.write(b'0')
            file.flush()
        file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Conflict('This workflow is already being continued by another process') from None
        try:
            yield
        finally:
            file.seek(0)
            if os.name == 'nt':
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file, fcntl.LOCK_UN)


@contextmanager
def workspace_file_lock(runs_root):
    directory = runs_root.parent / 'workflow-files-control'
    directory.mkdir(parents=True, exist_ok=True)
    with run_lock(directory, blocking=True):
        yield


def has_live_executor(run_dir):
    try:
        with run_lock(run_dir, inspect=True):
            return False
    except Conflict:
        return True
    except FileNotFoundError:
        return False


def active_workflow_run(runs_root, workspace, workflow_id, *, exclude=None):
    for directory, manifest in workspace_manifests(runs_root, workspace, workflow_id=workflow_id, for_lock=True):
        run_id = manifest['run_id']
        if run_id == exclude or manifest.get('workflow_id') != workflow_id:
            continue
        try:
            if has_live_executor(directory):
                runtime = directory / 'runtime.sqlite3'
                status = 'RUNNING'
                if runtime.is_file():
                    control = RuntimeControl(directory, create=False)
                    if control.setting('cancelled'):
                        status = 'CANCELLING'
                    elif control.setting('pause_requested'):
                        status = 'PAUSING'
                return {'run_id': run_id, 'status': status}
            report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
            if not report_matches_manifest(report, manifest):
                return {'run_id': run_id, 'status': 'NEEDS_REVIEW'}
            status = report['status']
            if status == 'RUNNING':
                status = workflow_status(directory)['status']
                if status in {'RUNNING', 'INTERRUPTED'}:
                    _, spec = saved_run(directory)
                    status = 'NEEDS_REVIEW' if requires_workflow_route_review(directory, spec) else 'INTERRUPTED'
            if status in {'QUEUED', 'RUNNING', 'PAUSING', 'PAUSED', 'CANCELLING', 'WAITING_APPROVAL', 'INTERRUPTED'}:
                if ((directory / 'runtime.sqlite3').is_file()
                        and RuntimeControl(directory, create=False).setting('cancelled')
                        and not has_live_executor(directory)):
                    continue
                return {'run_id': run_id, 'status': status}
        except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error):
            return {'run_id': run_id, 'status': 'NEEDS_REVIEW'}
    return None


def saved_run(run_dir):
    manifest = json.loads((run_dir / 'manifest.json').read_text(encoding='utf-8'))
    spec = load_spec(run_dir / 'workflow.json')
    if manifest['run_id'] != run_dir.name or spec.digest != manifest['version']:
        raise Conflict('Saved workflow identity or version changed')
    if 'purpose_workflow' not in manifest and (run_dir / 'authored-workflow.json').is_file():
        raise Conflict('The admitted purpose workflow is missing from this run')
    return manifest, spec


def _goal_binding(manifest):
    return {key: manifest[key] for key in ('run_id', 'version', 'workspace', 'goal_authorization')}


def _saved_goal_authorization(control, manifest):
    if 'goal_authorization' not in manifest:
        return None
    saved = control.setting('goal_binding')
    if saved is None or json.loads(saved) != _goal_binding(manifest):
        raise Conflict('Saved goal authorization no longer matches the run and workflow version')
    return GoalAuthorization.model_validate(manifest['goal_authorization'])


def uses_public_browser(spec):
    return any(isinstance(node, NodeSpec) and node.tool in PUBLIC_WEB_TOOLS for node in spec.nodes)


def workflow_file_policy(workspace):
    """Only host-registered operations with a file publication port add capabilities."""
    from flowcraft.workflows.definition import TOOLS
    publishers = (name for name, definition in TOOLS.items()
                  if definition.path_output_from == 'target' and definition.input_types.get('target') == 'path')
    return FilePolicy(workspace, publication_tools=publishers)


def public_browser_entries(validated):
    return tuple(dict.fromkeys(validated.inputs[node.id].url for node in validated.spec.nodes
                               if isinstance(node, NodeSpec) and node.tool in PUBLIC_WEB_TOOLS))


def public_browser_grant(validated, *, exact_host=False):
    canonical = dict.fromkeys(normalize_public_url(url) for url in public_browser_entries(validated))
    scope_for = PublicSiteScope.exact_origin if exact_host else PublicSiteScope.from_url
    return [{'url': url, 'scope': scope_for(url).to_record()} for url in canonical]


def content_step_ids(spec):
    return tuple(node.id for node in spec.nodes if isinstance(node, NodeSpec) and node.tool == CONTENT_PROCESS)


def browser_collection_steps(spec):
    return tuple(node.id for node in spec.nodes if isinstance(node, NodeSpec) and node.tool in BROWSER_CU_TOOLS)


def _content_run_model(content_gateway):
    if content_gateway is None or not content_gateway.settings.api_key:
        raise ModelError('The content model gateway is not configured in the local environment')
    return content_gateway.settings.model


def _content_binding(manifest):
    return {key: manifest[key] for key in ('run_id', 'version', 'workspace', 'content_processing')}


def _saved_content_authorization(control, manifest, content_gateway):
    if 'content_processing' not in manifest:
        raise tagged(Denied('This run has no authorization to process materials with the model'),
                     'MODEL_CONTENT_AUTHORIZATION')
    saved = control.setting('content_binding')
    if saved is None or json.loads(saved) != _content_binding(manifest):
        raise Conflict('The saved content authorization differs from the immutable run')
    if content_gateway is not None and manifest['content_processing']['model'] != content_gateway.settings.model:
        raise Conflict('The content model differs from the one authorized at admission')
    return True


def _content_request_unconfirmed(control, steps):
    if not steps:
        return False
    with control.db(read_only=True) as db:
        return any(row['id'].partition(':material_agent:')[0] in steps for row in db.execute(
            "SELECT id FROM models WHERE state IN ('IN_FLIGHT', 'UNKNOWN')"))


def _apply_content_model_failure(report, control, steps):
    if report['status'] not in {'FAILED', 'INTERRUPTED', 'NEEDS_REVIEW'}:
        return
    node = next(iter(report.get('next_nodes', ())), None)
    if node not in steps:
        return
    diagnostic = control.content_model_failure(node)
    if diagnostic is None:
        return
    report['model_failure'] = diagnostic
    if report['status'] == 'INTERRUPTED':
        # The model journal may have settled just before the worker stopped.
        report.update(status='FAILED', error_type='ModelError',
                      failure=failure_for(code=diagnostic['code'], node_id=node))
        report['nodes'][node] = 'FAILED'


def _reported_stop_time(report):
    # Older reports have no persisted pause. Their final timestamp bounds the wait.
    try:
        finished = datetime.fromisoformat(report['finished_utc'])
        if finished.tzinfo is not None:
            return finished.timestamp()
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        pass
    return None


def resumable_unsent_model(report, control, content_steps):
    diagnostic = report.get('model_failure') or {}
    node = diagnostic.get('node_id')
    if (report['status'] in {'FAILED', 'QUEUED'} and report.get('checkpoint_id')
            and diagnostic.get('kind') == 'not_sent' and node in content_steps
            and tuple(report.get('next_nodes', ())) == (node,)):
        stopped_at = _reported_stop_time(report)
        if control.can_continue_unsent_model(node, stopped_at=stopped_at):
            return node, stopped_at
    return None


def resumable_unknown_model(report, control, content_steps):
    pending = report.get('next_nodes', ())
    if (report['status'] not in {'NEEDS_REVIEW', 'QUEUED'} or not report.get('checkpoint_id')
            or report.get('pending_approval') or len(pending) != 1):
        return None
    node = pending[0]
    if (node not in content_steps or report['nodes'].get(node) != 'NEEDS_REVIEW'
            or node in report['outputs'] or _content_request_unconfirmed(control, set(content_steps) - {node})):
        return None
    try:
        actions = (control.directory / 'actions.sqlite3').resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(actions, uri=True)) as db:
            if db.execute("SELECT 1 FROM actions WHERE run_id=? AND state IN ('IN_FLIGHT','UNKNOWN') LIMIT 1",
                          (report['run_id'],)).fetchone():
                return None
        if requires_route_review(control.directory, report['schedule']):
            return None
    except (OSError, sqlite3.Error, ValueError, KeyError):
        return None
    # A crash between writing a local output and recording its result must preserve that evidence.
    artifact_root = Path(report['workspace']) / '.flowcraft-artifacts' / report['run_id']
    if any(os.path.lexists(artifact_root / f'{node}.{suffix}') for suffix in ('txt', 'json')):
        return None
    stopped_at = _reported_stop_time(report)
    return (node, stopped_at) if control.can_retry_unknown_content_model(node, stopped_at=stopped_at) else None


def requires_workflow_route_review(run_dir, spec):
    operations = PUBLIC_WEB_TOOLS | {BACKGROUND_ARTIFACT}
    return _calendar_create_unconfirmed(run_dir,spec) or requires_route_review(run_dir, (node.id for node in spec.nodes
                                           if isinstance(node, NodeSpec) and node.tool in operations))


def _calendar_create_unconfirmed(run_dir, spec):
    nodes = {node.id for node in spec.nodes if isinstance(node, NodeSpec) and node.tool == 'calendar.submit'}
    path = run_dir / 'actions.sqlite3'
    if not nodes or not path.is_file():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        rows = db.execute("SELECT action_id FROM actions WHERE run_id=? AND state IN ('IN_FLIGHT','UNKNOWN')",
                          (run_dir.name,))
        return any(node in nodes for node, in rows)


def _browser_binding(manifest):
    keys = ('run_id', 'version', 'workspace', 'browser_authorized', 'browser_collection', 'browser_sites',
            'browser_detail_strategy', 'browser_rank_strategy', 'browser_page_strategy')
    return {key: manifest[key] for key in keys if key in manifest}


def _saved_browser_authorization(control, manifest, validated):
    if manifest.get('browser_authorized') is not True:
        raise tagged(Denied('This run has no public webpage authorization'), 'PUBLIC_WEB_AUTHORIZATION')
    saved = control.setting('browser_binding')
    if saved is None or json.loads(saved) != _browser_binding(manifest):
        raise Conflict('Saved browser authorization no longer matches the run and workflow version')
    entries = public_browser_entries(validated)
    if 'browser_sites' not in manifest:
        return {url: PublicSiteScope.legacy_origin(url) for url in entries}
    try:
        scopes = {entry['url']: PublicSiteScope.from_record(entry['scope']) for entry in manifest['browser_sites']}
        canonical = {url: normalize_public_url(url) for url in entries}
        if tuple(scopes) != tuple(dict.fromkeys(canonical.values())) or len(scopes) != len(manifest['browser_sites']):
            raise ValueError('Browser entries differ from the frozen definition')
        for url, scope in scopes.items():
            scope.require(url)
    except (TypeError, ValueError, KeyError, PublicPageUnavailable):
        raise Conflict('Saved browser site policy cannot be verified') from None
    return {url: scopes[normalized] for url, normalized in canonical.items()}


def verify_outputs(policy, values, spec):
    latest = {}
    nodes = {node.id: node for node in spec.nodes}
    for node in values.get('completed', []):
        output = values['outputs'][node]
        definition = nodes[node]
        if isinstance(definition, GoalNodeSpec):
            from flowcraft.artifacts.store import verify_managed_output
            for name, entry in definition.outputs.items():
                if entry.file_backed:
                    verify_managed_output(policy, values['run_id'], node, name, output[name])
        else:
            latest[policy.bound(output['path'])] = output
    for path, output in latest.items():
        current = read_artifact(policy, path)
        if (current['sha256'], current['size']) != (output['sha256'], output['size']):
            raise Conflict('A checkpoint artifact changed; recovery is blocked')


def snapshot_report(manifest, snapshot, ledger, error_type=None):
    completed = snapshot.values.get('completed', [])
    status = 'SUCCEEDED' if not snapshot.next and not error_type else (
        'CANCELLED' if error_type in {'RunCancelled','DesktopStopped'} else
        'BUDGET_EXCEEDED' if error_type == 'BudgetExceeded' else
        'WAITING_APPROVAL' if error_type == 'ApprovalRequired' else
        'PAUSED' if error_type == 'ManualPause' else
        'REJECTED' if error_type == 'Denied' else
        'NEEDS_REVIEW' if error_type == 'ReplayBlocked' else 'FAILED')
    states = {n: 'SUCCEEDED' if n in completed else 'BLOCKED' for n in manifest['schedule']}
    if snapshot.next:
        states[snapshot.next[0]] = status if status in {'CANCELLED','BUDGET_EXCEEDED'} else 'WAITING_APPROVAL' if status == 'WAITING_APPROVAL' else (
            'REJECTED' if status == 'REJECTED' else 'FAILED')
        if status == 'NEEDS_REVIEW' and ('goal_authorization' in manifest or 'content_processing' in manifest):
            states[snapshot.next[0]] = status
        if status == 'PAUSED':
            states[snapshot.next[0]] = 'PENDING'
    report = {**manifest, 'status': status, 'error_type': None if status == 'PAUSED' else error_type, 'nodes': states,
              'outputs': snapshot.values.get('outputs', {}), 'next_nodes': list(snapshot.next),
              'checkpoint_id': snapshot.config.get('configurable', {}).get('checkpoint_id'),
              'finished_utc': datetime.now(timezone.utc).isoformat(), 'pending_approval': None}
    if status == 'PAUSED' and snapshot.values.get('plan_blocks'):
        report['edit_waits_for_review'] = True
    if reused := snapshot.values.get('reused_outputs'):
        report['reused_outputs'] = reused
    if status == 'WAITING_APPROVAL' and snapshot.next:
        node = snapshot.next[0]
        action = pending_goal_action(ledger.path.parent, node) if 'goal_authorization' in manifest else None
        if action is None:
            action = ledger.pending_move(manifest['run_id'], node)
        p = ledger.get_proposal(manifest['run_id'], action or node)
        if p:
            report['pending_approval'] = {**p.model_dump(), 'digest': p.digest}
            if p.capability == 'calendar.submit':
                from flowcraft.workflows.nodes.calendar import calendar_review
                report['pending_approval']['calendar'] = calendar_review(ledger.path.parent,p)
            if action:
                report['pending_approval']['node_id'] = node
    if 'goal_authorization' in manifest:
        report['goal_evidence'] = goal_evidence(ledger.path.parent)
    if admission := manifest.get('browser_collection'):
        from flowcraft.workflows.web_collection import collection_progress
        report['browser_collection_progress'] = collection_progress(
            RuntimeControl.for_execution(ledger.path.parent), admission['steps'])
    return report


def _update_breakpoint_report(report, control):
    report.pop('goal_review', None)
    if control is not None:
        report.update(control.breakpoint_report())
    else:
        report.update(pause_before=[], invalidated_breakpoints=[])
    if control is None or report['status'] != 'PAUSED':
        report['paused_before'] = None
        report.pop('goal_review', None)
    if report['status'] != 'PAUSED':
        report.pop('edit_waits_for_review', None)


def continue_graph(validated, policy, manifest, run_dir, *, control, resume=False, expected_checkpoint=None,
                   plan_choice=None, plan_decision=None, paused_checkpoint=None, **options):
    if 'purpose_workflow' not in manifest and control.setting('purpose_binding') is not None:
        raise Conflict('The admitted purpose workflow is missing from this run')
    history = revisions.load_history(control, manifest)
    if history:
        from flowcraft.workflows.paused_edit import effective_manifest
        revised = revisions.rebuild_execution_graph(validated.spec, history)
        manifest = effective_manifest(manifest, history)
        validated = validate_workflow(revised, policy, artifact_tasks=options.get('artifact_tasks'),
                                      allow_content=True, runtime_revision=True)
    try:
        while True:
            effective = {**manifest, 'schedule': list(validated.order)}
            if history:
                effective['plan_revisions'] = revisions.summarize_history(history)
            outcome = _continue_graph_once(validated, policy, effective, run_dir, control=control, resume=resume,
                                           expected_checkpoint=expected_checkpoint, history=history,
                                           plan_choice=plan_choice, plan_decision=plan_decision,
                                           paused_checkpoint=paused_checkpoint, **options)
            paused_checkpoint = None
            # A later boundary in the same run cannot consume an earlier paid retry again.
            options.pop('model_continuation', None)
            options.pop('unknown_model_retry', None)
            if isinstance(outcome, revisions.PendingBranches):
                resume, expected_checkpoint = True, outcome.checkpoint_id
                continue
            if not isinstance(outcome, revisions.AdoptedRevision):
                return outcome
            validated, history = outcome.validated, outcome.history
            resume, expected_checkpoint = True, history[-1]['checkpoint_id']
            plan_choice = plan_decision = None
    finally:
        control.close_manual_pause_window()


def _continue_graph_once(validated, policy, manifest, run_dir, *, control, resume=False, event_callback=None,
                   expected_checkpoint=None, gateway=None, background_factory=None, artifact_tasks=None,
                   goal_environments=(), content_gateway=None, model_continuation=None, unknown_model_retry=None,
                   browser_collection=None, history=(), plan_choice=None, plan_decision=None, paused_checkpoint=None):
    ledger = Ledger(run_dir / 'actions.sqlite3')
    goal_authorization = _saved_goal_authorization(control, manifest)
    browser_authorized = uses_public_browser(validated.spec)
    browser_sites = _saved_browser_authorization(control, manifest, validated) if browser_authorized else None
    if steps := browser_collection_steps(validated.spec):
        admitted = manifest.get('browser_collection') or {}
        if (browser_collection is not None and admitted.get('mode')
                and browser_collection.binding()['mode'] != admitted['mode'] and hasattr(browser_collection, 'select')):
            browser_collection = browser_collection.select(admitted['mode'])
        if (browser_collection is None or not browser_collection.configured or admitted != {
            **browser_collection.binding(), 'steps': list(steps),
        }):
            raise tagged(Denied('The browser collection environment or model differs from the saved authorization'),
                         'BROWSER_COLLECTION_AUTHORIZATION')
    content_steps = content_step_ids(validated.spec)
    blocked_steps = set(content_steps) - {unknown_model_retry[0]} if unknown_model_retry else content_steps
    if resume and _content_request_unconfirmed(control, blocked_steps):
        raise ReplayBlocked('A previous content model request has an unconfirmed outcome')
    content_authorized = False
    if content_steps:
        if 'content_processing' in manifest:
            content_authorized = _saved_content_authorization(control, manifest, content_gateway)
            if set(content_steps) != set(manifest['content_processing']['steps']):
                raise Conflict('Content steps no longer match the admitted grant')
        elif control.setting('content_binding') or not optional_content_authorization(validated, content_steps):
            raise Conflict('The original content grant is missing')
    check_routes = browser_authorized or 'purpose_workflow' in manifest
    if model_continuation is None and unknown_model_retry is None:
        control.check()
    declarations = run_deliverables(validated.spec, manifest)
    archive_errors = set()
    from flowcraft.workflows.deliveries import DeliveryStore
    deliveries = DeliveryStore(run_dir.parent, policy.root)
    def event(kind, **details):
        with (run_dir / 'events.jsonl').open('a', encoding='utf-8') as file:
            file.write(json.dumps({'kind': kind, **details}, ensure_ascii=False) + '\n')
        if event_callback:
            event_callback(kind, **details)
    config = {'configurable': {'thread_id': manifest['run_id']}, 'recursion_limit': 32}
    adaptive = revisions.enabled(manifest)
    def revise(snapshot, failure, choice=None):
        if (not adaptive or len(snapshot.next) != 1 or ledger.undecided_effects(manifest['run_id'])
                or requires_workflow_route_review(run_dir, validated.spec)):
            return None
        step, = snapshot.next
        if ledger.get_proposal(manifest['run_id'], step) is not None:
            return None  # A prepared, approved or published operation retains its original identity.
        control.check()
        revisions.verify_checkpoint_progress(validated.spec, snapshot.values)
        verify_outputs(policy, snapshot.values, validated.spec)
        result = revisions.resolve_plan_change(
            validated, policy, control, manifest, snapshot, failure, history,
            lambda spec: validate_workflow(spec, policy, artifact_tasks=artifact_tasks, allow_content=True, runtime_revision=True),
            decision=plan_decision, choice=choice)
        if isinstance(result, revisions.AdoptedRevision):
            current = snapshot_report(manifest, snapshot, ledger)
            current.update(status='RUNNING', plan_revisions=revisions.summarize_history(result.history))
            _update_breakpoint_report(current, control)
            write_json(run_dir / 'report.json', current)
            event('plan_revised', revision=revisions.summarize_history(result.history[-1:])[0],
                  schedule=list(result.validated.order))
        return result
    with graph_for(validated, policy, ledger, run_dir / 'checkpoints.sqlite3', event,
                   control=control,gateway=gateway,background_factory=background_factory,
                   artifact_tasks=artifact_tasks, goal_authorization=goal_authorization,
                   goal_environments=tuple(goal_environments), browser_authorized=browser_authorized,
                   browser_sites=browser_sites,
                   browser_collection=browser_collection,
                   content_authorized=content_authorized, content_gateway=content_gateway,
                   deliveries=deliveries, manifest=manifest, declarations=declarations, archive_errors=archive_errors) as graph:
        if resume:
            before = graph.get_state(config)
            checkpoint_id = before.config.get('configurable', {}).get('checkpoint_id')
            if not before.values or not checkpoint_id:
                raise Conflict('No durable checkpoint is available; do not replay this run')
            if expected_checkpoint and expected_checkpoint != checkpoint_id:
                raise Conflict('Checkpoint changed; refresh before continuing')
            if (before.values.get('version') != manifest['version']
                    or before.values.get('run_id') != manifest['run_id']):
                raise Conflict('Checkpoint and workflow versions differ')
            unknown = goal_authorization is not None and goal_run_unconfirmed(run_dir)
            if paused_checkpoint or goal_authorization is None:
                unknown = unknown or ledger.undecided_effects(manifest['run_id'])
            if unknown or (check_routes and requires_workflow_route_review(run_dir, validated.spec)):
                raise ReplayBlocked('Unconfirmed effects require manual reconciliation')
            if adaptive:
                revisions.verify_checkpoint_progress(validated.spec, before.values)
            verify_outputs(policy, before.values, validated.spec)
            checkpoint_revision = before.values.get('plan_revision', 0)
            if not history and checkpoint_revision != 0:
                raise Conflict('The revision recorded by the checkpoint is missing')
            if history and checkpoint_revision == len(history):
                if before.values.get('revision_version') != validated.spec.digest:
                    raise Conflict('Checkpoint and active plan revision differ')
            if history and checkpoint_revision != len(history):
                row = history[-1]
                if (checkpoint_id != row['checkpoint_id'] or checkpoint_revision != len(history) - 1
                        or before.values.get('revision_version', manifest['version']) != row['parent']):
                    raise Conflict('Revision and execution checkpoint differ')
                revisions.verify_revision_boundary(validated.spec, before, row['node_id'], row['added_steps'])
                if ledger.get_proposal(manifest['run_id'], row['node_id']) is not None:
                    raise ReplayBlocked('The pending revision would replace a prepared action')
                # Re-route the retained state through START. No completed node is invoked again.
                blocks = dict(before.values.get('plan_blocks', {}))
                blocks.pop(row['node_id'], None)
                graph.update_state(config, {**before.values, 'plan_revision': len(history), 'plan_blocks': blocks,
                                            'revision_version': validated.spec.digest}, as_node=START)
            if plan_choice is not None:
                selected = revise(before, plan_decision['failure'], plan_choice)
                if isinstance(selected, revisions.DeclinedRepair):
                    report = snapshot_report(manifest, before, ledger)
                    archive = selected.kind == 'browser_archive'
                    report.update(status='REJECTED', error_type='ArchiveDeclined' if archive else 'RepairDeclined',
                                  failure=plan_decision['failure'], runtime=control.summary(),
                                  plan_revisions=revisions.summarize_history(history))
                    if archive:
                        report['archive_declined'] = selected.node_id
                    else:
                        report['repair_declined'] = selected.kind
                    _update_breakpoint_report(report, control)
                    report['nodes'][selected.node_id] = 'REJECTED'
                    frozen = manifest['purpose_workflow']
                    report['purpose_progress'] = purpose_progress(frozen['trace'], report)
                    if 'requirements' in frozen:
                        report['task_progress'] = task_progress(frozen['requirements'], report)
                    if 'agents' in frozen:
                        report['business_agents'] = agent_progress(frozen, report, control=control)
                    write_json(run_dir / 'report.json', report)
                    event('archive_declined' if archive else 'repair_declined',
                          node=selected.node_id, checkpoint_id=checkpoint_id)
                    return report, run_dir
                if not isinstance(selected, revisions.AdoptedRevision):
                    raise Conflict('The selected plan adjustment is no longer available')
                return selected
            if model_continuation is not None:
                node, stopped_at = model_continuation
                if tuple(before.next) != (node,):
                    raise Conflict('The model step no longer matches the checkpoint')
                control.allow_unsent_model_continuation(node, stopped_at=stopped_at)
            if unknown_model_retry is not None:
                node, stopped_at, decision_id, expected_model_calls = unknown_model_retry
                if tuple(before.next) != (node,) or node in before.values['outputs']:
                    raise Conflict('The model step no longer matches the checkpoint')
                control.allow_unknown_content_model_retry(node, decision_id, stopped_at=stopped_at,
                                                          expected_model_calls=expected_model_calls)
                event('content_model_retry_approved', node=node, request_id=decision_id, checkpoint_id=checkpoint_id)
        if not control.setting('manual_pause_window'):
            if resume:
                resumed = graph.get_state(config)
                current = snapshot_report(manifest, resumed, ledger, 'ManualPause')
                current.update(status='RUNNING', finished_utc=None)
                _update_breakpoint_report(current, control)
                # Keep the pause receipt until the running report is durable.
                write_json(run_dir / 'report.json', current)
            control.open_manual_pause_window(checkpoint_id=paused_checkpoint)
            if paused_checkpoint:
                event('run_resumed', checkpoint_id=paused_checkpoint)
        initial = None if resume else {'run_id': manifest['run_id'], 'version': manifest['version'],
                                        'outputs': {}, 'completed': []}
        error_type = failure = paused_before = goal_review = None
        try:
            if event_callback and 'agents' in manifest.get('purpose_workflow', {}):
                for update in graph.stream(initial, config, stream_mode='updates', durability='sync'):
                    for step, values in update.items():
                        if isinstance(values, dict) and step in values.get('outputs', {}):
                            event_callback('node_checkpoint', node=step, output=values['outputs'][step])
            else:
                graph.invoke(initial, config, durability='sync')
        except Exception as error:
            error_type = type(error).__name__
            if isinstance(error, ManualPause):
                paused_before = error.before_step
                goal_review = error.goal_review
            if error_type not in {'ApprovalRequired', 'ManualPause'}:
                failure = failure_for(error)
        if ((goal_authorization is not None and goal_run_unconfirmed(run_dir))
                or (error_type == 'ManualPause' and ledger.undecided_effects(manifest['run_id']))
                or (error_type not in {None, 'RunCancelled', 'BudgetExceeded'}
                    and _content_request_unconfirmed(control, content_steps))
                or (check_routes and error_type not in {None, 'ApprovalRequired'}
                    and requires_workflow_route_review(run_dir, validated.spec))):
            error_type = 'ReplayBlocked'
            if failure is None or failure['code'] != 'NEEDS_REVIEW':
                failure = failure_for(code='NEEDS_REVIEW')
        snapshot = graph.get_state(config)
        if error_type == 'ManualPause':
            checkpoint_id = snapshot.config.get('configurable', {}).get('checkpoint_id')
            paused_step = goal_review['step'] if goal_review else paused_before
            if not snapshot.next or not checkpoint_id or (paused_step is not None and snapshot.next != (paused_step,)):
                raise Conflict('No durable checkpoint is available for this pause')
            try:
                if goal_review:
                    control.record_manual_pause(checkpoint_id, goal_review=goal_review)
                else:
                    control.record_manual_pause(checkpoint_id, paused_before=paused_before)
            except (RunCancelled, BudgetExceeded) as error:
                error_type, failure = type(error).__name__, failure_for(error)
            else:
                if paused_before is not None:
                    event('breakpoint_hit', node=paused_before, checkpoint_id=checkpoint_id)
                if goal_review:
                    event('goal_review_required', node=goal_review['step'], check=goal_review['kind'])
        decision = None
        if error_type == 'PlanDecisionRequired':
            decision = dict(snapshot.values['plan_blocks'][snapshot.next[0]])
            failure = decision['failure']
        elif (adaptive and failure and error_type != 'ReplayBlocked'
              and revisions.repairable_failure(manifest, failure['code'])):
            try:
                decision = revise(snapshot, failure)
            except (Conflict, Denied, OSError, RunCancelled, BudgetExceeded) as error:
                error_type, failure = type(error).__name__, failure_for(error)
            if isinstance(decision, revisions.AdoptedRevision):
                return decision
            if decision and not manifest['purpose_workflow'].get('review_plan_changes'):
                step = decision['node_id']
                blocks = {**snapshot.values.get('plan_blocks', {}), step: {**decision, 'failure': failure}}
                state = {**snapshot.values, 'plan_blocks': blocks}
                frozen = manifest['purpose_workflow']
                next_step = ready_router(validated, policy, frozen['agents'],
                                         checked_steps=frozen.get('goal_checks', {}))(state)
                if next_step not in blocks and next_step != END:
                    saved = graph.update_state(config, state, as_node=START)
                    event('plan_decision_deferred', node=step, next_node=next_step)
                    return revisions.PendingBranches(saved['configurable']['checkpoint_id'])
        report = snapshot_report(manifest, snapshot, ledger, error_type)
        if failure and snapshot.next:failure['node_id']=snapshot.next[0]
        report['failure']=failure
        if decision:
            if revisions.supports_columns(manifest):
                decision['repair_scope'] = revisions.repair_scope(
                    validated.spec, snapshot.values['completed'], decision['node_id'])
            decision.update(revision=len(history), checkpoint_id=report['checkpoint_id'], failure=failure)
            report.update(status='NEEDS_REVIEW', error_type='PlanDecisionRequired', plan_decision=decision)
            for step, pending in snapshot.values.get('plan_blocks', {}).items():
                if step in report['nodes'] and pending.get('kind') == material_dispatch.METHOD:
                    report['nodes'][step] = 'WAITING_CHOICE'
            report['nodes'][decision['node_id']] = 'NEEDS_REVIEW'
            event('plan_decision', decision=decision)
        report['runtime'] = control.summary()
        _apply_content_model_failure(report, control, content_steps)
        _update_breakpoint_report(report, control)
        if frozen := manifest.get('purpose_workflow'):
            report['purpose_progress'] = purpose_progress(frozen['trace'], report)
            if 'agents' in frozen:
                report['business_agents'] = agent_progress(frozen, report, control=control)
    if deliveries is not None and declarations and report['status'] == 'SUCCEEDED':
        try:
            deliveries.record_success(manifest, declarations)
        except (Conflict, Denied, OSError, sqlite3.Error):
            archive_errors.add('snapshot')
    if archive_errors:
        report['delivery_failure'] = failure_for(code='DELIVERY_ARCHIVE_FAILED')
    requirements = manifest.get('purpose_workflow', {}).get('requirements')
    if requirements is not None:
        report['task_progress'] = task_progress(requirements, report)
    control.close_manual_pause_window()
    write_json(run_dir / 'report.json', report)
    if report['status'] == 'PAUSED' and control.setting('cancelled'):
        report = workflow_status(run_dir, _stopped=True)
        write_json(run_dir / 'report.json', report)
    if deliveries is not None and declarations and report['status'] == 'SUCCEEDED':
        state = 'failed'
        try:
            archived = deliveries.finalize(manifest, declarations)
            state = archived['state']
        except (Conflict, Denied, OSError, sqlite3.Error):
            state = 'failed'
        if state == 'failed':
            report['delivery_failure'] = failure_for(code='DELIVERY_ARCHIVE_FAILED')
        if requirements is not None:
            report['task_progress'] = task_progress(requirements, report, archive_state=state)
        if requirements is not None or state == 'failed':
            write_json(run_dir / 'report.json', report)
    return report, run_dir


def prepare_workflow(spec: WorkflowSpec | PurposeWorkflowSpec, workspace: Path, runs_root: Path, *, run_id=None, options=None,
                     provenance=None, editor_snapshot=None, artifact_tasks=None, goal_authorization=None,
                     browser_authorized=False, computer_authorized=False, computer_capabilities=None,
                     content_authorized=False, content_gateway=None, browser_collection=None,
                     browser_collection_authorized=False, exact_browser_host=False, review_plan_changes=False,
                     pause_before: tuple[str, ...] = ()):
    policy = workflow_file_policy(workspace)
    authored = spec if isinstance(spec, PurposeWorkflowSpec) else None
    if type(review_plan_changes) is not bool or (review_plan_changes and authored is None):
        raise Conflict('Plan change review requires a purpose workflow')
    if authored is not None:
        compiled, artifact_tasks = prepare_purpose(authored, computer_capabilities)
        if artifact_tasks and computer_authorized is not True:
            raise Denied('Authorize the bound applications before starting this workflow')
        if goal_authorization is not None or provenance is not None:
            raise Conflict('Purpose workflows require the current admission contract')
        spec = compiled.execution
    validated = validate_workflow(spec, policy, artifact_tasks=artifact_tasks, allow_content=authored is not None)
    if (not isinstance(pause_before, tuple) or any(not isinstance(step, str) for step in pause_before)
            or (pause_before and (authored is None or len(set(pause_before)) != len(pause_before)
                                  or not set(pause_before).issubset(validated.order)))):
        raise tagged(Conflict('Breakpoints must name distinct execution steps in a v5 workflow'),
                     'INVALID_REQUEST', field='pause_before')
    if provenance is not None and provenance['version']!=validated.spec.digest:
        raise Conflict('Draft revision differs from the immutable execution definition')
    if editor_snapshot is not None and editor_snapshot['version'] != validated.spec.digest:
        raise Conflict('Saved workflow revision differs from the immutable execution definition')
    needs_browser = uses_public_browser(validated.spec)
    if needs_browser and browser_authorized is not True:
        raise tagged(Denied('Authorize public browsing before starting this workflow'), 'PUBLIC_WEB_AUTHORIZATION')
    browser_sites = public_browser_grant(validated, exact_host=exact_browser_host) if needs_browser else None
    collection_steps = browser_collection_steps(validated.spec)
    if collection_steps and (authored is None or browser_collection_authorized is not True or
                             browser_collection is None or not browser_collection.configured):
        raise tagged(Denied('Authorize the configured browser collection model for this workflow'),
                     'BROWSER_COLLECTION_AUTHORIZATION')
    if collection_steps:
        from flowcraft.workflows.web_collection import collection_modes
        if browser_collection.binding()['mode'] not in collection_modes(browser_collection, validated):
            raise tagged(Denied('The selected browser collection mode does not support this workflow'),
                         'BROWSER_COLLECTION_AUTHORIZATION')
    content_steps = content_step_ids(validated.spec)
    if content_steps:
        if content_authorized is not True and not optional_content_authorization(validated, content_steps):
            raise tagged(Denied('Authorize sending the selected materials to the content model'),
                         'MODEL_CONTENT_AUTHORIZATION')
        if content_authorized is True:
            content_model = _content_run_model(content_gateway)
    goal_authorization = (validate_goal_authorization(goal_authorization or GoalAuthorization(), policy)
                          if any(isinstance(node, GoalNodeSpec) for node in validated.spec.nodes) else None)
    options = options or (RunOptions(budget=DEFAULT_GOAL_BUDGET) if goal_authorization is not None else RunOptions())
    if collection_steps and 'budget' not in options.model_fields_set:
        options = options.model_copy(update={'budget': DEFAULT_BROWSER_CU_BUDGET})
    elif (authored is not None and 'budget' not in options.model_fields_set
          and any(isinstance(task.task, VisualArtifactTask) for task in artifact_tasks.values())):
        options = options.model_copy(update={'budget': DEFAULT_DESKTOP_CU_BUDGET})
    run_id = str(uuid.UUID(run_id)) if run_id else str(uuid.uuid4())
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / 'workflow.json').write_text(validated.spec.canonical_json, encoding='utf-8')
    control = RuntimeControl(run_dir, options)
    control.configure_breakpoints([step for step in validated.order if step in pause_before])
    manifest = {'run_id': run_id, 'version': validated.spec.digest, 'workspace': str(policy.root),
                'options':options.model_dump(),
                'schedule': list(validated.order), 'started_utc': datetime.now(timezone.utc).isoformat()}
    if authored is not None:
        manifest['purpose_workflow'] = purpose_manifest(authored, compiled, artifact_tasks)
        manifest['purpose_workflow']['requirements'] = freeze_requirements(
            authored, manifest['purpose_workflow'], run_deliverables(validated.spec, manifest))
        if review_plan_changes:
            manifest['purpose_workflow']['review_plan_changes'] = True
        manifest['adaptive_planning'] = revisions.STRATEGY
        if _shareable_file_graph(validated.spec):
            manifest['executor_sharing'] = 'local-read-v1'
        (run_dir / 'authored-workflow.json').write_text(authored.canonical_json, encoding='utf-8')
        with control.db() as db:
            db.execute('INSERT INTO settings VALUES(?,?)',
                       ('plan_revisions', json.dumps({'base': manifest['version'], 'strategy': revisions.STRATEGY,
                                                      'entries': []})))
            db.execute('INSERT INTO settings VALUES(?,?)',
                       ('purpose_binding', json.dumps(manifest['purpose_workflow'], ensure_ascii=False)))
    if validated.spec.deliverables:
        manifest['delivery_archive'] = True
    if goal_authorization is not None:
        manifest['goal_authorization'] = goal_authorization.model_dump(mode='json')
        with control.db() as db:
            db.execute('INSERT INTO settings VALUES(?,?)', ('goal_binding', json.dumps(_goal_binding(manifest))))
    if needs_browser:
        manifest['browser_authorized'] = True
        manifest['browser_sites'] = browser_sites
        if collection_steps:
            manifest['browser_collection'] = {**browser_collection.binding(), 'steps': list(collection_steps)}
            from flowcraft.workflows.replanning import pagination
            if any(pagination.eligible(validated.inputs[step]) for step in collection_steps):
                manifest['browser_page_strategy'] = pagination.STRATEGY
            if any(getattr(validated.inputs[step], 'rank_by', None) for step in collection_steps):
                manifest['browser_rank_strategy'] = 'observed-rank-v1'
            if (manifest['browser_collection']['mode'] == 'public_interactive' and
                    any(getattr(validated.inputs[step], 'search_goal', None) == 'detail' for step in collection_steps)):
                from flowcraft.workflows.interactive_search import DETAIL_DECISION_STRATEGY
                manifest['browser_detail_strategy'] = DETAIL_DECISION_STRATEGY
        with control.db() as db:
            db.execute('INSERT INTO settings VALUES(?,?)', ('browser_binding', json.dumps(_browser_binding(manifest))))
    if content_steps and content_authorized is True:
        manifest['content_processing'] = {'model': content_model, 'steps': list(content_steps)}
        with control.db() as db:
            db.execute('INSERT INTO settings VALUES(?,?)', ('content_binding', json.dumps(_content_binding(manifest))))
    if provenance is not None:
        manifest['editing']={key:provenance[key] for key in ('draft_id','revision','version','candidate_version','layout_version','source','plan_id','metrics')}
        if workflow_id := provenance.get('workflow_id'):
            manifest['workflow_id'] = workflow_id
        write_json(run_dir/'editing.json',provenance)
        write_json(run_dir/'candidate-workflow.json',provenance['candidate'])
        write_json(run_dir/'canvas-layout.json',provenance['layout'])
    if editor_snapshot is not None:
        manifest['workflow_file'] = editor_snapshot['workflow_file']
        manifest['workflow_id'] = editor_snapshot['workflow_file']['workflow_id']
        manifest['editing'] = {key: value for key, value in editor_snapshot.items()
                               if key not in {'workflow_file', 'layout', 'candidate'}}
        write_json(run_dir / 'editing.json', editor_snapshot)
        write_json(run_dir / 'canvas-layout.json', editor_snapshot['layout'])
        if editor_snapshot.get('candidate') is not None:
            write_json(run_dir / 'candidate-workflow.json', editor_snapshot['candidate'])
    references, file_references = {}, set()
    for node in validated.spec.nodes:
        if isinstance(node, NodeSpec) and node.tool == REUSE_ARTIFACT:
            source = validated.inputs[node.id]
            key = (source.run_id, source.node, source.output)
            references[key] = None
            file_references.add(key)
        if not isinstance(node, GoalNodeSpec):
            continue
        for name, value in node.inputs.items():
            if isinstance(value, ArchivedOutputRef):
                key = (value.run_id, value.node, value.output)
                expected = node.input_types.get(name) or ('table' if value.columns else None)
                if expected and references.get(key) not in {None, expected}:
                    raise Conflict('An archived output is requested as two different content types')
                references[key] = expected or references.get(key)
    if references:
        from flowcraft.workflows.deliveries import DeliveryStore
        DeliveryStore(runs_root, policy.root).bind_inputs(manifest, references,
                                                         expected_kinds={key: kind for key, kind in references.items() if kind},
                                                         file_required=file_references)
    write_json(run_dir / 'report.json', {**manifest, **control.breakpoint_report(), 'status': 'QUEUED', 'outputs': {},
                                       'nodes':{n:'PENDING' for n in validated.order},
                                       'next_nodes': [], 'checkpoint_id': None})
    write_json(run_dir / 'manifest.json', manifest)
    manifest_published(run_dir)
    return validated,policy,manifest,run_dir


def _shareable_file_graph(spec):
    return bool(spec.nodes) and all(
        isinstance(node, NodeSpec) and node.tool in {'file.inspect', 'file.verify', 'file.find', 'text.read'}
        for node in spec.nodes
    )


def run_workflow(spec: WorkflowSpec | PurposeWorkflowSpec, workspace: Path, runs_root: Path, *, run_id=None, event_callback=None,
                 options=None, gateway=None, background_factory=None, prepared=False, artifact_tasks=None,
                 goal_authorization=None, goal_environments=(), browser_authorized=False,
                 computer_authorized=False, computer_capabilities=None, content_authorized=False, content_gateway=None,
                 browser_collection=None, browser_collection_authorized=False, review_plan_changes=False,
                 pause_before: tuple[str, ...] = ()):
    if prepared:
        if pause_before:
            raise Conflict('Prepared runs use the breakpoints frozen at admission')
        if (goal_authorization is not None or browser_authorized or computer_authorized or content_authorized
                or browser_collection_authorized or review_plan_changes):
            raise Conflict('Prepared runs use the authorization frozen at admission')
        run_dir = runs_root/str(uuid.UUID(run_id))
        manifest,saved = saved_run(run_dir)
        expected = (manifest.get('purpose_workflow', {}).get('version')
                    if isinstance(spec, PurposeWorkflowSpec) else saved.digest)
        if expected != spec.digest or Path(manifest['workspace']).resolve() != Path(workspace).resolve():
            raise Conflict('Queued workflow differs from its saved definition')
        policy=workflow_file_policy(workspace)
        if 'purpose_workflow' in manifest:
            artifact_tasks = restore_computer_tasks(run_dir, manifest, saved, computer_capabilities)
        validated=validate_workflow(saved,policy,artifact_tasks=artifact_tasks,
                                   allow_content='purpose_workflow' in manifest)
    else:
        validated,policy,manifest,run_dir=prepare_workflow(spec,workspace,runs_root,run_id=run_id,options=options,
                                                         artifact_tasks=artifact_tasks, goal_authorization=goal_authorization,
                                                         browser_authorized=browser_authorized,
                                                         computer_authorized=computer_authorized,
                                                         computer_capabilities=computer_capabilities,
                                                         content_authorized=content_authorized, content_gateway=content_gateway,
                                                         browser_collection=browser_collection,
                                                         review_plan_changes=review_plan_changes,
                                                         pause_before=pause_before,
                                                         browser_collection_authorized=browser_collection_authorized)
        if 'purpose_workflow' in manifest:
            artifact_tasks = restore_computer_tasks(run_dir, manifest, validated.spec, computer_capabilities)
    # Only local, non-publishing file reads may share the executor. The full
    # frozen graph determines eligibility; resume and all other tools stay exclusive.
    read_only = manifest.get('executor_sharing') == 'local-read-v1' and _shareable_file_graph(validated.spec)
    with executor_lock(runs_root, read_only=read_only), run_lock(run_dir):
        report=json.loads((run_dir/'report.json').read_text(encoding='utf-8'))
        if report['status']!='QUEUED':
            raise Conflict('Prepared run has already started; use checkpoint recovery')
        control = RuntimeControl.for_execution(run_dir)
        report['status']='RUNNING'
        write_json(run_dir/'report.json',report)
        return continue_graph(validated, policy, manifest, run_dir, control=control, event_callback=event_callback,
                              gateway=gateway,background_factory=background_factory,artifact_tasks=artifact_tasks,
                              goal_environments=goal_environments, content_gateway=content_gateway,
                              browser_collection=browser_collection)


def resume_workflow(run_dir, *, expected_version=None, expected_checkpoint=None, event_callback=None,
                    gateway=None,background_factory=None,artifact_tasks=None, goal_environments=(),
                    computer_capabilities=None, content_gateway=None, retry_unsent_model=False,
                    retry_unknown_model=None, expected_model_calls=None, browser_collection=None,
                    plan_choice=None, expected_plan_revision=None):
    with executor_lock(run_dir.parent),run_lock(run_dir):
        manifest, spec = saved_run(run_dir)
        if expected_version and expected_version != manifest['version']:
            raise Conflict('Workflow version changed; recovery is blocked')
        previous = json.loads((run_dir / 'report.json').read_text(encoding='utf-8'))
        if previous['status'] in {'REJECTED','CANCELLED','BUDGET_EXCEEDED'}:
            raise Denied('A rejected run cannot be resumed; create a new workflow run')
        stop_code = (previous.get('failure') or {}).get('code')
        if stop_code in CLOSED_WINDOW_STOPS and previous['status'] == 'FAILED':
            raise tagged(Conflict('The private window associated with this input is closed'), stop_code)
        control = RuntimeControl.for_execution(run_dir)
        control.close_manual_pause_window()
        if control.setting('cancelled'):
            control.check()
        if control.setting('pending_edit'):
            from flowcraft.workflows.paused_edit import finish_pending_edit
            finish_pending_edit(run_dir, control)
            previous = json.loads((run_dir / 'report.json').read_bytes())
        paused_checkpoint = control.manual_pause_checkpoint()
        if paused_checkpoint or previous['status'] == 'PAUSED':
            if (not paused_checkpoint or expected_checkpoint not in {None, paused_checkpoint}
                    or retry_unsent_model or retry_unknown_model is not None or plan_choice is not None):
                raise Conflict('The paused checkpoint changed; refresh before continuing')
            expected_checkpoint = paused_checkpoint
            if control.breakpoint_report().get('goal_review'):
                raise Conflict('Review the business requirement and confirm a revised plan before continuing')
        decision = previous.get('plan_decision')
        if decision and len(revisions.load_history(control, manifest)) > decision['revision']:
            decision = None  # Adoption committed before the old decision was removed from the public report.
        if plan_choice is not None:
            if (not decision or retry_unsent_model or retry_unknown_model is not None
                    or expected_version != manifest['version'] or not expected_checkpoint
                    or expected_checkpoint != decision['checkpoint_id'] or type(expected_plan_revision) is not int
                    or expected_plan_revision != decision['revision'] or not revisions.accepts_choice(decision, plan_choice)
                    or expected_plan_revision != len(revisions.load_history(control, manifest))):
                raise Conflict('The plan decision changed; refresh before choosing a route')
        elif decision:
            return previous, run_dir
        model_continuation = None
        unknown_model_retry = None
        if retry_unknown_model is not None:
            if retry_unsent_model:
                raise Conflict('Choose only one kind of model continuation')
            if type(expected_model_calls) is not int or expected_model_calls < 1:
                raise Conflict('The confirmation must identify the stopped model request')
            if expected_version != manifest['version'] or not expected_checkpoint or expected_checkpoint != previous.get('checkpoint_id'):
                raise Conflict('Checkpoint changed; refresh before continuing')
            continuation = resumable_unknown_model(previous, control, content_step_ids(spec))
            if continuation is None:
                raise tagged(Conflict('No unconfirmed content request is eligible for an extra attempt'),
                             'MODEL_CONTINUATION_UNAVAILABLE')
            unknown_model_retry = (*continuation, str(uuid.UUID(retry_unknown_model)), expected_model_calls)
        elif retry_unsent_model:
            if not expected_checkpoint or expected_checkpoint != previous.get('checkpoint_id'):
                raise Conflict('Checkpoint changed; refresh before continuing')
            model_continuation = resumable_unsent_model(previous, control, content_step_ids(spec))
            if model_continuation is None:
                raise tagged(Conflict('No confirmed unsent model request is eligible to continue'),
                             'MODEL_CONTINUATION_UNAVAILABLE')
        elif previous['status'] == 'FAILED' and previous.get('model_failure'):
            if expected_checkpoint and previous.get('checkpoint_id') != expected_checkpoint:
                raise Conflict('Checkpoint changed; refresh before continuing')
            return previous, run_dir
        policy = workflow_file_policy(Path(manifest['workspace']))
        if 'purpose_workflow' in manifest:
            artifact_tasks = restore_computer_tasks(run_dir, manifest, spec, computer_capabilities)
        validated = validate_workflow(spec, policy, artifact_tasks=artifact_tasks,
                                      allow_content='purpose_workflow' in manifest)
        if workflow_id := manifest.get('workflow_id'):
            from flowcraft.workspace.workflow_files import workflow_locked
            with workspace_file_lock(run_dir.parent):
                if active_workflow_run(run_dir.parent, policy.root, workflow_id, exclude=run_dir.name):
                    raise workflow_locked()
        return continue_graph(validated, policy, manifest, run_dir, control=control, resume=True, event_callback=event_callback,
                              expected_checkpoint=expected_checkpoint,gateway=gateway,background_factory=background_factory,
                              artifact_tasks=artifact_tasks, goal_environments=goal_environments, content_gateway=content_gateway,
                              browser_collection=browser_collection,
                              model_continuation=model_continuation, unknown_model_retry=unknown_model_retry,
                              plan_choice=plan_choice, plan_decision=decision, paused_checkpoint=paused_checkpoint)


def pause_workflow(run_dir, *, expected_version=None, request_id=None):
    manifest, _ = saved_run(run_dir)
    if expected_version is not None and expected_version != manifest['version']:
        raise Conflict('Workflow version changed; refresh before pausing')
    if request_id is not None:
        request_id = str(uuid.UUID(str(request_id)))
    control = RuntimeControl.for_execution(run_dir)
    # The active executor owns the checkpoint. Only it may mark a pause settled.
    control.request_manual_pause(request_id, live=has_live_executor(run_dir))
    return workflow_status(run_dir)


def cancel_workflow(run_dir):
    # Cancellation must not wait for the execution lock held by the running worker.
    manifest, spec = saved_run(run_dir)
    report = json.loads((run_dir/'report.json').read_text(encoding='utf-8'))
    if report['status'] in {'SUCCEEDED','FAILED','REJECTED','NEEDS_REVIEW','CANCELLED','BUDGET_EXCEEDED'}:
        return report
    try:
        control = RuntimeControl(run_dir, create=False)
    except FileNotFoundError:
        raise Conflict('Saved runtime is unavailable for cancellation') from None
    control.cancel()
    report.update(status='CANCELLING',runtime=control.summary())
    _update_breakpoint_report(report, control)
    try:
        # Nonblocking: a live worker retains its lock until it observes cancellation.
        # A queued, waiting or crashed worker has no lock; cancellation can settle durably.
        with run_lock(run_dir):
            report=json.loads((run_dir/'report.json').read_text(encoding='utf-8'))
            if report['status'] not in {'SUCCEEDED','FAILED','REJECTED','NEEDS_REVIEW','CANCELLED','BUDGET_EXCEEDED'}:
                paused = control.manual_pause_checkpoint()
                if paused:
                    report = workflow_status(run_dir, _stopped=True)
                elif 'goal_authorization' in manifest and goal_run_unconfirmed(run_dir):
                    report.update(status='NEEDS_REVIEW', error_type='ReplayBlocked',
                                  failure=failure_for(code='NEEDS_REVIEW'), goal_evidence=goal_evidence(run_dir))
                elif _content_request_unconfirmed(control, content_step_ids(spec)) or _calendar_create_unconfirmed(run_dir, spec):
                    report.update(status='NEEDS_REVIEW', error_type='ReplayBlocked',
                                  failure=failure_for(code='NEEDS_REVIEW'))
                else:
                    report['status'] = 'CANCELLED'
                    for node,state in report['nodes'].items():
                        if state == 'WAITING_APPROVAL':
                            report['nodes'][node] = 'CANCELLED'
                report.update(pending_approval=None, runtime=control.summary())
                write_json(run_dir/'report.json',report)
    except Conflict:
        if control.manual_pause_checkpoint():
            return workflow_status(run_dir, _stopped=True)
    return report


def decide_workflow(run_dir, *, version, action_digest, allowed, decision_id):
    with run_lock(run_dir):
        manifest, _ = saved_run(run_dir)
        control = RuntimeControl.for_execution(run_dir)
        _saved_goal_authorization(control, manifest)
        if manifest['version'] != version:
            raise Conflict('Approval version does not match the saved workflow')
        ledger = Ledger(run_dir / 'actions.sqlite3')
        existing = ledger.decision(decision_id)
        if existing is not None:
            if existing['digest'] != action_digest or bool(existing['allowed']) != allowed:
                raise Conflict('Decision ID was reused with different approval parameters')
            return  # Idempotent delivery never renews or consumes a decision twice.
        report = json.loads((run_dir / 'report.json').read_text(encoding='utf-8'))
        pending = report.get('pending_approval')
        if report['status'] != 'WAITING_APPROVAL' or not pending or pending['digest'] != action_digest:
            raise Conflict('This approval is no longer pending; refresh the run')
        p = ledger.get_proposal(manifest['run_id'], pending['action_id'])
        if p is None or p.digest != action_digest:
            raise Conflict('Approval action changed')
        if p.capability == 'calendar.submit':
            if allowed:
                from flowcraft.workflows.nodes.calendar import validate_calendar_approval, calendar_review
                if calendar_review(run_dir,p) is None:
                    raise Conflict('The calendar approval summary could not be verified')
                validate_calendar_approval(Path(manifest['workspace']),p)
        else:
            workflow_file_policy(Path(manifest['workspace'])).validate(p)
        ledger.decide(p, allowed, actor='local-ui-operator', decision_id=decision_id)
        if not allowed:
            report.update(status='REJECTED', error_type='Denied', pending_approval=None)
            node = pending.get('node_id', p.action_id)
            report['nodes'][node] = 'REJECTED'
            report['failure']=failure_for(Denied('Operator rejected this action'),node_id=node)
            write_json(run_dir / 'report.json', report)


def workflow_status(run_dir: Path, *, _stopped=False):
    # Never invoke tools on inspection. A committed edit interrupted between
    # journal and report can finish its checkpoint switch under the run lock.
    manifest = json.loads((run_dir / 'manifest.json').read_text(encoding='utf-8'))
    report = json.loads((run_dir / 'report.json').read_text(encoding='utf-8'))
    goal_run = 'goal_authorization' in manifest
    browser_run = manifest.get('browser_authorized') is True
    content_run = 'content_processing' in manifest
    queued_content_resume = report['status'] == 'QUEUED' and content_run and bool(report.get('checkpoint_id'))
    queued_plan_choice = report['status'] == 'QUEUED' and bool(report.get('plan_decision'))
    control = RuntimeControl(run_dir, create=False) if (run_dir / 'runtime.sqlite3').is_file() else None
    if control is not None and control.setting('pending_edit') and not control.setting('cancelled'):
        from flowcraft.workflows.paused_edit import finish_pending_edit
        if _stopped:
            finish_pending_edit(run_dir, control)
        else:
            with run_lock(run_dir):
                finish_pending_edit(run_dir, control)
        report = json.loads((run_dir / 'report.json').read_bytes())
    pause_window = control is not None and control.setting('manual_pause_window')
    paused_checkpoint = (control.manual_pause_checkpoint()
                         if control is not None and report['status'] in {'PAUSED', 'RUNNING', 'CANCELLING'} else None)
    active = (not _stopped
              and (pause_window or report['status'] in {'RUNNING', 'CANCELLING'}
                   or queued_content_resume or queued_plan_choice)
              and has_live_executor(run_dir))
    checkpoint_path = run_dir / 'checkpoints.sqlite3'
    count = 0
    if checkpoint_path.is_file():
        with closing(sqlite3.connect(checkpoint_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='checkpoints' AND type='table'").fetchone():
                count = db.execute('SELECT count(*) FROM checkpoints WHERE thread_id=?',
                                   (manifest['run_id'],)).fetchone()[0]
    if active:
        if control is not None and control.setting('cancelled'):
            report['status'] = 'CANCELLING'
        elif paused_checkpoint:
            report['status'] = 'PAUSING'
        elif pause_window:
            report['status'] = 'PAUSING' if control.setting('pause_requested') else 'RUNNING'
        _update_breakpoint_report(report, control)
        return {**report, 'persisted_checkpoint_count': count}
    cancelled_pause = paused_checkpoint and control.setting('cancelled')
    history = []
    if revisions.enabled(manifest):
        history = revisions.load_history(RuntimeControl(run_dir, create=False), manifest)
        if history:
            from flowcraft.workflows.paused_edit import effective_manifest
            manifest = effective_manifest(manifest, history)
        if len(history) > len(report.get('plan_revisions', [])) and not paused_checkpoint:
            # Adoption committed just before the worker stopped or updated its public report.
            report = {**report, 'status': 'RUNNING'}
            report.pop('plan_decision', None)
        if history:
            report['plan_revisions'] = revisions.summarize_history(history)
    if queued_plan_choice and report.get('plan_decision'):
        # A cold queued choice has not committed. Re-open the original decision.
        report = {**report, 'status': 'NEEDS_REVIEW'}
    content_control = control if content_run else None
    unconfirmed = False
    if report['status'] in {'RUNNING', 'FAILED', 'INTERRUPTED', 'CANCELLING', 'PAUSED'} or queued_content_resume:
        unconfirmed = goal_run and goal_run_unconfirmed(run_dir)
        if not unconfirmed and (browser_run or content_run or 'purpose_workflow' in manifest):
            _, spec = saved_run(run_dir)
            unconfirmed = requires_workflow_route_review(run_dir, spec)
            if not unconfirmed and content_control is not None:
                unconfirmed = _content_request_unconfirmed(content_control, content_step_ids(spec))
    recovered_pause = False
    if report['status'] in {'RUNNING', 'PAUSED'} or queued_content_resume or paused_checkpoint:
        manifest, spec = saved_run(run_dir)
        if history:
            spec = revisions.rebuild_execution_graph(spec, history)
            manifest = {**effective_manifest(manifest, history), 'schedule': [node.id for node in spec.nodes],
                        'plan_revisions': revisions.summarize_history(history)}
        policy = workflow_file_policy(Path(manifest['workspace']))
        # Reconstruct an existing graph only to read its checkpoint. This never
        # invokes nodes, and execution still requires the original host grants.
        if count:
            if paused_checkpoint or goal_run or browser_run or content_run or 'purpose_workflow' in manifest:
                # Cold inspection must still work after a declared file target
                # has been moved, replaced, or redirected since dispatch.
                validated = ValidatedWorkflow(spec, tuple(manifest['schedule']), {})
            else:
                historical_nodes = {node.id: True for node in spec.nodes
                                    if isinstance(node, NodeSpec) and node.tool == BACKGROUND_ARTIFACT}
                validated = validate_workflow(spec, policy, artifact_tasks=historical_nodes)
            ledger = Ledger(run_dir / 'actions.sqlite3')
            with graph_for(validated, policy, ledger, checkpoint_path, lambda *a, **k: None, manifest=manifest) as graph:
                snapshot = graph.get_state({'configurable': {'thread_id': manifest['run_id']}})
            if snapshot.values:
                if paused_checkpoint:
                    unconfirmed = unconfirmed or bool(ledger.undecided_effects(manifest['run_id']))
                    durable_checkpoint = snapshot.config.get('configurable', {}).get('checkpoint_id')
                    if not snapshot.next or durable_checkpoint != paused_checkpoint:
                        unconfirmed = True
                    error_type = ('ReplayBlocked' if unconfirmed else
                                  'RunCancelled' if cancelled_pause else 'ManualPause')
                elif report['status'] == 'PAUSED':
                    # A pause report alone cannot attest that the executor reached this boundary.
                    unconfirmed, error_type = True, 'ReplayBlocked'
                else:
                    error_type = 'ReplayBlocked' if unconfirmed else 'Interrupted' if snapshot.next else None
                recovered = snapshot_report(manifest, snapshot, ledger, error_type)
                if queued_content_resume and report.get('finished_utc') and recovered['next_nodes'] == report['next_nodes']:
                    recovered['finished_utc'] = report['finished_utc']
                if (error_type == 'ManualPause' and report['status'] == 'PAUSED'
                        and report.get('checkpoint_id') == paused_checkpoint):
                    recovered.update({key: report[key] for key in ('finished_utc', 'failure', 'delivery_failure')
                                      if key in report})
                recovered_pause = bool(paused_checkpoint)
                report = recovered
                if error_type == 'Interrupted':
                    report['status'] = 'INTERRUPTED'
                    report['nodes'][snapshot.next[0]] = 'INTERRUPTED'
        if paused_checkpoint and not recovered_pause:
            unconfirmed = True
    if unconfirmed:
        node = next(iter(report['next_nodes']), None)
        report.update(status='NEEDS_REVIEW', error_type='ReplayBlocked',
                      failure=failure_for(code='NEEDS_REVIEW', node_id=node))
        if goal_run:
            report['goal_evidence'] = goal_evidence(run_dir)
        if node is not None:
            report['nodes'][node] = 'NEEDS_REVIEW'
    if content_control is not None and report['status'] in {'FAILED', 'INTERRUPTED', 'NEEDS_REVIEW'}:
        report.pop('model_failure', None)
        _apply_content_model_failure(report, content_control, manifest['content_processing']['steps'])
    _update_breakpoint_report(report, control)
    frozen = manifest.get('purpose_workflow', {})
    if 'agents' in frozen:
        report['purpose_progress'] = purpose_progress(frozen['trace'], report)
        report['business_agents'] = agent_progress(frozen, report, control=control)
    if recovered_pause:
        report.update(runtime=control.summary())
        if 'requirements' in frozen:
            report['task_progress'] = task_progress(frozen['requirements'], report)
    return {**report, 'persisted_checkpoint_count': count}
