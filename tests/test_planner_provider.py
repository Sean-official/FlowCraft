"""Planning credentials and dispatch must remain separate from execution roles."""

import json
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

from flowcraft.cli import main
from flowcraft.web.server import create_app


def test_configured_deepseek_planning_only_and_offline_approval(tmp_path, monkeypatch, capsys):
    # No credential files, live services, redirects or shared workspaces.
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("FLOWCRAFT_PLANNER_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-placeholder")
    monkeypatch.setenv("DEEPSEEK_PLANNER_MODEL", "deepseek-flash")
    requests = []

    def reply(self, request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        body = json.loads(request.content)
        assert body["response_format"]["type"] == "json_object"
        assert body["model"] == "deepseek-flash"
        assert "do-not-share" not in request.content.decode()
        requests.append(request.url.path)
        value = {"changes": [{"field": "title", "value": "Review"}]}
        return httpx.Response(
            200,
            request=request,
            json={
                "model": "deepseek-flash",
                "id": "fake-id",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(value), "role": "assistant"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                    "prompt_cache_hit_tokens": 50,
                    "prompt_cache_miss_tokens": 50,
                },
            },
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reply)
    root = tmp_path / "server"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "data.csv").write_text("group,amount\ndo-not-share,42\n", encoding="utf-8")
    assert main(["--project-root", str(root), "doctor"]) == 0
    output = capsys.readouterr().out
    assert "fixture-placeholder" not in output
    doctor = json.loads(output)
    assert doctor["planner_provider"] == "deepseek" and doctor["planner_configured"]
    assert doctor["models"]["planner"] == "deepseek-flash" and not doctor["api_key_configured"]
    app = create_app(root, workspace, purpose_mode=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        boot = client.get("/api/bootstrap")
        assert "fixture-placeholder" not in boot.text
        cfg = boot.json()
        assert (
            cfg["planner_provider"] == "deepseek" and cfg["planner_configured"] and not cfg["model_configured"]
        )
        assert not requests
        client.headers.update({"X-FlowCraft-Local": "1", "X-FlowCraft-Session": cfg["session_token"]})
        spec = dict(
            schema_version=5,
            name="Plan",
            nodes=[
                dict(id="read", tool="file.inspect", inputs={"path": "data.csv"}),
                dict(
                    id="chart",
                    tool="data.chart",
                    inputs=dict(
                        label_column="group", value_column="amount", title="Source", target="output.png"
                    ),
                ),
            ],
            bindings=[dict(source=dict(node="read", output="path"), target=dict(node="chart", input="source"))],
        )
        saved = client.post(
            "/api/workspace/workflows/create", json={"directory": "", "name": "Plan", "workflow": spec}
        )
        assert saved.status_code == 201, saved.text
        doc = saved.json()
        response = client.post(
            "/api/runs",
            json=dict(
                workflow_file={k: doc[k] for k in ("path", "revision", "workflow_id")},
                request_id=str(uuid4()),
                version=doc["version"],
                pause_before=["chart"],
            ),
        )
        assert response.status_code == 202, response.text
        url = "/api/runs/" + response.json()["run_id"]
        from time import monotonic, sleep

        until = monotonic() + 12
        while monotonic() < until:
            paused = client.get(url).json()
            if paused["status"] == "PAUSED":
                break
            sleep(0.05)
        assert paused["status"] == "PAUSED" and not requests
        body = {key: paused[key] for key in ("version", "checkpoint_id")}
        body.update(
            workflow=paused["purpose_document"],
            layout=paused["editing_layout"],
            instruction="标题改为Review",
            node_id="chart",
        )
        for local, count in ((True, 0), (False, 1)):
            result = client.post(
                url + "/paused-edit/suggest", json=dict(body, request_id=str(uuid4()), local_only=local)
            )
            assert result.status_code == 200, result.text
            assert result.json()["preview"]["changes"][0]["after"] == "Review"
            assert len(requests) == count and "fixture-placeholder" not in result.text
            assert client.get(url).json()["checkpoint_id"] == body["checkpoint_id"]
            assert not (workspace / "output.png").exists()
