"""OpenAI-compatible HTTP providers. stdlib urllib only; no openai SDK."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

from cdm_ir.harness import (
    CancellationToken,
    Message,
    ModelErrorCategory,
    ModelGatewayError,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    ToolCall,
    ToolSchema,
)
from cdm_ir.harness.contracts import reject_media
from cdm_ir.vnext.credentials import DASHSCOPE_ENV, redact, resolve_api_key
from cdm_ir.vnext.live_provider import (
    map_parsed_to_response,
    parse_model_json,
    unknown_response,
)


DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL_MAP_ENVIRONMENT_VARIABLE = "DEEPSEEK_MODEL_MAP"


def deepseek_wire_model(model: str) -> str:
    """The id ``model`` is sent as. A gateway that names DeepSeek's models its own way is mapped
    in ``DEEPSEEK_MODEL_MAP`` (``"deepseek-flash=<gateway id>,..."``); everything on this side
    (cache keys, records, ``VISION_MODELS``) keeps the DeepSeek name.

    It lives here, not in ``cdm_ir.llm.settings``, so a deterministic module (the desktop bridge)
    can map a wire model without importing the model side; ``cdm_ir.llm.settings`` re-exports it.
    """

    raw = os.environ.get(DEEPSEEK_MODEL_MAP_ENVIRONMENT_VARIABLE, "")
    for pair in raw.split(","):
        name, _, wire = pair.partition("=")
        if name.strip() == model and wire.strip():
            return wire.strip()
    return model

DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_TIMEOUT_SECONDS = 180.0
INSUFFICIENT_BALANCE_MESSAGE = "模型额度不足或账号欠费，请充值或切换其他可用模型"
BUILTIN_DEEPSEEK_IDS = frozenset({
    "deepseek-chat",
    "deepseek-reasoner",
    "deepseek-v4-flash",
    "deepseek-v4-pro",
})
BUILTIN_QWEN_ORDER = (
    "qwen38-max",
    "qwen-flash",
    "qwen-plus",
    "qwen-turbo",
)
BUILTIN_QWEN_IDS = frozenset(BUILTIN_QWEN_ORDER)
QWEN_WIRE_MODELS = {
    "qwen38-max": "qwen3.8-max",
    "qwen-flash": "qwen-flash",
    "qwen-plus": "qwen-plus",
    "qwen-turbo": "qwen-turbo",
}
QWEN_DISPLAY_NAMES = {
    "qwen38-max": "Qwen 3.8 Max (DashScope)",
    "qwen-flash": "Qwen Flash (DashScope)",
    "qwen-plus": "Qwen Plus (DashScope)",
    "qwen-turbo": "Qwen Turbo (DashScope)",
}
_BALANCE_MARKERS = (
    "arrearage",
    "isv.out_of_service",
    "insufficient_quota",
    "insufficient_balance",
    "allocationquota.freetieronly",
    "余额不足",
    "账号欠费",
)
_HIDDEN_KEYS = frozenset({
    "reasoning",
    "thought",
    "thoughts",
    "chain_of_thought",
    "internal_monologue",
    "reasoning_content",
})
_METRICS_RELATIVE = Path("cache") / "llm" / "metrics.jsonl"
OPENAI_FUNCTION_NAME_PATTERN = r"^[a-zA-Z0-9_-]+$"
OPENAI_FUNCTION_NAME_RE = re.compile(OPENAI_FUNCTION_NAME_PATTERN)
_OPENAI_TOOL_DOT = "."
_OPENAI_TOOL_DOT_WIRE = "__"
JSON_OBJECT_RESPONSE_FORMAT = {"type": "json_object"}
JSON_OBJECT_INSTRUCTION = (
    "Reply with ONE json object and nothing else. No markdown. No prose. "
    'Use {"tool_call":{...}} or {"answer":{...}}. '
    "answer.answer_kind=chat for greetings, general knowledge, or product help "
    "(citations []). answer.answer_kind=grounded for this-project drawing facts "
    "(cite allowed_fact_refs or status unknown). "
    "A successful tool_result is evidence: cite its cite_ref and do not repeat that call. "
    "plan_param is construction-plan side, never a drawing section. "
    "Drawing geometry/section/rebar MUST call extract.* this turn; "
    "do not answer from snapshot plan_param (a disclaimer is not an answer). "
    "Plan clauses: plan.search/sections. Consistency: plan.cross_check."
)
_JSON_FORMAT_REJECT_MARKERS = (
    "response_format",
    "json_object",
    "json mode",
    "json_mode",
    "response format",
)


def fold_provider_name(name: str) -> str:
    return str(name or "").strip().casefold().replace("_", "-")


def is_dashscope_qwen(provider_id: str) -> bool:
    folded = fold_provider_name(provider_id)
    return folded in BUILTIN_QWEN_IDS or folded in {"qwen", "qwen3.8-max"}


def is_insufficient_balance(status: int, body_text: str) -> bool:
    """DashScope 400-Arrearage / 403 FreeTier / 429 AllocationQuota, plus 余额不足 wording."""

    code = int(status)
    if code not in {400, 402, 403, 429}:
        return False
    text = body_text or ""
    lowered = text.casefold()
    if "access denied" in lowered and "good standing" in lowered:
        return True
    if any(marker in lowered or marker in text for marker in _BALANCE_MARKERS):
        if code == 429:
            return "insufficient_quota" in lowered or "allocationquota" in lowered
        return True
    return False


def llm_metrics_path(project_root: Path) -> Path:
    return Path(project_root) / _METRICS_RELATIVE


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _strip_hidden(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _strip_hidden(item)
            for key, item in value.items()
            if str(key).strip().casefold() not in _HIDDEN_KEYS
        }
    if isinstance(value, list):
        return [_strip_hidden(item) for item in value]
    return value


def _content_string(message: Message) -> str:
    parts = [_dump(dict(block.data)) for block in message.content]
    return "".join(parts)


def ensure_json_object_instruction(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep a static json-object reminder after the first system message. P0-stable."""

    mapped = [dict(item) for item in messages]
    marker = "ONE json object"
    if any(
        item.get("role") == "system" and marker in str(item.get("content") or "")
        for item in mapped
    ):
        return mapped
    reminder = {"role": "system", "content": JSON_OBJECT_INSTRUCTION}
    insert_at = 1 if mapped and mapped[0].get("role") == "system" else 0
    mapped.insert(insert_at, reminder)
    return mapped


