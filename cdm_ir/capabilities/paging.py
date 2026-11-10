"""Page caps and limit clamping shared by every paged capability, plan-side and drawing-side.

DSH strips JSON-schema maximums from tool parameters, so the model only
learns a cap from the purpose / L2 hint and may still ask for more. An
over-cap limit is served at the cap with a warning instead of being rejected.
"""

from __future__ import annotations

from cdm_ir.capabilities.models import ResultSizePolicy

ENVELOPE_ITEM_LIMIT = 40
REGION_DEFAULT_LIMIT = 16
REGION_MAX_LIMIT = 40
SELECTION_DEFAULT_LIMIT = 20
SELECTION_MAX_LIMIT = 50


def limit_warnings(
    requested: int,
    maximum: int,
    *,
    field: str = "limit",
    paged: bool = True,
    more: str = "",
) -> list[str]:
    """The warning for a ``requested`` limit over ``maximum``; empty within it.

    The model acts on the text literally: pass ``more`` only once the query
    has shown that something was left out (a next page exists, hits were
    cut), and ``paged=False`` for tools that take no page / offset.
    """

    if requested <= maximum:
        return []
    cap = "每页上限" if paged else "上限"
    note = f"{field} {requested} 超过{cap} {maximum}，已调整为 {maximum}"
    return [f"{note}；{more}" if more else f"{note}。"]


def clamp_page_limit(
    limit: int, maximum: int, *, field: str = "limit", more: str = "",
) -> tuple[int, list[str]]:
    """``limit`` capped at ``maximum`` plus its warning, for callers that already know ``more``."""

    return min(limit, maximum), limit_warnings(limit, maximum, field=field, more=more)


def page_policy(page_cap: int, max_bytes: int) -> ResultSizePolicy:
    """Size policy for a tool whose executor pages its own results.

    It has to hold one full page of real cards at the cap, or the runtime
    flags a page the executor served as designed.
    """
    return ResultSizePolicy(
        max_items=page_cap, max_bytes=max_bytes, overflow="truncate_with_warning",
    )


__all__ = [
    "ENVELOPE_ITEM_LIMIT",
    "REGION_DEFAULT_LIMIT",
    "REGION_MAX_LIMIT",
    "SELECTION_DEFAULT_LIMIT",
    "SELECTION_MAX_LIMIT",
    "clamp_page_limit",
    "limit_warnings",
    "page_policy",
]
