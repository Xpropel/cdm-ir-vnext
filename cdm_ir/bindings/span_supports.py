"""Parse 平法 span suffixes: ``(2)`` / ``（2）`` / ``(2A)`` / ``(3B)``.

``KL1(3)`` is 3 spans with no cantilever. ``(3A)`` is one-end cantilever;
``(3B)`` is both-end cantilever. The cantilever is not an extra span.
A letter right after the number is part of the mark (``KL8a (2)`` is ``KL8a``),
never ``x`` (``L100x10`` is an angle section, not a beam).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


MARK_SUFFIX = r"(?P<suffix>[a-wyz](?![a-z\d]))?"
MARK_SPAN_RE = re.compile(
    r"(?P<family>WKL|KZL|JZL|JLL|KL|LL|XL|L)(?P<number>\d+)" + MARK_SUFFIX
    + r"\s*[\(（](?P<span>\d+)(?P<cantilever>AB|BA|[AB]?)[\)）]",
    re.IGNORECASE,
)
MARK_SPAN_ONLY_RE = re.compile(
    r"^(?P<family>WKL|KZL|JZL|JLL|KL|LL|XL|L)(?P<number>\d+)" + MARK_SUFFIX
    + r"\s*[\(（](?P<span>\d+)(?P<cantilever>AB|BA|[AB]?)[\)）]\s*$",
    re.IGNORECASE,
)

_CANTILEVER_ALIASES = {
    "": "none",
    "NONE": "none",
    "A": "one_end",
    "LEFT": "one_end",
    "START": "one_end",
    "ONE_END": "one_end",
    "B": "both_ends",
    "RIGHT": "both_ends",
    "END": "both_ends",
    "BOTH": "both_ends",
    "BOTH_ENDS": "both_ends",
    "AB": "both_ends",
    "BA": "both_ends",
}


def normalize_cantilever(value: Any) -> str:
    """Map A/B / one_end / both_ends onto the knowledge-card vocabulary."""

    text = str(value or "").strip().upper()
    return _CANTILEVER_ALIASES.get(text, "none")


def parse_mark_span_text(
    text: str,
    *,
    require_only: bool = False,
) -> dict[str, Any] | None:
    """Parse ``JLL3(2)`` / ``JLL3（2A）`` / ``KL1(3B) 300x700``.

    Full-width and ASCII parentheses are both accepted.
    """

    cleaned = unicodedata.normalize("NFKC", str(text or "")).strip()
    if require_only:
        match = MARK_SPAN_ONLY_RE.match(cleaned)
    else:
        match = MARK_SPAN_RE.search(cleaned)
    if match is None:
        return None
    family = match.group("family").upper()
    suffix = str(match.group("cantilever") or "").upper()
    return {
        "annotation_role": "mark_only",
        "mark": f"{family}{match.group('number')}{match.group('suffix') or ''}",
        "member_kind": family,
        "span_count": int(match.group("span")),
        "cantilever": normalize_cantilever(suffix),
    }
