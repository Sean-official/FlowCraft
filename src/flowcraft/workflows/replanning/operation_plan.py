"""Execute bounded plans against an isolated tool provider.

The provider owns permissions, argument binding, and the action ledger. A failed
call is revisable only when the provider can certify that continuing is safe.
An exception leaves the attempt open and prevents another dispatch.
"""
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
import json
from pathlib import Path

from flowcraft.records import durable_json, json_digest


class PlanRejected(ValueError):
    """A binding or contract check failed before dispatch."""


@dataclass(frozen=True)
class PlannedStep:
    tool: str
    arguments: dict
    dependencies: tuple[int, ...] = ()
    produces: tuple[str, ...] = ()

    def descriptor(self):
        return dict(tool=self.tool, arguments_sha256=json_digest(self.arguments),
                    dependencies=list(self.dependencies), produces=list(self.produces))


@dataclass(frozen=True)
class PlanOutcome:
    blocked: bool
    index: int | None = None
    reason: str = ""
    finished: bool = False


def _names(values):
    if isinstance(values, (str, bytes)):
        raise PlanRejected("Expected a list of goals")
    names = set()
    for name in values:
        if not isinstance(name, str) or not name.strip() or len(name) > 512:
            raise PlanRejected("Invalid goal name")
        names.add(name)
    return names


class OperationPlan:
    """Keep the successful prefix while replacing only an unexecuted suffix."""

    def __init__(self, folder: Path, *, strategy: str, max_steps: int, max_revisions: int):
        if strategy not in {"react", "static", "adaptive"} or max_steps < 1 or max_revisions < 0:
            raise ValueError("Invalid plan limits")
        self.directory = folder / "operation-plan"
        self.directory.mkdir()
        self.strategy = strategy
        self.max_steps = max_steps
        self.max_revisions = max_revisions
        self.revisions = self.count = self.version = 0
        self.required: set[str] = set()
        self.delivered: set[str] = set()
        self.succeeded: set[int] = set()
        self.blocked = self.finished = self.open_action = self.closed = False
        self._record("start", strategy=strategy, max_steps=max_steps, max_revisions=max_revisions)

    def _record(self, kind, **data):
        self.version += 1
        path = self.directory / f"{self.version:04d}.json"
        durable_json(path, dict(kind=kind, **data))

    def _next(self):
        if self.open_action or self.closed or self.finished:
            raise RuntimeError("Cannot dispatch after an unresolved or terminal action")
        if self.blocked and self.strategy != "react":
            if self.strategy != "adaptive" or self.revisions >= self.max_revisions:
                raise RuntimeError("No further plan revision is permitted")
            self.revisions += 1
        self.blocked = False

    def _block(self, reason, index):
        self.blocked = True
        self._record("blocked", index=index, reason=reason, required=sorted(self.required), revision=self.revisions)
        return PlanOutcome(True, index, reason)

    def reject(self, reason: str, index: int = 0, *, required=()):
        self._next()
        self.required.update(_names(required))
        return self._block(reason, index)

    def execute(self, steps: Sequence[PlannedStep], *, required: Iterable[str], final: bool,
                dispatch: Callable[[int, PlannedStep], bool]) -> PlanOutcome:
        self._next()
        index = 0
        steps = tuple(steps)
        try:
            self.required.update(_names(required))
            if not steps or self.count + len(steps) > self.max_steps or type(final) is not bool:
                raise PlanRejected("Invalid batch or operation budget exceeded")
            if self.strategy == "react" and len(steps) != 1:
                raise PlanRejected("One operation expected")
            available = self.succeeded.copy()
            coverage = self.delivered.copy()
            for index, step in enumerate(steps):
                if not isinstance(step.tool, str) or not step.tool.strip() or not isinstance(step.arguments, dict):
                    raise PlanRejected("Missing tool or invalid arguments")
                if any(type(ref) is not int or ref not in available for ref in step.dependencies):
                    raise PlanRejected("A dependency refers to a failed, missing or later operation")
                available.add(self.count + index + 1)
                coverage.update(_names(step.produces))
            if final and not self.required <= coverage:
                raise PlanRejected("The plan omits outstanding goals: " + ", ".join(sorted(self.required - coverage)))
        except PlanRejected as exc:
            return self._block(str(exc), index)

        self._record("plan", revision=self.revisions, final=final, required=sorted(self.required),
                     steps=[step.descriptor() for step in steps])
        for index, step in enumerate(steps):
            number = self.count + 1
            self.open_action = True
            self._record("intent", number=number, index=index)
            try:
                ok = dispatch(number, step)
            except PlanRejected as exc:
                self._record("not_dispatched", number=number)
                self.open_action = False
                return self._block(str(exc), index)
            if type(ok) is not bool:
                raise RuntimeError("Unconfirmed operation outcome")
            self._record("receipt", number=number, tool=step.tool, ok=ok)
            self.open_action = False
            self.count = number
            if not ok:
                return self._block("", index)
            self.succeeded.add(number)
            self.delivered.update(step.produces)
        self.finished = final
        return PlanOutcome(False, finished=final)

    def finish(self, status: str):
        if self.closed or self.open_action or (status == "FINISHED") != self.finished:
            raise RuntimeError("Plan and trial status disagree")
        self.closed = True
        files = sorted(self.directory.glob("*.json"))
        events = [json.loads(path.read_bytes()) for path in files]
        durable_json(self.directory / "summary.json", dict(
            status=status, steps=self.count, revisions=self.revisions, required=sorted(self.required),
            delivered=sorted(self.delivered), missing=sorted(self.required - self.delivered),
            events=self.version, digest=json_digest(events)))


