"""Application-independent, declarative tasks over a trusted computer session.

Tasks grant no authority: every effect passes through ``session.act``. Approval
continuations use only the original live session and saved, unconsumed action.
"""

from __future__ import annotations

from typing import Literal
from copy import deepcopy
from threading import Lock
import time

from pydantic import BaseModel, ConfigDict, Field, model_validator

from flowcraft.computer.session import NeedsApproval
from flowcraft.computer.control_query import same_display_name
from flowcraft.computer.local_visual import LocalVisualTask
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked, Unsupported
from flowcraft.computer.protocol import Capture, ComputerAction, LIST_FOCUS_UNCONFIRMED, Shortcut
from flowcraft.records import json_digest as digest
from flowcraft.execution.control import BudgetExceeded, RunCancelled


_CONTEXT_LOCK = Lock()


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Target(_Strict):
    role: str | None = Field(default=None, min_length=1, max_length=100)
    label: str | None = Field(default=None, min_length=1, max_length=512)
    label_match: Literal['name'] | None = Field(default=None, exclude_if=lambda value: value is None)
    automation_id: str | None = Field(default=None, min_length=1, max_length=256)
    capability: Literal[
        "click", "open", "type_text", "type_text.insert", "type_text.replace", "press_key", "scroll", "drag",
        "key_combo.select_all", "key_combo.undo",
    ] | None = None

    @model_validator(mode="after")
    def selector_shape(self):
        values = [self.role, self.label, self.automation_id, self.capability]
        if not any(values) or any(value is not None and not value.strip() for value in values):
            raise ValueError("A target needs a nonempty selector")
        if self.label_match and not self.label:
            raise ValueError("Name matching requires a label")
        return self

    def matches(self, control) -> bool:
        return (
            (self.role is None or control.role == self.role)
            and (self.label is None or control.label == self.label or
                 self.label_match == 'name' and same_display_name(control.label, self.label))
            and (self.automation_id is None or getattr(control, "automation_id", None) == self.automation_id)
            and (self.capability is None or self.capability in control.capabilities
                 or (self.capability == 'type_text' and any(c in control.capabilities
                     for c in ('type_text.insert', 'type_text.replace'))))
        )


class DesiredField(_Strict):
    """A readable property of the exact selected form control."""
    selected: bool | None = None
    toggle_state: Literal["off","on","indeterminate"] | None = None
    expand_state: Literal["collapsed","expanded"] | None = None

    @model_validator(mode='after')
    def one_property(self):
        if len(self.model_fields_set) != 1 or getattr(self, next(iter(self.model_fields_set))) is None:
            raise ValueError('Select one observable control property')
        return self


class TaskStep(_Strict):
    action: Literal["click", "open", "type_text", "press_key", "scroll", "drag", "key_combo"]
    target: Target
    text: str | None = None
    artifact_file: Literal["input_name","output_name","input_path","output_path"] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    ensure: DesiredField | Literal['value'] | None = Field(default=None, exclude_if=lambda value: value is None)
    mode: Literal["insert", "replace"] | None = None
    key: str | None = None
    direction: Literal["up", "down", "left", "right"] | None = None
    amount: int | None = None
    destination: Target | None = Field(default=None, exclude_if=lambda value: value is None)
    x: int | None = Field(default=None, exclude_if=lambda value: value is None)
    y: int | None = Field(default=None, exclude_if=lambda value: value is None)
    to_x: int | None = Field(default=None, exclude_if=lambda value: value is None)
    to_y: int | None = Field(default=None, exclude_if=lambda value: value is None)
    shortcut: Shortcut | None = Field(default=None, exclude_if=lambda value: value is None)

    def parameters(self, artifact_fields=None):
        parameters = self.model_dump(exclude={"target", "destination", "ensure", "artifact_file"}, exclude_none=True)
        if self.artifact_file:
            if not artifact_fields or self.artifact_file not in artifact_fields:
                raise Denied('This session has no bound artifact field')
            parameters['text'] = artifact_fields[self.artifact_file]
        return parameters

    @model_validator(mode="after")
    def action_shape(self):
        if self.artifact_file and (self.action != 'type_text' or self.mode != 'replace' or self.text is not None
                                   or self.target.role != 'edit'):
            raise ValueError('A task file can fill only an explicitly selected edit control')
        if self.ensure == 'value' and (self.action != 'type_text' or self.mode != 'replace'):
            raise ValueError('Verifying a form value requires a replacement input')
        if isinstance(self.ensure, DesiredField) and self.action != 'click':
            raise ValueError('A control state may be ensured only by its bound click')
        # Share the core action boundary instead of a second set of key/text
        # semantics. The temporary target and UUID are never executed.
        ComputerAction(
            frame_id="00000000-0000-0000-0000-000000000000",
            target="target",
            destination="destination" if self.destination is not None else None,
            **self.parameters({self.artifact_file:'document'} if self.artifact_file else None),
        )
        return self


