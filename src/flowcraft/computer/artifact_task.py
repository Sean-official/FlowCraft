"""Bounded visual subgoals and one-use live approvals for private workers."""

from dataclasses import replace
from pathlib import Path
import re
import time
from typing import Literal
import uuid

from pydantic import Field, StrictStr

from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked
from flowcraft.computer.records import read_record
from flowcraft.records import durable_json, json_digest
from flowcraft.computer.session import safe, write_new
from flowcraft.models.schema import FrozenModel


class VisualArtifactTask(FrozenModel):
    goal: StrictStr = Field(min_length=1, max_length=1200)
    model: StrictStr = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$')
    max_steps: int = Field(default=8, ge=1, le=32, strict=True)
    reasoning_effort: Literal['low', 'medium', 'high'] = 'high'


def _read(path):
    return read_record(safe(path))


def _decision_file(child, digest):
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise Denied('Invalid approval digest')
    return safe(child / ('decision-' + digest + '.json'))


def _supports_live_approval(handoff):
    return handoff.get('mode') == 'vision' or handoff.get('application') is not None


def approval_child(parent, pending, base):
    node = pending['node_id']
    child_id = pending['child_run_id']
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', node) or str(uuid.UUID(child_id)) != child_id:
        raise Denied('Invalid visual approval identity')
    handoff = _read(parent / 'artifact-handoffs' / (node + '.json'))
    manifest = _read(parent / 'manifest.json')
    child = safe(base / 'runs' / child_id)
    request = _read(child / 'request.json')
    if (not _supports_live_approval(handoff) or handoff['child_run_id'] != child_id
            or handoff['run_id'] != parent.name or manifest['run_id'] != parent.name
            or handoff['version'] != pending['version'] or manifest['version'] != pending['version']
            or handoff['node_id'] != node or node not in manifest['schedule']
            or request['artifact_handoff'] != handoff or safe(request['parent_directory']) != safe(parent)):
        raise Conflict('Visual approval belongs to another workflow')
    return child


def live_approval(parent, base):
    """Read an active request. The caller must own the active parent runner."""
    intents = safe(parent / 'artifact-handoffs')
    for path in intents.glob('*.json'):
        try:
            link = _read(path)
            if not _supports_live_approval(link):
                continue
            child = approval_child(parent, link, base)
            receipt = safe(child / 'pending-approval.json')
            if not receipt.exists() or (child / 'stop.flag').exists() or (child / 'report.json').exists():
                continue
            pending = _read(receipt)
            if (all(pending.get(key) == link.get(key) for key in ('version', 'node_id', 'child_run_id'))
                    and pending['expires'] > time.time()
                    and not _decision_file(child, pending['action_digest']).exists()):
                fields = ('version', 'node_id', 'child_run_id', 'action_digest', 'frame_id', 'action')
                return {key: pending[key] for key in (*fields, 'pointer_path') if key in pending}
        except (OSError, ValueError, KeyError, Denied, Conflict):
            continue
    return None


def decide_live_approval(parent, base, decision):
    child = approval_child(parent, decision, base)
    path = _decision_file(child, decision['action_digest'])
    if path.exists():
        if _read(path) != decision:
            raise Conflict('Visual approval has already been decided')
        return
    pending = live_approval(parent, base)
    if pending is None or any(pending[key] != decision[key] for key in (
            'version', 'node_id', 'child_run_id', 'action_digest')):
        raise Conflict('Original visual approval is no longer pending')
    write_new(path, decision)


def _write_live_receipt(path, record):
    # Windows can reject an atomic replace while a polling reader has the
    # old receipt open. Retry the receipt write without repeating the decision.
    for attempt in range(6):
        try:
            durable_json(path, record)
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) not in {5, 32, 33} or attempt == 5:
                raise
            time.sleep(.025)


