import json
from types import SimpleNamespace

import httpx
import pytest

from flowcraft.models import deepseek, gateway
from flowcraft.models.deepseek import DeepSeekPlannerGateway, DeepSeekPlannerSettings, load_planner_gateway
from flowcraft.models.gateway import ModelError, ModelSettings, OpenAIGateway
from flowcraft.models.metering import call_json
from flowcraft.workflows.purpose.planning_schema import planning_response_schema


_MOCK_KEY = "sk-test-deepseek-planner"
_PRIVATE_REPLY = "private synthetic provider reply"


@pytest.fixture
def settings_environment(monkeypatch):
    settings = SimpleNamespace(environ={})
    monkeypatch.setattr(deepseek, "os", settings)
    monkeypatch.setattr(gateway, "os", settings)
    return settings.environ


def completion(content, *, reason="stop", **extra):
    return dict(object="chat.completion", model="deepseek-flash", choices=[{
        "finish_reason": reason, "message": {"content": content, "role": "assistant"},
    }], **extra)


def mock_gateway(handler):
    return DeepSeekPlannerGateway(DeepSeekPlannerSettings(_MOCK_KEY), httpx.MockTransport(handler))


def test_default_openai_keeps_the_existing_planner_role_and_endpoint_check(tmp_path, settings_environment):
    (tmp_path / ".env.local").write_text(
        "OPENAI_API_KEY=mock-openai\nOPENAI_PLANNER_MODEL=gpt-local-plan\n"
        "OPENAI_PLANNER_REASONING_EFFORT=medium\nDEEPSEEK_API_KEY=mock-deepseek\n", encoding="utf-8-sig")
    loaded = load_planner_gateway(tmp_path, timeout_s=31)
    assert isinstance(loaded, OpenAIGateway)
    assert loaded.settings.api_key == "mock-openai"
    assert loaded.settings.model == "gpt-local-plan"
    assert loaded.settings.role == "planner"
    assert loaded.settings.timeout_s == 31
    assert loaded.settings.reasoning_effort == "medium"
    settings_environment["OPENAI_BASE_URL"] = "https://api.deepseek.com"
    with pytest.raises(ModelError, match="official HTTPS OpenAI endpoint"):
        load_planner_gateway(tmp_path)


def test_deepseek_ignores_openai_and_uses_environment_precedence(tmp_path, settings_environment):
    (tmp_path / ".env.local").write_text(
        'FLOWCRAFT_PLANNER_PROVIDER="deepseek"\nDEEPSEEK_API_KEY="mock-deepseek-local"\n'
        "DEEPSEEK_PLANNER_MODEL=deepseek-v4-pro\nOPENAI_API_KEY=mock-openai-local\n"
        "OPENAI_BASE_URL=https://wrong.invalid\nOPENAI_TIMEOUT_S=invalid\n", encoding="utf-8-sig")
    local = load_planner_gateway(tmp_path)
    assert isinstance(local, DeepSeekPlannerGateway)
    assert local.provider == "deepseek" and local.settings.role == "planner"
    assert local.settings.model == "deepseek-v4-pro" and local.settings.timeout_s == 60
    assert local.settings.api_key == "mock-deepseek-local"
    assert local.settings.api_key not in repr(local.settings)

    settings_environment.update(DEEPSEEK_PLANNER_MODEL="deepseek-flash", DEEPSEEK_API_KEY=_MOCK_KEY,
                                OPENAI_API_KEY="mock-openai-env", OPENAI_BASE_URL="https://api.openai.com/v1",
                                OPENAI_TIMEOUT_S="30")
    env = load_planner_gateway(tmp_path)
    assert env.settings.api_key == _MOCK_KEY and env.settings.model == "deepseek-flash"
    for role in ("default", "content", "computer"):
        assert ModelSettings.load(tmp_path, role=role).api_key == "mock-openai-env"

    settings_environment["FLOWCRAFT_PLANNER_PROVIDER"] = "openai"
    assert load_planner_gateway(tmp_path).settings.api_key == "mock-openai-env"