class TaskExpectation(_Strict):
    target: Target
    value: str | None = Field(default=None, max_length=4096)
    focused: bool | None = None
    selected: bool | None = None
    toggle_state: Literal["off", "on", "indeterminate"] | None = None
    expand_state: Literal["collapsed", "expanded", "partially_expanded", "leaf"] | None = None
    present: bool | None = None

    @model_validator(mode="after")
    def condition_shape(self):
        conditions = self.model_fields_set - {"target"}
        if not conditions:
            raise ValueError("An expectation needs at least one condition")
        if self.present is False and conditions != {"present"}:
            raise ValueError("Absent targets cannot have state conditions")
        if any(getattr(self, name) is None for name in conditions):
            raise ValueError("State conditions cannot be null")
        return self


class BackgroundTask(_Strict):
    # A task can verify an already visible result without dispatching an input.
    steps: list[TaskStep] = Field(max_length=64)
    expect: list[TaskExpectation] = Field(min_length=1, max_length=64)
    settle_seconds: int = Field(default=0, ge=0, le=10, exclude_if=lambda value: value == 0)
    local_visual: LocalVisualTask | None = Field(default=None, exclude_if=lambda value: value is None)
    application_output_name: str | None = Field(default=None, min_length=1, max_length=128, exclude_if=lambda value: value is None)


def _desired_field(control, step, parameters):
    if step.ensure == 'value':
        return None if control.value is None else control.value == parameters['text']
    field = next(iter(step.ensure.model_fields_set))
    actual = getattr(control, field)
    return None if actual is None else actual == getattr(step.ensure, field)


def _matches(capture, target):
    # Core captures contain only visible, bounded controls. Never filter an
    # ambiguous selector into a seemingly unique permission to write.
    return [c for c in capture.controls if target.matches(c)]


def _usable(control):
    return control.enabled and not control.sensitive


def _scope_complete(capture):
    private = getattr(capture, "private", None)
    private = private if isinstance(private, dict) else {}
    root = private.get("root_info", {})
    return (
        not private.get("controls_truncated")
        and private.get("scope_complete") is not False
        and not root.get("controls_truncated")
    )


class _TargetConflict(Conflict):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _unique_target(capture, selector):
    local = selector.role in {'visual_text','visual_image'} and isinstance(capture.private, dict) and capture.private.get('local_visual_reader')
    if not local and not _scope_complete(capture):
        raise _TargetConflict("target_tree_incomplete")
    matches = _matches(capture, selector)
    if not matches:
        raise _TargetConflict("target_missing")
    if len(matches) != 1:
        raise _TargetConflict("target_ambiguous")
    if not _usable(matches[0]):
        raise _TargetConflict("target_unavailable")
    return matches[0]


def _observe_targets(session, step, settle_seconds):
    deadline = time.monotonic() + settle_seconds
    frame = session.observe()
    initial = frame.capture
    while True:
        try:
            target = _unique_target(frame.capture, step.target)
            destination = _unique_target(frame.capture, step.destination) if step.destination is not None else None
            return frame, target, destination
        except _TargetConflict as error:
            remaining = deadline - time.monotonic()
            if error.reason not in {'target_missing', 'target_tree_incomplete'} or remaining <= 0:
                raise
        session.control.check()
        time.sleep(min(.2, remaining))
        frame = session.observe()
        if (frame.capture.binding, frame.capture.scope) != (initial.binding, initial.scope):
            raise _TargetConflict('target_changed')


def _condition_results(capture, expected):
    names = sorted(expected.model_fields_set - {"target"})
    matches = _matches(capture, expected.target)
    if expected.target.role in {'visual_text','visual_image'} and isinstance(capture.private, dict) and capture.private.get('local_visual_reader'):
        # OCR supplies positive matches; it cannot establish absence or focus.
        return {name: True if name == 'present' and expected.present is True and len(matches) == 1 else None for name in names}
    if not _scope_complete(capture) or len(matches) > 1 or matches and not _usable(matches[0]):
        return dict.fromkeys(names, None)
    if not matches:
        return {name: name == "present" and expected.present is False for name in names}
    control = matches[0]
    return {
        name: (
            expected.present is True
            if name == "present"
            else None
            if getattr(control, name, None) is None
            else getattr(control, name) == getattr(expected, name)
        )
        for name in names
    }


