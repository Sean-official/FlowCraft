"""Text planning over the official DeepSeek Chat Completions endpoint."""
from dataclasses import dataclass, field, replace
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Literal

import httpx

from flowcraft.models.gateway import (
    ModelError, ModelFailure, ModelSettings, OpenAIGateway,
    _duration_ms, _HTTP_REJECTIONS, _http_error_code, _local_model_settings, public_model_id, public_usage,
)


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_DEFAULT_MODEL = "deepseek-flash"
_PROVIDER_SETTING = "FLOWCRAFT_PLANNER_PROVIDER"
_RESPONSE_ERROR = "DeepSeek did not return a completed JSON object matching the planning schema"


@dataclass(frozen=True)
class DeepSeekPlannerSettings:
    api_key: str = field(repr=False)
    model: str = _DEFAULT_MODEL
    timeout_s: float = 60
    role: Literal["planner"] = field(default="planner", init=False)

    def __post_init__(self):
        if public_model_id(self.model) is None or self.model == self.api_key:
            raise ModelError("Invalid DeepSeek planner model", failure_code="MODEL_NOT_CONFIGURED")
        if not 0 < self.timeout_s <= 120:
            raise ModelError("Model timeout must be between 0 and 120 seconds")
        if self.api_key and re.fullmatch(r"[!-~]+", self.api_key) is None:
            raise ModelError("Invalid DeepSeek planner key format", failure_code="MODEL_AUTH")


def load_planner_gateway(root: Path, *, timeout_s=60) -> "OpenAIGateway | DeepSeekPlannerGateway":
    root = Path(root)
    provider = os.environ.get(_PROVIDER_SETTING)
    if provider is None:
        provider = _local_model_settings(root, names={_PROVIDER_SETTING}).get(_PROVIDER_SETTING, "openai")
    provider = provider.strip().lower()
    if provider == "openai":
        return OpenAIGateway(replace(ModelSettings.load(root, role="planner"), timeout_s=timeout_s))
    if provider == "deepseek":
        local = _local_model_settings(root, names={"DEEPSEEK_API_KEY", "DEEPSEEK_PLANNER_MODEL"})
        return DeepSeekPlannerGateway(DeepSeekPlannerSettings(
            api_key=os.environ.get("DEEPSEEK_API_KEY", local.get("DEEPSEEK_API_KEY", "")),
            model=os.environ.get("DEEPSEEK_PLANNER_MODEL", local.get("DEEPSEEK_PLANNER_MODEL", _DEFAULT_MODEL)),
            timeout_s=timeout_s,
        ))
    raise ModelError("FLOWCRAFT_PLANNER_PROVIDER must be openai or deepseek", failure_code="MODEL_NOT_CONFIGURED")


