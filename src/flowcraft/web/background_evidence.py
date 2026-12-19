"""Read-only projection of a parent workflow's admitted background child."""

from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Annotated
import uuid

from fastapi import HTTPException, Path as RoutePath, Request, Response

from flowcraft.computer import task_service as computer_task_cli
from flowcraft.execution.file_policy import Conflict, CopyProposal, Denied
from flowcraft.computer.artifact_handoff import ArtifactApplication
from flowcraft.computer.artifact_task import live_approval
from flowcraft.computer.diagnostic_stages import ACTION_STAGES, DECISION_STAGES, project_diagnostic
from flowcraft.computer.session import safe
from flowcraft.computer.protocol import DECISION_DENIALS, canonical_uuid, normalize_dispatch_receipt
from flowcraft.computer.video_observation import DecodedVideoReference, match_recorded_video
from flowcraft.records import json_digest as digest
from flowcraft.artifacts.preview_frames import MAX_BYTES, _png
from flowcraft.workflows.definition import BACKGROUND_ARTIFACT
from flowcraft.workflows.nodes.computer_artifact import staged_computer_artifact


_NODE = r'^[A-Za-z][A-Za-z0-9_]{0,47}$'
_RECORD_BYTES = 256 * 1024
_ACTION_LIMIT = 64  # BackgroundTask admits at most 64 steps.
_ACTION_STATES = {'IN_FLIGHT', 'VERIFIED', 'UNKNOWN'}
_CHILD_STATES = {'SUCCEEDED', 'FAILED', 'UNKNOWN', 'DENIED', 'CONFLICT', 'UNSUPPORTED', 'NO_PROGRESS',
                 'CANCELLED', 'BUDGET_EXCEEDED', 'BLOCKED', 'NEEDS_APPROVAL', 'MODEL_UNCONFIRMED'}
_WINDOW_ADMISSION_STATES = {'OBSERVING', 'CONFIRMED', 'NO_VISIBLE_WINDOW', 'TASK_DOCUMENT_UNCONFIRMED',
                            'AMBIGUOUS_TASK_WINDOWS', 'TASK_WINDOW_BLOCKED', 'STARTUP_MODAL_BLOCKED', 'STARTUP_DIALOG_VISIBLE', 'WINDOWS_CHANGING',
                            'OBSERVATION_TIMEOUT', 'OBSERVATION_INTERRUPTED'}
_WINDOW_EVIDENCE = {'staged_input_caption', 'staged_input_text', 'staged_input_mdi_caption'}
_READBACK_STATES = {'verified', 'not_observed', 'writing', 'invalid_format', 'changed_after_close',
                    'cleanup_unconfirmed', 'unconfirmed'}
_RECOVERY_EVENTS = ('agent_observation_changed', 'agent_route_unavailable', 'agent_finish_not_confirmed')
_EVENT_ACTIVITY = {
    'observed': 'observe', 'frame_unavailable': 'wait', 'agent_waiting_for_frame': 'wait',
    'condition_observed': 'wait', 'agent_step_observed': 'observe',
    **dict.fromkeys(_RECOVERY_EVENTS, 'observe'),
    'agent_model_reserved': 'decide', 'host_selection_proposed': 'decide',
    'host_state_change_proposed': 'decide', 'host_button_relocated': 'decide', 'agent_image_requested': 'observe',
    'host_dialog_action_selected': 'decide', 'agent_control_query_repeated': 'decide',
    'approval_required': 'approval', 'approval_superseded': 'observe', 'agent_approval_resuming': 'act',
    'action_started': 'act', 'action_verified': 'verify', 'agent_step_verified': 'verify',
    'action_unknown': 'review', 'cancel_requested': 'cleanup', 'closed': 'cleanup',
}
_CORE_CLEANUP = ('worker_released', 'desktop_released', 'confirmed')
NodeId = Annotated[str, RoutePath(pattern=_NODE)]


def _record(path, *, optional=False, limit=_RECORD_BYTES):
    path = safe(path)
    if not path.is_file():
        if optional and not path.exists():
            return None
        raise FileNotFoundError(path)
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Evidence record exceeds its bound')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Invalid evidence record')
    return value


