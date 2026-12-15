"""Exercise the real workspace, checkpoint and preview APIs with a local planner substitute."""

from contextlib import contextmanager
import json
from pathlib import Path
from shutil import copyfile
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from flowcraft.models.gateway import ModelError
from flowcraft.web.server import create_app
from flowcraft.workflows.purpose.definition import validate_purpose_editor
from flowcraft.workflows.purpose.paused_planning import SuggestionUnavailable, offline_change

SAMPLE = Path(__file__).resolve().parents[1] / "examples/orders"


class Planner:
    def __init__(self):
        self.requests = []
        self.answer = {
            "changes": [
                {
                    "field": "add_filter",
                    "value": json.dumps(
                        {"column": "发货状态", "op": "eq", "value": "已发货"}, ensure_ascii=False
                    ),
                }
            ]
        }
        self.on_call = None

    def complete_json(self, prompt, **options):
        self.requests.append(json.loads(prompt))
        if self.on_call:
            self.on_call()
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer, {"provider": "fixture"}


@contextmanager
def serve(root, workspace, planner):
    app = create_app(root, workspace, purpose_mode=True, gateway=planner)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        token = client.get("/api/bootstrap").json()["session_token"]
        client.headers.update({"X-FlowCraft-Local": "1", "X-FlowCraft-Session": token})
        yield client


def await_state(client, url, status):
    deadline = monotonic() + 16
    while monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200, response.text
        report = response.json()
        if report["status"] == status:
            return report
        if report["status"] not in {"QUEUED", "RUNNING", "PAUSING"}:
            break
        sleep(0.04)
    pytest.fail(f"Expected {status}, got {report['status']} {report.get('failure')}")


def start(client, workflow, pauses):
    saved = client.post(
        "/api/workspace/workflows/create", json={"directory": "", "name": workflow["name"], "workflow": workflow}
    )
    assert saved.status_code == 201, saved.text
    document = saved.json()
    request = dict(
        workflow_file={k: document[k] for k in ("path", "revision", "workflow_id")},
        request_id=str(uuid4()),
        version=document["version"],
        pause_before=pauses,
    )
    return request


def run_to_pause(client, request):
    response = client.post("/api/runs", json=request)
    assert response.status_code == 202, response.text
    url = "/api/runs/" + response.json()["run_id"]
    paused = await_state(client, url, "PAUSED")
    assert paused["paused_before"] == request["pause_before"][0]
    payload = {k: paused[k] for k in ("version", "checkpoint_id")}
    payload.update(workflow=paused["purpose_document"], layout=paused["editing_layout"])
    return url, payload


def ask(client, url, payload, **extra):
    body = dict(payload, request_id=str(uuid4()), instruction="只统计已发货的订单", node_id="regions")
    body.update(extra)
    return client.post(url + "/paused-edit/suggest", json=body)


def orders(workspace):
    workspace.mkdir()
    copyfile(SAMPLE / "销售订单.csv", workspace / "销售订单.csv")
    return json.loads((SAMPLE / "订单分析.workflow.json").read_bytes())["workflow"]


