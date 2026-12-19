"""Trusted artifact handoffs between a workflow and a supervised private Desktop."""

from dataclasses import dataclass, field
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Callable, Literal
import uuid

from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked, Unsupported
from flowcraft.execution.failures import tagged
from flowcraft.execution.routing import (PreferredCapability, RouteContext, SupervisedComputerFallback,
                                 TrustedResult, execute_capability)
from flowcraft.computer.artifact_handoff import (
    ArtifactApplication, check_application_output_name, check_artifact_suffix, exchange_paths, read_artifact,
)
from flowcraft.computer.session import safe, write_new
from flowcraft.computer.records import read_record
from flowcraft.computer.protocol import LIST_FOCUS_UNCONFIRMED, CONTROL_NOT_RESOLVED
from flowcraft.computer.video_observation import DecodedVideoReference, VideoFrameCheck, match_recorded_video
from flowcraft.computer.hosts.registry import ARTIFACT_APPLICATION_HOST
from flowcraft.computer.task import BackgroundTask
from flowcraft.records import json_digest as digest
from flowcraft.execution.control import BudgetExceeded
from flowcraft.computer.artifact_task import VisualArtifactTask
from flowcraft.workspace.paths import workspace_file_path, workspace_path_parts
from flowcraft.workflows.definition import WorkspaceFileInput


@dataclass(frozen=True)
class ArtifactResult:
    state: Literal['VERIFIED', 'NO_SIDE_EFFECT', 'UNKNOWN']
    content: bytes | None = None
    evidence: dict = field(default_factory=dict)


@dataclass(frozen=True)
class PreferredArtifactTask:
    backend: str
    available: bool
    execute: Callable[[RouteContext, bytes], ArtifactResult]

    def __post_init__(self):
        if self.backend == 'background_cu' or not re.fullmatch(r'[a-z][a-z0-9_.-]{0,63}', self.backend):
            raise ValueError('Dedicated backend names must be distinct bounded identifiers')


@dataclass(frozen=True)
class BackgroundArtifactTask:
    """A host-admitted operation with one staged input and a verified result."""

    provider: str
    task: BackgroundTask | VisualArtifactTask
    input_suffix: str
    output_suffix: str
    verify: Callable[[bytes, bytes], bool] | None
    admit_visual_input: Callable[[bytes], bool] | None = None
    preferred: PreferredArtifactTask | None = None
    application: ArtifactApplication | None = None
    registration_sha256: str | None = None
    verify_observation: Literal['video_content'] | None = None
    video_frame_check: VideoFrameCheck | None = None
    reviewed_sources: tuple[WorkspaceFileInput, ...] = ()

    @property
    def observation_grant(self):
        if self.verify_observation is None:
            return {}
        return {'verify_observation': self.verify_observation,
                'video_check_sha256': self.video_frame_check.digest if self.video_frame_check else None}

    def __post_init__(self):
        check_artifact_suffix(self.input_suffix)
        check_artifact_suffix(self.output_suffix)
        if ((self.verify_observation is not None and
             (self.verify_observation != 'video_content' or self.application is None or self.preferred is not None))
                or self.video_frame_check is not None and self.verify_observation is None):
            raise ValueError('A video observation requires an admitted document-window route')
        if (self.application is not None) != (self.provider == ARTIFACT_APPLICATION_HOST):
            raise ValueError('A generic artifact application requires a bound executable grant')
        if self.application and self.application.working_copy and (
                not isinstance(self.task, VisualArtifactTask) or self.verify is None or self.input_suffix != self.output_suffix):
            raise Denied('Editing an existing private copy requires a visual task, matching extensions and a result verifier')
        if isinstance(self.task, BackgroundTask):
            if self.application and self.application.screenshot_only:
                raise Denied('Screenshot-only applications require a visual task')
            if self.task.local_visual and not (self.application and self.application.allow_local_visual):
                raise Denied('Local visual operations require an admitted application')
            if self.task.application_output_name is not None:
                if not self.application or self.readback_only:
                    raise Denied('Only a bound application export can name a private file')
                check_application_output_name(self.task.application_output_name, self.input_suffix, self.output_suffix)
        if self.registration_sha256 is not None and (
                self.application is None or not isinstance(self.task, VisualArtifactTask)
                or not re.fullmatch(r'[0-9a-f]{64}', self.registration_sha256)):
            raise ValueError('A registration fingerprint requires a bound visual application')
        if self.application is not None and isinstance(self.task, VisualArtifactTask) and len(self.task.goal.strip()) > 750:
            raise ValueError('Generic visual goal must leave room for the staged file instructions')
        if isinstance(self.task, VisualArtifactTask) and self.readback_only != (self.task.interface_check is not None):
            raise ValueError('Visual readback needs a frozen interface check')
        if self.readback_only and (self.application is None or self.preferred is not None
                                   or self.application.screenshot_only or self.output_suffix != '.json'
                                   or self.verify_observation is not None):
            raise ValueError('Terminal readback requires a bound application and JSON receipt')

    @property
    def readback_only(self):
        return self.verify is None

    @cached_property
    def task_bytes(self):
        return self.task.model_dump_json(exclude_unset=isinstance(self.task, BackgroundTask)).encode('utf-8')

    @cached_property
    def task_sha256(self):
        return hashlib.sha256(self.task_bytes).hexdigest()


