"""Heading numbers as written in Chinese construction plans, and TOC entry text."""

from __future__ import annotations

import re
from dataclasses import dataclass


_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN = "零〇一二三四五六七八九十百两"
_NUMBER_PATTERNS = (
    ("chapter", re.compile(rf"^第\s*([{_CN}\d]{{1,4}})\s*[章节篇部]\s*(.*)$")),
    ("cn", re.compile(rf"^([{_CN}]{{1,4}})\s*[、.]\s*(.*)$")),
    ("cn_paren", re.compile(rf"^\(\s*([{_CN}]{{1,4}})\s*\)\s*(.*)$")),
    ("dotted", re.compile(r"^(\d{1,3}(?:\s*\.\s*\d{1,3})+)(?!\d)[.、]?\s*(.*)$")),
    ("num_dun", re.compile(r"^(\d{1,3})\s*、\s*(.*)$")),
    ("num_dot", re.compile(r"^(\d{1,3})\s*\.(?!\d)\s*(.*)$")),
    ("num_paren", re.compile(r"^\(\s*(\d{1,3})\s*\)\s*(.*)$")),
    ("num_half", re.compile(r"^(\d{1,3})\s*\)\s*(.*)$")),
    ("num_space", re.compile(r"^(\d{1,3})\s+(\S.*)$")),
)
_TOC_LEADER_RE = re.compile(r"[\s.…·_\-]*\d+$")
_WHITESPACE_RE = re.compile(r"\s+")
_NOT_HEADING_TEXTS = frozenset({"目录", "目次", "contents", "tableofcontents"})


@dataclass(frozen=True)
class HeadingNumber:
    """``kind`` names the numbering scheme; dotted numbers carry their depth ("dotted2")."""

    kind: str
    number: tuple[int, ...]
    rest: str


def chinese_number(text: str) -> int | None:
    raw = str(text or "").strip()
    if raw.isdigit():
        return int(raw)
    total = 0
    current = 0
    seen = False
    for char in raw:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
            seen = True
        elif char == "十":
            total += (current or 1) * 10
            current = 0
            seen = True
        elif char == "百":
            total += (current or 1) * 100
            current = 0
            seen = True
        else:
            return None
    value = total + current
    return value if seen and value > 0 else None


def parse_heading_number(text: str) -> HeadingNumber | None:
    """Leading heading number: 第三章 / 三、 / （三） / 3.1 / 1、 / 1. / (1) / 1) / "1 标题"."""

    raw = str(text or "").strip()
    for kind, pattern in _NUMBER_PATTERNS:
        match = pattern.match(raw)
        if match is None:
            continue
        rest = match.group(2).strip()
        if kind == "dotted":
            parts = tuple(int(item) for item in re.split(r"\s*\.\s*", match.group(1)))
            if 0 in parts:
                return None
            return HeadingNumber(f"dotted{len(parts)}", parts, rest)
        if kind in {"chapter", "cn", "cn_paren"}:
            value = chinese_number(match.group(1))
            if value is None:
                continue
            return HeadingNumber(kind, (value,), rest)
        return HeadingNumber(kind, (int(match.group(1)),), rest)
    return None


def collapse_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", str(text or "")).strip()


def compact_text(text: str) -> str:
    return _WHITESPACE_RE.sub("", str(text or "")).casefold()


def toc_entry_text(text: str) -> str:
    """TOC line without its page number ("一、工程概况\\t1" → "一、工程概况")."""

    raw = str(text or "")
    if "\t" in raw.strip():
        raw = raw.strip().rsplit("\t", 1)[0]
    else:
        raw = _TOC_LEADER_RE.sub("", raw.strip())
    return collapse_whitespace(raw)


def is_toc_title(text: str) -> bool:
    return compact_text(text) in _NOT_HEADING_TEXTS


__all__ = [
    "HeadingNumber",
    "chinese_number",
    "collapse_whitespace",
    "compact_text",
    "is_toc_title",
    "parse_heading_number",
    "toc_entry_text",
]