def json_object_format_rejected(status: int, body_text: str) -> bool:
    """True when a 400 is about json_object / response_format, not other contract errors."""

    if int(status) != 400:
        return False
    lowered = (body_text or "").casefold()
    if "discontinued" in lowered:
        return False
    return any(token in lowered for token in _JSON_FORMAT_REJECT_MARKERS)


def messages_to_openai(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """Map harness Message envelopes onto OpenAI chat messages (single string content)."""

    mapped: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            call_id = ""
            cite_ref = ""
            result: Any = None
            for block in message.content:
                data = block.data if isinstance(block.data, Mapping) else {}
                if data.get("call_id"):
                    call_id = str(data["call_id"])
                if data.get("cite_ref"):
                    cite_ref = str(data["cite_ref"])
                if "result" in data:
                    result = data["result"]
            if result is None and message.content:
                result = dict(message.content[0].data)
            payload = _strip_hidden(result)
            if cite_ref and isinstance(payload, dict) and not payload.get("cite_ref"):
                payload = dict(payload)
                payload["cite_ref"] = cite_ref
            mapped.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": _dump(payload),
            })
            continue
        mapped.append({
            "role": message.role,
            "content": _content_string(message),
        })
    return mapped


def openai_function_name(capability_id: str) -> str:
    """Map a capability id onto an OpenAI function name (`.` → `__`)."""

    return str(capability_id).replace(_OPENAI_TOOL_DOT, _OPENAI_TOOL_DOT_WIRE)


def restore_openai_tool_name(
    wire_name: str,
    tools: Sequence[ToolSchema] | None = None,
) -> str:
    """Restore an OpenAI wire name onto a capability id (`__` → `.`)."""

    raw = str(wire_name or "").strip()
    if not raw:
        return raw
    if tools:
        _, reverse = openai_tool_name_maps(tools)
        mapped = reverse.get(raw)
        if mapped:
            return mapped
        originals = {item.name for item in tools}
        if raw in originals:
            return raw
    return raw.replace(_OPENAI_TOOL_DOT_WIRE, _OPENAI_TOOL_DOT)


def openai_tool_name_maps(tools: Sequence[ToolSchema]) -> tuple[dict[str, str], dict[str, str]]:
    """Bidirectional capability_id ↔ OpenAI function name. Fail-closed on collision."""

    originals = [str(item.name) for item in tools]
    mapped = [openai_function_name(name) for name in originals]
    if len(set(mapped)) != len(originals):
        raise _gateway_error(
            ModelErrorCategory.INVALID_RESPONSE,
            "OpenAI tool function names collide after '.' -> '__' mapping",
            retryable=False,
            provider_code="openai-tool-name-collision",
        )
    forward = dict(zip(originals, mapped, strict=True))
    reverse = {wire: cap for cap, wire in forward.items()}
    return forward, reverse


def schemas_to_openai_tools(tools: Sequence[ToolSchema]) -> list[dict[str, Any]]:
    forward, _ = openai_tool_name_maps(tools)
    return [
        {
            "type": "function",
            "function": {
                "name": forward[item.name],
                "description": item.description,
                "parameters": dict(item.input_schema),
            },
        }
        for item in tools
    ]


def usage_from_openai(payload: Mapping[str, Any]) -> ModelUsage:
    raw = payload.get("usage") if isinstance(payload.get("usage"), Mapping) else {}
    details = raw.get("input_tokens_details") if isinstance(raw.get("input_tokens_details"), Mapping) else {}
    return ModelUsage(
        input_tokens=int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0),
        output_tokens=int(raw.get("completion_tokens") or raw.get("output_tokens") or 0),
        cache_read_tokens=int(
            raw.get("prompt_cache_hit_tokens") or details.get("cached_tokens") or 0
        ),
        cache_write_tokens=int(raw.get("cache_write_tokens") or 0),
    )


def _strip_schema_key(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _strip_schema_key(item)
            for key, item in value.items()
            if str(key) != "$schema"
        }
    if isinstance(value, list):
        return [_strip_schema_key(item) for item in value]
    return value