def _verified_terminal_checks(task, checks):
    if not isinstance(checks, list) or len(checks) != len(task.expect):
        return False
    frame = None
    for index, (expected, check) in enumerate(zip(task.expect, checks)):
        if (not isinstance(check, dict)
                or check.keys() != {'index', 'target_digest', 'conditions', 'passed', 'frame_id'}
                or not isinstance(check['frame_id'], str)):
            return False
        if frame is None:
            try:
                frame = str(uuid.UUID(check['frame_id']))
            except ValueError:
                return False
        condition_names = expected.model_fields_set - {'target'}
        if (check['frame_id'] != frame or type(check.get('index')) is not int or check['index'] != index
                or check.get('target_digest') != digest(expected.target.model_dump())
                or check.get('passed') is not True or not isinstance(check.get('conditions'), dict)
                or check['conditions'].keys() != condition_names
                or any(value is not True for value in check['conditions'].values())):
            return False
    return True


def _interface_stopped_before_input(result):
    """Only classify a closed, zero-dispatch run. Never infer this from a model reply."""
    terminal = result.get('task', {})
    runtime = result.get('runtime', {})
    ledger = result.get('session_ledger', {})
    return (result.get('state') == terminal.get('state') == 'BUDGET_EXCEEDED'
            and runtime.get('model_calls') == runtime.get('limits', {}).get('max_model_calls') == 0
            and terminal.get('steps') == terminal.get('verified_actions') == 0 and terminal.get('history') == []
            and ledger.get('state') == 'CLEAR' and ledger.get('verified_count') == 0
            and ledger.get('unconfirmed_action_ids') == [] and ledger.get('errors') == []
            and result.get('artifact_state') == 'PASSED' and result.get('cleanup', {}).get('confirmed') is True
            and result.get('desktop_released') is True and result.get('worker_released') is True
            and result.get('worker_exit_code') == 0 and not any(result.get(key) for key in
                ('error_type','stopped','worker_timeout','input_desktop_changed')))


def _confirmed_interface(result, task):
    terminal = result['task']
    checks = terminal.get('checks')
    count = terminal.get('verified_actions')
    return (result.get('state') == 'SUCCEEDED' and result.get('artifact_state') == 'PASSED'
            and result.get('cleanup', {}).get('confirmed') is True and result.get('desktop_released') is True
            and result.get('worker_released') is True and type(count) is int and 0 <= count <= task.max_steps
            and count == result['session_ledger'].get('verified_count')
            and bool(task.expect) and _verified_terminal_checks(task, checks)
            and checks[0]['frame_id'] == terminal.get('latest_frame_id'))


def staged_computer_artifact(policy, run_id, node, output_suffix):
    check_artifact_suffix(output_suffix)
    return policy.bound(safe(policy.root / '.flowcraft-artifacts' / run_id / (node + '-cu' + output_suffix)))