def _rows(path, query, parameters=()):
    path = safe(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.3)) as db:
        return db.execute(query, parameters).fetchall()


def _label(value):
    if isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', value):
        return value
    return None


def _application_name(grant):
    if grant is None:
        return None
    try:
        name = ArtifactApplication.model_validate(grant).binding.name
    except ValueError:
        return None
    if (not re.fullmatch(r"[\w .&+()'’-]{1,80}", name) or not name[0].isalnum() or name != name.strip()
            or '..' in name or re.search(r'\.(?:exe|dll|cmd|bat|lnk|ps1|msi|com)$', name, re.I)
            or re.search(r'[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', name, re.I)):
        return None
    return name


@dataclass(frozen=True)
class ChildEvidence:
    parent: Path
    child: Path | None
    session: Path | None
    association: dict
    target: Path | None
    resource_key: str
    route: dict
    requested: bool
    video_grant: tuple[str, str | None] | None = None
    interface_check: dict | None = None
    application_name: str | None = None
    readback_only: bool | None = None


def _child(runs_root, policy, run_id, node_id, job):
    parent = safe(runs_root / run_id)
    manifest = _record(parent / 'manifest.json')
    node = next((node for node in job['workflow']['nodes'] if node['id'] == node_id), None)
    if (manifest['run_id'] != run_id or job['run_id'] != run_id or manifest['version'] != job['version']
            or Path(manifest['workspace']).resolve() != policy.root or node_id not in manifest['schedule']
            or node is None or node.get('tool') != BACKGROUND_ARTIFACT):
        raise FileNotFoundError('Background node is outside the selected run')
    route = _record(parent / 'capability-routes' / (digest(node_id) + '.json'))
    target_value = node['inputs'].get('target')
    target = policy.scoped(target_value) if target_value is not None else None
    frozen = manifest.get('purpose_workflow')
    step=(frozen or {}).get('computer_steps',{}).get(node_id,{})
    registered=(frozen or {}).get('computer_admissions',{}).get(node_id,{})
    requirement=step.get('verify_observation')
    if requirement!=registered.get('verify_observation'):
        raise Conflict('Window observation requirement differs from the frozen grant')
    admission = frozen['computer_admissions'][node_id] if target is None and frozen else None
    handoff = None
    if target is not None:
        resource_key = os.path.normcase(str(target))
    elif admission is not None and admission.get('readback_only') is False:
        resource = staged_computer_artifact(policy, run_id, node_id, admission['output_suffix'])
        resource_key = os.path.normcase(str(resource))
    else:
        handoff = _record(parent / 'artifact-handoffs' / (node_id + '.json'))
        application = ArtifactApplication.model_validate(handoff['application'])
        if handoff.get('readback_only') is not True:
            raise Conflict('Readback evidence differs from the admitted application')
        resource_key = os.path.normcase(application.binding.executable)
    route_binding = route['binding']
    expected = {'run_id': run_id, 'node_id': node_id, 'resource': digest({'resource_key': resource_key}),
                'workflow_version': job['version']}
    if any(route_binding.get(key) != value for key, value in expected.items()):
        raise Conflict('Route receipt differs from the selected workflow node')
    association = {'run_id': run_id, 'version': job['version'], 'node_id': node_id, 'child_run_id': None}
    backend = _label(route.get('backend'))
    if backend is None:
        raise FileNotFoundError('No admitted artifact conversion route')
    if backend != 'background_cu':
        if requirement is not None:raise Conflict('An independent window observation requires the admitted child')
        return ChildEvidence(parent, None, None, association, target, resource_key, route, False, readback_only=False)
    if handoff is None:
        handoff = _record(parent / 'artifact-handoffs' / (node_id + '.json'))
    readback_only = handoff.get('readback_only', False)
    if type(readback_only) is not bool or (readback_only and (target is not None or handoff.get('output_suffix') != '.json')):
        raise Conflict('Readback evidence differs from the admitted artifact')
    if (handoff.get('verify_observation')!=requirement
            or handoff.get('video_check_sha256')!=registered.get('video_check_sha256')):
        raise Conflict('Window observation receipt differs from the frozen grant')
    if target is None and admission is not None and (
        admission.get('readback_only') != handoff.get('readback_only', False)
        or any(admission.get(key) != handoff.get(key) for key in (
                'application', 'input_suffix', 'output_suffix', 'task_sha256', 'registration_sha256', 'preferred_backend'))
    ):
        raise Conflict('Managed artifact evidence differs from the frozen application grant')
    child_id = canonical_uuid(handoff['child_run_id'])
    association['child_run_id'] = child_id
    if (any(handoff.get(key) != value for key, value in association.items())
            or handoff['target'] != (str(target) if target is not None else None)
            or handoff['resource_key'] != resource_key):
        raise Conflict('Child handoff differs from the frozen parent node')
    binding = {key: value for key, value in handoff.items() if key != 'child_run_id'}
    if (route_binding.get('operation_digest') != digest(binding)
            or (route.get('state') in {'VERIFIED', 'STOPPED'} and route.get('evidence', {}).get('child_run_id') != child_id)):
        raise Conflict('Route receipt differs from the admitted child')
    child = computer_task_cli._directory(child_id)
    request = _record(child / 'request.json', optional=True)
    if request is not None and (request.get('artifact_handoff') != handoff
                                or safe(request['parent_directory']) != parent
                                or request.get('provider') != handoff['provider']
                                or request.get('task_sha256') != handoff['task_sha256']):
        raise Conflict('Child request differs from the parent handoff')
    interface_check = None
    if request is not None and readback_only:
        visual = handoff.get('mode') == 'vision'
        _, task_hash, task = computer_task_cli._task(child / 'task.json', visual=visual)
        if task_hash != handoff['task_sha256'] or not task.expect:
            raise Conflict('Terminal check differs from the admitted child task')
        if visual:
            interface_check = task.interface_check.model_dump()
    return ChildEvidence(parent, child, safe(child.parent.parent / 'sessions' / child_id), association,
                         target, resource_key, route, request is not None,
                         video_grant=(handoff['source_sha256'], handoff.get('video_check_sha256'))
                         if requirement == 'video_content' else None,
                         interface_check=interface_check, application_name=_application_name(handoff.get('application')),
                         readback_only=readback_only if request is not None or not readback_only else None)


