"""证据引用解析：三种 handle 形态都要认。

测量踩过的坑：只认 ``source-record:`` 会漏掉距离提取器的裸 handle，
也会漏掉 ``cad:<handle>`` 形态的 source_id。扫描 JSON/JSONL 时递归
收集这三类，再与 CAD-IR entity handle 闭集求交。
"""

from __future__ import annotations

import re
from typing import Any

HANDLE_FIELDS = frozenset({"handle", "source_handle", "entity_handle"})
SOURCE_RECORD_RE = re.compile(
    r"source-record:libredwg:[^:]+:([0-9A-Fa-f]+)",
    re.IGNORECASE,
)
CAD_SOURCE_RE = re.compile(r"cad:([0-9A-Fa-f]+)", re.IGNORECASE)
BARE_HANDLE_RE = re.compile(r"^[0-9A-Fa-f]+$")


def normalize_handle(value: str) -> str | None:
    """把单个字段值收成大写 handle；认不出三种形态则返回 None。"""

    text = str(value).strip()
    if not text:
        return None
    match = SOURCE_RECORD_RE.fullmatch(text)
    if match:
        return match.group(1).upper()
    if text.lower().startswith("cad:"):
        text = text[4:]
    if BARE_HANDLE_RE.fullmatch(text):
        return text.upper()
    return None


def extract_handles_from_string(text: str) -> set[str]:
    """从任意字符串里找出 source-record: 与 cad: 两种引用。"""

    found = {match.group(1).upper() for match in SOURCE_RECORD_RE.finditer(text)}
    found.update(match.group(1).upper() for match in CAD_SOURCE_RE.finditer(text))
    return found


def extract_handles(value: Any) -> set[str]:
    """递归收集 JSON 值里的 handle（三种形态）。"""

    found: set[str] = set()
    _collect(value, found)
    return found


def _collect(value: Any, found: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in HANDLE_FIELDS:
                _collect_handle_field(item, found)
            _collect(item, found)
        return
    if isinstance(value, list):
        for item in value:
            _collect(item, found)
        return
    if isinstance(value, str):
        found.update(extract_handles_from_string(value))


def _collect_handle_field(value: Any, found: set[str]) -> None:
    if isinstance(value, list):
        for item in value:
            _collect_handle_field(item, found)
        return
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return
    handle = normalize_handle(value)
    if handle:
        found.add(handle)
    found.update(extract_handles_from_string(value))
