"""DeepSeek-native chat/completions wire (lab-proven, no json_object).

Contract: native `tools`, no `response_format`, assistant `content` is never
null, tool results are `{role: tool, tool_call_id}`. Reasoning is replayed
only on assistant turns that carried tool_calls.

Harness Message lists often omit the assistant.tool_calls turn. This module
reconstructs that turn from following `role=tool` messages so the official
API (and edgefn) accept the replay.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from cdm_ir.harness import (
    Message,
    ModelErrorCategory,
    ModelGatewayError,
    ModelUsage,
    ToolCall,
    ToolSchema,
)
from cdm_ir.harness.contracts import reject_media
from cdm_ir.vnext.credentials import redact
from cdm_ir.vnext.http_provider import (
    openai_function_name,
    openai_tool_name_maps,
    schemas_to_openai_tools,
    usage_from_openai,
)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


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


def flatten_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, Mapping):
        return str(content.get("text") or "")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping):
                parts.append(str(item.get("text") or ""))
            elif item is not None:
                parts.append(str(item))
        return "".join(parts)
    return str(content)


def normalize_tool_calls(raw_calls: Sequence[Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for item in raw_calls:
        if not isinstance(item, Mapping):
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "tool_calls entry must be an object",
                retryable=False,
                provider_code="deepseek-tool-shape",
            )
        function = item.get("function") if isinstance(item.get("function"), Mapping) else {}
        name = str(function.get("name") or item.get("tool_name") or item.get("name") or "").strip()
        if not name:
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "tool_call is missing function.name",
                retryable=False,
                provider_code="deepseek-tool-name",
            )
        arguments = function.get("arguments")
        if arguments is None and "arguments" in item:
            arguments = item.get("arguments")
        if isinstance(arguments, Mapping):
            arg_text = _dump(arguments)
        else:
            arg_text = str(arguments or "")
        calls.append({
            "id": str(item.get("id") or item.get("call_id") or "").strip(),
            "type": "function",
            "function": {"name": name, "arguments": arg_text},
        })
    return calls


def serialize_assistant(message: Mapping[str, Any]) -> dict[str, Any]:
    """Replay one assistant turn. content is '' never null (DSH / live API)."""

    text = flatten_text(message.get("content"))
    tool_calls = normalize_tool_calls(message.get("tool_calls") or ())
    reasoning = flatten_text(message.get("reasoning_content"))
    wire: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_calls:
        wire["tool_calls"] = tool_calls
        if reasoning:
            wire["reasoning_content"] = reasoning
    return wire


def serialize_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    for message in messages:
        role = str(message.get("role") or "")
        if role == "system":
            wire.append({"role": "system", "content": flatten_text(message.get("content"))})
            continue
        if role == "assistant":
            wire.append(serialize_assistant(message))
            continue
        if role == "tool":
            content = flatten_text(message.get("content")) or "(no output)"
            wire.append({
                "role": "tool",
                "tool_call_id": str(message.get("tool_call_id") or ""),
                "content": content,
            })
            continue
        if role == "user":
            wire.append({"role": "user", "content": flatten_text(message.get("content"))})
            continue
        raise _gateway_error(
            ModelErrorCategory.INVALID_RESPONSE,
            f"unsupported DeepSeek message role: {role}",
            retryable=False,
            provider_code="deepseek-role",
        )
    return wire


def serialize_request(
    *,
    model: str,
    messages: Sequence[Mapping[str, Any]],
    tools: Sequence[ToolSchema] = (),
    temperature: float | None = 0.0,
    max_tokens: int | None = 4096,
    thinking: str | None = None,
) -> dict[str, Any]:
    """Build a chat/completions body. Optional fields are omitted, never null."""

    body: dict[str, Any] = {
        "model": str(model),
        "messages": serialize_messages(messages),
    }
    if tools:
        body["tools"] = schemas_to_openai_tools(tools)
    if thinking in {"enabled", "disabled"}:
        body["thinking"] = {"type": thinking}
    if temperature is not None:
        body["temperature"] = float(temperature)
    if max_tokens is not None:
        body["max_tokens"] = int(max_tokens)
    return body


def tool_calls_from_wire(
    raw_calls: Sequence[Mapping[str, Any]],
    tools: Sequence[ToolSchema],
    *,
    step: str,
) -> tuple[ToolCall, ...]:
    reverse: dict[str, str] = {}
    if tools:
        _, reverse = openai_tool_name_maps(tools)
    calls: list[ToolCall] = []
    for index, item in enumerate(raw_calls, start=1):
        function = item["function"]
        wire_name = str(function["name"])
        capability_id = reverse.get(wire_name, wire_name.replace("__", "."))
        call_id = str(item.get("id") or "").strip() or f"deepseek:{step}:{index}"
        try:
            loaded = json.loads(str(function.get("arguments") or "{}") or "{}")
        except json.JSONDecodeError as error:
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "tool_call arguments are not JSON",
                retryable=False,
                provider_code="deepseek-tool-args",
            ) from error
        if not isinstance(loaded, Mapping):
            raise _gateway_error(
                ModelErrorCategory.INVALID_RESPONSE,
                "tool_call arguments must be an object",
                retryable=False,
                provider_code="deepseek-tool-args",
            )
        parsed = dict(loaded)
        reject_media(parsed)
        calls.append(ToolCall(call_id=call_id, tool_name=capability_id, arguments=parsed))
    return tuple(calls)


def parse_completion(
    payload: Mapping[str, Any],
    tools: Sequence[ToolSchema],
    *,
    step: str = "act-1",
) -> tuple[dict[str, Any], tuple[ToolCall, ...], str, ModelUsage, str, str | None]:
    usage = usage_from_openai(payload)
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise _gateway_error(
            ModelErrorCategory.INVALID_RESPONSE,
            "chat completions response has no choices",
            retryable=False,
            provider_code="deepseek-no-choices",
        )
    first = choices[0] if isinstance(choices[0], Mapping) else {}
    message = first.get("message") if isinstance(first.get("message"), Mapping) else {}
    raw_calls = message.get("tool_calls")
    wire_calls = normalize_tool_calls(raw_calls) if isinstance(raw_calls, list) and raw_calls else []
    assistant = serialize_assistant({
        "content": message.get("content"),
        "tool_calls": wire_calls,
        "reasoning_content": message.get("reasoning_content"),
    })
    parsed_calls = tool_calls_from_wire(wire_calls, tools, step=step) if wire_calls else ()
    text = str(assistant.get("content") or "")
    if not parsed_calls and not text.strip():
        raise _gateway_error(
            ModelErrorCategory.INVALID_RESPONSE,
            "empty content and no tool_calls",
            retryable=False,
            provider_code="deepseek-empty",
        )
    return (
        assistant,
        parsed_calls,
        text,
        usage,
        str(first.get("finish_reason") or "stop"),
        str(payload.get("id") or "") or None,
    )


def _content_string(message: Message) -> str:
    parts = [_dump(dict(block.data)) for block in message.content]
    return "".join(parts)


def _tool_fields(message: Message) -> tuple[str, str, Any]:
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
    return call_id, tool_name, result


def _assistant_has_call(message: Mapping[str, Any], call_id: str) -> bool:
    if str(message.get("role") or "") != "assistant":
        return False
    for item in message.get("tool_calls") or ():
        if isinstance(item, Mapping) and str(item.get("id") or "") == call_id:
            return True
    return False


def harness_messages_to_deepseek(
    messages: Sequence[Message],
    tools: Sequence[ToolSchema] = (),
) -> list[dict[str, Any]]:
    """Map harness envelopes onto DeepSeek chat messages, reconstructing tool replay."""

    forward: dict[str, str] = {}
    if tools:
        forward, _ = openai_tool_name_maps(tools)
    wire: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            call_id, tool_name, result = _tool_fields(message)
            if call_id and not any(_assistant_has_call(item, call_id) for item in wire):
                wire_name = forward.get(tool_name, openai_function_name(tool_name) if tool_name else "")
                if wire_name:
                    wire.append({
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": call_id,
                            "type": "function",
                            "function": {"name": wire_name, "arguments": "{}"},
                        }],
                    })
            payload = result
            if isinstance(payload, (Mapping, list)):
                content = _dump(payload)
            else:
                content = str(payload or "")
            wire.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": content or "(no output)",
            })
            continue
        if message.role == "assistant":
            calls: list[dict[str, Any]] = []
            text_parts: list[str] = []
            for block in message.content:
                data = block.data if isinstance(block.data, Mapping) else {}
                raw_calls = data.get("tool_calls")
                if isinstance(raw_calls, list) and raw_calls:
                    for item in raw_calls:
                        if not isinstance(item, Mapping):
                            continue
                        name = str(item.get("tool_name") or item.get("name") or "")
                        wire_name = forward.get(name, openai_function_name(name) if name else "")
                        arguments = item.get("arguments")
                        if isinstance(arguments, Mapping):
                            arg_text = _dump(arguments)
                        else:
                            arg_text = str(arguments or "{}")
                        calls.append({
                            "id": str(item.get("call_id") or item.get("id") or ""),
                            "type": "function",
                            "function": {"name": wire_name, "arguments": arg_text},
                        })
                    continue
                text_parts.append(_dump(dict(data)))
            wire.append({
                "role": "assistant",
                "content": "".join(text_parts),
                "tool_calls": calls,
            })
            continue
        wire.append({
            "role": message.role,
            "content": _content_string(message),
        })
    return serialize_messages(wire)


__all__ = [
    "flatten_text",
    "harness_messages_to_deepseek",
    "normalize_tool_calls",
    "parse_completion",
    "serialize_assistant",
    "serialize_messages",
    "serialize_request",
    "tool_calls_from_wire",
]
