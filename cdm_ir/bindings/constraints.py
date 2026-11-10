"""Hard constraints for beam geometry ↔ annotation edges.

Nearest-neighbour is never a hard reason to accept or reject a pair.
View, level, leader host, and corridor-crossing are.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence


GROUP_KIND = "group"
SINGLE_KIND = "single"

_GROUP_TEXT_RE = re.compile(
    r"集中标注|集中标|通长|各梁|下列各梁|以下各梁|同截面|同一编号"
)

_LEADER_BAND_TOL = 80.0
_LEADER_ALONG_TOL = 300.0
_DEFAULT_HALF_WIDTH = 150.0


def is_group_annotation(annotation: Mapping[str, Any]) -> bool:
    """True when the caller marked a group, or the text is a 集中标注."""

    kind = str(annotation.get("kind") or "").strip().lower()
    if kind == GROUP_KIND:
        return True
    if kind == SINGLE_KIND:
        return False
    text = str(annotation.get("text") or annotation.get("mark") or "")
    return bool(_GROUP_TEXT_RE.search(text))


def hard_constraints_ok(
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
    features: Mapping[str, Any],
    *,
    beams: Sequence[Mapping[str, Any]] = (),
) -> tuple[bool, str | None]:
    """Return (ok, reason). reason is set only on hard failure."""

    if _views_conflict(beam, annotation):
        return False, "OUTSIDE_PRIMARY_VIEW"
    if _level_scopes_conflict(beam.get("level_scope"), annotation.get("level_scope")):
        return False, "SEMANTIC_EVIDENCE_CONFLICT"
    if features.get("crosses_other_beam"):
        return False, "HARD_CONSTRAINT_VIOLATION"
    if features.get("span_compatible") is False:
        return False, "HARD_CONSTRAINT_VIOLATION"
    if _leader_clearly_on_other_beam(beam, annotation, beams):
        return False, "HARD_CONSTRAINT_VIOLATION"
    return True, None


def _views_conflict(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    left_view = _optional_text(left.get("view_ref"))
    right_view = _optional_text(right.get("view_ref"))
    if left_view is None or right_view is None:
        return False
    return left_view != right_view


def _level_scopes_conflict(left: Any, right: Any) -> bool:
    left_key = _level_scope_key(left)
    right_key = _level_scope_key(right)
    if left_key is None or right_key is None:
        return False
    return left_key != right_key


def _level_scope_key(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, Mapping):
        if not value:
            return None
        status = str(value.get("status") or "").strip().lower()
        if status in {"missing", "unknown", "unresolved", "not_applicable"}:
            return None
        for key in ("storey", "level", "name", "code", "raw", "label"):
            item = value.get(key)
            if item not in (None, ""):
                return str(item).strip()
        levels = value.get("levels") or value.get("storeys")
        if isinstance(levels, Sequence) and not isinstance(levels, (str, bytes)):
            parts = [str(item).strip() for item in levels if item not in (None, "")]
            if parts:
                return "|".join(parts)
        return None
    return str(value).strip() or None


def _leader_clearly_on_other_beam(
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
    beams: Sequence[Mapping[str, Any]],
) -> bool:
    leader = _as_xy(annotation.get("leader_end"))
    if leader is None:
        return False
    if _point_on_beam(leader, beam):
        return False
    beam_id = _record_id(beam)
    for other in beams:
        if _record_id(other) == beam_id:
            continue
        if _point_on_beam(leader, other):
            return True
    return False


def _point_on_beam(point: tuple[float, float], beam: Mapping[str, Any]) -> bool:
    start, end = _beam_ends(beam)
    if start is None or end is None:
        return False
    half = _beam_half_width(beam) + _LEADER_BAND_TOL
    across, along, extent0, extent1 = _beam_frame(point, start, end, beam)
    return abs(across) <= half and (extent0 - _LEADER_ALONG_TOL) <= along <= (
        extent1 + _LEADER_ALONG_TOL
    )


def _beam_ends(
    beam: Mapping[str, Any],
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    start = _as_xy(beam.get("start"))
    end = _as_xy(beam.get("end"))
    if start is not None and end is not None:
        return start, end
    bbox = _as_bbox(beam.get("bbox"))
    if bbox is None:
        return None, None
    orientation = _axis_orientation(beam, bbox)
    if orientation == "v":
        x = 0.5 * (bbox[0] + bbox[2])
        return (x, bbox[1]), (x, bbox[3])
    y = 0.5 * (bbox[1] + bbox[3])
    return (bbox[0], y), (bbox[2], y)


def _beam_half_width(beam: Mapping[str, Any]) -> float:
    bbox = _as_bbox(beam.get("bbox"))
    if bbox is None:
        return _DEFAULT_HALF_WIDTH
    orientation = _axis_orientation(beam, bbox)
    if orientation == "v":
        return max((bbox[2] - bbox[0]) * 0.5, 1.0)
    return max((bbox[3] - bbox[1]) * 0.5, 1.0)


def _axis_orientation(
    beam: Mapping[str, Any],
    bbox: tuple[float, float, float, float] | None = None,
) -> str:
    raw = str(beam.get("axis_orientation") or beam.get("orientation") or "").lower()
    if raw in {"h", "horizontal", "x"}:
        return "h"
    if raw in {"v", "vertical", "y"}:
        return "v"
    start, end = _as_xy(beam.get("start")), _as_xy(beam.get("end"))
    if start is not None and end is not None:
        return "h" if abs(end[0] - start[0]) >= abs(end[1] - start[1]) else "v"
    if bbox is not None:
        return "h" if (bbox[2] - bbox[0]) >= (bbox[3] - bbox[1]) else "v"
    return "h"


def _beam_frame(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
    beam: Mapping[str, Any],
) -> tuple[float, float, float, float]:
    orientation = _axis_orientation(beam)
    if orientation == "h":
        center = 0.5 * (start[1] + end[1])
        lo, hi = (start[0], end[0]) if start[0] <= end[0] else (end[0], start[0])
        return point[1] - center, point[0], lo, hi
    center = 0.5 * (start[0] + end[0])
    lo, hi = (start[1], end[1]) if start[1] <= end[1] else (end[1], start[1])
    return point[0] - center, point[1], lo, hi


def _as_xy(value: Any) -> tuple[float, float] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        if "x" in value and "y" in value:
            return float(value["x"]), float(value["y"])
        return None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2:
        return float(value[0]), float(value[1])
    return None


def _as_bbox(value: Any) -> tuple[float, float, float, float] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        keys = ("minx", "miny", "maxx", "maxy")
        if all(key in value for key in keys):
            return (
                float(value["minx"]),
                float(value["miny"]),
                float(value["maxx"]),
                float(value["maxy"]),
            )
        return None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 4:
        x0, y0, x1, y1 = float(value[0]), float(value[1]), float(value[2]), float(value[3])
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    return None


def _record_id(record: Mapping[str, Any]) -> str:
    for key in ("id", "ref", "candidate_id", "beam_id", "annotation_id"):
        value = record.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
