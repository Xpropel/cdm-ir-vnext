"""通道A（文字语义通道）共享工具：JSONL 读取、文本归一化、证据引用抽取。

文本防伪与归一化原语已下沉 cdm_ir.core.antiforgery（llm 层也要用，
避免 llm ↔ reading 循环）；这里保留同名转发。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

from cdm_ir.core.antiforgery import (
    BARE_NUMERIC_RANGE_RE,
    ELEVATION_WORD_RANGE_RE,
    LABELED_NUMERIC_RANGE_RE,
    PREFIXED_ELEVATION_RE,
    RANGE_SEPARATOR,
    SIGNED_DECIMAL_RE,
    STOREY_HEIGHT_RE,
    compact_text,
    normalise_text,
    number_supported_by_texts,
    strip_range_expressions,
    text_supported_by_texts,
)

__all__ = [
    "BARE_NUMERIC_RANGE_RE",
    "ELEVATION_WORD_RANGE_RE",
    "LABELED_NUMERIC_RANGE_RE",
    "PREFIXED_ELEVATION_RE",
    "RANGE_SEPARATOR",
    "SIGNED_DECIMAL_RE",
    "STOREY_HEIGHT_RE",
    "canonical_source_record_id",
    "compact_text",
    "digest",
    "is_canonical_source_record",
    "normalise_text",
    "source_record_revision",
    "number_supported_by_texts",
    "read_jsonl",
    "sheet_numbers",
    "source_record_refs",
    "strip_range_expressions",
    "text_supported_by_texts",
    "to_number",
    "write_json",
]


from cdm_ir.core.io import iter_jsonl as read_jsonl  # noqa: E402（IO 收敛到 core）
from cdm_ir.core.io import write_json  # noqa: E402（IO 收敛到 core）


_CANONICAL_SOURCE_RE = re.compile(
    r"^source-record:libredwg:([^:]+):([0-9A-Fa-f]+)$",
    re.IGNORECASE,
)
_SHORT_SOURCE_RE = re.compile(
    r"^source-record:libredwg:([0-9A-Fa-f]+)$",
    re.IGNORECASE,
)
_CAD_SOURCE_RE = re.compile(r"^cad:([0-9A-Fa-f]+)$", re.IGNORECASE)
_HANDLE_RE = re.compile(r"^[0-9A-Fa-f]+$")
_CELL_REF_RE = re.compile(r"^r\d+c\d+$", re.IGNORECASE)
_DOCUMENT_ID_PREFIXES = (
    "annotation:",
    "note-item:",
    "noteitem:",
    "observation:",
    "table_cell:",
    "tablecell:",
    "table:",
)


def is_canonical_source_record(value: str) -> bool:
    return bool(_CANONICAL_SOURCE_RE.fullmatch(str(value or "")))


def source_record_revision(value: Any) -> str | None:
    match = _CANONICAL_SOURCE_RE.fullmatch(str(value or "").strip())
    return match.group(1) if match else None


def _hex_handle(value: Any) -> str | None:
    text = str(value or "").strip()
    if text and _HANDLE_RE.fullmatch(text):
        return text.upper()
    return None


def canonical_source_record_id(
    value: Any,
    *,
    handle: Any = None,
    revision: str | None = None,
) -> str | None:
    """把 documents ``_source_ref`` / 裸 handle 收成规范实体引用。

    认 ``source-record:libredwg:<rev>:<handle>``、缺 revision 的三字段
    旧式、``cad:<handle>``、以及 ``handle`` 字段。没有 revision 时只
    能在已经是四字段规范式时返回。
    """

    text = str(value or "").strip()
    match = _CANONICAL_SOURCE_RE.fullmatch(text)
    if match:
        return f"source-record:libredwg:{match.group(1)}:{match.group(2).upper()}"
    short = _SHORT_SOURCE_RE.fullmatch(text)
    if short and revision:
        return f"source-record:libredwg:{revision}:{short.group(1).upper()}"
    cad = _CAD_SOURCE_RE.fullmatch(text)
    found = _hex_handle(handle) or (cad.group(1).upper() if cad else None)
    if found and revision:
        return f"source-record:libredwg:{revision}:{found}"
    return None


def _looks_like_document_id(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    lowered = text.lower()
    if any(lowered.startswith(prefix) for prefix in _DOCUMENT_ID_PREFIXES):
        return True
    return bool(_CELL_REF_RE.fullmatch(text))


def source_record_refs(
    source_refs: Any,
    *,
    revision: str | None = None,
    document_index: Any = None,
) -> list[str]:
    """抽取证据引用；有 documents 索引时再补一跳到实体 handle。

    兼容 documents.builder ``_source_ref``（source_record_id / handle /
    raw_ref）。``document_index`` 是 ``load_document_source_index`` 的
    产物：annotation_id / observation_id / cell_ref 经同一套函数下钻，
    不另写解析器。
    """

    refs: list[str] = []
    rev = revision or getattr(document_index, "revision", None)

    def add(ref: str) -> None:
        if ref and ref not in refs:
            refs.append(ref)

    def hop(key: Any) -> None:
        lookup = getattr(document_index, "lookup", None)
        if lookup is None or key in (None, ""):
            return
        for hopped in lookup(key) or ():
            add(str(hopped))

    for item in source_refs or ():
        if isinstance(item, Mapping):
            sid = item.get("source_record_id")
            handle = item.get("handle")
            canonical = canonical_source_record_id(
                sid, handle=handle, revision=rev
            )
            if canonical:
                add(canonical)
            if sid not in (None, "") and str(sid) != canonical:
                if not _looks_like_document_id(str(sid)):
                    add(str(sid))
            if document_index is not None:
                hop(item)
                hop(sid)
                hop(handle)
            continue
        if not isinstance(item, str) or not item:
            continue
        canonical = canonical_source_record_id(item, revision=rev)
        if canonical:
            add(canonical)
            continue
        if document_index is not None:
            before = len(refs)
            hop(item)
            if len(refs) > before:
                continue
        add(item)
    return refs


def sheet_numbers(documents_dir: Path) -> dict[str, str]:
    """sheet_id → drawing_number 映射。"""

    return {
        str(record["sheet_id"]): str(record.get("drawing_number") or "")
        for record in read_jsonl(documents_dir / "documents.jsonl")
        if record.get("object_type") == "Sheet" and record.get("sheet_id")
    }


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def to_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number == number and abs(number) < 1e9 else None
    if isinstance(value, str):
        try:
            return to_number(float(value))
        except ValueError:
            return None
    return None