def schemas_to_responses_tools(tools: Sequence[ToolSchema]) -> list[dict[str, Any]]:
    """Responses API function tools. Wire names use `.` → `__`."""

    forward, _ = openai_tool_name_maps(tools)
    return [
        {
            "type": "function",
            "name": forward[item.name],
            "description": item.description,
            "parameters": _strip_schema_key(dict(item.input_schema)),
        }
        for item in tools
    ]


def wrap_prose_as_answer(text: str) -> dict[str, Any]:
    """Lab-proven DeepSeek / Responses close: prose is an answer, not unknown."""

    from cdm_ir.harness.admission import looks_like_project_fact_assertion

    lowered = str(text or "").casefold()
    unknown = any(
        token in lowered
        for token in ("unknown", "未检索", "没有", "无法", "不足", "未找到")
    )
    if looks_like_project_fact_assertion(text):
        return {
            "status": "unknown" if unknown else "completed",
            "answer": text,
            "citations": [],
        }
    return {
        "status": "completed",
        "answer": text,
        "citations": [],
        "answer_kind": "chat",
    }


def harness_messages_to_responses(
    messages: Sequence[Message],
    tools: Sequence[ToolSchema] = (),
) -> tuple[str, list[dict[str, Any]]]:
    """Split system text into instructions; map the rest onto Responses input items."""

    forward: dict[str, str] = {}
    if tools:
        forward, _ = openai_tool_name_maps(tools)
    instructions: list[str] = []
    items: list[dict[str, Any]] = []

    def _seen_call(call_id: str) -> bool:
        return any(
            str(item.get("type") or "") == "function_call"
            and str(item.get("call_id") or "") == call_id
            for item in items
        )

    for message in messages:
        if message.role == "system":
            instructions.append(_content_string(message))
            continue
        if message.role == "tool":
            call_id = ""
            tool_name = ""
            result: Any = None
            for block in message.content:
                data = block.data if isinstance(block.data, Mapping) else {}
                if data.get("call_id"):
                    call_id = str(data["call_id"])
                if data.get("tool_name"):
                    tool_name = str(data["tool_name"])
                if "result" in data:
                    result = data["result"]
            if result is None and message.content:
                result = dict(message.content[0].data)
            if call_id and not _seen_call(call_id):
                wire_name = forward.get(tool_name, openai_function_name(tool_name) if tool_name else "")
                items.append({
                    "type": "function_call",
                    "call_id": call_id,
                    "name": wire_name,
                    "arguments": "{}",
                })
            items.append({
                "type": "function_call_output",
                "call_id": call_id,
                "output": _dump(result) if result is not None else "(no output)",
            })
            continue
        if message.role == "assistant":
            echoed = False
            for block in message.content:
                data = block.data if isinstance(block.data, Mapping) else {}
                raw_calls = data.get("tool_calls")
                if isinstance(raw_calls, list) and raw_calls:
                    for item in raw_calls:
                        if not isinstance(item, Mapping):
                            continue
                        name = str(item.get("tool_name") or item.get("name") or "")
                        arguments = item.get("arguments")
                        if isinstance(arguments, Mapping):
                            arg_text = _dump(arguments)
                        else:
                            arg_text = str(arguments or "{}")
                        items.append({
                            "type": "function_call",
                            "call_id": str(item.get("call_id") or item.get("id") or ""),
                            "name": forward.get(name, openai_function_name(name) if name else ""),
                            "arguments": arg_text,
                        })
                    echoed = True
            if not echoed:
                items.append({
                    "type": "message",
                    "role": "assistant",
                    "content": _content_string(message),
                })
            continue
        items.append({
            "role": message.role,
            "content": _content_string(message),
        })
    return "\n".join(part for part in instructions if part), items


def _function_calls_from_responses(
    request: "ModelRequest",
    payload: Mapping[str, Any],
) -> tuple[ToolCall, ...]:
    _, reverse = openai_tool_name_maps(request.tools) if request.tools else ({}, {})
    raw = payload.get("output")
    if not isinstance(raw, list):
        return ()
    calls: list[ToolCall] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, Mapping):
            continue
        if str(item.get("type") or "") != "function_call":
            continue
        wire_name = str(item.get("name") or "").strip()
        if not wire_name:
            continue
        capability_id = reverse.get(wire_name, wire_name.replace("__", "."))
        arguments = item.get("arguments")
        if isinstance(arguments, Mapping):
            parsed_args = dict(arguments)
        else:
            try:
                loaded = json.loads(str(arguments or "{}") or "{}")
            except json.JSONDecodeError as error:
                raise _gateway_error(
                    ModelErrorCategory.INVALID_RESPONSE,
                    "tool_call arguments are not JSON",
                    retryable=False,
                    provider_code="openai-tool-args",
                ) from error
            if not isinstance(loaded, Mapping):
                raise _gateway_error(
                    ModelErrorCategory.INVALID_RESPONSE,
                    "tool_call arguments must be an object",
                    retryable=False,
                    provider_code="openai-tool-args",
                )
            parsed_args = dict(loaded)
        parsed_args = _strip_hidden(parsed_args)
        reject_media(parsed_args)
        call_id = str(item.get("call_id") or item.get("id") or "").strip() or (
            f"http:{request.step_id}:{index}"
        )
        calls.append(ToolCall(call_id=call_id, tool_name=capability_id, arguments=parsed_args))
    return tuple(calls)