def test_provider_does_not_fall_back_when_missing_or_unrecognized(tmp_path, settings_environment):
    settings_environment.update(FLOWCRAFT_PLANNER_PROVIDER="deepseek", OPENAI_API_KEY="mock-openai")
    selected = load_planner_gateway(tmp_path)
    assert selected.settings.model == "deepseek-flash" and selected.settings.api_key == ""
    no_key = DeepSeekPlannerGateway(selected.settings, httpx.MockTransport(lambda _: pytest.fail("unexpected request")))
    with pytest.raises(ModelError) as error:
        no_key.complete_json("Test prompt")
    assert error.value.user_failure_code == "MODEL_NOT_CONFIGURED"
    assert error.value.diagnostic.kind == "not_sent"
    assert error.value.metrics["provider"] == "deepseek"

    settings_environment["FLOWCRAFT_PLANNER_PROVIDER"] = _MOCK_KEY
    with pytest.raises(ModelError, match="must be openai or deepseek") as invalid_provider:
        load_planner_gateway(tmp_path)
    assert _MOCK_KEY not in str(invalid_provider.value)
    with pytest.raises(ModelError, match="planner credentials"):
        DeepSeekPlannerGateway(ModelSettings("mock-openai", role="planner"))


def test_deepseek_sends_existing_planning_schema_and_meters_safe_usage(monkeypatch):
    available = {"tools": {"text.write": {"inputs": {"body": "text"}}}, "computer": []}
    schema = planning_response_schema(available, expansion=False)
    answer = {"workflow": {"schema_version": 5, "name": "写出记录", "nodes": [
        {"id": "note", "tool": "text.write", "name": None, "goal": None,
         "inputs": [{"name": "body", "value": "合成记录"}]},
    ], "bindings": [], "order": [], "deliverables": []}, "blocker": None}
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=completion(json.dumps(answer, ensure_ascii=False), usage={
            "prompt_tokens": 18, "completion_tokens": 12, "total_tokens": 30,
            "prompt_cache_hit_tokens": 10, "prompt_cache_miss_tokens": 8,
            "completion_tokens_details": {"reasoning_tokens": 0, "private": _PRIVATE_REPLY},
            "raw_text": _MOCK_KEY,
        }))

    options = []
    client = httpx.Client

    def record_client_options(**kwargs):
        options.append(kwargs)
        return client(**kwargs)

    monkeypatch.setattr(deepseek.httpx, "Client", record_client_options)
    receipts = []
    result, metrics = call_json(mock_gateway(handle), "合成规划要求", schema=schema, system_prompt="仅生成工作流计划",
                                max_output_tokens=4096, trailing_prompt="附加规划条件", record=receipts.append,
                                role="planner", template="test_authoring", schema_version=5)
    assert result == answer
    assert len(requests) == len(receipts) == len(options) == 1
    assert options[0]["trust_env"] is False and options[0]["follow_redirects"] is False
    request = requests[0]
    assert request.method == "POST" and str(request.url) == "https://api.deepseek.com/chat/completions"
    assert request.headers["Authorization"] == "Bearer " + _MOCK_KEY
    payload = json.loads(request.content)
    assert payload["model"] == "deepseek-flash" and payload["max_tokens"] == 4096
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["thinking"] == {"type": "disabled"} and payload["stream"] is False
    system, user = payload["messages"]
    assert system["role"] == "system" and system["content"].startswith("仅生成工作流计划")
    example = system["content"].split("Follow this JSON schema:\n", 1)[1]
    assert json.loads(example) == schema
    assert user == {"role": "user", "content": "合成规划要求\n\n附加规划条件"}
    assert metrics["usage"] == {"input_tokens": 18, "output_tokens": 12, "total_tokens": 30,
                                "input_tokens_details": {"cached_tokens": 10},
                                "output_tokens_details": {"reasoning_tokens": 0}}
    assert receipts[0]["provider"] == "deepseek" and receipts[0]["cache_read_tokens"] == 10
    assert receipts[0]["cache_write_tokens"] is None
    assert _PRIVATE_REPLY not in repr(metrics) and _MOCK_KEY not in repr(metrics)


