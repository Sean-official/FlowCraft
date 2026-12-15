"""OpenAI Responses gateway. Never log credentials, prompts, or response bodies."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import time
from typing import Callable, Literal
from urllib.parse import urlparse

import httpx


ModelFailureKind = Literal["not_sent", "rejected", "response_unusable", "outcome_unknown"]
ModelFailureStage = Literal["connect", "request", "response"]
ModelStreamPhase = Literal["accepted", "generating"]
StreamObserver = Callable[[ModelStreamPhase | None], Literal["CANCELLED", "BUDGET_EXCEEDED"] | None]


@dataclass(frozen=True)
class ModelFailure:
    kind: ModelFailureKind
    stage: ModelFailureStage
    code: str
    duration_ms: int
    http_status: int | None = None
    request_id: str | None = None
    first_event_ms: int | None = None
    max_event_gap_ms: int | None = None


class ModelError(RuntimeError):
    def __init__(self, message: str, *, failure_code: str | None = None,
                 diagnostic: ModelFailure | None = None, metrics: dict | None = None):
        super().__init__(message)
        self.user_failure_code = failure_code
        self.diagnostic = diagnostic
        self.metrics = metrics


ModelRole = Literal["default", "planner", "computer", "content"]
_HTTP_REJECTIONS = {400, 401, 403, 404, 413, 415, 422, 429}
_ERROR_CODES = {
    "insufficient_quota": "MODEL_QUOTA",
    "rate_limit_exceeded": "MODEL_RATE_LIMIT",
    "model_not_found": "MODEL_AUTH",
    "invalid_api_key": "MODEL_AUTH",
    "permission_denied": "MODEL_AUTH",
}
_TERMINAL_STATUSES = ("completed", "incomplete", "failed", "cancelled")
_STREAM_TERMINAL = {"response.completed": "completed", "response.incomplete": "incomplete",
                    "response.failed": "failed"}
_UNUSABLE_RESPONSE = "OpenAI did not return a valid JSON object"
_CONTENT_IMAGE_URL_PREFIXES = ("data:image/png;base64,", "data:image/jpeg;base64,")


def public_model_id(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        if not value.lower().startswith(("sk-", "req_")):
            return value
    return None


def public_usage(value):
    if not isinstance(value, dict):
        return {}

    def counters(source, names):
        return {key: source[key] for key in names if type(source.get(key)) is int and source[key] >= 0}

    result = counters(value, ("input_tokens", "output_tokens", "total_tokens"))
    for field, names in (
        ("input_tokens_details", ("cached_tokens", "cache_write_tokens")),
        ("output_tokens_details", ("reasoning_tokens",)),
    ):
        detail = value.get(field)
        if isinstance(detail, dict) and (known := counters(detail, names)):
            result[field] = known
    return result


def content_image_token_reserve(model: str, width: int, height: int) -> int:
    """Reserve image input tokens before dispatching a high-detail content request."""
    if model.startswith("gpt-4o-mini"):
        tiles = ((width + 511) // 512) * ((height + 511) // 512)
        return min(50_000, 2_833 + 5_667 * tiles)
    # Account for the documented patch models up to their high-detail processing limit.
    patches = ((width + 31) // 32) * ((height + 31) // 32)
    estimate = 256 + 2 * patches
    if model.startswith("gpt-4.1-mini"):
        return min(10_000, estimate)
    if model.startswith(("gpt-6", "gpt-5.6", "gpt-5.5", "gpt-5.4")):
        return min(4_096, estimate)
    return min(8_192, estimate) if model.startswith("gpt-5.2") else 6_144


def _http_error_code(status: int, provider_code: str | None) -> str:
    if status in (408, 504):
        return "MODEL_TIMEOUT"
    if 500 <= status < 600:
        return "MODEL_SERVICE_UNAVAILABLE"
    if provider_code == "insufficient_quota":
        return "MODEL_QUOTA"
    if status == 429 or provider_code == "rate_limit_exceeded":
        return "MODEL_RATE_LIMIT"
    if status in (401, 403):
        return "MODEL_AUTH"
    return _ERROR_CODES.get(provider_code or "", "MODEL_FAILED")


def _duration_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


@dataclass
class _StreamTiming:
    started: float
    first_event_ms: int | None = None
    last_event_ms: int | None = None
    max_event_gap_ms: int | None = None

    def record_event(self):
        elapsed = _duration_ms(self.started)
        if self.last_event_ms is None:
            self.first_event_ms = elapsed
        else:
            self.max_event_gap_ms = max(self.max_event_gap_ms or 0, elapsed - self.last_event_ms)
        self.last_event_ms = elapsed

    def diagnostics(self):
        return {key: value for key, value in (("first_event_ms", self.first_event_ms),
                                               ("max_event_gap_ms", self.max_event_gap_ms)) if value is not None}


def _read_response_stream(response, timing, observe, failure):
    if response.headers.get("content-type", "").partition(";")[0].strip().lower() != "text/event-stream":
        raise ValueError("Expected a Responses event stream")

    def observe_progress(progress):
        if observe is not None and (stop := observe(progress)):
            raise failure("Stopped reading the OpenAI response", "outcome_unknown", "response", stop)

    data_lines = []
    phase = None
    for line in _sse_lines(response.iter_bytes()):
        if line is None:
            observe_progress(None)
            continue
        progress = None
        if line == b"" and data_lines:
            event = json.loads(b"\n".join(data_lines).decode("utf-8"))
            data_lines.clear()
            kind = event.get("type")
            if not isinstance(kind, str):
                raise ValueError("Expected a Responses event type")
            timing.record_event()
            if kind in _STREAM_TERMINAL:
                data = event["response"]
                if data.get("status") != _STREAM_TERMINAL[kind]:
                    raise ValueError("Inconsistent terminal response")
                return data
            if kind == "error":
                code = event.get("code")
                code = _ERROR_CODES.get(code, "MODEL_FAILED") if isinstance(code, str) else "MODEL_FAILED"
                raise failure("OpenAI stream reported an error", "outcome_unknown", "response", code)
            if phase != "generating" and kind in {"response.in_progress", "response.output_text.delta"}:
                progress = phase = "generating"
            elif phase is None and kind == "response.created":
                progress = phase = "accepted"
        elif line.startswith(b"data:"):
            data_lines.append(line[5:].removeprefix(b" "))

        if progress is not None:
            observe_progress(progress)

    raise failure("OpenAI stream ended before a terminal event", "outcome_unknown", "response", "MODEL_CONNECTION")


def _sse_lines(chunks):
    # SSE recognizes CR, LF and CRLF, including across network chunks.
    parts = []
    trailing_cr = False
    for chunk in chunks:
        if trailing_cr:
            chunk = chunk.removeprefix(b"\n")
        trailing_cr = chunk.endswith(b"\r")
        first, *remaining = chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
        parts.append(first)
        if remaining:
            yield b"".join(parts)
            yield from remaining[:-1]
            parts = [remaining[-1]]
        # Also check execution time while the network delivers only part of a line.
        yield None


def _local_model_settings(root: Path, *, names=None):
    local = {}
    path = root / ".env.local"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                key = key.strip()
                if names is None or key in names:
                    local[key] = value.strip().strip("\"'")
    return local


@dataclass(frozen=True)
class ModelSettings:
    api_key: str = field(repr=False)
    model: str = "gpt-6.1-sol"
    base_url: str = "https://api.openai.com/v1"
    timeout_s: float = 30
    role: ModelRole = "default"
    reasoning_effort: str = "low"

    def __post_init__(self):
        url = urlparse(self.base_url)
        if (url.scheme != "https" or url.netloc not in {"api.openai.com", "api.openai.com:443"}
                or url.query or url.fragment or url.path.rstrip('/') not in {'', '/v1'}):
            raise ModelError("Stage 0 permits only the official HTTPS OpenAI endpoint")
        if not 0 < self.timeout_s <= 120:
            raise ModelError("Model timeout must be between 0 and 120 seconds")
        if self.reasoning_effort not in {"low", "medium", "high"}:
            raise ModelError("Model reasoning effort must be low, medium, or high")

    @classmethod
    def load(cls, root: Path, *, role: ModelRole = "default") -> "ModelSettings":
        local = _local_model_settings(root)
        def value(name, default=""):
            return os.environ.get(name, local.get(name, default))
        try:
            timeout = float(value("OPENAI_TIMEOUT_S", "30"))
        except ValueError:
            raise ModelError("Model timeout configuration is not numeric") from None
        models = {
            "default": value("OPENAI_MODEL", "gpt-6.1-sol"),
            "planner": value("OPENAI_PLANNER_MODEL", value("OPENAI_MODEL", "gpt-6.1-sol")),
            "content": value("OPENAI_CONTENT_MODEL", value("OPENAI_MODEL", "gpt-6.1-sol")),
            # The CU default is independent of the legacy single-model setting.
            "computer": value("OPENAI_COMPUTER_MODEL", "gpt-6.1-terra"),
        }
        effort_setting = {
            "planner": "OPENAI_PLANNER_REASONING_EFFORT",
            "computer": "OPENAI_COMPUTER_REASONING_EFFORT",
        }.get(role)
        effort = value(effort_setting, "low") if effort_setting else "low"
        return cls(value("OPENAI_API_KEY"), models[role],
                   value("OPENAI_BASE_URL", "https://api.openai.com/v1"), timeout, role, effort)


class OpenAIGateway:
    def __init__(self, settings: ModelSettings, transport=None):
        self.settings = settings
        self.transport = transport

    def complete_json(self, prompt: str, image_data_url: str | None = None, *,
                      image_data_urls: tuple[str, ...] = (), image_detail: str = 'low',
                      schema: dict | None = None, system_prompt: str | None = None,
                      trailing_prompt: str | None = None,
                      max_output_tokens: int = 1024, observe_stream: StreamObserver | None = None) -> tuple[dict, dict]:
        http_status: int | None = None
        request_id: str | None = None
        started = time.monotonic()
        streaming = self.settings.role == "content" or observe_stream is not None
        timing = _StreamTiming(started)

        data = None

        def metrics():
            response = data if isinstance(data, dict) else {}
            return {"provider": "openai", "model_role": self.settings.role,
                    "requested_model": public_model_id(self.settings.model),
                    "response_model": public_model_id(response.get("model")),
                    "reasoning_effort": self.settings.reasoning_effort,
                    "usage": public_usage(response.get("usage")), "duration_ms": _duration_ms(started),
                    **timing.diagnostics(), **({"request_id": request_id} if request_id else {})}

        def failure(message: str, kind: ModelFailureKind, stage: ModelFailureStage, code: str) -> ModelError:
            return ModelError(message, failure_code=code, diagnostic=ModelFailure(
                kind, stage, code, _duration_ms(started), http_status, request_id, **timing.diagnostics()),
                metrics=metrics())

        if not self.settings.api_key:
            raise failure("OPENAI_API_KEY is not configured in the local environment",
                          "not_sent", "request", "MODEL_NOT_CONFIGURED")
        content = [{"type": "input_text", "text": prompt}]
        if image_data_urls:
            if (self.settings.role != "content" or image_data_url is not None or len(image_data_urls) > 12
                    or any(not isinstance(url, str) or not url.startswith(_CONTENT_IMAGE_URL_PREFIXES)
                           or not url.partition(",")[2] for url in image_data_urls)):
                raise failure("Content images must be inline PNG or JPEG files admitted by the workflow",
                              "not_sent", "request", "MODEL_FAILED")
            content.extend({"type": "input_image", "image_url": url, "detail": "high"} for url in image_data_urls)
        if image_detail != 'low' and not (image_detail == 'high' and image_data_url and self.settings.role == 'computer'):
            raise failure('Invalid detail for a single application frame', 'not_sent', 'request', 'MODEL_FAILED')
        if image_data_url:
            if not image_data_url.startswith("data:image/png;base64,"):
                raise failure("Stage 0 accepts only inline PNG images", "not_sent", "request", "MODEL_FAILED")
            content.append({"type": "input_image", "image_url": image_data_url, "detail": image_detail})
        if trailing_prompt is not None:
            content.append({"type": "input_text", "text": trailing_prompt})
        if not 1 <= max_output_tokens <= 4096:
            raise failure("Output token limit must be between 1 and 4096", "not_sent", "request", "MODEL_FAILED")
        output_format = ({"type": "json_schema", "name": "flowcraft_workflow_plan", "strict": True,
                          "schema": schema} if schema else {"type": "json_object"})
        payload = {"model": self.settings.model, "input": [
            {"role": "system", "content": system_prompt or "Return one JSON object only. No external tools are available."},
            {"role": "user", "content": content}], "text": {"format": output_format},
            "reasoning": {"effort": self.settings.reasoning_effort}, "max_output_tokens": max_output_tokens, "store": False,
            "stream": streaming}
        try:
            base = self.settings.base_url.rstrip("/")
            endpoint = base + ("/responses" if urlparse(base).path == "/v1" else "/v1/responses")
            with httpx.Client(timeout=self.settings.timeout_s, transport=self.transport,
                              follow_redirects=False, trust_env=False) as client:
                headers = {"Authorization": "Bearer " + self.settings.api_key}
                if streaming:
                    headers["Accept"] = "text/event-stream"
                with client.stream("POST", endpoint, headers=headers, json=payload) as response:
                    http_status = response.status_code
                    header = response.headers.get("x-request-id", "")
                    if re.fullmatch(r"req_[A-Za-z0-9]{1,64}", header):
                        request_id = header
                    if http_status != 200:
                        provider_code = _rejection_code(response)
                        category = f" ({provider_code})" if provider_code else ""
                        kind = "rejected" if http_status in _HTTP_REJECTIONS else "outcome_unknown"
                        raise failure(f"OpenAI returned HTTP {http_status}{category}", kind, "response",
                                      _http_error_code(http_status, provider_code))
                    if streaming:
                        data = _read_response_stream(response, timing, observe_stream, failure)
                    else:
                        response.read()
                        data = response.json()
        except httpx.RequestError as error:
            # A fresh direct HTTPX transport has no request retry, proxy, or redirects.
            before_send = http_status is None and isinstance(
                error, (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout))
            kind: ModelFailureKind = "not_sent" if before_send else "outcome_unknown"
            stage: ModelFailureStage = "response" if http_status is not None else "connect" if before_send else "request"
            if isinstance(error, httpx.TimeoutException):
                raise failure("OpenAI request timed out", kind, stage, "MODEL_TIMEOUT") from None
            raise failure("OpenAI network request failed", kind, stage, "MODEL_CONNECTION") from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            stage = "response" if http_status is not None else "request"
            raise failure(_UNUSABLE_RESPONSE, "outcome_unknown", stage, "MODEL_RESPONSE_UNUSABLE") from None

        response_kind: ModelFailureKind = "outcome_unknown"
        try:
            status = data.get("status")
            if status in _TERMINAL_STATUSES:
                response_kind = "response_unusable"
            if status != "completed":
                raise failure("OpenAI response did not complete; no automatic retry was made",
                              response_kind, "response", "MODEL_RESPONSE_UNUSABLE")
            parts = []
            for item in data["output"]:
                if item["type"] == "message":
                    for part in item["content"]:
                        if part["type"] == "refusal":
                            raise failure("OpenAI declined the request", response_kind, "response",
                                          "MODEL_RESPONSE_UNUSABLE")
                        if part["type"] == "output_text":
                            parts.append(part["text"])
            result = json.loads("".join(parts))
            if not isinstance(result, dict):
                raise ValueError()
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            raise failure(_UNUSABLE_RESPONSE, response_kind, "response", "MODEL_RESPONSE_UNUSABLE") from None
        return result, metrics()


def _rejection_code(response):
    # The HTTP status remains authoritative if the error body cannot be read.
    try:
        response.read()
        code = response.json().get("error", {}).get("code")
        if isinstance(code, str) and code in _ERROR_CODES:
            return code
    except (httpx.RequestError, ValueError, AttributeError, TypeError, RecursionError):
        pass
    return None