def _output_text_from_responses(payload: Mapping[str, Any]) -> str:
    direct = str(payload.get("output_text") or "").strip()
    if direct:
        return direct
    parts: list[str] = []
    raw = payload.get("output")
    if not isinstance(raw, list):
        return ""
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        if str(item.get("type") or "") != "message":
            continue
        content = item.get("content")
        if isinstance(content, str):
            parts.append(content)
            continue
        if isinstance(content, list):
            for block in content:
                if isinstance(block, Mapping):
                    text = block.get("text") or block.get("output_text")
                    if text:
                        parts.append(str(text))
    return "".join(parts)


def parse_responses_payload(request: ModelRequest, payload: Mapping[str, Any]) -> ModelResponse:
    """Map one /v1/responses object onto ModelResponse. Prose is a valid answer."""

    cleaned = _strip_hidden(dict(payload))
    usage = usage_from_openai(cleaned)
    provider_response_id = str(cleaned.get("id") or request.request_id)
    tool_calls = _function_calls_from_responses(request, cleaned)
    if tool_calls:
        return ModelResponse(
            request_id=request.request_id,
            structured_output={},
            tool_calls=tool_calls,
            usage=usage,
            finish_reason="completed",
            provider_response_id=provider_response_id,
        )
    text = _output_text_from_responses(cleaned)
    if not text:
        response = unknown_response(
            request, "empty content and no tool_calls",
            provider_response_id=provider_response_id,
        )
        return ModelResponse(
            request_id=response.request_id,
            structured_output=dict(response.structured_output),
            tool_calls=response.tool_calls,
            usage=usage,
            finish_reason=response.finish_reason,
            provider_response_id=provider_response_id,
        )
    try:
        parsed = _strip_hidden(parse_model_json(text))
        mapped = map_parsed_to_response(
            request, parsed, provider_response_id=provider_response_id,
        )
        return ModelResponse(
            request_id=mapped.request_id,
            structured_output=dict(mapped.structured_output),
            tool_calls=mapped.tool_calls,
            usage=usage,
            finish_reason=mapped.finish_reason,
            provider_response_id=provider_response_id,
        )
    except Exception:
        wrapped = wrap_prose_as_answer(text)
        return ModelResponse(
            request_id=request.request_id,
            structured_output=wrapped,
            tool_calls=(),
            usage=usage,
            finish_reason="completed",
            provider_response_id=provider_response_id,
        )


def _prefix_hashes(request: ModelRequest, openai_messages: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    p0 = ""
    p1 = ""
    for item in openai_messages:
        if item.get("role") == "system" and not p0:
            p0 = _sha256_text(str(item.get("content") or ""))
        elif item.get("role") == "user" and not p1:
            p1 = _sha256_text(str(item.get("content") or ""))
    tools_blob = _dump(schemas_to_openai_tools(request.tools))
    return {
        "p0_sha256": p0 or _sha256_text(""),
        "p1_sha256": p1 or _sha256_text(""),
        "tools_sha256": _sha256_text(tools_blob),
    }


def append_llm_metrics(
    project_root: Path | None,
    request: ModelRequest,
    *,
    provider: str,
    model: str,
    usage: ModelUsage,
    openai_messages: Sequence[Mapping[str, Any]],
) -> Path | None:
    """Append one metrics.jsonl row. Skip when no project root (pure unit)."""

    if project_root is None:
        return None
    hashes = _prefix_hashes(request, openai_messages)
    record = {
        "at": datetime.now(timezone.utc).isoformat(),
        "session_id": request.session_id,
        "turn_id": request.turn_id,
        "step_id": request.step_id,
        "provider": provider,
        "model": model,
        "p0_sha256": hashes["p0_sha256"],
        "p1_sha256": hashes["p1_sha256"],
        "tools_sha256": hashes["tools_sha256"],
        "prompt_tokens": usage.input_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
    }
    path = llm_metrics_path(Path(project_root))
    path.parent.mkdir(parents=True, exist_ok=True)
    previous_p0 = _last_p0_for_session(path, request.session_id)
    if previous_p0 and previous_p0 != record["p0_sha256"]:
        record["prefix_regression"] = True
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def _last_p0_for_session(path: Path, session_id: str) -> str | None:
    if not path.is_file():
        return None
    found = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, Mapping) and row.get("session_id") == session_id:
            found = str(row.get("p0_sha256") or "") or None
    return found


def read_llm_metrics(project_root: Path | None) -> list[dict[str, Any]]:
    if project_root is None:
        return []
    path = llm_metrics_path(Path(project_root))
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, Mapping):
            rows.append(dict(item))
    return rows


def aggregate_llm_metrics(project_root: Path | None) -> dict[str, Any]:
    """Hit-rate query over cache/llm/metrics.jsonl. Omit hit_rate when prompt_tokens is 0."""

    rows = read_llm_metrics(project_root)
    prompt_tokens = sum(int(item.get("prompt_tokens") or 0) for item in rows)
    cache_read = sum(int(item.get("cache_read_tokens") or 0) for item in rows)
    cache_write = sum(int(item.get("cache_write_tokens") or 0) for item in rows)
    payload: dict[str, Any] = {
        "rows": len(rows),
        "prompt_tokens": prompt_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "prefix_regression_count": sum(1 for item in rows if item.get("prefix_regression")),
    }
    if prompt_tokens > 0:
        payload["hit_rate"] = cache_read / prompt_tokens
    return payload