def _closed_readback_stop(result, task):
    """A cleanly closed readback may stop after verified navigation, before the next input."""
    terminal = result.get('task', {})
    failures = terminal.get('failures', [])
    history = terminal.get('history', [])
    verified = [row for row in history if row.get('state') == 'VERIFIED']
    if (not task.readback_only or not isinstance(task.task, BackgroundTask)
            or result.get('state') != 'CONFLICT' or terminal.get('state') != 'CONFLICT'
            or terminal.get('task_digest') != digest(task.task.model_dump()) or result.get('artifact_state') != 'PASSED'
            or not all((result.get('cleanup', {}).get('confirmed'), result.get('worker_released'), result.get('desktop_released')))
            or any(result.get(k) for k in ('stopped', 'worker_timeout', 'input_desktop_changed', 'error_type'))
            or result.get('session_ledger', {}).get('state') != 'CLEAR'
            or result['session_ledger'].get('verified_count') != len(verified) or len(verified) != terminal.get('verified_actions')
            or len(failures) != 1 or failures[0].get('dispatch') != 'not_started'
            or failures[0].get('step') != len(history) or len(history) >= len(task.task.steps)
            or any(row.get('step') != index for index, row in enumerate(history))
            or failures[0].get('reason') not in {'target_missing', 'target_ambiguous', 'target_unavailable', 'target_tree_incomplete'}
            or not all(row.get('state') in {'OBSERVED','VERIFIED'} for row in history)
            or not all(row.get('verification') in {'target_selected', 'expand_state_changed', 'list_navigation_verified'}
                       for row in verified)):
        return None
    return {'failure_code': CONTROL_NOT_RESOLVED, 'reason': failures[0]['reason'], 'verified_actions': len(verified)}


