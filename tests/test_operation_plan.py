import json

import pytest

from flowcraft.workflows.replanning.operation_plan import (
    OperationPlan, PlanRejected, PlannedStep, verify_operation_plan,
)


def plan(folder, strategy="adaptive"):
    return OperationPlan(folder, strategy=strategy, max_steps=5, max_revisions=1)


READ = PlannedStep("read", {"input": "private content"})
WRITE = PlannedStep("write", {}, (1,), ("report",))


def test_check_whole_plan_and_preserve_the_missing_goals(tmp_path):
    current = plan(tmp_path)
    never = lambda *_: pytest.fail("preflight must precede dispatch")
    bad = PlannedStep("publish", {}, (2,), ("other",))
    outcome = current.execute([READ, bad], required=["report"], final=True, dispatch=never)
    assert outcome.blocked and outcome.index == 1
    outcome = current.execute([READ], required=[], final=True, dispatch=never)
    assert outcome.blocked and "report" in outcome.reason
    with pytest.raises(RuntimeError, match="No further"):
        current.execute([READ, WRITE], required=[], final=True, dispatch=never)
    current.finish("BLOCKED")
    assert verify_operation_plan(tmp_path, status="BLOCKED", steps=0)["missing"] == ["report"]


def test_replace_only_suffix_and_use_absolute_call_numbers(tmp_path):
    current = plan(tmp_path)
    seen = []

    def dispatch(number, step):
        seen.append((number, step.tool))
        return number != 2

    first = current.execute([READ, WRITE], required=["report"], final=True, dispatch=dispatch)
    assert first.blocked and first.index == 1
    revised = [PlannedStep("convert", {}, (1,)), PlannedStep("publish", {}, (3,), ("report",))]
    assert current.execute(revised, required=[], final=True, dispatch=dispatch).finished
    assert seen == [(1, "read"), (2, "write"), (3, "convert"), (4, "publish")]
    current.finish("FINISHED")
    checked = verify_operation_plan(tmp_path, status="FINISHED", steps=4,
                                    outcomes=[True, False, True, True], tools=[tool for _, tool in seen])
    assert checked["revisions"] == 1 and checked["delivered"] == ["report"]
    assert "private content" not in "".join(p.read_text() for p in current.directory.glob("*.json"))
    with pytest.raises(RuntimeError):
        verify_operation_plan(tmp_path, status="FINISHED", steps=4, outcomes=[True] * 4)
    (current.directory / "0003.json").write_text(json.dumps({"kind": "altered"}))
    with pytest.raises(RuntimeError):
        verify_operation_plan(tmp_path, status="FINISHED", steps=4)


def test_unknown_outcome_cannot_be_replayed_or_marked_finished(tmp_path):
    current = plan(tmp_path)
    def unknown(*_):
        raise TimeoutError
    with pytest.raises(TimeoutError):
        current.execute([READ], required=[], final=True, dispatch=unknown)
    with pytest.raises(RuntimeError):
        current.execute([READ], required=[], final=True, dispatch=unknown)
    with pytest.raises(RuntimeError):
        current.finish("FINISHED")
    with pytest.raises(FileExistsError):
        plan(tmp_path)


def test_pre_dispatch_rejection_does_not_consume_an_action(tmp_path):
    current = plan(tmp_path, "static")
    def reject(*_):
        raise PlanRejected("binding unavailable")
    assert current.execute([READ], required=[], final=True, dispatch=reject).blocked
    with pytest.raises(RuntimeError):
        current.execute([READ], required=[], final=True, dispatch=reject)
    current.finish("BLOCKED")
    verify_operation_plan(tmp_path, status="BLOCKED", steps=0)