def _session_id(child):
    if not child.requested:
        return None
    session = _record(child.session / 'session.json', optional=True)
    if session is None:
        return None
    if session.get('resource_key') != child.resource_key:
        raise Conflict('Computer session differs from the admitted resource')
    return canonical_uuid(session['session_id'])


def _action_rows(child):
    rows = _rows(child.session / 'computer.sqlite3',
                 'SELECT id,state,CASE WHEN length(CAST(record AS BLOB)) <= ? THEN record END'
                 ' FROM actions ORDER BY rowid LIMIT ?',
                 (_RECORD_BYTES, _ACTION_LIMIT + 1))
    if len(rows) > _ACTION_LIMIT:
        raise ValueError('Action ledger exceeds the task step bound')
    actions = []
    for action_id, state, raw in rows:
        record = json.loads(raw)
        association = record.get('workflow', {})
        if (any(association.get(key) != value for key, value in child.association.items())
                or action_id != record.get('action_id') or state not in _ACTION_STATES):
            raise Conflict('Action ledger record differs from the selected child and node')
        action = record.get('action', {}).get('action')
        if action not in {'click', 'open', 'type_text', 'press_key', 'scroll', 'drag', 'key_combo'}:
            raise ValueError('Invalid background task action')
        row = {
            'id': canonical_uuid(action_id), 'state': state, 'action': action,
            'backend': _label(record.get('backend')), 'verification': _label(record.get('verification')),
            'before_frame_id': canonical_uuid(record['before_frame_id']),
            'after_frame_id': canonical_uuid(record['after_frame_id']) if record.get('after_frame_id') else None,
        }
        if row['backend'] == 'screenshot_click':
            receipt = normalize_dispatch_receipt(record.get('dispatch_receipt'), record['action'])
            if receipt is not None:
                row['dispatch_receipt'] = receipt
        if state == 'UNKNOWN':
            failure = project_diagnostic(record.get('failure_diagnostic'), ACTION_STAGES)
            if failure is not None:
                row['failure_diagnostic'] = failure
        actions.append(row)
    return actions


