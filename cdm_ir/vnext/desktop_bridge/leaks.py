"""Tool calls a model wrote into its answer instead of making them.

A model may end a turn with the call it meant to make printed as text: DeepSeek's DSML markup
(``<｜DSML｜invoke name="review_findings_record">``) or its ``<｜tool▁call▁begin｜>`` tokens,
``<tool_call>{`` , ``<invoke name=…>``/``<function=…>``/``functions.…`` naming one of the
session's tools, or a bare JSON argument block (KEYS_MIN or more keys only tool arguments use).
Nothing ran, so the session asks the model once to make the call (``nudge``), and the user sees
the answer up to where the call starts, with LEAK_NOTE in its place (``strip_leak``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

NUDGE_MARK = "〔自动提醒〕"
LEAK_NOTE = "（此处原为写成正文的工具调用，未执行，已隐去。）"
# Argument keys of the review tools that an answer for people never shows.
ARGUMENT_KEYS = frozenset({
    "inbox_entry_id", "plan_anchor", "paragraph_id", "fact_refs", "accept_pending", "finding_ids",
    "drawing_ids", "needs_confirmation", "evidence", "handles", "findings",
})
KEYS_MIN = 3

_TOKENS = re.compile(r"<\s*[｜|]\s*(?:DSML\s*[｜|]|tool[▁_\s]*calls?[▁_\s]*begin)", re.IGNORECASE)
_TOOL_CALL = re.compile(r"<\s*tool_call\s*>\s*[\[{]", re.IGNORECASE)
_NAMED = re.compile(
    r"<\s*invoke\s+name\s*=\s*[\"']?(?P<invoke>[\w.\-]+)|<\s*function\s*=\s*(?P<function>[\w.\-]+)"
    r"|\bfunctions\.(?P<functions>[\w.\-]+)",
    re.IGNORECASE,
)
_NAME = re.compile(r"name\s*=\s*[\"']?([\w.\-]+)")
_KEY = re.compile(r"[\"'](?P<key>[a-z_]+)[\"']\s*:")
_FENCE = re.compile(r"\s*```\w*\s*")
_OPENING = re.compile(r"<[^<>\n]{0,12}$")


def leak_start(text: str, known: Callable[[str], bool] = lambda name: False) -> int | None:
    """Where in ``text`` a tool call written as text starts; None when there is none. ``known``
    tells a tool name of the session (wire or dotted) from any other word."""

    found = [match.start() for match in (_TOKENS.search(text), _TOOL_CALL.search(text)) if match]
    for match in _NAMED.finditer(text):
        if known(next(name for name in match.groups() if name)):
            found.append(match.start())
            break
    keys: dict[str, int] = {}
    for match in _KEY.finditer(text):
        if match.group("key") in ARGUMENT_KEYS:
            keys.setdefault(match.group("key"), match.start())
    if len(keys) >= KEYS_MIN:
        found.append(_json_start(text, min(keys.values())))
    return min(found) if found else None


def called_name(text: str, known: Callable[[str], bool] = lambda name: False) -> str:
    """The tool a leaked call names (DSML ``invoke name=…`` and the like), else ""."""

    at = leak_start(text, known)
    match = _NAME.search(text, at) if at is not None else None
    return match.group(1) if match else ""


def strip_leak(text: str, known: Callable[[str], bool] = lambda name: False) -> str:
    """``text`` up to where a leaked call starts, LEAK_NOTE in its place; ``text`` itself without one."""

    at = leak_start(text, known)
    if at is None:
        return text
    kept = text[:at].rstrip()
    return f"{kept}\n\n{LEAK_NOTE}" if kept else LEAK_NOTE


def nudge(name: str = "") -> str:
    """The message asking the model to make the call it wrote as text (NUDGE_MARK first)."""

    named = f"（{name} 的参数）" if name else ""
    return (
        f"{NUDGE_MARK}上一条回答把工具调用写成了正文{named}，工具没有执行，内容也没有记入。"
        "请直接调用工具重新提交（参数只放在工具调用里，不要写进回答），成功后再用中文简短答复。"
    )


def is_nudge(text: str) -> bool:
    return str(text or "").lstrip().startswith(NUDGE_MARK)


def clean_events(
    events: Iterable[Mapping[str, Any]], message_text: Callable[[Mapping[str, Any]], str],
    known: Callable[[str], bool] = lambda name: False,
) -> list[dict[str, Any]]:
    """Session events with leaked calls cut out of what the user sees: the text chunks of a step
    from where its streamed text leaks are emptied (a trailing ``<…`` that may open a call
    waits for the next chunk), a block's closing text and the step's assistant/message keep
    what comes before (``strip_leak``); a nudge (``is_nudge``) is marked as the bridge's
    (source kind ``bridge``), which the chat leaves out like runtime context. ``message_text``
    reads a message event's ``data``."""

    streamed: dict[tuple[Any, Any], str] = {}
    shown: dict[tuple[Any, Any], int] = {}
    cut: set[tuple[Any, Any]] = set()
    cleaned: list[dict[str, Any]] = []
    for event in events:
        event = dict(event)
        data = event.get("data") if isinstance(event.get("data"), Mapping) else {}
        step = (data.get("turn"), data.get("step"))
        kind = event.get("type")
        if kind == "assistant/chunk" and isinstance(data.get("chunk"), Mapping):
            chunk = data["chunk"]
            if chunk.get("type") in ("text-delta", "text"):
                text = streamed[step] = streamed.get(step, "") + str(chunk.get("text") or "")
                at = None if step in cut else leak_start(text, known)
                if at is not None:
                    cut.add(step)
                elif step not in cut:
                    held = _OPENING.search(text)  # a tag that may yet turn out a call waits for the next chunk
                    at = held.start() if held else len(text)
                piece = text[shown.get(step, 0):at] if at is not None else ""
                shown[step] = shown.get(step, 0) + len(piece)
                if piece != chunk.get("text"):
                    event["data"] = {**data, "chunk": {**chunk, "text": piece}}
            elif chunk.get("type") == "block-end" and isinstance(chunk.get("block"), Mapping):
                block = chunk["block"]
                text = block.get("text")
                if isinstance(text, str) and leak_start(text, known) is not None:
                    event["data"] = {**data, "chunk": {**chunk, "block": {**block, "text": strip_leak(text, known)}}}
        elif kind == "assistant/message":
            streamed.pop(step, None)
            shown.pop(step, None)
            cut.discard(step)
            text = message_text(data)
            if leak_start(text, known) is not None:
                event["data"] = _with_text(data, strip_leak(text, known))
        elif kind == "user/message" and is_nudge(message_text(data)):
            event["data"] = {**data, "source": {"kind": "bridge", "form": "nudge"}}
        cleaned.append(event)
    return cleaned