def test_reopen_after_publication_then_edit_one_branch_without_replaying(tmp_path):
    workspace, root = tmp_path / "work", tmp_path / "server"
    workflow = orders(workspace)
    gateway = Planner()
    with serve(root, workspace, gateway) as client:
        request = start(client, workflow, ["chart", "summary"])
        for invalid in [["unknown"], ["chart", "chart"]]:
            assert client.post("/api/runs", json=dict(request, pause_before=invalid)).status_code == 422
        url, base = run_to_pause(client, request)
        assert not (workspace / "地区销售额.png").exists()
        first = (workspace / "发货清单.xlsx").read_bytes()
        original = (workspace / request["workflow_file"]["path"]).read_bytes()
    with serve(root, workspace, gateway) as client:
        paused = client.get(url).json()
        assert paused["paused_before"] == "chart" and paused["pause_before"] == ["summary"]
        suggestion = ask(client, url, base)
        assert suggestion.status_code == 200, suggestion.text
        proposed = suggestion.json()
        assert len(gateway.requests) == 1
        prompt = json.dumps(gateway.requests, ensure_ascii=False)
        for private in (
            "销售订单.csv",
            "发货清单.xlsx",
            "OD001",
            "runtime",
            "待发货",
            "商品销量",
            "金额",
            base["checkpoint_id"],
            client.headers["X-FlowCraft-Session"],
        ):
            assert private not in prompt
        impact = proposed["preview"]
        assert impact["invalidated_steps"] == ["regions"]
        assert set(impact["retained_steps"]) == {"orders", "products", "shipments", "pending"}
        assert set(impact["affected_steps"]) == {"regions", "chart"}
        assert set(impact["pending_steps"]) == {"regions", "chart", "summary"}
        assert impact["changes"] == [
            dict(node_id="regions", kind="modified", field="筛选条件", before="不限", after="发货状态等于已发货")
        ]
        # Both forms of editing must lead to exactly the same draft, not just the same count.
        local = ask(client, url, base, local_only=True, instruction="只保留发货状态等于已发货的记录")
        assert local.json() == proposed and len(gateway.requests) == 1
        edit = dict(base, workflow=proposed["workflow"], layout=proposed["layout"])
        assert client.post(url + "/paused-edit/preview", json=edit).json() == impact
        assert client.get(url).json()["checkpoint_id"] == base["checkpoint_id"]
        assert not (workspace / "地区销售额.png").exists()
        applied = client.post(
            url + "/paused-edit",
            json=dict(edit, preview_digest=impact["preview_digest"], request_id=str(uuid4())),
        )
        assert applied.status_code == 200, applied.text
        assert ask(client, url, base).status_code == 409 and len(gateway.requests) == 1
        current = applied.json()
        assert current["checkpoint_id"] != base["checkpoint_id"]
        assert (
            client.post(
                url + "/resume",
                json={k: current[k] for k in ("version", "checkpoint_id")} | {"request_id": str(uuid4())},
            ).status_code
            == 202
        )
        final_pause = await_state(client, url, "PAUSED")
        assert final_pause["paused_before"] == "summary"
        assert final_pause["pause_before"] == [] and not (workspace / "商品销量.csv").exists()
        assert (workspace / "地区销售额.png").is_file()
    with serve(root, workspace, gateway) as client:
        assert (
            client.post(
                url + "/resume",
                json={k: final_pause[k] for k in ("version", "checkpoint_id")} | {"request_id": str(uuid4())},
            ).status_code
            == 202
        )
        final = await_state(client, url, "SUCCEEDED")
        assert final["paused_before"] is None and final["pause_before"] == []
        assert first == (workspace / "发货清单.xlsx").read_bytes()
        assert (workspace / request["workflow_file"]["path"]).read_bytes() == original
        assert (workspace / "商品销量.csv").is_file()
        table = workspace / final["outputs"]["regions"]["path"]
        assert sum(row["销售额"] for row in json.loads(table.read_bytes())["records"]) == 1050
        log = root / ".runtime" / "workflows" / final["run_id"] / "events.jsonl"
        starts = [
            e["node"] for e in map(json.loads, log.read_bytes().splitlines()) if e["kind"] == "node_started"
        ]
        assert starts.count("shipments") == 1 and starts.count("regions") == 2


def test_suggestions_are_session_bound_fail_closed_and_do_not_retry(tmp_path):
    workspace = tmp_path / "work"
    workflow = orders(workspace)
    planner = Planner()
    with serve(tmp_path / "server", workspace, planner) as client:
        url, base = run_to_pause(client, start(client, workflow, ["orders"]))
        payload = dict(base, node_id="regions", instruction="更改筛选", request_id=str(uuid4()))
        endpoint = url + "/paused-edit/suggest"
        assert client.post(endpoint, json=payload, headers={"X-FlowCraft-Session": ""}).status_code == 403
        assert (
            client.post(endpoint, json=payload, headers={"Origin": "https://other.invalid"}).status_code == 403
        )
        assert ask(client, url, base, instruction=" ").status_code == 422
        assert ask(client, url, base, node_id="orders").status_code == 422
        assert ask(client, url, base, local_only=True, instruction="随便修改").status_code == 422
        assert not planner.requests
        planner.answer = ModelError("do not expose error")
        failed = client.post(endpoint, json=payload)
        assert failed.status_code in (502, 503, 504) and "do not expose" not in failed.text
        assert client.post(endpoint, json=payload).status_code == 409
        assert len(planner.requests) == 1
        for invalid in (
            {"changes": []},
            {"changes": [{"field": "target", "value": "unauthorized.json"}]},
            {"changes": [{"field": "source", "value": "unrelated.txt"}]},
            {"changes": [{"field": "where", "value": "not JSON"}]},
            {"changes": [{"field": "limit", "value": "-1"}]},
            {"changes": [{"field": "limit", "value": "3"}], "nodes": []},
        ):
            planner.answer = invalid
            rejected = ask(client, url, base)
            assert rejected.status_code == 422, rejected.text
        assert client.get(url).json()["checkpoint_id"] == base["checkpoint_id"]
        assert not (workspace / "发货清单.xlsx").exists()