class DeepSeekPlannerGateway:
    provider = "deepseek"

    def __init__(self, settings: DeepSeekPlannerSettings, transport=None):
        if not isinstance(settings, DeepSeekPlannerSettings):
            raise ModelError("DeepSeek requires planner credentials", failure_code="MODEL_NOT_CONFIGURED")
        self.settings = settings
        self.transport = transport

    def complete_json(self, prompt: str, image_data_url: str | None = None, *,
                      image_data_urls: tuple[str, ...] = (), image_detail: str = "low",
                      schema: dict | None = None, system_prompt: str | None = None,
                      trailing_prompt: str | None = None, max_output_tokens: int = 1024,
                      observe_stream=None) -> tuple[dict, dict]:
        started = time.monotonic()
        http_status = None
        response_data = None

        def metrics():
            data = response_data if isinstance(response_data, dict) else {}
            response_model = public_model_id(data.get("model"))
            if response_model and self.settings.api_key and self.settings.api_key in response_model:
                response_model = None
            return {"provider": self.provider, "model_role": self.settings.role,
                    "requested_model": public_model_id(self.settings.model), "response_model": response_model,
                    "usage": _usage(data.get("usage")), "duration_ms": _duration_ms(started)}

        def failure(message, kind, stage, code):
            return ModelError(message, failure_code=code,
                              diagnostic=ModelFailure(kind, stage, code, _duration_ms(started), http_status),
                              metrics=metrics())

        if not self.settings.api_key:
            raise failure("DEEPSEEK_API_KEY is not configured in the local environment",
                          "not_sent", "request", "MODEL_NOT_CONFIGURED")
        if (not isinstance(prompt, str) or any(text is not None and not isinstance(text, str)
                                               for text in (system_prompt, trailing_prompt))
                or image_data_url is not None or image_data_urls or image_detail != "low" or observe_stream is not None):
            raise failure("DeepSeek planning accepts only non-streaming text requests",
                          "not_sent", "request", "MODEL_FAILED")
        if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 4096:
            raise failure("Output token limit must be between 1 and 4096", "not_sent", "request", "MODEL_FAILED")

        instruction = "Return exactly one JSON object without Markdown."
        definitions = {}
        if schema is not None:
            try:
                definitions = schema.get("$defs", {})
                _check_schema(schema, definitions)
                instruction += "\nFollow this JSON schema:\n" + json.dumps(schema, ensure_ascii=False,
                                                                          separators=(",", ":"), allow_nan=False)
            except (ValueError, TypeError, AttributeError, RecursionError, re.error):
                raise failure("The JSON schema is unsupported for DeepSeek planning",
                              "not_sent", "request", "MODEL_FAILED") from None
        if system_prompt:
            instruction = system_prompt + "\n\n" + instruction
        if trailing_prompt is not None:
            prompt += "\n\n" + trailing_prompt
        payload = {"model": self.settings.model, "messages": [{"role": "system", "content": instruction},
                                                               {"role": "user", "content": prompt}],
                   "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"},
                   "max_tokens": max_output_tokens, "stream": False}

        try:
            with httpx.Client(timeout=self.settings.timeout_s, transport=self.transport,
                              follow_redirects=False, trust_env=False) as client:
                headers = {"Authorization": "Bearer " + self.settings.api_key}
                with client.stream("POST", _ENDPOINT, headers=headers, json=payload) as response:
                    http_status = response.status_code
                    if http_status != 200:
                        rejected = http_status == 402 or http_status in _HTTP_REJECTIONS
                        code = "MODEL_QUOTA" if http_status == 402 else _http_error_code(http_status, None)
                        raise failure(f"DeepSeek returned HTTP {http_status}",
                                      "rejected" if rejected else "outcome_unknown", "response", code)
                    response_data = _parse_json(response.read())
        except httpx.RequestError as error:
            before_send = http_status is None and isinstance(
                error, (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout))
            stage = "response" if http_status is not None else "connect" if before_send else "request"
            kind = "not_sent" if before_send else "outcome_unknown"
            if isinstance(error, httpx.TimeoutException):
                raise failure("DeepSeek request timed out", kind, stage, "MODEL_TIMEOUT") from None
            raise failure("DeepSeek network request failed", kind, stage, "MODEL_CONNECTION") from None
        except (ValueError, RecursionError):
            if http_status is None:
                raise failure("The DeepSeek planning request could not be encoded", "not_sent", "request",
                              "MODEL_FAILED") from None
            raise failure(_RESPONSE_ERROR, "outcome_unknown", "response", "MODEL_RESPONSE_UNUSABLE") from None

        try:
            result = _completion_object(response_data)
            if schema is not None and not _matches_schema(result, schema, definitions):
                raise ValueError
        except (ValueError, TypeError, RecursionError, re.error):
            raise failure(_RESPONSE_ERROR, "response_unusable", "response", "MODEL_RESPONSE_UNUSABLE") from None
        return result, metrics()


def _usage(source):
    if not isinstance(source, dict):
        return {}
    details = source.get("completion_tokens_details")
    return public_usage({
        "input_tokens": source.get("prompt_tokens"), "output_tokens": source.get("completion_tokens"),
        "total_tokens": source.get("total_tokens"), "input_tokens_details": {
            "cached_tokens": source.get("prompt_cache_hit_tokens"),
        }, "output_tokens_details": {
            "reasoning_tokens": details.get("reasoning_tokens") if isinstance(details, dict) else None,
        },
    })