def _gateway_error(
    category: ModelErrorCategory,
    message: str,
    *,
    retryable: bool,
    provider_code: str,
    secrets: Sequence[str] = (),
) -> ModelGatewayError:
    return ModelGatewayError(
        category,
        redact(message, secrets),
        retryable=retryable,
        provider_code=provider_code,
    )


def _http_category(status: int, body_text: str) -> tuple[ModelErrorCategory, bool]:
    lowered = body_text.casefold()
    if is_insufficient_balance(status, body_text):
        return ModelErrorCategory.PROVIDER_UNAVAILABLE, False
    if status in {401, 403}:
        return ModelErrorCategory.AUTHENTICATION, False
    if status == 429:
        return ModelErrorCategory.RATE_LIMIT, True
    if status == 408:
        return ModelErrorCategory.TIMEOUT, True
    if status >= 500:
        return ModelErrorCategory.PROVIDER_UNAVAILABLE, True
    if status in {400, 404} and "discontinued" in lowered:
        return ModelErrorCategory.PROVIDER_UNAVAILABLE, False
    if status == 400:
        return ModelErrorCategory.INVALID_RESPONSE, False
    return ModelErrorCategory.PROVIDER_UNAVAILABLE, False


def _tool_calls_from_openai(request: ModelRequest, raw_calls: Sequence[Any]) -> tuple[ToolCall, ...]:
    _, reverse = openai_tool_name_maps(request.tools)
    calls: list[ToolCall] = []
    for index, item in enumerate(raw_calls, start=1):
        if not isinstance(item, Mapping):
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "tool_calls entry must be an object",
                retryable=False,
                provider_code="openai-tool-shape",
            )
        function = item.get("function") if isinstance(item.get("function"), Mapping) else {}
        name = str(function.get("name") or "").strip()
        if not name:
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "tool_call is missing function.name",
                retryable=False,
                provider_code="openai-tool-name",
            )
        capability_id = reverse.get(name, name.replace(_OPENAI_TOOL_DOT_WIRE, _OPENAI_TOOL_DOT))
        call_id = str(item.get("id") or "").strip() or f"http:{request.step_id}:{index}"
        arguments = function.get("arguments")
        if isinstance(arguments, Mapping):
            parsed_args = dict(arguments)
        else:
            try:
                loaded = json.loads(str(arguments or "{}"))
            except json.JSONDecodeError as error:
                raise _gateway_error(
                    ModelErrorCategory.INVALID_RESPONSE,
                    "tool_call arguments are not JSON",
                    retryable=False,
                    provider_code="openai-tool-args",
                ) from error
            if not isinstance(loaded, Mapping):
                raise _gateway_error(
                    ModelErrorCategory.INVALID_RESPONSE,
                    "tool_call arguments must be an object",
                    retryable=False,
                    provider_code="openai-tool-args",
                )
            parsed_args = dict(loaded)
        parsed_args = _strip_hidden(parsed_args)
        reject_media(parsed_args)
        calls.append(ToolCall(call_id=call_id, tool_name=capability_id, arguments=parsed_args))
    return tuple(calls)


def parse_openai_response(request: ModelRequest, payload: Mapping[str, Any]) -> ModelResponse:
    """Map one chat-completions JSON object onto ModelResponse. Missing usage → 0."""

    cleaned = _strip_hidden(dict(payload))
    usage = usage_from_openai(cleaned)
    choices = cleaned.get("choices")
    if not isinstance(choices, list) or not choices:
        raise _gateway_error(
            ModelErrorCategory.INVALID_RESPONSE,
            "chat completions response has no choices",
            retryable=False,
            provider_code="openai-no-choices",
        )
    first = choices[0] if isinstance(choices[0], Mapping) else {}
    message = first.get("message") if isinstance(first.get("message"), Mapping) else {}
    provider_response_id = str(cleaned.get("id") or request.request_id)
    raw_calls = message.get("tool_calls")
    if isinstance(raw_calls, list) and raw_calls:
        tool_calls = _tool_calls_from_openai(request, raw_calls)
        return ModelResponse(
            request_id=request.request_id,
            structured_output={},
            tool_calls=tool_calls,
            usage=usage,
            finish_reason="completed",
            provider_response_id=provider_response_id,
        )
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, Mapping)
        )
    text = str(content or "").strip()
    if not text:
        response = unknown_response(
            request, "empty content and no tool_calls",
            provider_response_id=provider_response_id,
        )
        return ModelResponse(
            request_id=response.request_id,
            structured_output=dict(response.structured_output),
            tool_calls=response.tool_calls,
            usage=usage,
            finish_reason=response.finish_reason,
            provider_response_id=provider_response_id,
        )
    try:
        parsed = _strip_hidden(parse_model_json(text))
        mapped = map_parsed_to_response(
            request, parsed, provider_response_id=provider_response_id,
        )
    except Exception:
        response = unknown_response(
            request, "unparseable JSON content",
            provider_response_id=provider_response_id,
        )
        return ModelResponse(
            request_id=response.request_id,
            structured_output=dict(response.structured_output),
            tool_calls=response.tool_calls,
            usage=usage,
            finish_reason=response.finish_reason,
            provider_response_id=provider_response_id,
        )
    return ModelResponse(
        request_id=mapped.request_id,
        structured_output=dict(mapped.structured_output),
        tool_calls=mapped.tool_calls,
        usage=usage,
        finish_reason=mapped.finish_reason,
        provider_response_id=provider_response_id,
    )