def test_reply_arriving_after_cancel_does_not_apply_or_reopen(tmp_path):
    workspace = tmp_path / "work"
    workflow = orders(workspace)
    planner = Planner()
    with serve(tmp_path / "server", workspace, planner) as client:
        url, base = run_to_pause(client, start(client, workflow, ["orders"]))

        def cancel():
            assert (
                client.post(url + "/cancel", json={"version": base["version"]}).json()["status"] == "CANCELLED"
            )

        planner.on_call = cancel
        assert ask(client, url, base).status_code == 409
        assert client.get(url).json()["status"] == "CANCELLED"


def test_selected_purpose_can_replace_internal_steps_without_changing_the_consumer(tmp_path):
    root, workspace = tmp_path / "server", tmp_path / "work"
    workspace.mkdir()
    (workspace / "source.txt").write_text("private test content", encoding="utf8")
    spec = json.loads((SAMPLE.parent / "quickstart" / "复核材料副本.workflow.json").read_bytes())["workflow"]
    planner = Planner()
    with serve(root, workspace, planner) as client:
        url, base = run_to_pause(client, start(client, spec, ["backup__copy", "verify"]))
        card = base["workflow"]["nodes"][0]
        # Change a single group. Add an independent verification between the read and copy.
        steps = json.loads(json.dumps(card["subflow"]))
        steps["nodes"].insert(1, {"id": "check", "tool": "file.verify", "inputs": {}})
        steps["nodes"][-1]["inputs"] = {}
        steps["bindings"] = [
            {"source": {"node": "inspect", "output": "path"}, "target": {"node": "check", "input": "path"}},
            {"source": {"node": "check", "output": "path"}, "target": {"node": "copy", "input": "source"}},
        ]
        planner.answer = {"subflow": steps}
        response = ask(client, url, base, node_id="backup", instruction="在复制前增加一步文件核验。")
        assert response.status_code == 200, response.text
        proposed = response.json()
        assert proposed["workflow"]["nodes"][1] == base["workflow"]["nodes"][1]
        assert proposed["workflow"]["bindings"] == base["workflow"]["bindings"]
        assert "backup__check" in proposed["preview"]["pending_steps"]
        assert any(c["node_id"] == "backup" and c["kind"] == "added" for c in proposed["preview"]["changes"])
        assert not (workspace / "archive.txt").exists()
        assert "private test content" not in json.dumps(planner.requests)
        assert client.get(url).json()["checkpoint_id"] == base["checkpoint_id"]


def test_manual_preview_explains_changed_parameters_and_removed_breakpoint(tmp_path):
    workspace = tmp_path / "work"
    original = orders(workspace)
    with serve(tmp_path / "server", workspace, Planner()) as client:
        url, base = run_to_pause(client, start(client, original, ["orders", "summary"]))
        spec = base["workflow"]
        spec["nodes"] = [n for n in spec["nodes"] if n["id"] != "summary"]
        spec["bindings"] = [b for b in spec["bindings"] if b["target"]["node"] != "summary"]
        spec["deliverables"] = [d for d in spec["deliverables"] if d["source"]["node"] != "summary"]
        next(n for n in spec["nodes"] if n["id"] == "chart")["inputs"]["title"] = "新标题"
        preview = client.post(url + "/paused-edit/preview", json=base)
        assert preview.status_code == 200, preview.text
        impact = preview.json()
        assert impact["invalidated_breakpoints"] == ["summary"]
        assert impact["affected_steps"] == ["chart"]
        assert any(
            c["node_id"] == "chart" and c["field"] == "图表标题" and c["after"] == "新标题"
            for c in impact["changes"]
        )
        assert any(c["node_id"] == "summary" and c["kind"] == "removed" for c in impact["changes"])
        assert client.get(url).json()["pause_before"] == ["summary"]


@pytest.mark.parametrize(
    ("tool", "instruction", "field", "expected"),
    [
        ("data.transform", "只取前 10 行", "limit", 10),
        ("data.transform", "按销售额升序排列", "sort", [{"column": "销售额", "direction": "asc"}]),
        ("data.chart", "标题改为地区销售额", "title", "地区销售额"),
        ("data.chart", "改为饼图", "chart_type", "pie"),
    ],
)
def test_explicit_local_commands(tool, instruction, field, expected):
    inputs = {"rules": '{"select":["销售额"]}'} if tool == "data.transform" else {}
    current = validate_purpose_editor(
        dict(schema_version=5, name="Edit", nodes=[dict(id="first", tool=tool, inputs=inputs)])
    )
    changed = offline_change(current, current.nodes[0], instruction)
    result = changed.nodes[0].inputs
    if tool == "data.transform":
        result = json.loads(result["rules"])
        assert result["select"] == ["销售额"]
    assert result[field] == expected
    with pytest.raises(SuggestionUnavailable):
        offline_change(current, current.nodes[0], "改为未定义的目标")
