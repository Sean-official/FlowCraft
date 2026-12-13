import json

from flowcraft.execution.file_policy import Conflict
from flowcraft.workflows.deliveries import DeliveryStore
from flowcraft.workflows.purpose.definition import purpose_contract, validate_purpose_editor
from flowcraft.workflows.purpose.task_progress import task_progress
from flowcraft.workflows.runner import run_workflow


def workflow():
    ref = dict(node="write", output="path")
    card = dict(id="prepare", kind="purpose", name="准备报告", purpose="生成报告",
                outputs={"report": {"kind": "file"}}, completion={"ready": "报告已生成"},
                subflow=dict(nodes=[dict(id="write", tool="text.write",
                                         inputs={"body": "Hello", "target": "report.txt"})],
                             output_map={"report": ref}, evidence={"ready": ref}))
    value = dict(schema_version=5, name="报告", nodes=[card],
                 deliverables=[dict(name="交付报告", source=dict(node="prepare", output="report"))])
    card["review"] = purpose_contract(validate_purpose_editor(value).nodes[0]).model_dump(mode="json")
    return validate_purpose_editor(value)


def test_frozen_goals_and_delivery_are_counted_separately(tmp_path):
    report, folder = run_workflow(workflow(), tmp_path, tmp_path / "runs")
    progress = report["task_progress"]
    assert progress == json.loads((folder / "report.json").read_bytes())["task_progress"]
    assert progress["state"] == "VERIFIED" and progress["verified"] == progress["total"] == 2
    assert [row["label"] for row in progress["items"]] == ["报告已生成", "交付报告"]
    assert "prepare__write" not in str(progress)
    requirements = report["purpose_workflow"]["requirements"]
    lost = task_progress(requirements, {**report, "outputs": {}}, archive_state="available")
    assert lost["state"] == "NEEDS_REVIEW" and lost["verified"] == 0


def test_archive_failure_keeps_the_execution_result_but_flags_delivery(tmp_path, monkeypatch):
    def fail(*_):
        raise Conflict("archive unavailable")
    monkeypatch.setattr(DeliveryStore, "finalize", fail)
    report, _ = run_workflow(workflow(), tmp_path, tmp_path / "runs")
    assert report["status"] == "SUCCEEDED"
    checks = report["task_progress"]
    assert checks["state"] == "NEEDS_REVIEW" and checks["verified"] == 1
    assert checks["items"][1]["state"] == "UNAVAILABLE"