def _observed(child, frame_id=None):
    query = "SELECT json_extract(record,'$.frame_id') FROM events WHERE kind='observed'"
    query += " AND json_extract(record,'$.frame_id')=?" if frame_id else ''
    rows = _rows(child.session / 'computer.sqlite3', query + ' ORDER BY id DESC LIMIT 1',
                 (frame_id,) if frame_id else ())
    return canonical_uuid(rows[0][0]) if rows else None


def _video_observation(child, closed):
    source_sha, reference_sha = child.video_grant
    evidence = child.route.get('evidence') or {}
    proof = evidence.get('video_observation')
    if (
        closed
        and child.requested
        and reference_sha
        and child.route.get('state') == 'VERIFIED'
        and evidence.get('artifact_verified') is True
        and isinstance(proof, dict)
    ):
        try:
            reference = DecodedVideoReference.model_validate(
                _record(child.parent / 'video-observations' / (child.association['node_id'] + '.json'))
            )
            if reference.check.digest == reference_sha and match_recorded_video(
                child.child, source_sha, reference, lambda: None, receipt=proof
            ):
                return {
                    'state': 'verified',
                    'frame_id': proof['frame_id'],
                    'frame_sha256': proof['frame_sha256'],
                    'at_ms': reference.check.at_ms,
                }
        except (OSError, TypeError, ValueError, KeyError, Denied, Conflict):
            pass
    return {'state': 'unverified'}


def _publication(child, policy, job):
    run_id, node_id = (child.association[key] for key in ('run_id', 'node_id'))
    state = 'NOT_PUBLISHED' if child.target is not None else 'NOT_REQUESTED'
    path = str(child.target.relative_to(policy.root)) if child.target is not None else None
    result = {'state': state, 'target': path, 'artifact': None, 'backend': None}
    if (child.route.get('state') != 'VERIFIED'
            or child.route.get('evidence', {}).get('artifact_verified') is not True):
        return result
    output = child.route['output']
    digest_sha = output['sha256']
    if (not re.fullmatch('[0-9a-f]{64}', digest_sha) or type(output['size']) is not int
            or not 0 <= output['size'] <= policy.max_bytes):
        raise ValueError('Invalid verified child artifact metadata')
    result['artifact'] = {'size': output['size'], 'sha256': digest_sha}
    if child.target is None:
        return result
    rows = _rows(child.parent / 'actions.sqlite3',
                 'SELECT digest,state,backend,CASE WHEN length(CAST(proposal AS BLOB))<=? THEN proposal END FROM actions'
                 ' WHERE run_id=? AND action_id=?', (_RECORD_BYTES, run_id, node_id))
    if not rows:
        return result
    proposal_digest, action_state, backend, raw = rows[0]
    proposal = CopyProposal.model_validate_json(raw)
    if (proposal_digest != proposal.digest or proposal.run_id != run_id or proposal.action_id != node_id
            or proposal.target != str(child.target) or proposal.source != output['path']
            or proposal.source_hash != digest_sha or proposal.capability != BACKGROUND_ARTIFACT):
        raise Conflict('Publication action differs from the admitted child artifact')
    pending = job.get('pending_approval') or {}
    if action_state == 'VERIFIED':
        state = 'PUBLISHED'
    elif action_state in {'IN_FLIGHT', 'UNKNOWN'}:
        state = action_state
    elif job['nodes'].get(node_id) in {'REJECTED', 'CANCELLED'}:
        state = job['nodes'][node_id]
    elif job['status'] == 'WAITING_APPROVAL' and pending.get('digest') == proposal_digest:
        state = 'WAITING_APPROVAL'
    return {**result, 'state': state, 'backend': _label(backend)}


def _capture_status(child):
    rows = _rows(child.session / 'computer.sqlite3',
                 "SELECT kind,json_type(record,'$.controls_incomplete') FROM events "
                 "WHERE kind IN ('observed','frame_unavailable') ORDER BY id DESC LIMIT 1")
    if rows:
        kind, incomplete = rows[0]
        if kind == 'frame_unavailable':
            return 'unavailable'
        if incomplete == 'true':
            return 'controls_incomplete'
    return None