@pytest.mark.parametrize("status,code", [(302, "MODEL_FAILED"), (401, "MODEL_AUTH"), (402, "MODEL_QUOTA"),
                                        (429, "MODEL_RATE_LIMIT"), (503, "MODEL_SERVICE_UNAVAILABLE")])
def test_http_errors_are_redacted_and_only_one_request_is_sent(status, code):
    urls = []

    def handle(request):
        urls.append(str(request.url))
        return httpx.Response(status, headers={"Location": "https://unrelated.invalid/" + _MOCK_KEY},
                              json={"error": {"message": _PRIVATE_REPLY, "key": _MOCK_KEY}})

    with pytest.raises(ModelError) as failed:
        mock_gateway(handle).complete_json("Synthetic prompt")
    assert failed.value.user_failure_code == code
    assert failed.value.diagnostic.http_status == status
    assert urls == ["https://api.deepseek.com/chat/completions"]
    assert _PRIVATE_REPLY not in str(failed.value) and _MOCK_KEY not in repr(failed.value.metrics)


@pytest.mark.parametrize("exception,kind", [(httpx.ConnectTimeout, "not_sent"), (httpx.ReadTimeout, "outcome_unknown")])
def test_transport_timeout_is_reported_without_retry(exception, kind):
    requests = []

    def handle(request):
        requests.append(request)
        raise exception(_MOCK_KEY, request=request)

    with pytest.raises(ModelError) as failed:
        mock_gateway(handle).complete_json("Synthetic prompt")
    assert failed.value.user_failure_code == "MODEL_TIMEOUT"
    assert failed.value.diagnostic.kind == kind
    assert len(requests) == 1 and _MOCK_KEY not in str(failed.value)


@pytest.mark.parametrize("data", [
    completion("   "), completion('{"n":1}', reason="length"), completion('{"n":1}', reason="content_filter"),
    completion(_PRIVATE_REPLY), completion("[1]"), completion('{"n":'), completion('{"n":1,"n":2}'),
    completion('{"n":true}'), completion('{"n":12}'), completion('{"n":1e999}'), completion('{"n":NaN}'),
    completion('{"n":1,"extra":1}'), {"choices": []},
])
def test_incomplete_or_invalid_responses_have_no_usable_result(data):
    schema = {"type": "object", "properties": {"n": {"$ref": "#/$defs/Count"}}, "required": ["n"],
              "additionalProperties": False, "$defs": {"Count": {"type": "integer", "maximum": 8}}}
    with pytest.raises(ModelError) as failed:
        mock_gateway(lambda _: httpx.Response(200, json=data)).complete_json("Synthetic prompt", schema=schema)
    assert failed.value.user_failure_code == "MODEL_RESPONSE_UNUSABLE"
    assert failed.value.diagnostic.kind == "response_unusable"
    assert _PRIVATE_REPLY not in str(failed.value)


def test_unreadable_http_200_body_has_unknown_result():
    with pytest.raises(ModelError) as failed:
        mock_gateway(lambda _: httpx.Response(200, content=_PRIVATE_REPLY.encode())).complete_json("Synthetic prompt")
    assert failed.value.user_failure_code == "MODEL_RESPONSE_UNUSABLE"
    assert failed.value.diagnostic.kind == "outcome_unknown"
    assert _PRIVATE_REPLY not in str(failed.value)


@pytest.mark.parametrize("options", [
    {"image_data_url": "data:image/png;base64,AAAA"}, {"observe_stream": lambda _: None},
    {"schema": {"$ref": "https://unrelated.invalid/schema.json"}}, {"max_output_tokens": 4097},
])
def test_unsupported_planning_options_stop_before_dispatch(options):
    client = mock_gateway(lambda request: pytest.fail(f"Unexpected request to {request.url}"))
    with pytest.raises(ModelError) as failed:
        client.complete_json("Synthetic prompt", **options)
    assert failed.value.user_failure_code == "MODEL_FAILED"
    assert failed.value.diagnostic.kind == "not_sent"