def verify_operation_plan(folder: Path, *, status: str, steps: int,
                          tools: Sequence[str] | None = None, outcomes: Sequence[bool] | None = None):
    """Reconcile the host journal without loading a provider or replaying a call."""
    directory = folder / "operation-plan"
    summary = json.loads((directory / "summary.json").read_bytes())
    files = sorted(p for p in directory.glob("*.json") if p.name != "summary.json")
    events = [json.loads(path.read_bytes()) for path in files]
    receipts = [event for event in events if event["kind"] == "receipt"]
    required, delivered, succeeded = set(), set(), set()
    batch = pending = None
    position = revision = 0
    for event in events[1:]:
        kind = event["kind"]
        if kind in ("plan", "blocked") and pending is None:
            if not required.issubset(event["required"]) or event["revision"] > events[0]["max_revisions"]:
                raise RuntimeError("A revision discarded goals or exceeded its budget")
            revision = event["revision"]
            required.update(event["required"])
            batch = event if kind == "plan" else None
            position = 0
        elif kind == "intent" and batch and pending is None:
            if position != event["index"] or position >= len(batch["steps"]):
                raise RuntimeError("Operation does not match the accepted plan")
            pending = batch["steps"][position]
            if not succeeded.issuperset(pending["dependencies"]):
                raise RuntimeError("Operation consumed an unsuccessful result")
        elif kind in ("receipt", "not_dispatched") and pending:
            if kind == "receipt":
                if event["tool"] != pending["tool"] or type(event["ok"]) is not bool:
                    raise RuntimeError("Receipt differs from the accepted operation")
                if event["ok"]:
                    succeeded.add(event["number"])
                    delivered.update(pending["produces"])
            position += 1
            pending = None
        else:
            raise RuntimeError("Unexpected operation plan record")
    if (not events or events[0]["kind"] != "start" or len(events) != summary["events"]
            or json_digest(events) != summary["digest"] or summary["status"] != status
            or summary["steps"] != steps or len(receipts) != steps
            or pending or steps > events[0]["max_steps"] or revision != summary["revisions"]
            or summary["required"] != sorted(required) or summary["delivered"] != sorted(delivered)
            or (tools is not None and list(tools) != [item["tool"] for item in receipts])
            or (outcomes is not None and list(outcomes) != [item["ok"] for item in receipts])
            or [item["number"] for item in receipts] != list(range(1, steps + 1))
            or summary["missing"] != sorted(set(summary["required"]) - set(summary["delivered"]))
            or (status == "FINISHED" and (not batch or not batch["final"] or position != len(batch["steps"])
                                         or summary["missing"] or events[-1]["kind"] != "receipt"
                                         or not events[-1]["ok"]))):
        raise RuntimeError("Operation plan evidence differs from the recorded trial")
    return summary
