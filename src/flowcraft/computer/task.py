"""Application-independent, declarative tasks over a trusted computer session.

Tasks grant no authority: every effect passes through ``session.act``. Approval
continuations use only the original live session and saved, unconsumed action.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from flowcraft.computer.session import NeedsApproval
from flowcraft.computer.control_query import ITEM_CONTAINERS, in_viewport, same_display_name, scope_complete
from flowcraft.computer.local_visual import LocalVisualTask
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked, Unsupported
from flowcraft.computer.protocol import Capture, ComputerAction, LIST_FOCUS_UNCONFIRMED, Shortcut
from flowcraft.records import json_digest as digest
from flowcraft.execution.control import BudgetExceeded, RunCancelled


_CONTEXT_LOCK = Lock()


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class _Selector(_Strict):
    role: str | None = Field(default=None, min_length=1, max_length=100)
    label: str | None = Field(default=None, min_length=1, max_length=512)
    label_match: Literal['name'] | None = Field(default=None, exclude_if=lambda value: value is None)
    automation_id: str | None = Field(default=None, min_length=1, max_length=256)
    capability: Literal[
        "click", "open", "type_text", "type_text.insert", "type_text.replace", "press_key", "scroll", "drag",
        "key_combo.select_all", "key_combo.undo", "select_item", "select_text",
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


class Target(_Selector):
    """Optionally narrow a row or item to one observed container, never by ordinal."""
    container: _Selector | None = Field(default=None, exclude_if=lambda value: value is None)

    def matches(self, control, *, parent=None) -> bool:
        if self.container is not None and (
            parent is None or control.container_id != parent.id or not self.container.matches(parent)
        ):
            return False
        return super().matches(control)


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
    action: Literal["click", "open", "type_text", "press_key", "scroll", "drag", "key_combo",
                    "scroll_into_view", "select_item", "select_text"]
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
    max_scrolls: int | None = Field(default=None, ge=1, le=32, exclude_if=lambda value: value is None)
    selection_start: int | None = Field(default=None, exclude_if=lambda value: value is None)
    selection_end: int | None = Field(default=None, exclude_if=lambda value: value is None)

    def parameters(self, artifact_fields=None):
        parameters = self.model_dump(
            exclude={"target", "destination", "ensure", "artifact_file", "max_scrolls"}, exclude_none=True)
        if self.action == 'scroll_into_view':
            parameters.update(action='scroll', amount=1)
        if self.artifact_file:
            if not artifact_fields or self.artifact_file not in artifact_fields:
                raise Denied('This session has no bound artifact field')
            parameters['text'] = artifact_fields[self.artifact_file]
        return parameters

    @model_validator(mode="after")
    def action_shape(self):
        if self.action == 'scroll_into_view':
            roles = ITEM_CONTAINERS.get(self.target.role, ())
            if (self.target.role == 'tabitem' or self.target.container is None
                    or self.target.container.role not in roles or not (self.target.label or self.target.automation_id)
                    or self.direction not in {'up', 'down'} or self.max_scrolls is None or self.amount is not None):
                raise ValueError('Scrolling to an item needs a named or identified item, its container, direction and bound')
        elif self.max_scrolls is not None:
            raise ValueError('A scroll count belongs to scrolling into view')
        if self.action == 'select_item' and self.target.role not in ITEM_CONTAINERS:
            raise ValueError('Select a supported item role')
        if self.action == 'select_text' and self.target.role != 'edit':
            raise ValueError('Text selection needs an explicit edit target')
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
    text_selection: list[Annotated[int, Field(ge=0, le=2048)]] | None = Field(
        default=None, min_length=2, max_length=2, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def condition_shape(self):
        conditions = self.model_fields_set - {"target"}
        if not conditions:
            raise ValueError("An expectation needs at least one condition")
        if self.present is False and conditions != {"present"}:
            raise ValueError("Absent targets cannot have state conditions")
        if any(getattr(self, name) is None for name in conditions):
            raise ValueError("State conditions cannot be null")
        if self.text_selection is not None and self.text_selection[0] > self.text_selection[1]:
            raise ValueError("Text selection boundaries must be ordered")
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


def _pin_control(pinned, selector, control):
    if pinned is None:
        return
    # Enabled, selection, focus and value may change while an app is busy.
    # A different item taking its place must not inherit the pending action.
    identity = (control.id, control.container_id, control.role, control.automation_id)
    if pinned.setdefault(selector, identity) != identity:
        raise _TargetConflict('target_changed')


def _required_container(capture, selector, pinned):
    if not scope_complete(capture):
        raise _TargetConflict('target_tree_incomplete', transient=True)
    candidates = [c for c in capture.controls if selector.matches(c)]
    if not candidates:
        raise _TargetConflict('target_missing', transient=True)
    if len(candidates) != 1:
        raise _TargetConflict('target_ambiguous')
    parent = candidates[0]
    _pin_control(pinned, selector, parent)
    if not _usable(parent):
        raise _TargetConflict('target_unavailable', transient=not parent.sensitive)
    return parent


def _matches(capture, target, pinned=None):
    # Never filter an ambiguous selector into a unique permission to write.
    parent = _required_container(capture, target.container, pinned) if target.container else None
    return [c for c in capture.controls if target.matches(c, parent=parent)]


def _usable(control):
    return control.enabled and not control.sensitive


class _TargetConflict(Conflict):
    def __init__(self, reason, *, transient=False):
        self.reason = reason
        self.transient = transient
        super().__init__(reason)


def _unique_target(capture, selector, *, pinned=None):
    local = selector.role in {'visual_text','visual_image'} and isinstance(capture.private, dict) and capture.private.get('local_visual_reader')
    if not local and not scope_complete(capture):
        raise _TargetConflict("target_tree_incomplete", transient=True)
    matches = _matches(capture, selector, pinned)
    if not matches:
        raise _TargetConflict("target_missing", transient=True)
    if len(matches) != 1:
        raise _TargetConflict("target_ambiguous")
    target = matches[0]
    _pin_control(pinned, selector, target)
    if not _usable(target):
        raise _TargetConflict("target_unavailable", transient=not target.sensitive)
    return target


def unique_target_matches(capture, selector, clicked):
    try:
        return _unique_target(capture, selector) == clicked
    except _TargetConflict:
        return False


def _window_fingerprint(capture):
    return capture.scope, digest(capture.binding), capture.geometry, capture.dpi


@dataclass
class _ScrollSearch:
    window: tuple
    pinned: dict = field(default_factory=dict)
    pages: set = field(default_factory=set)
    approval_viewport: tuple | None = None
    after_frame_id: str | None = None
    moves: int = 0


def _check_known_list_duplicates(capture, selector, container_id):
    # Native lists may report names of offscreen rows. Include those known
    # duplicates without turning hidden elements into actionable targets.
    if selector.role != 'listitem' or not selector.label or selector.automation_id:
        return
    private = capture.private if isinstance(capture.private, dict) else {}
    names = private.get('root_info', {}).get('list_contents', {}).get(container_id, {})
    if sum(count for label, count in names.items() if label == selector.label
           or selector.label_match == 'name' and same_display_name(label, selector.label)) > 1:
        raise _TargetConflict('target_ambiguous')


def _scroll_control(before, step, search, *, pending=None):
    capture = before.capture
    if _window_fingerprint(capture) != search.window:
        raise _TargetConflict('target_changed')
    container = _required_container(capture, step.target.container, search.pinned)
    _check_known_list_duplicates(capture, step.target, container.id)
    try:
        target = _unique_target(capture, step.target, pinned=search.pinned)
    except _TargetConflict as error:
        if error.reason != 'target_missing':
            raise
    else:
        if in_viewport(target, container):
            if pending is not None:
                raise _TargetConflict('scroll_target_changed')
            return None

    visible = [c for c in capture.controls if c.container_id == container.id and in_viewport(c, container)]
    viewport = tuple(sorted((c.id, c.signature) for c in visible))
    action = ComputerAction(frame_id=before.frame_id, target=container.id, **step.parameters())
    if pending is not None:
        if pending != action or viewport != search.approval_viewport:
            raise _TargetConflict('scroll_target_changed')
        return pending
    # A redrawn row with the same name and bounds does not establish progress.
    page = tuple(sorted((c.role, c.label, c.automation_id or '', c.bounds) for c in visible))
    if page in search.pages:
        raise _TargetConflict('scroll_no_progress')
    if search.moves >= step.max_scrolls:
        raise _TargetConflict('scroll_limit_reached')
    if 'scroll' not in container.capabilities:
        raise _TargetConflict('scroll_unavailable')
    search.pages.add(page)
    search.approval_viewport = viewport
    return action


@dataclass
class _LocatedTarget:
    selector: Target
    window: tuple
    pinned: dict


def _located_pins(capture, located, target):
    if located is None or target != located.selector:
        return {}
    if _window_fingerprint(capture) != located.window:
        raise _TargetConflict('target_changed')
    return located.pinned.copy()


def _selection_satisfied(capture, selector, action, target):
    if action.action == 'select_item':
        parent = next((item for item in capture.controls if item.id == target.container_id), None)
        if ('select_item' not in target.capabilities or type(target.selected) is not bool or parent is None
                or not _usable(parent) or parent.role not in ITEM_CONTAINERS[target.role]
                or not in_viewport(target, parent)):
            raise _TargetConflict('selection_state_unavailable')
        _check_known_list_duplicates(capture, selector, parent.id)
        return target.selected
    selection = action.text_selection_range(target.value)
    if ('select_text' not in target.capabilities or target.text_selection is None or not target.focused):
        raise _TargetConflict('selection_state_unavailable')
    if selection is None:
        raise _TargetConflict('selection_out_of_bounds')
    return target.text_selection == selection


def settling_frames(session, settle_seconds, *, initial_frame=None):
    """Wait on a single owned window. Never repeat a dispatch during a wait."""
    deadline = time.monotonic() + settle_seconds
    frame = initial_frame if initial_frame is not None else session.observe()
    initial = frame.capture
    while True:
        yield frame
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        session.control.check()
        time.sleep(min(.2, remaining))
        frame = session.observe()
        if (frame.capture.binding, frame.capture.scope) != (initial.binding, initial.scope):
            raise _TargetConflict('target_changed')


def _observe_targets(session, step, settle_seconds, *, located=None, initial_frame=None):
    pinned = None
    reason = 'target_missing'
    for frame in settling_frames(session, settle_seconds, initial_frame=initial_frame):
        try:
            if pinned is None:
                pinned = _located_pins(frame.capture, located, step.target)
            target = _unique_target(frame.capture, step.target, pinned=pinned)
            destination = (_unique_target(frame.capture, step.destination, pinned=pinned)
                           if step.destination is not None else None)
            return frame, target, destination
        except _TargetConflict as error:
            if not error.transient:
                raise
            reason = error.reason
    raise _TargetConflict(reason)


def _confirm_field(session, step, before, action, settle_seconds):
    parameters = step.parameters(getattr(session, 'artifact_fields', None))
    pinned = {}
    if _unique_target(before.capture, step.target, pinned=pinned).id != action.target:
        raise _TargetConflict('target_changed')
    for observed in settling_frames(session, settle_seconds):
        if (observed.capture.binding, observed.capture.scope) != (before.capture.binding, before.capture.scope):
            raise _TargetConflict('target_changed')
        try:
            confirmed = _unique_target(observed.capture, step.target, pinned=pinned)
        except _TargetConflict as error:
            if not error.transient:
                raise
            continue
        if _desired_field(confirmed, step, parameters) is True:
            return observed.frame_id
    raise _TargetConflict('field_value_not_confirmed')


def _action_readback(session, frame_id):
    after = session.current
    if after is None or after.frame_id != frame_id:
        raise _TargetConflict('action_readback_unavailable')
    return after


def _confirm_selection(session, step, before, action, frame_id):
    after = _action_readback(session, frame_id)
    if (before.capture.binding, before.capture.scope) != (after.capture.binding, after.capture.scope):
        raise _TargetConflict('target_changed')
    pinned = {}
    previous = _unique_target(before.capture, step.target, pinned=pinned)
    confirmed = _unique_target(after.capture, step.target, pinned=pinned)
    if (action.action == 'select_text' and previous.value != confirmed.value
            or not _selection_satisfied(after.capture, step.target, action, confirmed)):
        raise _TargetConflict('selection_not_confirmed')
    return after.frame_id


def _condition_results(capture, expected):
    names = sorted(expected.model_fields_set - {"target"})
    try:
        matches = _matches(capture, expected.target)
    except _TargetConflict:
        return dict.fromkeys(names, None)
    if expected.target.role in {'visual_text','visual_image'} and isinstance(capture.private, dict) and capture.private.get('local_visual_reader'):
        # OCR supplies positive matches; it cannot establish absence or focus.
        return {name: True if name == 'present' and expected.present is True and len(matches) == 1 else None for name in names}
    if not scope_complete(capture) or len(matches) > 1 or matches and not _usable(matches[0]):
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
            else getattr(control, name) == (tuple(expected.text_selection) if name == 'text_selection'
                                           else getattr(expected, name))
        )
        for name in names
    }


def expectation_result(capture: Capture, expected: TaskExpectation) -> bool | None:
    """Read one conjunction: None means unreadable, ambiguous or incomplete."""
    results = _condition_results(capture, expected).values()
    if any(value is False for value in results):
        return False
    return True if all(value is True for value in results) else None


def terminal_checks(observation, expectations):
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


def _selection_terminal_frame(session, task, history):
    """A verified selection already has a post-input observation with a pinned target."""
    if not history or history[-1]['state'] != 'VERIFIED':
        return None
    frame_id = history[-1].get('selection_readback_frame_id')
    if not frame_id or frame_id != history[-1].get('after_frame_id'):
        return None
    step = task.steps[-1]
    field = 'selected' if step.action == 'select_item' else 'text_selection'
    for expected in task.expect:
        if (expected.target != step.target or expected.model_fields_set - {'target', field, 'present'}
                or expected.present is False or expected.selected is False):
            return None
    frame = session.reusable_observation(frame_id)
    if frame is not None and all(expectation_result(frame.capture, item) is True for item in task.expect):
        return frame
    return None


def run_background_task(session, task: BackgroundTask | dict, *, initial_frame_id=None) -> dict:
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
        context.update(task=task, next_step=0, pending=None, scroll_search=None, located=None)
        context["used"].add(task_digest)
        return _run_segment(session, context, task_digest, initial_frame_id=initial_frame_id)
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


def _run_segment(session, context, task_digest, *, action_digest=None, initial_frame_id=None):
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
        while context["next_step"] < len(task.steps):
            index = context["next_step"]
            step = task.steps[index]
            locating = step.action == 'scroll_into_view'
            selecting = step.action in {'select_item', 'select_text'}
            search = context['scroll_search']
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
                if locating:
                    _scroll_control(before, step, search, pending=action)
                else:
                    pinned = _located_pins(before.capture, context['located'], step.target)
                    target = _unique_target(before.capture, step.target, pinned=pinned)
                    if target.id != action.target:
                        raise _TargetConflict("target_changed")
                    if step.destination is not None and _unique_target(before.capture, step.destination).id != action.destination:
                        raise _TargetConflict("destination_changed")
                    if selecting and _selection_satisfied(before.capture, step.target, action, target):
                        raise _TargetConflict('target_changed')
            elif locating:
                reason = 'observation_failed'
                if search is None:
                    before = session.observe()
                    search = context['scroll_search'] = _ScrollSearch(_window_fingerprint(before.capture))
                else:
                    before = _action_readback(session, search.after_frame_id)
                action = _scroll_control(before, step, search)
                if action is None:
                    result['history'].append({'step':index, 'before_frame_id':before.frame_id,
                        'after_frame_id':before.frame_id, 'verification':'target_in_view', 'state':'OBSERVED'})
                    context.update(next_step=index + 1, scroll_search=None,
                                   located=_LocatedTarget(step.target, search.window, search.pinned))
                    continue
            else:
                reason = "observation_failed"
                # Only a caller's immediately preceding selection preflight can
                # seed step zero. Resume always follows the approval rebind path.
                initial = (session.reusable_observation(initial_frame_id)
                           if index == 0 and selecting and initial_frame_id else None)
                before, target, destination = _observe_targets(session, step, task.settle_seconds,
                                                               located=context['located'], initial_frame=initial)
                params = step.parameters(getattr(session, 'artifact_fields', None))
                action = ComputerAction(
                    frame_id=before.frame_id,
                    target=target.id,
                    destination=destination.id if destination is not None else None,
                    **params,
                )
                if step.ensure is not None or selecting:
                    satisfied = (_selection_satisfied(before.capture, step.target, action, target) if selecting
                                 else _desired_field(target, step, params))
                    if satisfied is None:
                        raise _TargetConflict('field_state_unavailable')
                    if satisfied:
                        verification = 'selection_already_satisfied' if selecting else 'field_already_satisfied'
                        result['history'].append({'step':index, 'before_frame_id':before.frame_id,
                            'after_frame_id':before.frame_id, 'verification':verification, 'state':'OBSERVED'})
                        context.update(next_step=index + 1, located=None)
                        continue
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
            if locating:
                search.moves += 1
                search.after_frame_id = record.get('after_frame_id')
                continue
            if selecting:
                result['history'][-1]['selection_readback_frame_id'] = _confirm_selection(
                    session, step, before, action, record.get('after_frame_id'))
            elif step.ensure is not None:
                result['history'][-1]['field_readback_frame_id'] = _confirm_field(
                    session, step, before, action, task.settle_seconds)
            context.update(next_step=index + 1, located=None)
        index = len(task.steps)
        reason = "final_observation_failed"
        verified = _selection_terminal_frame(session, task, result['history'])
        for final in settling_frames(session, task.settle_seconds, initial_frame=verified):
            reason = "final_verification_failed"
            located = context['located']
            if located and any(expected.target == located.selector for expected in task.expect):
                pins = _located_pins(final.capture, located, located.selector)
                _unique_target(final.capture, located.selector, pinned=pins)
            result['checks'] = terminal_checks(final, task.expect)
            if all(item['passed'] for item in result['checks']):
                break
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
        search = context.get('scroll_search')
        if before_dispatch and state == 'CONFLICT' and (search is None or search.moves == 0):
            result['failures'][0]['dispatch'] = 'not_started'
    if result["state"] != "NEEDS_APPROVAL":
        session.status.pop("approval_digest", None)
    session.status.update(deepcopy(result))
    context["last"] = deepcopy(result)
    return result
