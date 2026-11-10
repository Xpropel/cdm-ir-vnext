"""Compatibility exports for paper-symbol classification.

The implementation lives in :mod:`cdm_ir.primitives.paper_symbol` so the
spatial layer can consume it without depending on the observations layer.
"""

from cdm_ir.primitives.paper_symbol import (
    INDEX_TOKEN_RE,
    ROLE_AXIS_BUBBLE,
    ROLE_DETAIL_SYMBOL,
    ROLE_INDEX_CIRCLE,
    ROLE_REBAR_TAG,
    ROLE_UNKNOWN,
    RULE_ID,
    SAME_AS_MARKERS,
    confirmed_index_circle,
    paper_circle_role,
    paper_diameter_mm,
)

__all__ = [
    "INDEX_TOKEN_RE",
    "ROLE_AXIS_BUBBLE",
    "ROLE_DETAIL_SYMBOL",
    "ROLE_INDEX_CIRCLE",
    "ROLE_REBAR_TAG",
    "ROLE_UNKNOWN",
    "RULE_ID",
    "SAME_AS_MARKERS",
    "confirmed_index_circle",
    "paper_circle_role",
    "paper_diameter_mm",
]