def _completion_object(data):
    if not isinstance(data, dict) or data.get("error") or data.get("object", "chat.completion") != "chat.completion":
        raise ValueError
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError
    choice = choices[0]
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        raise ValueError
    message = choice.get("message")
    if (not isinstance(message, dict) or message.get("role") != "assistant"
            or message.get("refusal") or message.get("tool_calls")):
        raise ValueError
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError
    result = _parse_json(content)
    if not isinstance(result, dict):
        raise ValueError
    return result


def _parse_json(raw):
    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    def finite_number(literal):
        value = float(literal)
        if not math.isfinite(value):
            raise ValueError
        return value

    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=finite_number, parse_float=finite_number)


# The planner's local schemas use this subset. Never resolve a reference over the network.
_TYPES = {"object": (dict,), "array": (list,), "string": (str,), "integer": (int,),
          "number": (int, float), "boolean": (bool,), "null": (type(None),)}
_SCHEMA_FIELDS = {
    "$defs", "$ref", "type", "properties", "required", "additionalProperties", "anyOf", "items",
    "enum", "const", "minLength", "maxLength", "minItems", "maxItems", "pattern", "minimum", "maximum",
    "title", "description", "default", "examples",
}


def _check_schema(schema, definitions):
    if type(schema) is bool:
        return
    if not isinstance(schema, dict) or schema.keys() - _SCHEMA_FIELDS:
        raise ValueError
    if "type" in schema and schema["type"] not in _TYPES:
        raise ValueError
    if "$ref" in schema:
        _referenced_schema(schema["$ref"], definitions)
    if "pattern" in schema:
        re.compile(schema["pattern"])
    for keyword in ("$defs", "properties"):
        for child in schema.get(keyword, {}).values():
            _check_schema(child, definitions)
    for child in schema.get("anyOf", ()):
        _check_schema(child, definitions)
    for keyword in ("items", "additionalProperties"):
        if keyword in schema:
            _check_schema(schema[keyword], definitions)


def _referenced_schema(reference, definitions):
    if not isinstance(reference, str) or not reference.startswith("#/$defs/"):
        raise ValueError
    name = reference.removeprefix("#/$defs/")
    if name not in definitions:
        raise ValueError
    return definitions[name]


def _same_json_value(value, expected):
    if type(value) is bool or type(expected) is bool:
        return value is expected
    if isinstance(value, dict) and isinstance(expected, dict):
        return value.keys() == expected.keys() and all(_same_json_value(item, expected[key]) for key, item in value.items())
    if isinstance(value, list) and isinstance(expected, list):
        return len(value) == len(expected) and all(_same_json_value(item, peer) for item, peer in zip(value, expected))
    return value == expected


def _matches_schema(value, schema, definitions):
    if type(schema) is bool:
        return schema
    if "$ref" in schema:
        referenced = _referenced_schema(schema["$ref"], definitions)
        if not _matches_schema(value, referenced, definitions):
            return False
    if "anyOf" in schema and not any(_matches_schema(value, child, definitions) for child in schema["anyOf"]):
        return False
    if "const" in schema and not _same_json_value(value, schema["const"]):
        return False
    if "enum" in schema and not any(_same_json_value(value, item) for item in schema["enum"]):
        return False
    kind = schema.get("type")
    value_type = type(value)
    if kind == "integer" and value_type is float and value.is_integer():
        value_type = int
    if kind is not None and value_type not in _TYPES[kind]:
        return False
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        return (set(schema.get("required", ())) <= value.keys()
                and all(_matches_schema(item, properties.get(key, extra), definitions) for key, item in value.items()))
    if isinstance(value, list):
        return (schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", math.inf)
                and all(_matches_schema(item, schema.get("items", True), definitions) for item in value))
    if isinstance(value, str):
        return (schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", math.inf)
                and ("pattern" not in schema or re.search(schema["pattern"], value) is not None))
    return value_type not in (int, float) or schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf)