def _effective_timeout(adapter_timeout: float, request: ModelRequest) -> float:
    configured = float(adapter_timeout)
    if configured <= 0:
        raise _gateway_error(
            ModelErrorCategory.TIMEOUT,
            "provider timeout_seconds must be positive",
            retryable=False,
            provider_code="http-timeout-config",
        )
    budget = float(request.config.timeout_seconds)
    return min(configured, budget) if budget > 0 else configured


def validate_base_url(base_url: str) -> str:
    raw = str(base_url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme == "https" and parsed.netloc:
        return raw
    if parsed.scheme == "http" and host in {"127.0.0.1", "localhost"}:
        return raw
    raise _gateway_error(
        ModelErrorCategory.PROVIDER_UNAVAILABLE,
        "base_url must be https:// (http allowed only for 127.0.0.1/localhost)",
        retryable=False,
        provider_code="http-base-url",
    )


@dataclass(slots=True)
class OpenAICompatibleProvider:
    provider_id: str
    model: str
    base_url: str
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    api_key_ref: str = "env:DEEPSEEK_API_KEY"
    extra_headers: Mapping[str, str] = field(default_factory=dict)
    project_root: Path | None = None
    _json_object_supported: bool | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.base_url = validate_base_url(self.base_url)

    @classmethod
    def from_record(cls, record: Mapping[str, Any], *, project_root: Path | None = None) -> "OpenAICompatibleProvider":
        return cls(
            provider_id=str(record["id"]),
            model=str(record.get("model") or record["id"]),
            base_url=str(record["base_url"]),
            timeout_seconds=float(record.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS),
            api_key_ref=str(record.get("api_key_ref") or f"file:{record['id']}"),
            extra_headers=dict(record.get("extra_headers") or {}),
            project_root=project_root,
        )

    @classmethod
    def dashscope_builtin(
        cls,
        provider_id: str,
        *,
        timeout_seconds: float | None = None,
        project_root: Path | None = None,
    ) -> "OpenAICompatibleProvider":
        folded = fold_provider_name(provider_id)
        if folded not in BUILTIN_QWEN_IDS:
            raise ModelGatewayError(
                ModelErrorCategory.PROVIDER_UNAVAILABLE,
                f"unknown DashScope provider: {provider_id}",
                retryable=False,
                provider_code="dashscope-unknown-id",
            )
        return cls(
            provider_id=folded,
            model=QWEN_WIRE_MODELS[folded],
            base_url=DASHSCOPE_BASE_URL,
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else float(timeout_seconds),
            api_key_ref=f"env:{DASHSCOPE_ENV}",
            project_root=project_root,
        )

    def invoke(self, request: ModelRequest, cancellation: CancellationToken) -> ModelResponse:
        cancellation.raise_if_cancelled()
        try:
            api_key = resolve_api_key(self.api_key_ref)
        except ModelGatewayError:
            raise
        secrets = (api_key,)
        timeout = _effective_timeout(self.timeout_seconds, request)
        from cdm_ir.vnext.transport import (
            FAMILY_DEEPSEEK,
            TRANSPORT_RESPONSES,
            resolve_family,
            resolve_transport,
        )

        family = resolve_family(
            provider_id=self.provider_id, model=self.model, base_url=self.base_url,
        )
        transport = resolve_transport(
            provider_id=self.provider_id, model=self.model, base_url=self.base_url,
        )
        if family == FAMILY_DEEPSEEK:
            return self._invoke_deepseek_native(request, cancellation, secrets, timeout)
        if transport == TRANSPORT_RESPONSES:
            return self._invoke_responses(request, cancellation, secrets, timeout)
        return self._invoke_chat_json(request, cancellation, secrets, timeout)

    def _auth_headers(self, api_key: str) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        for key, value in self.extra_headers.items():
            folded = str(key).strip().casefold()
            if folded in {"authorization", "api-key", "x-api-key"}:
                continue
            headers[str(key)] = str(value)
        return headers

    def _invoke_chat_json(
        self,
        request: ModelRequest,
        cancellation: CancellationToken,
        secrets: Sequence[str],
        timeout: float,
    ) -> ModelResponse:
        openai_messages = ensure_json_object_instruction(messages_to_openai(request.messages))
        body: dict[str, Any] = {
            "model": self.model,
            "messages": openai_messages,
            "temperature": float(request.config.temperature),
            "max_tokens": int(request.config.max_output_tokens),
        }
        if request.tools:
            body["tools"] = schemas_to_openai_tools(request.tools)
        if self._json_object_supported is not False:
            body["response_format"] = dict(JSON_OBJECT_RESPONSE_FORMAT)
        headers = self._auth_headers(secrets[0])
        url = f"{self.base_url}/chat/completions"
        payload = self._post_chat(url, body, headers, timeout, secrets=secrets)
        cancellation.raise_if_cancelled()
        response = parse_openai_response(request, payload)
        append_llm_metrics(
            self.project_root,
            request,
            provider=self.provider_id,
            model=self.model,
            usage=response.usage,
            openai_messages=openai_messages,
        )
        return response

    def _invoke_deepseek_native(
        self,
        request: ModelRequest,
        cancellation: CancellationToken,
        secrets: Sequence[str],
        timeout: float,
    ) -> ModelResponse:
        from cdm_ir.vnext.deepseek_native import (
            harness_messages_to_deepseek,
            parse_completion,
            serialize_request,
        )

        thinking = "enabled" if fold_provider_name(self.provider_id) == "deepseek-reasoner" else None
        openai_messages = harness_messages_to_deepseek(request.messages, request.tools)
        body = serialize_request(
            model=self.model,
            messages=openai_messages,
            tools=request.tools,
            temperature=float(request.config.temperature),
            max_tokens=max(int(request.config.max_output_tokens), 8192),
            thinking=thinking,
        )
        headers = self._auth_headers(secrets[0])
        url = f"{self.base_url}/chat/completions"
        payload = self._post_json(url, body, headers, timeout, secrets=secrets)
        cancellation.raise_if_cancelled()
        assistant, tool_calls, text, usage, _finish, provider_response_id = parse_completion(
            payload, request.tools, step=request.step_id,
        )
        del assistant
        if tool_calls:
            response = ModelResponse(
                request_id=request.request_id,
                structured_output={},
                tool_calls=tool_calls,
                usage=usage,
                finish_reason="completed",
                provider_response_id=provider_response_id or request.request_id,
            )
        else:
            try:
                parsed = _strip_hidden(parse_model_json(text))
                mapped = map_parsed_to_response(
                    request, parsed,
                    provider_response_id=provider_response_id or request.request_id,
                )
                response = ModelResponse(
                    request_id=mapped.request_id,
                    structured_output=dict(mapped.structured_output),
                    tool_calls=mapped.tool_calls,
                    usage=usage,
                    finish_reason=mapped.finish_reason,
                    provider_response_id=provider_response_id or request.request_id,
                )
            except Exception:
                wrapped = wrap_prose_as_answer(text)
                response = ModelResponse(
                    request_id=request.request_id,
                    structured_output=wrapped,
                    tool_calls=(),
                    usage=usage,
                    finish_reason="completed",
                    provider_response_id=provider_response_id or request.request_id,
                )
        append_llm_metrics(
            self.project_root,
            request,
            provider=self.provider_id,
            model=self.model,
            usage=response.usage,
            openai_messages=openai_messages,
        )
        return response

    def _invoke_responses(
        self,
        request: ModelRequest,
        cancellation: CancellationToken,
        secrets: Sequence[str],
        timeout: float,
    ) -> ModelResponse:
        instructions, input_items = harness_messages_to_responses(request.messages, request.tools)
        body: dict[str, Any] = {
            "model": self.model,
            "input": input_items,
        }
        if instructions.strip():
            body["instructions"] = instructions
        if request.tools:
            body["tools"] = schemas_to_responses_tools(request.tools)
        headers = self._auth_headers(secrets[0])
        url = f"{self.base_url}/responses"
        payload = self._post_json(url, body, headers, timeout, secrets=secrets)
        cancellation.raise_if_cancelled()
        response = parse_responses_payload(request, payload)
        append_llm_metrics(
            self.project_root,
            request,
            provider=self.provider_id,
            model=self.model,
            usage=response.usage,
            openai_messages=messages_to_openai(request.messages),
        )
        return response

    def _post_chat(
        self,
        url: str,
        body: Mapping[str, Any],
        headers: Mapping[str, str],
        timeout: float,
        *,
        secrets: Sequence[str],
    ) -> dict[str, Any]:
        outbound = dict(body)
        try:
            return self._post_json(url, outbound, headers, timeout, secrets=secrets)
        except ModelGatewayError as error:
            if not self._should_retry_without_json_object(error, outbound):
                raise
            self._json_object_supported = False
            retry_body = {key: value for key, value in outbound.items() if key != "response_format"}
            return self._post_json(url, retry_body, headers, timeout, secrets=secrets)

    def _should_retry_without_json_object(
        self, error: ModelGatewayError, body: Mapping[str, Any],
    ) -> bool:
        if self._json_object_supported is False:
            return False
        if "response_format" not in body:
            return False
        if error.category is not ModelErrorCategory.INVALID_RESPONSE:
            return False
        code = str(error.provider_code or "")
        if not code.endswith("-http-400"):
            return False
        detail = str(error).casefold()
        return "response_format" in detail or "json_object" in detail

    def _post_json(
        self,
        url: str,
        body: Mapping[str, Any],
        headers: Mapping[str, str],
        timeout: float,
        *,
        secrets: Sequence[str],
    ) -> dict[str, Any]:
        status, raw = self._exchange(url, body, headers, timeout, secrets=secrets)
        body_text = redact(raw.decode("utf-8", errors="replace"), secrets)
        if status >= 400:
            category, retryable = _http_category(status, body_text)
            message = f"HTTP {status}"
            if is_insufficient_balance(status, body_text):
                message = INSUFFICIENT_BALANCE_MESSAGE
            if json_object_format_rejected(status, body_text):
                message = f"HTTP {status} response_format unsupported"
                category = ModelErrorCategory.INVALID_RESPONSE
                retryable = False
            raise _gateway_error(
                category,
                message,
                retryable=retryable,
                provider_code=f"{self.provider_id}-http-{status}",
                secrets=secrets,
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "chat completions body is not JSON",
                retryable=False,
                provider_code=f"{self.provider_id}-bad-json",
                secrets=secrets,
            ) from error
        if not isinstance(payload, Mapping):
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "chat completions JSON root must be an object",
                retryable=False,
                provider_code=f"{self.provider_id}-bad-json",
                secrets=secrets,
            )
        return dict(payload)

    def _exchange(
        self,
        url: str,
        body: Mapping[str, Any],
        headers: Mapping[str, str],
        timeout: float,
        *,
        secrets: Sequence[str],
    ) -> tuple[int, bytes]:
        data = _dump(dict(body)).encode("utf-8")
        request = urllib.request.Request(url, data=data, method="POST")
        for key, value in headers.items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                status = int(getattr(response, "status", 200) or 200)
        except TimeoutError as error:
            raise _gateway_error(
                ModelErrorCategory.TIMEOUT,
                f"provider exceeded {timeout} seconds",
                retryable=True,
                provider_code=f"{self.provider_id}-timeout",
                secrets=secrets,
            ) from error
        except socket.timeout as error:
            raise _gateway_error(
                ModelErrorCategory.TIMEOUT,
                f"provider exceeded {timeout} seconds",
                retryable=True,
                provider_code=f"{self.provider_id}-timeout",
                secrets=secrets,
            ) from error
        except urllib.error.HTTPError as error:
            try:
                raw = error.read() if error.fp is not None else b""
            finally:
                error.close()
            status = int(error.code)
            body_text = redact(raw.decode("utf-8", errors="replace"), secrets)
            if json_object_format_rejected(status, body_text) and "response_format" in body:
                raise _gateway_error(
                    ModelErrorCategory.INVALID_RESPONSE,
                    f"HTTP {status} response_format unsupported",
                    retryable=False,
                    provider_code=f"{self.provider_id}-http-{status}",
                    secrets=secrets,
                ) from error
            category, retryable = _http_category(status, body_text)
            message = (
                INSUFFICIENT_BALANCE_MESSAGE
                if is_insufficient_balance(status, body_text)
                else f"HTTP {status}"
            )
            raise _gateway_error(
                category,
                message,
                retryable=retryable,
                provider_code=f"{self.provider_id}-http-{status}",
                secrets=secrets,
            ) from error
        except urllib.error.URLError as error:
            reason = error.reason
            timed_out = isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).casefold()
            if timed_out:
                raise _gateway_error(
                    ModelErrorCategory.TIMEOUT,
                    f"provider exceeded {timeout} seconds",
                    retryable=True,
                    provider_code=f"{self.provider_id}-timeout",
                    secrets=secrets,
                ) from error
            raise _gateway_error(
                ModelErrorCategory.PROVIDER_UNAVAILABLE,
                "provider request failed",
                retryable=True,
                provider_code=f"{self.provider_id}-unavailable",
                secrets=secrets,
            ) from error
        return status, raw