def _await_approval(session, directory, handoff, action_digest, check):
    action = session.pending[action_digest]
    pending = {'frame_id': action.frame_id, 'action': action.redacted()}
    if action.action == 'drag':
        observation = session.current
        if observation is None or observation.frame_id != action.frame_id:
            raise Conflict('Drag approval lacks its original frame')
        capture = observation.capture
        controls = {item.id: item for item in capture.controls}
        endpoints = []
        for target, x, y in ((action.target, action.x, action.y), (action.destination, action.to_x, action.to_y)):
            left, top, width, height = controls[target].bounds
            endpoints.append([left + width // 2, top + height // 2] if x is None else [x, y])
        pending['pointer_path'] = {'start': endpoints[0], 'end': endpoints[1],
                                   'width': capture.width, 'height': capture.height}
    allowed = _operator_decision(directory, handoff, action_digest, pending, check)
    session.approve(action_digest, allowed)
    return allowed


def _operator_decision(directory, handoff, action_digest, pending, check):
    receipt = safe(directory / 'pending-approval.json')
    expires = time.time() + 90
    association = {key: handoff[key] for key in ('version', 'node_id', 'child_run_id')}
    pending = {**association, **pending, 'action_digest': action_digest, 'expires': expires}
    _write_live_receipt(receipt, pending)
    path = _decision_file(directory, action_digest)
    try:
        while time.time() < expires:
            check()
            if path.exists():
                decision = _read(path)
                if (any(decision.get(key) != value for key, value in association.items())
                        or decision.get('action_digest') != action_digest or type(decision.get('allowed')) is not bool):
                    raise Conflict('Decision does not match the original visual action')
                return decision['allowed']
            time.sleep(0.1)
        raise ReplayBlocked('Live visual approval expired')
    finally:
        _write_live_receipt(receipt, {'state': 'CLOSED'})


def _review_screenshot(session, directory, handoff, observation, check):
    pending = {'frame_id': observation.frame_id, 'action': {'action': 'share_frame',
               'frame_sha256': observation.sha256}}
    identity = json_digest([handoff['run_id'], handoff['version'], handoff['node_id'], handoff['child_run_id'],
                            session.session_id, observation.capture.binding, pending])
    allowed = _operator_decision(directory, handoff, identity, pending, check)
    session.event('screenshot_disclosure_decided', {'frame_id': observation.frame_id, 'sha256': observation.sha256,
                                                   'decision_digest': identity, 'allowed': allowed})
    return allowed


class _SavedResultVerifier:
    """A file appearing during editing is not evidence that all edits are done."""
    def __init__(self, session, host):
        self.session = session
        self.verify_output = host.wait_for_artifact or host.artifact_ready

    def __call__(self, observation):
        # An automatic save may be an intermediate edit in a multi-step task.
        return False

    def on_finish(self, observation):
        with self.session.db() as db:
            if db.execute("SELECT 1 FROM actions WHERE state='VERIFIED' LIMIT 1").fetchone() is None:
                return False
        return self.verify_output(observation)


def run_visual_artifact(session, host, directory: Path, handoff, task: VisualArtifactTask, check, *, gateway=None):
    from flowcraft.computer.agent import ComputerDecider, resume_computer_agent, run_computer_agent
    from flowcraft.models.gateway import ModelSettings, OpenAIGateway
    from flowcraft.paths import PROJECT_ROOT

    if host.synthetic is not True or session.synthetic is not True or host.artifact_ready is None:
        raise Denied('Visual subgoals require an admitted synthetic window and output verifier')
    if gateway is None:
        selected = ModelSettings.load(PROJECT_ROOT, role='computer')
        gateway = OpenAIGateway(replace(selected, model=task.model, reasoning_effort=task.reasoning_effort))
    goal = task.goal
    source = output = None
    verifier = host.artifact_ready
    if handoff.get('application') is not None:
        from flowcraft.computer.artifact_handoff import exchange_paths
        from flowcraft.computer.hosts.artifact_application import application_paths
        source, output = application_paths(directory, exchange_paths(directory, handoff), handoff.get('application_output_name'))
        working_copy = handoff['application'].get('working_copy') is True
        explicit_finish = handoff['application'].get('require_explicit_finish') is True
        if working_copy or explicit_finish:
            verifier = _SavedResultVerifier(session, host)
        if working_copy:
            goal += ('\nThe application has opened an independent writable copy of the source document. '
                     'Edit this open working copy and save it normally in the application. '
                     'Choose finish when all requested edits are complete and saved.')
            source = output = None
        else:
            goal += (f'\nThe application opens staged input{handoff["input_suffix"]}. '
                     f'Save the result as output{handoff["output_suffix"]} in the same directory as the staged input.')
            if explicit_finish:
                goal += (' Choose finish only after completing all requested edits and saving the final result.'
                         ' An intermediate Save As alone does not complete the task.')
    review = None
    if getattr(host, 'screenshot_access', None) is not None:
        def review(observation):
            return _review_screenshot(session, directory, handoff, observation, check)
    decider = ComputerDecider(gateway, synthetic=True, staged_input=source, staged_output=output, review_screenshot=review)
    result = run_computer_agent(session, decider, goal, verifier, max_steps=task.max_steps)
    while result['state'] == 'NEEDS_APPROVAL':
        action_digest = result['approval_digest']
        if not _await_approval(session, directory, handoff, action_digest, check):
            return {**result, 'state': 'DENIED', 'operator_rejected': True}
        result = resume_computer_agent(session, decider, goal, verifier,
                                       action_digest=action_digest, max_steps=task.max_steps)
    return result


def run_scripted_artifact(session, host, directory, handoff, task, check):
    from flowcraft.computer.task import resume_background_task, run_background_task

    if handoff.get('application') is not None and any(step.artifact_file for step in task.steps):
        from flowcraft.computer.artifact_handoff import exchange_paths
        from flowcraft.computer.hosts.artifact_application import application_paths
        source, output = application_paths(directory, exchange_paths(directory, handoff), handoff.get('application_output_name'))
        session.artifact_fields = {'input_name':source.name, 'output_name':output.name,
                                   'input_path':str(source), 'output_path':str(output)}
    result = run_background_task(session, task)
    while result['state'] == 'NEEDS_APPROVAL':
        action_digest = result['approval_digest']
        if not _await_approval(session, directory, handoff, action_digest, check):
            return {**result, 'state': 'DENIED', 'operator_rejected': True}
        result = resume_background_task(session, task, action_digest=action_digest)
    if result['state'] == 'SUCCEEDED' and not handoff.get('readback_only'):
        verify = getattr(host, 'wait_for_artifact', None) or host.artifact_ready
        if verify(session.observe()) is not True:
            raise Conflict('The admitted application output is unavailable')
    return result