def run_computer_artifact_node(tools, node, arguments, target, task: BackgroundArtifactTask):
    from flowcraft.computer.task_service import MAX_BYTES, _directory, _provider_name, _run

    requested = Path(arguments['source'])
    source = (tools.policy.bound(requested) if requested.is_absolute()
              else workspace_file_path(tools.policy, workspace_path_parts(arguments['source'])))
    limit = tools.policy.max_bytes
    if ((target is not None and task.readback_only) or source.suffix.lower() != task.input_suffix
            or (target is not None and (source == target or not target.parent.is_dir()
                                       or target.suffix.lower() != task.output_suffix))):
        raise Denied('Artifact paths do not match the admitted conversion')
    reviewed_source = None
    if task.reviewed_sources:
        relative = source.relative_to(tools.policy.root).as_posix()
        reviewed_source = next((item for item in task.reviewed_sources if item.path == relative), None)
        if reviewed_source is None:
            raise tagged(Denied('This workspace path was not reviewed for the selected application'),
                         'APPLICATION_SOURCE_CHANGED', node_id=node, field='source')
        source = workspace_file_path(tools.policy, workspace_path_parts(reviewed_source.path))
    raw = read_artifact(source, limit)
    source_sha = hashlib.sha256(raw).hexdigest()
    if source_sha != arguments['expected_sha256']:
        raise Conflict('Artifact changed after its upstream verification')
    if reviewed_source is not None and source_sha != reviewed_source.sha256:
        raise tagged(Conflict('The application input changed after review'),
                     'APPLICATION_SOURCE_CHANGED', node_id=node, field='source')
    _provider_name(task.provider)
    visual = isinstance(task.task, VisualArtifactTask)
    if visual and (task.admit_visual_input is None or task.admit_visual_input(raw) is not True):
        raise Denied('Local artifact is outside the authorized synthetic visual inputs')
    if visual and task.application is not None and not task.application.allow_synthetic_frames:
        raise Denied('The admitted application does not grant synthetic frame access')
    task_bytes = task.task_bytes
    if len(task_bytes) > MAX_BYTES:
        raise Denied('Admitted child task exceeds the task size bound')
    staged_name = node + '-cu'
    staged = staged_computer_artifact(tools.policy, tools.run_id, node, task.output_suffix)
    resource = target or (Path(task.application.binding.executable) if task.readback_only else staged)
    binding = {
        'run_id': tools.run_id, 'node_id': node, 'version': tools.workflow_version,
        'source': str(source), 'source_sha256': source_sha, 'target': str(target) if target is not None else None,
        'resource_key': os.path.normcase(str(resource)),
        'provider': task.provider, 'task_sha256': task.task_sha256, 'max_bytes': limit,
        'input_suffix': task.input_suffix, 'output_suffix': task.output_suffix,
    }
    if visual:
        binding['mode'] = 'vision'
    if task.readback_only:
        binding['readback_only'] = True
    if task.preferred is not None:
        binding['preferred_backend'] = task.preferred.backend
    if task.application is not None:
        binding['application'] = task.application.model_dump(mode='json')
        if isinstance(task.task, BackgroundTask) and task.task.application_output_name is not None:
            binding['application_output_name'] = task.task.application_output_name
    if task.registration_sha256 is not None:
        binding['registration_sha256'] = task.registration_sha256
    binding.update(task.observation_grant)
    context = RouteContext(tools.run_id, node, binding['resource_key'], digest(binding), tools.control,
                           event=tools.event, workflow_version=tools.workflow_version)

    def verify_output(output):
        if len(output) > limit:
            return False
        if not task.readback_only:
            return task.verify(raw, output) is True
        return _verified_terminal_checks(task.task, json.loads(output)['checks'])

    def verified(output, evidence):
        if not verify_output(output):
            if task.readback_only:
                raise ReplayBlocked('The native terminal checks could not be verified')
            raise Conflict('Independent artifact verification failed')
        generated = tools.prepared_bytes(staged_name, output, task.output_suffix)
        return TrustedResult('VERIFIED', generated, {**evidence, 'artifact_verified': True})

    def dispatch(_context):
        child_id = str(uuid.uuid4())
        handoff = {**binding, 'child_run_id': child_id}
        intent = safe(tools.control.directory / 'artifact-handoffs')
        intent.mkdir(exist_ok=True)
        if staged.exists() or (intent / (node + '.json')).exists():
            raise ReplayBlocked('A previous child or staged artifact requires review')
        write_new(intent / (node + '.json'), handoff)
        directory = _directory(child_id)
        directory.mkdir(parents=True)
        exchange = exchange_paths(directory, handoff)
        exchange.source.write_bytes(raw)
        task_path = directory / 'task.json'
        task_path.write_bytes(task_bytes)
        if tools.event:
            tools.event('artifact_handoff', child_run_id=child_id)
        try:
            result = _run(task_path, binding['task_sha256'], task.provider, run_id=child_id,
                          parent_control=tools.control, handoff=handoff)
        except Exception as error:
            raise ReplayBlocked('Background supervisor did not produce a trusted receipt') from error
        ledger_state = result['session_ledger']['state']
        if not result['passed'] or ledger_state != 'CLEAR':
            if result['state'] == 'UNKNOWN' or ledger_state == 'UNKNOWN' or (
                ledger_state == 'CLEAR' and not (result['cleanup']['confirmed']
                                                and result['worker_released'] and result['desktop_released'])
            ):
                raise ReplayBlocked('Unconfirmed child actions or cleanup require review')
            tools.control.check()
            if visual and task.readback_only and _interface_stopped_before_input(result) and not safe(exchange.output).exists():
                return TrustedResult('STOPPED', evidence={'child_run_id': child_id, 'failure_code': CONTROL_NOT_RESOLVED,
                                                          'reason': 'interface_state_not_met', 'verified_actions': 0})
            if result['state'] == 'BUDGET_EXCEEDED' and ledger_state == 'CLEAR':
                raise BudgetExceeded('The child exhausted the shared workflow budget')
            if ledger_state == 'CLEAR' and result.get('task', {}).get('operator_rejected') is True:
                raise Denied('Operator rejected the pending computer action')
            if (result['state'] == 'UNSUPPORTED' and ledger_state == 'CLEAR'
                    and result.get('task', {}).get('failure_code') == LIST_FOCUS_UNCONFIRMED
                    and not safe(exchange.output).exists()):
                return TrustedResult('STOPPED', evidence={'child_run_id': child_id, 'failure_code': LIST_FOCUS_UNCONFIRMED})
            if (stop := _closed_readback_stop(result, task)) and not safe(exchange.output).exists():
                return TrustedResult('STOPPED', evidence={'child_run_id': child_id, **stop})
            raise ReplayBlocked('Background task or cleanup requires review before publication')
        if task.readback_only:
            terminal = result.get('task', {})
            count = terminal.get('verified_actions')
            if (terminal.get('state') != 'SUCCEEDED' or type(count) is not int
                    or not visual and count != len(task.task.steps) or safe(exchange.output).exists()):
                raise ReplayBlocked('The supervised application did not confirm terminal readback')
            checks = terminal.get('checks')
            if visual and not _confirmed_interface(result, task.task):
                raise ReplayBlocked('The supervised interface result requires review')
            output = json.dumps({'checks': checks}, sort_keys=True).encode('utf-8')
        else:
            output = read_artifact(safe(exchange.output), limit)
        evidence = {'child_run_id': child_id}
        if task.verify_observation:
            if (result['state'] != 'SUCCEEDED' or result['cleanup']['confirmed'] is not True
                    or result['desktop_released'] is not True or result['worker_released'] is not True):
                raise ReplayBlocked('The private session and its resources require review')
            reference = (task.video_frame_check.decode(raw, directory=tools.control.directory, limit=limit,
                         check=tools.control.check) if task.video_frame_check else None)
            proof = match_recorded_video(directory, source_sha, reference, tools.control.check)
            if proof is None:
                return TrustedResult('STOPPED', evidence={**evidence, 'failure_code': 'CU_VIDEO_CONTENT_UNVERIFIED'})
            # Source-derived reference pixels stay in the private parent record.
            references = safe(tools.control.directory / 'video-observations')
            references.mkdir(exist_ok=True)
            write_new(references / (node + '.json'), reference.model_dump(mode='json'))
            evidence['video_observation'] = proof
        return verified(output, evidence)

    def specialized(ctx):
        if staged.exists():
            raise ReplayBlocked('A previous staged artifact requires review')
        outcome = task.preferred.execute(ctx, raw)
        if outcome.state == 'VERIFIED' and outcome.content is not None:
            return verified(outcome.content, outcome.evidence)
        if outcome.state == 'NO_SIDE_EFFECT' and outcome.content is None:
            return TrustedResult('NO_SIDE_EFFECT', evidence=outcome.evidence)
        return TrustedResult('UNKNOWN')

    def revalidate(saved):
        if saved['path'] != str(staged):
            return False
        output = read_artifact(safe(staged), limit)
        if task.verify_observation:
            try:
                route = read_record(safe(tools.control.directory / 'capability-routes' / (digest(node) + '.json')))
                evidence = route['evidence']
                reference = DecodedVideoReference.model_validate(
                    read_record(safe(tools.control.directory / 'video-observations' / (node + '.json'))))
                receipt = evidence['video_observation']
                if (task.video_frame_check != reference.check or not isinstance(receipt, dict) or not match_recorded_video(
                        _directory(evidence['child_run_id']), source_sha, reference, tools.control.check, receipt=receipt)):
                    return False
            except (OSError, KeyError, ValueError, TypeError, Conflict, Denied):
                return False
        return (len(output) == saved['size'] and hashlib.sha256(output).hexdigest() == saved['sha256']
                and verify_output(output))

    preferred = None if task.preferred is None else PreferredCapability(
        task.preferred.backend, True, task.preferred.available, specialized,
    )
    result = execute_capability(context, preferred=preferred, cu=lambda _: SupervisedComputerFallback(dispatch),
                                revalidate=revalidate)
    if result.state == 'STOPPED':
        raise tagged(Unsupported('The closed private session could not complete the requested input'), result.evidence['failure_code'], node_id=node)
    if result.reused and tools.event:
        tools.event('execution_route', backend=result.backend, previous_backend=None, reason='verified_cache')
    return result.output