def expectation_result(capture: Capture, expected: TaskExpectation) -> bool | None:
    """Read one conjunction: None means unreadable, ambiguous or incomplete."""
    results = _condition_results(capture, expected).values()
    if any(value is False for value in results):
        return False
    return True if all(value is True for value in results) else None


def _checks(observation, expectations):
    checks = []
    for index, expected in enumerate(expectations):
        results = _condition_results(observation.capture, expected)
        checks.append(
            {
                "index": index,
                "target_digest": digest(expected.target.model_dump()),
                "conditions": results,
                "passed": all(value is True for value in results.values()),
                "frame_id": observation.frame_id,
            }
        )
    return checks


def run_background_task(session, task: BackgroundTask | dict) -> dict:
    """Start a plan once. Only explicit same-session approval resume may continue."""
    task = BackgroundTask.model_validate(
        task.model_dump(exclude_unset=True) if isinstance(task, BackgroundTask) else task
    )
    task_digest = digest(task.model_dump())
    with _CONTEXT_LOCK:
        context = getattr(session, "_background_task_context", None)
        if context is None:
            context = {"lock": Lock(), "used": set(), "last": None}
            session._background_task_context = context
    if not context["lock"].acquire(blocking=False):
        raise Conflict("Another desktop task segment is active")
    try:
        if task_digest in context["used"]:
            raise ReplayBlocked("This desktop plan was already invoked")
        if (
            session.status.get("state") in {"NEEDS_APPROVAL", "RUNNING"}
            or context["last"]
            and context["last"]["state"] == "NEEDS_APPROVAL"
        ):
            raise Conflict("An unfinished desktop plan requires its original continuation")
        if session.status.get("state") == "UNKNOWN":
            raise ReplayBlocked("An unknown desktop effect needs review")
        context.update(task=task, next_step=0, pending=None)
        context["used"].add(task_digest)
        return _run_segment(session, context, task_digest)
    finally:
        context["lock"].release()


def resume_background_task(session, task: BackgroundTask | dict, *, action_digest: str) -> dict:
    """Consume an operator-approved saved action, without replay or disk recovery."""
    task = BackgroundTask.model_validate(
        task.model_dump(exclude_unset=True) if isinstance(task, BackgroundTask) else task
    )
    context = getattr(session, "_background_task_context", None)
    if context is None or session.closed:
        raise ReplayBlocked("The original live desktop task is required")
    if not context["lock"].acquire(blocking=False):
        raise Conflict("Another desktop task segment is active")
    try:
        previous = context["last"]
        if (
            not previous
            or previous["state"] != "NEEDS_APPROVAL"
            or session.status.get("state") != "NEEDS_APPROVAL"
            or digest(task.model_dump()) != previous["task_digest"]
        ):
            raise ReplayBlocked("Only the unchanged paused desktop plan may continue")
        if action_digest != previous.get("approval_digest"):
            raise Denied("Approval does not match the saved desktop action")
        pending = session.pending.get(action_digest)
        if pending is None or pending is not context["pending"]:
            raise ReplayBlocked("The original pending desktop action is unavailable")
        with session.db() as db:
            row = db.execute("SELECT state FROM approvals WHERE digest=?", (action_digest,)).fetchone()
        if not row or row["state"] != "APPROVED":
            raise ReplayBlocked("The saved action needs an unconsumed operator approval")
        return _run_segment(session, context, previous["task_digest"], action_digest=action_digest)
    finally:
        context["lock"].release()