def _session_activity(child, in_flight):
    event_kinds = (*_EVENT_ACTIVITY, 'agent_decision_validated', 'agent_stopped', 'approval_decided')
    event_slots = ','.join('?' for _ in event_kinds)
    pending_id = in_flight['id'] if in_flight else None
    rows = _rows(child.session / 'computer.sqlite3',
                 "SELECT kind, CASE kind WHEN 'agent_decision_validated' THEN json_extract(record,'$.action')"
                 " WHEN 'agent_stopped' THEN json_extract(record,'$.state')"
                 " WHEN 'closed' THEN json_type(record,'$.confirmed')"
                 " WHEN 'approval_decided' THEN json_type(record,'$.allowed') END,"
                 " CASE WHEN kind IN ('observed','frame_unavailable') AND ? IS NOT NULL THEN EXISTS ("
                 " SELECT 1 FROM events AS started WHERE started.kind='action_started' AND started.id < recent.id"
                 " AND json_extract(started.record,'$.action_id')=?) ELSE 0 END"
                 f' FROM events AS recent WHERE kind IN ({event_slots}) ORDER BY id DESC LIMIT 1',
                 (pending_id, pending_id, *event_kinds))
    recovery_slots = ','.join('?' for _ in _RECOVERY_EVENTS)
    (observations, recoveries), = _rows(child.session / 'computer.sqlite3',
        "SELECT COUNT(CASE WHEN kind='observed' THEN 1 END),"
        f" COUNT(CASE WHEN kind IN ({recovery_slots})"
        " AND id < (SELECT MAX(id) FROM events WHERE kind='observed') THEN 1 END) FROM events",
        _RECOVERY_EVENTS)
    counts = {'observation_count': observations, 'recovery_count': recoveries}
    # Expose only the latest completed decision's source, never the prompt,
    # window labels or a reservation that may have failed before dispatch.
    sources = _rows(child.session / 'computer.sqlite3',
        "SELECT CASE WHEN kind='agent_decision_validated' THEN json_extract(record,'$.input_mode')"
        " ELSE 'local' END FROM events WHERE kind IN ('agent_decision_validated',"
        " 'host_selection_proposed','host_state_change_proposed','host_dialog_action_selected','host_button_relocated')"
        " ORDER BY id DESC LIMIT 1")
    if sources and sources[0][0] in ('local', 'controls', 'combined', 'screenshot'):
        counts['decision_source'] = sources[0][0]
    if not rows:
        return None, counts
    kind, detail, post_action = rows[0]
    if post_action:
        return 'verify', counts
    if kind == 'agent_decision_validated':
        return {'wait': 'wait', 'wait_for': 'wait', 'finish': 'verify'}.get(detail, 'decide'), counts
    if kind == 'agent_stopped':
        return {'NEEDS_APPROVAL': 'approval', 'UNKNOWN': 'review'}.get(detail, 'cleanup'), counts
    if kind == 'closed' and detail == 'false':
        return 'review', counts
    if kind == 'approval_decided':
        return ('act' if detail == 'true' else 'cleanup'), counts
    return _EVENT_ACTIVITY[kind], counts