@dataclass(slots=True)
class DeepSeekProvider(OpenAICompatibleProvider):
    @classmethod
    def builtin(
        cls,
        provider_id: str,
        *,
        timeout_seconds: float | None = None,
        project_root: Path | None = None,
        base_url: str | None = None,
    ) -> "DeepSeekProvider":
        folded = fold_provider_name(provider_id)
        if folded not in BUILTIN_DEEPSEEK_IDS:
            raise ModelGatewayError(
                ModelErrorCategory.PROVIDER_UNAVAILABLE,
                f"unknown DeepSeek provider: {provider_id}",
                retryable=False,
                provider_code="deepseek-unknown-id",
            )
        from cdm_ir.llm.settings import resolve_http_transport

        endpoint, wire_model = resolve_http_transport(base_url or DEEPSEEK_BASE_URL, folded)
        return cls(
            provider_id=folded,
            model=wire_model,
            base_url=endpoint,
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else float(timeout_seconds),
            api_key_ref="env:DEEPSEEK_API_KEY",
            project_root=project_root,
        )


__all__ = [
    "BUILTIN_DEEPSEEK_IDS",
    "BUILTIN_QWEN_IDS",
    "BUILTIN_QWEN_ORDER",
    "DASHSCOPE_BASE_URL",
    "DEEPSEEK_BASE_URL",
    "DEFAULT_TIMEOUT_SECONDS",
    "INSUFFICIENT_BALANCE_MESSAGE",
    "OPENAI_FUNCTION_NAME_PATTERN",
    "OPENAI_FUNCTION_NAME_RE",
    "QWEN_DISPLAY_NAMES",
    "QWEN_WIRE_MODELS",
    "DeepSeekProvider",
    "JSON_OBJECT_INSTRUCTION",
    "JSON_OBJECT_RESPONSE_FORMAT",
    "OpenAICompatibleProvider",
    "append_llm_metrics",
    "ensure_json_object_instruction",
    "fold_provider_name",
    "harness_messages_to_responses",
    "is_dashscope_qwen",
    "is_insufficient_balance",
    "json_object_format_rejected",
    "llm_metrics_path",
    "messages_to_openai",
    "openai_function_name",
    "openai_tool_name_maps",
    "restore_openai_tool_name",
    "parse_openai_response",
    "parse_responses_payload",
    "schemas_to_openai_tools",
    "schemas_to_responses_tools",
    "usage_from_openai",
    "validate_base_url",
    "wrap_prose_as_answer",
]
