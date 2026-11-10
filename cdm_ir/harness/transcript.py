"""Derive append-only model-visible transcripts from the session ledger."""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.harness.contracts import ContentBlock, Message, json_plain
from cdm_ir.harness.events import EventType, SessionEvent
from cdm_ir.skills.prompt_layers import dumps_stable

_STRIP_KEYS = frozenset({
    "path",
    "file_path",
    "png_url",
    "image",
    "images",
    "image_url",
    "input_image",
    "output_image",
    "audio",
    "video",
    "reasoning",
    "thought",
    "thoughts",
    "chain_of_thought",
    "internal_monologue",
    "reasoning_content",
})


def derive_prior_messages(
    events: Iterable[SessionEvent],
    session_id: str,
    *,
    exclude_turn_id: str | None = None,
) -> list[Message]:
    """Rebuild completed-turn suffixes. Same session, later turn = prior + append."""

    stream = [
        event for event in events
        if event.session_id == session_id
        and (exclude_turn_id is None or event.turn_id != exclude_turn_id)
        and event.event_type is not EventType.COMPACTION_CHECKPOINT
    ]
    derived: list[Message] = []
    for turn_id in _turn_ids(stream):
        derived.extend(_derive_turn(stream, turn_id, already=derived))
    return derived


def fit_prior_messages(
    messages: Sequence[Message],
    *,
    budget_chars: int,
) -> list[Message]:
    """Drop oldest complete turns (keep newest) when the suffix exceeds budget."""

    items = list(messages)
    if budget_chars < 1 or _chars(items) <= budget_chars:
        return items
    turns = _split_completed_turns(items)
    while turns and _chars(_flatten(turns)) > budget_chars:
        turns.pop(0)
    return _flatten(turns)


def extract_frozen_opener(
    events: Iterable[SessionEvent],
    session_id: str,
) -> dict[str, Any] | None:
    for event in events:
        if event.session_id != session_id or event.event_type is not EventType.MODEL_REQUEST:
            continue
        request = event.payload.get("model_request")
        if not isinstance(request, Mapping):
            continue
        for message in request.get("messages") or ():
            if not isinstance(message, Mapping) or message.get("role") != "user":
                continue
            for block in message.get("content") or ():
                data = block.get("data") if isinstance(block, Mapping) else None
                if isinstance(data, Mapping) and data.get("session_opener") is True:
                    return _sanitize(data)
    return None