def _activity(child, job, evidence, event_phase, in_flight):
    state = evidence['state']
    route = evidence['route']['state']
    ledger = evidence['ledger_state']
    cleanup = evidence['cleanup']
    publication = evidence['publication']
    node_state = job['nodes'].get(child.association['node_id'])
    running = job['status'] in {'RUNNING', 'PAUSING', 'CANCELLING'}
    closed = cleanup is not None and all(cleanup.get(key) is True for key in _CORE_CLEANUP)
    if (any(value in {'UNKNOWN', 'UNCONFIRMED', 'NEEDS_REVIEW', 'INTERRUPTED'} for value in
            (state, route, ledger, publication['state'], node_state)) or event_phase == 'review'
            or any(row['state'] == 'UNKNOWN' for row in evidence['actions'])
            or (cleanup and any(value is False for value in cleanup.values()))):
        return 'review'
    if in_flight:
        if not running or state != 'RUNNING' or event_phase == 'cleanup':
            return 'review'
        receipt = in_flight.get('dispatch_receipt')
        if receipt and any(message['state'] != 'queued' for message in receipt['messages']):
            return 'review'
        # A send receipt or a later observation starts verification. Only the
        # independent effect check can change the persisted action to VERIFIED.
        return 'verify' if event_phase == 'verify' or receipt else 'act'
    if child.child is not None and route == 'VERIFIED' and state != 'SUCCEEDED':
        return 'review'
    if state == 'SUCCEEDED' and (ledger != 'CLEAR' or not closed):
        return 'review'
    if route == 'STOPPED' or publication['state'] in {'REJECTED', 'CANCELLED'}:
        return 'stopped'
    if child.child is not None and state in _CHILD_STATES - {'SUCCEEDED'}:
        return 'stopped'
    if publication['state'] == 'WAITING_APPROVAL':
        return 'approval'
    if child.child is None or state == 'SUCCEEDED':
        if publication['artifact'] and publication['state'] in {'PUBLISHED', 'NOT_REQUESTED'}:
            return 'complete'
        if running:
            return 'verify'
        if node_state in {'FAILED', 'REJECTED', 'CANCELLED', 'BUDGET_EXCEEDED', 'SKIPPED'}:
            return 'stopped'
        return 'review'
    if job['status'] in {'INTERRUPTED', 'NEEDS_REVIEW'}:
        return 'review'
    if not running:
        if job['status'] in {'PAUSED', 'QUEUED'}:
            return 'wait'
        return 'review' if route == 'IN_FLIGHT' and child.requested else 'stopped'
    if event_phase == 'cleanup':
        return 'cleanup'
    if (child.requested and job['status'] != 'CANCELLING'
            and safe(child.child / 'pending-approval.json').is_file()):
        pending = live_approval(child.parent, child.child.parent.parent)
        if pending and all(pending.get(key) == child.association[key] for key in ('version', 'node_id', 'child_run_id')):
            return 'approval'
        if event_phase == 'approval':
            return 'wait'
    return event_phase or ('observe' if evidence.get('window_admission') or 'observation_count' in evidence else 'launch')