def _run_segment(session, context, task_digest, *, action_digest=None):
    task = context["task"]
    result = {
        "state": "FAILED",
        "verified_actions": 0,
        "history": [],
        "checks": [],
        "failures": [],
        "task_digest": task_digest,
        "resumable": False,
    }
    if action_digest:
        result["verified_actions"] = context["last"]["verified_actions"]
        result["history"] = deepcopy(context["last"]["history"])
    index = context["next_step"]
    reason = "observation_failed"
    try:
        for index in range(context["next_step"], len(task.steps)):
            step = task.steps[index]
            if action_digest:
                reason = "approval_rebind_failed"
                action = session.refresh(context["pending"])
                before = session.current
                prepared = session.backend.prepare(action, before)
                if (
                    session._approval_digest(action, before, prepared) != action_digest
                    or session.policy(action, before, prepared) != "approve"
                ):
                    raise Conflict("The approved desktop route or policy changed")
            else:
                reason = "observation_failed"
                before, target, destination = _observe_targets(session, step, task.settle_seconds)
                params = step.parameters(getattr(session, 'artifact_fields', None))
                if step.ensure is not None:
                    satisfied = _desired_field(target, step, params)
                    if satisfied is None:
                        raise _TargetConflict('field_state_unavailable')
                    if satisfied:
                        result['history'].append({'step':index, 'before_frame_id':before.frame_id,
                            'after_frame_id':before.frame_id, 'verification':'field_already_satisfied', 'state':'OBSERVED'})
                        context['next_step'] = index + 1
                        continue
                action = ComputerAction(
                    frame_id=before.frame_id,
                    target=target.id,
                    destination=destination.id if destination is not None else None,
                    **params,
                )
            if action_digest:
                if _unique_target(before.capture, step.target).id != action.target:
                    raise _TargetConflict("target_changed")
                if step.destination is not None and _unique_target(before.capture, step.destination).id != action.destination:
                    raise _TargetConflict("destination_changed")
            reason = "action_execution_failed"
            record = (session.act(action, expected_approval_digest=action_digest) if action_digest
                      else session.act(action))
            if action_digest:
                session.pending.pop(action_digest, None)
                action_digest = None
            redacted = record.get("action", action.redacted()).copy()
            redacted["target_sha256"] = digest(redacted.pop("target"))
            if "destination" in redacted:
                redacted["destination_sha256"] = digest(redacted.pop("destination"))
            result["history"].append(
                {
                    "step": index,
                    "action_id": record.get("action_id"),
                    "action": redacted,
                    "before_frame_id": record.get("before_frame_id", before.frame_id),
                    "after_frame_id": record.get("after_frame_id"),
                    "verification": record.get("verification"),
                    "state": record["state"],
                }
            )
            if record["state"] != "VERIFIED":
                session.status["state"] = "UNKNOWN"
                raise Conflict("Desktop effect was not confirmed")
            result["verified_actions"] += 1
            if step.ensure is not None:
                observed = session.observe()
                confirmed = _unique_target(observed.capture, step.target)
                if _desired_field(confirmed, step, step.parameters(getattr(session, 'artifact_fields', None))) is not True:
                    raise _TargetConflict('field_value_not_confirmed')
                result['history'][-1]['field_readback_frame_id'] = observed.frame_id
            context["next_step"] = index + 1
        index = len(task.steps)
        reason = "final_observation_failed"
        final = session.observe()
        reason = "final_verification_failed"
        result["checks"] = _checks(final, task.expect)
        deadline = time.monotonic() + task.settle_seconds
        while task.settle_seconds and not all(item['passed'] for item in result['checks']) and time.monotonic() < deadline:
            session.control.check()
            time.sleep(min(.2, max(0,deadline-time.monotonic())))
            final = session.observe()
            result['checks'] = _checks(final, task.expect)
        result["failures"] = [
            {"check": check["index"], "step": index, "reason": "final_condition_failed"}
            for check in result["checks"]
            if not check["passed"]
        ]
        if not result["failures"]:
            result["state"] = "SUCCEEDED"
    except NeedsApproval as error:
        context["pending"] = session.pending.get(error.action_digest)
        result.update(state="NEEDS_APPROVAL", approval_digest=error.action_digest, resumable=True)
    except Exception as error:
        before_dispatch = reason == 'observation_failed' and isinstance(error, _TargetConflict)
        state = "FAILED"
        if session.status.get("state") in {"UNKNOWN", "RUNNING"}:
            state = "UNKNOWN"
        elif isinstance(error, RunCancelled):
            state = "CANCELLED"
        elif isinstance(error, BudgetExceeded):
            state = "BUDGET_EXCEEDED"
        elif isinstance(error, Unsupported):
            state = "UNSUPPORTED"
            if getattr(error, 'user_failure_code', None) == LIST_FOCUS_UNCONFIRMED:
                result['failure_code'] = LIST_FOCUS_UNCONFIRMED
        elif isinstance(error, Denied):
            state = "DENIED"
        elif isinstance(error, ReplayBlocked):
            state = "BLOCKED"
        elif isinstance(error, Conflict):
            state = "CONFLICT"
        reason = (
            "effect_unconfirmed"
            if state == "UNKNOWN"
            else error.reason
            if isinstance(error, _TargetConflict)
            else reason
        )
        result.update(
            state=state, failures=[{"reason": reason, "step": index, "error_type": type(error).__name__}]
        )
        if before_dispatch and state == 'CONFLICT':
            result['failures'][0]['dispatch'] = 'not_started'
    if result["state"] != "NEEDS_APPROVAL":
        session.status.pop("approval_digest", None)
    session.status.update(deepcopy(result))
    context["last"] = deepcopy(result)
    return result