def _turn_ids(events: Sequence[SessionEvent]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for event in events:
        if event.turn_id not in seen:
            seen.add(event.turn_id)
            ordered.append(event.turn_id)
    return ordered


def _derive_turn(
    stream: Sequence[SessionEvent],
    turn_id: str,
    *,
    already: Sequence[Message],
) -> list[Message]:
    turn = [event for event in stream if event.turn_id == turn_id]
    requests = [event for event in turn if event.event_type is EventType.MODEL_REQUEST]
    if requests:
        first_suffix = _strip_prefix(_messages_from_request(requests[0]))
        last_suffix = _strip_prefix(_messages_from_request(requests[-1]))
        prefix_len = len(already)
        if _same_prefix(first_suffix, already):
            contribution = last_suffix[prefix_len:]
        else:
            contribution = last_suffix
        result = list(contribution)
        assistant = _final_assistant(turn, requests[-1])
        if assistant is not None and not _same_message(result[-1] if result else None, assistant):
            result.append(assistant)
        return result
    return _fallback_turn(turn)


def _messages_from_request(event: SessionEvent) -> list[Message]:
    payload = event.payload.get("model_request")
    if not isinstance(payload, Mapping):
        return []
    messages = []
    for item in payload.get("messages") or ():
        if not isinstance(item, Mapping):
            continue
        try:
            messages.append(_message_from_dict(item))
        except (KeyError, TypeError, ValueError):
            continue
    return messages


def _strip_prefix(messages: Sequence[Message]) -> list[Message]:
    stripped: list[Message] = []
    skipped_opener = False
    for message in messages:
        if message.role == "system":
            continue
        if not skipped_opener and message.role == "user" and _is_opener(message):
            skipped_opener = True
            continue
        stripped.append(message)
    return stripped


def _is_opener(message: Message) -> bool:
    return any(
        isinstance(block.data, Mapping) and block.data.get("session_opener") is True
        for block in message.content
    )


def _final_assistant(
    turn: Sequence[SessionEvent],
    last_request: SessionEvent,
) -> Message | None:
    later = [event for event in turn if event.sequence >= last_request.sequence]
    for event in reversed(later):
        if event.event_type is EventType.MODEL_RESPONSE:
            payload = event.payload.get("model_response")
            if not isinstance(payload, Mapping):
                continue
            calls = payload.get("tool_calls") or ()
            if calls:
                return Message("assistant", (ContentBlock("structured_text", {
                    "tool_calls": _sanitize(list(calls)),
                }),))
            output = payload.get("structured_output")
            if isinstance(output, Mapping) and (
                output.get("answer") is not None or output.get("status") is not None
            ):
                return Message("assistant", (ContentBlock("structured_text", {
                    "answer": str(output.get("answer") or ""),
                    "citations": list(output.get("citations") or ()),
                    "status": str(output.get("status") or ""),
                }),))
        if event.event_type is EventType.ANSWER:
            return Message("assistant", (ContentBlock("structured_text", {
                "answer": str(event.payload.get("answer") or ""),
                "citations": list(event.payload.get("citations") or ()),
                "status": str(event.payload.get("stop_reason") or ""),
            }),))
    return None


def _fallback_turn(turn: Sequence[SessionEvent]) -> list[Message]:
    messages: list[Message] = []
    goal = ""
    for event in turn:
        if event.event_type is EventType.REQUEST_HEADER:
            header = event.payload.get("request_header")
            if isinstance(header, Mapping):
                goal = str(header.get("goal") or "")
    if goal:
        messages.append(Message("user", (ContentBlock("structured_text", {"goal": goal}),)))
    for event in turn:
        if event.event_type is EventType.MODEL_RESPONSE:
            payload = event.payload.get("model_response")
            if isinstance(payload, Mapping) and payload.get("tool_calls"):
                messages.append(Message("assistant", (ContentBlock("structured_text", {
                    "tool_calls": _sanitize(list(payload.get("tool_calls") or ())),
                }),)))
        elif event.event_type is EventType.TOOL_RESULT:
            result = event.payload.get("tool_result")
            if isinstance(result, Mapping):
                messages.append(Message("tool", (ContentBlock("tool_result", {
                    "call_id": str(result.get("call_id") or ""),
                    "tool_name": str(result.get("tool_name") or ""),
                    "result": _sanitize(result),
                }),)))
        elif event.event_type is EventType.ANSWER:
            messages.append(Message("assistant", (ContentBlock("structured_text", {
                "answer": str(event.payload.get("answer") or ""),
                "citations": list(event.payload.get("citations") or ()),
                "status": str(event.payload.get("stop_reason") or ""),
            }),)))
        elif event.event_type is EventType.ERROR and not any(
            item.event_type is EventType.ANSWER for item in turn
        ):
            messages.append(Message("user", (ContentBlock("structured_text", {
                "error": True,
                "category": str(event.payload.get("category") or "error"),
            }),)))
    return messages


def _message_from_dict(value: Mapping[str, Any]) -> Message:
    role = str(value["role"])
    blocks = []
    for item in value.get("content") or ():
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or "structured_text")
        data = _sanitize(item.get("data") or {})
        blocks.append(ContentBlock(kind, data if isinstance(data, Mapping) else {"value": data}))
    if not blocks:
        raise ValueError("empty message")
    return Message(role, tuple(blocks))


def _sanitize(value: Any) -> Any:
    if isinstance(value, Mapping):
        cleaned = {}
        for key, item in value.items():
            folded = str(key).strip().casefold()
            if folded in _STRIP_KEYS or folded.endswith("_path"):
                continue
            cleaned[str(key)] = _sanitize(item)
        return json_plain(cleaned)
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    return value


def _same_prefix(messages: Sequence[Message], prefix: Sequence[Message]) -> bool:
    if len(messages) < len(prefix):
        return False
    return all(_same_message(messages[index], prefix[index]) for index in range(len(prefix)))


def _same_message(left: Message | None, right: Message | None) -> bool:
    if left is None or right is None:
        return False
    return dumps_stable(left.to_dict()) == dumps_stable(right.to_dict())


def _split_completed_turns(messages: Sequence[Message]) -> list[list[Message]]:
    turns: list[list[Message]] = []
    current: list[Message] = []
    for message in messages:
        current.append(message)
        if message.role == "assistant" and not _has_tool_calls(message):
            turns.append(current)
            current = []
    if current:
        turns.append(current)
    return turns


def _has_tool_calls(message: Message) -> bool:
    return any(
        isinstance(block.data, Mapping) and block.data.get("tool_calls")
        for block in message.content
    )


def _flatten(turns: Sequence[Sequence[Message]]) -> list[Message]:
    return [item for turn in turns for item in turn]


def _chars(messages: Sequence[Message]) -> int:
    return sum(len(dumps_stable(item.to_dict())) for item in messages)
