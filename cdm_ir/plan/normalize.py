"""NFKC plan text and member-id normalization. Contract: cadh-plan-blueprint §3.3."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from cdm_ir.bindings.span_supports import parse_mark_span_text


# Longer families first so WKL/KZL/JZL/JLL win over KL/KZ/LL.
KNOWN_FAMILIES = (
    "WKL", "KZL", "JZL", "JLL", "ATB",
    "KL", "LL", "XL", "LB", "WB", "KZ", "GZ", "JZ", "KB",
    "L", "Q",
)
_FAMILY_ALT = "|".join(KNOWN_FAMILIES)
_PREFIX_RE = re.compile(r"^(?:框架梁|次梁|楼板|连梁|框支梁|柱)")
_SHORT_PREFIX_RE = re.compile(r"^(?:板|梁)(?=[A-Z])")
_FALLBACK_MARK_RE = re.compile(
    rf"^({_FAMILY_ALT})(\d+)([A-Za-z])?$",
    re.IGNORECASE,
)
MARK_IN_TEXT_RE = re.compile(
    rf"(?:框架梁|次梁|楼板|连梁|框支梁|柱)?\s*({_FAMILY_ALT})[-\s_]*(\d+)([A-Za-z])?",
    re.IGNORECASE,
)
DRAWING_MENTION_RE = re.compile(
    r"(?:结施图|结构图|图号|图纸)\s*([A-Z]\d{2,3})",
    re.IGNORECASE,
)
DRAWING_BARE_RE = re.compile(r"\b([A-Z]\d{2,3})\b")
PLAN_NAME_RE = re.compile(r"方案|施工组织|专项")
STRUCTURE_DISCIPLINE_RE = re.compile(r"结施|结构")


def normalize_plan_text(text: str) -> str:
    """NFKC + unify newlines. Offsets are relative to this string."""

    cleaned = unicodedata.normalize("NFKC", str(text or ""))
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned


def strip_member_prefix(text: str) -> str:
    raw = str(text or "")
    matched = _PREFIX_RE.match(raw)
    if matched:
        return raw[matched.end():]
    matched = _SHORT_PREFIX_RE.match(raw)
    if matched:
        return raw[matched.end():]
    return raw


def normalize_member_id(raw: str) -> dict[str, Any] | None:
    """KL1 = KL-1 = 框架梁KL1 = KL1(3A) number. Cannot normalize → None."""

    text = unicodedata.normalize("NFKC", str(raw or "")).replace(" ", "")
    text = strip_member_prefix(text)
    text = text.replace("-", "").replace("_", "")
    if not text:
        return None
    parsed = parse_mark_span_text(str(raw or ""), require_only=False)
    if parsed and parsed.get("mark"):
        mark = str(parsed["mark"]).upper()
        family = str(parsed.get("member_kind") or "").upper()
        return {
            "member_id_norm": mark,
            "member_family": family or _family_of(mark),
            "span_count": parsed.get("span_count"),
            "cantilever": parsed.get("cantilever"),
            "from_span": True,
        }
    match = _FALLBACK_MARK_RE.fullmatch(text)
    if match is None:
        return None
    family = match.group(1).upper()
    number = match.group(2)
    letter = (match.group(3) or "").upper()
    mark = f"{family}{number}{letter}"
    return {
        "member_id_norm": mark,
        "member_family": family,
        "span_count": None,
        "cantilever": None,
        "from_span": False,
    }


def _family_of(mark: str) -> str:
    text = str(mark or "").upper()
    for family in KNOWN_FAMILIES:
        if text.startswith(family) and text[len(family):len(family) + 1].isdigit():
            return family
    return "unknown"


def collect_drawing_mentions(text: str) -> list[str]:
    found: list[str] = []
    for match in DRAWING_MENTION_RE.finditer(str(text or "")):
        token = match.group(1).upper()
        if token not in found:
            found.append(token)
    if found:
        return found
    return []


def looks_like_plan_name(*parts: str) -> bool:
    blob = " ".join(str(item or "") for item in parts)
    return bool(PLAN_NAME_RE.search(blob))


def discipline_from_text(text: str) -> str | None:
    if STRUCTURE_DISCIPLINE_RE.search(str(text or "")):
        return "structure"
    return None