def _project(child, policy, job):
    session_id = _session_id(child)
    report = _record(child.child / 'report.json', optional=True) if child.requested else None
    route_state = child.route['state']
    if report is not None and (report.get('run_id') != child.association['child_run_id']
                               or report.get('state') not in _CHILD_STATES):
        raise Conflict('Supervisor report differs from the admitted child')
    actions = _action_rows(child) if session_id else []
    latest = _observed(child) if session_id else None
    admission = None
    readback_status = None
    stop_reason = None
    failure = None
    if report is not None:
        child_state = report['state']
        task = report.get('task') or {}
        if child_state in {'CONFLICT', 'DENIED', 'UNSUPPORTED'} and isinstance(task, dict) and task.get('state') == child_state:
            failure = project_diagnostic(task.get('failure_diagnostic'), DECISION_STAGES)
        if (child_state == 'NO_PROGRESS' and isinstance(task, dict)
                and task.get('stop_reason') in ('target_unavailable', 'method_unavailable', 'evidence_insufficient',
                                                'repeated_unavailable_method', 'repeated_control_query')):
            stop_reason = task['stop_reason']
        if child_state == 'DENIED' and isinstance(task, dict) and isinstance(task.get('failure_code'), str):
            stop_reason = DECISION_DENIALS.get(task['failure_code'])
        ledger_state = report.get('session_ledger', {}).get('state')
        cleanup = {key: report.get(key) is True for key in ('worker_released', 'desktop_released')}
        app_cleanup = report.get('cleanup', {})
        cleanup['confirmed'] = app_cleanup.get('confirmed') is True
        for key in ('window_released', 'root_process_released', 'job_released', 'launcher_released'):
            if type(app_cleanup.get(key)) is bool:
                cleanup[key] = app_cleanup[key]
        admission = report.get('window_admission')
        readback = app_cleanup.get('artifact_readback')
        if isinstance(readback, dict) and _label(readback.get('status')) in _READBACK_STATES:
            readback_status = readback['status']
    else:
        ledger_state = None
        cleanup = dict.fromkeys(('worker_released', 'desktop_released', 'confirmed'))
        if child.child is None:
            child_state = route_state
            cleanup = None
        elif route_state == 'UNKNOWN' or job['status'] in {'INTERRUPTED', 'NEEDS_REVIEW'}:
            child_state = 'UNCONFIRMED'
        else:
            child_state = 'RUNNING' if child.requested else 'PREPARING'
    if admission is None and child.requested:
        admission = _record(child.child / 'application-admission.json', optional=True)
    window_admission = {}
    if isinstance(admission, dict) and _label(admission.get('state')) in _WINDOW_ADMISSION_STATES:
        window_admission = {'state': admission['state']}
        if _label(admission.get('evidence')) in _WINDOW_EVIDENCE:
            window_admission['evidence'] = admission['evidence']
            if admission['state'] == 'CONFIRMED' and admission.get('initial_surface') == 'owned_modal':
                window_admission['initial_surface'] = 'owned_modal'
    route = {key: _label(child.route.get(key)) for key in ('state', 'backend', 'reason', 'previous_backend')}
    capture_status = _capture_status(child) if session_id else None
    in_flight = next((row for row in actions if row['state'] == 'IN_FLIGHT'), None)
    event_phase, counts = _session_activity(child, in_flight) if session_id else (None, {})
    evidence = {**child.association, 'state': child_state, 'route': route,
            'ledger_state': ledger_state if ledger_state in {'NOT_STARTED', 'CLEAR', 'UNKNOWN'} else None,
            'actions': actions, 'latest_frame_id': latest, 'cleanup': cleanup,
            **counts,
            **({'application_name': child.application_name} if child.application_name else {}),
            **({'readback_only': child.readback_only} if child.readback_only is not None else {}),
            **({'interface_check': child.interface_check} if child.interface_check else {}),
            **({'window_admission': window_admission} if window_admission else {}),
            **({'video_observation': _video_observation(child, child_state == 'SUCCEEDED' and ledger_state == 'CLEAR'
                and all(cleanup[k] is True for k in _CORE_CLEANUP))}
               if child.video_grant else {}),
            **({'capture_status': capture_status} if capture_status else {}),
            **({'artifact_readback': readback_status} if readback_status else {}),
            **({'decision_stop': stop_reason} if stop_reason else {}),
            **({'failure_diagnostic': failure} if failure else {}),
            'publication': _publication(child, policy, job)}
    evidence['activity'] = _activity(child, job, evidence, event_phase, in_flight)
    return evidence


def _frame(child, frame_id):
    session_id = _session_id(child)
    if session_id is None or _observed(child, frame_id) != frame_id:
        raise FileNotFoundError('Frame does not belong to this background child')
    path = safe(child.session / 'frames' / (frame_id + '.png'))
    manifest = _record(path.with_suffix('.json'), limit=1024 * 1024)
    if not path.is_file():
        raise FileNotFoundError(path)
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if (manifest.get('session_id') != session_id or manifest.get('frame_id') != frame_id
            or _png(raw) != (manifest['width'], manifest['height'])
            or hashlib.sha256(raw).hexdigest() != manifest['sha256']):
        raise Conflict('Child screenshot differs from the stored observation')
    return raw


def attach_workflow_evidence(app, runs_root, policy, session_token, get_job):
    def read(run_id, node_id, request, reader):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '后台子运行证据需要当前本地操作者会话')
        job = get_job(run_id)
        try:
            return reader(_child(runs_root, policy, run_id, node_id, job), job)
        except FileNotFoundError:
            raise HTTPException(404, '尚无当前节点的后台子运行证据') from None
        except (Conflict, Denied, OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(409, '后台子运行证据暂不可校验') from None

    @app.get('/api/runs/{run_id}/background-evidence/{node_id}')
    def background_evidence(run_id: uuid.UUID, node_id: NodeId, request: Request):
        return read(str(run_id), node_id, request, lambda child, job: _project(child, policy, job))

    @app.get('/api/runs/{run_id}/background-evidence/{node_id}/frames/{frame_id}')
    def background_frame(run_id: uuid.UUID, node_id: NodeId, frame_id: uuid.UUID, request: Request):
        raw = read(str(run_id), node_id, request, lambda child, _: _frame(child, str(frame_id)))
        return Response(raw, media_type='image/png')