def _with_text(data: Mapping[str, Any], text: str) -> dict[str, Any]:
    """``data`` of a message event with its text blocks replaced by one block of ``text``."""

    def replaced(content: Any) -> Any:
        if not isinstance(content, (list, tuple)):
            return text
        blocks = [dict(block) for block in content if isinstance(block, Mapping)]
        at = next((index for index, block in enumerate(blocks) if block.get("type") == "text"), None)
        if at is None:
            return [*blocks, {"type": "text", "text": text}]
        return [*blocks[:at], {**blocks[at], "text": text}, *(block for block in blocks[at + 1:] if block.get("type") != "text")]

    message = data.get("message")
    if isinstance(message, Mapping):
        return {**data, "message": {**message, "content": replaced(message.get("content"))}}
    return {**data, "content": replaced(data.get("content"))}


def _json_start(text: str, at: int) -> int:
    """Where the JSON block holding the key at ``at`` starts: its first opening bracket in the
    paragraph, from the start of that line (or of a code fence just above it) when nothing else
    is on the line before it."""

    paragraph = text.rfind("\n\n", 0, at)
    paragraph = 0 if paragraph < 0 else paragraph + 2
    openers = [index for index in (text.find("{", paragraph, at), text.find("[", paragraph, at)) if index >= 0]
    start = min(openers) if openers else at
    line = text.rfind("\n", 0, start) + 1
    if text[line:start].strip(" \t`"):
        return start
    above = text.rfind("\n", 0, max(0, line - 1)) + 1
    if line and _FENCE.fullmatch(text[above:line]):
        return above
    return line


__all__ = [
    "ARGUMENT_KEYS",
    "KEYS_MIN",
    "LEAK_NOTE",
    "NUDGE_MARK",
    "called_name",
    "clean_events",
    "is_nudge",
    "leak_start",
    "nudge",
    "strip_leak",
]
