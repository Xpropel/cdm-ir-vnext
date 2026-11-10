"""Deterministic beam ↔ annotation candidate edges.

Features are geometry/text evidence. Cost ranks edges; it is not a final
assignment. The solver decides matches globally.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

from cdm_ir.bindings.constraints import (
    hard_constraints_ok,
    is_group_annotation,
)
from cdm_ir.bindings.models import BindingEdge
from cdm_ir.bindings.span_supports import normalize_cantilever, parse_mark_span_text


BEAM_ANNOTATION_SLOT = "identity.member_mark"
DISTANCE_SCALE_MM = 5000.0
CORRIDOR_HALF_MM = 400.0
LEADER_BAND_TOL = 80.0
LEADER_ALONG_TOL = 300.0
DEFAULT_HALF_WIDTH = 150.0
ROTATION_TOL_DEG = 35.0

_MARK_RE = re.compile(
    r"(?:W?K?L|KL|L|WKL|LL|KLQ|WLL)\s*-?\s*\d+[A-Za-z]?",
    re.IGNORECASE,
)
_PROFILE_RE = re.compile(r"(\d{2,4})\s*[xX×*]\s*(\d{2,4})")

_NO_LEADER_PENALTY = 1.0
_DIRECTION_PENALTY = 0.25
_ROTATION_PENALTY = 0.15
_CORRIDOR_PENALTY = 0.35
_REGION_PENALTY = 0.40
_LAYER_PENALTY = 0.10
_PROJECTION_WEIGHT = 0.20
_CROSS_PENALTY = 2.0
_MARK_PENALTY = 0.15
_PROFILE_PENALTY = 0.10
_WIDTH_MISMATCH_PENALTY = 0.45
_SPAN_MISMATCH_PENALTY = 0.80
_WIDTH_TOL_MM = 40.0
_SPAN_MISMATCH_MIN = 2
_CANTILEVER_SPAN_MISMATCH_MIN = 3


def beam_edge_features(
    *,
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
    other_beams: Sequence[Mapping[str, Any]] = (),
    other_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute deterministic pairing features. No IO."""

    context = dict(other_context or {})
    peers = list(other_beams)
    if not peers:
        peers = [item for item in context.get("other_beams") or () if item is not beam]

    beam_start, beam_end = _beam_ends(beam)
    ann_point = _annotation_anchor(annotation)
    leader = _as_xy(annotation.get("leader_end"))
    distance = _distance_to_beam(ann_point, beam_start, beam_end)
    beam_length = _segment_length(beam_start, beam_end)
    scale = max(beam_length, DISTANCE_SCALE_MM)
    distance_normalized = distance / scale if distance is not None else 1.0

    leader_connected = bool(leader is not None and _point_on_beam(leader, beam))
    same_axis_corridor = _same_axis_corridor(beam, annotation, beam_start, beam_end)
    direction_consistency = _direction_consistency(
        beam, ann_point, beam_start, beam_end, leader_connected
    )
    text_rotation_consistency = _text_rotation_consistency(beam, annotation)
    same_detail_region = _same_detail_region(beam, annotation, context)
    same_layer_role = _same_layer_role(beam, annotation)
    bbox_projection_overlap = _bbox_projection_overlap(beam, annotation, beam_start, beam_end)
    crosses_other_beam = _crosses_other_beam(
        beam, annotation, peers, leader_connected=leader_connected
    )
    mark_pattern_match = _mark_pattern_match(beam, annotation)
    profile_pattern_match = _profile_pattern_match(beam, annotation)
    width_compatible = _width_compatible(beam, annotation)
    span_compatible = _span_compatible(beam, annotation)

    return {
        "leader_connected": leader_connected,
        "distance": None if distance is None else round(distance, 6),
        "distance_normalized": round(distance_normalized, 6),
        "direction_consistency": direction_consistency,
        "text_rotation_consistency": text_rotation_consistency,
        "same_axis_corridor": same_axis_corridor,
        "same_detail_region": same_detail_region,
        "same_layer_role": same_layer_role,
        "bbox_projection_overlap": round(bbox_projection_overlap, 6),
        "crosses_other_beam": crosses_other_beam,
        "mark_pattern_match": mark_pattern_match,
        "profile_pattern_match": profile_pattern_match,
        "width_compatible": width_compatible,
        "span_compatible": span_compatible,
        "is_group": is_group_annotation(annotation),
    }


def build_beam_edges(
    beams: Sequence[Mapping[str, Any]],
    annotations: Sequence[Mapping[str, Any]],
    *,
    other_context: Mapping[str, Any] | None = None,
) -> list[BindingEdge]:
    """One edge per same-view beam×annotation pair. Higher cost is worse."""

    context = dict(other_context or {})
    extra = [item for item in context.get("other_beams") or ()]
    edges: list[BindingEdge] = []
    for beam in beams:
        beam_id = _record_id(beam)
        peers = [item for item in beams if _record_id(item) != beam_id]
        peers.extend(extra)
        for annotation in annotations:
            if not _same_view(beam, annotation):
                continue
            features = beam_edge_features(
                beam=beam,
                annotation=annotation,
                other_beams=peers,
                other_context=context,
            )
            ok, _reason = hard_constraints_ok(
                beam, annotation, features, beams=list(beams) + extra
            )
            left_ref = beam_id
            right_ref = _record_id(annotation)
            edges.append(
                BindingEdge(
                    edge_id=f"beam-edge:{left_ref}:{right_ref}:{BEAM_ANNOTATION_SLOT}",
                    left_ref=left_ref,
                    right_ref=right_ref,
                    slot=BEAM_ANNOTATION_SLOT,
                    cost=_edge_cost(features),
                    features=features,
                    hard_ok=ok,
                    evidence_refs=_evidence_refs(beam, annotation),
                )
            )
    return edges


def _edge_cost(features: Mapping[str, Any]) -> float:
    cost = float(features.get("distance_normalized") or 0.0)
    if not features.get("leader_connected"):
        cost += _NO_LEADER_PENALTY
    if not features.get("direction_consistency"):
        cost += _DIRECTION_PENALTY
    if not features.get("text_rotation_consistency"):
        cost += _ROTATION_PENALTY
    if not features.get("same_axis_corridor"):
        cost += _CORRIDOR_PENALTY
    if not features.get("same_detail_region"):
        cost += _REGION_PENALTY
    if not features.get("same_layer_role"):
        cost += _LAYER_PENALTY
    overlap = float(features.get("bbox_projection_overlap") or 0.0)
    cost += _PROJECTION_WEIGHT * (1.0 - max(0.0, min(1.0, overlap)))
    if features.get("crosses_other_beam"):
        cost += _CROSS_PENALTY
    if not features.get("mark_pattern_match"):
        cost += _MARK_PENALTY
    if not features.get("profile_pattern_match"):
        cost += _PROFILE_PENALTY
    if features.get("width_compatible") is False:
        cost += _WIDTH_MISMATCH_PENALTY
    if features.get("span_compatible") is False:
        cost += _SPAN_MISMATCH_PENALTY
    return round(cost, 6)


def _same_view(beam: Mapping[str, Any], annotation: Mapping[str, Any]) -> bool:
    left = _optional_text(beam.get("view_ref"))
    right = _optional_text(annotation.get("view_ref"))
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    return left == right


def _annotation_anchor(annotation: Mapping[str, Any]) -> tuple[float, float] | None:
    bbox = _as_bbox(annotation.get("bbox"))
    if bbox is not None:
        return (0.5 * (bbox[0] + bbox[2]), 0.5 * (bbox[1] + bbox[3]))
    for key in ("center", "point", "leader_end"):
        point = _as_xy(annotation.get(key))
        if point is not None:
            return point
    return None


def _distance_to_beam(
    point: tuple[float, float] | None,
    start: tuple[float, float] | None,
    end: tuple[float, float] | None,
) -> float | None:
    if point is None or start is None or end is None:
        return None
    return _point_to_segment(point[0], point[1], start[0], start[1], end[0], end[1])


def _point_on_beam(point: tuple[float, float], beam: Mapping[str, Any]) -> bool:
    start, end = _beam_ends(beam)
    if start is None or end is None:
        return False
    half = _beam_half_width(beam) + LEADER_BAND_TOL
    across, along, lo, hi = _beam_frame(point, start, end, beam)
    return abs(across) <= half and (lo - LEADER_ALONG_TOL) <= along <= (hi + LEADER_ALONG_TOL)


def _same_axis_corridor(
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
    start: tuple[float, float] | None,
    end: tuple[float, float] | None,
) -> bool:
    point = _annotation_anchor(annotation)
    if point is None or start is None or end is None:
        return False
    across, along, lo, hi = _beam_frame(point, start, end, beam)
    half = _beam_half_width(beam) + CORRIDOR_HALF_MM
    return abs(across) <= half and (lo - CORRIDOR_HALF_MM) <= along <= (hi + CORRIDOR_HALF_MM)


def _direction_consistency(
    beam: Mapping[str, Any],
    point: tuple[float, float] | None,
    start: tuple[float, float] | None,
    end: tuple[float, float] | None,
    leader_connected: bool,
) -> bool:
    if leader_connected:
        return True
    if point is None or start is None or end is None:
        return True
    axis = (end[0] - start[0], end[1] - start[1])
    mid = (0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1]))
    vec = (point[0] - mid[0], point[1] - mid[1])
    axis_len = math.hypot(axis[0], axis[1])
    vec_len = math.hypot(vec[0], vec[1])
    if axis_len <= 1e-9 or vec_len <= 1e-9:
        return True
    sine = abs(axis[0] * vec[1] - axis[1] * vec[0]) / (axis_len * vec_len)
    return sine >= 0.5


def _text_rotation_consistency(
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
) -> bool:
    rotation = annotation.get("rotation")
    if rotation is None or rotation == "":
        return True
    try:
        degrees = float(rotation)
    except (TypeError, ValueError):
        return True
    orientation = _axis_orientation(beam)
    folded = abs(degrees) % 180.0
    if orientation == "h":
        return folded <= ROTATION_TOL_DEG or folded >= (180.0 - ROTATION_TOL_DEG)
    return abs(folded - 90.0) <= ROTATION_TOL_DEG


def _same_detail_region(
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
    context: Mapping[str, Any],
) -> bool:
    left = _optional_text(
        beam.get("detail_region") or beam.get("region_ref") or beam.get("detail_ref")
    )
    right = _optional_text(
        annotation.get("detail_region")
        or annotation.get("region_ref")
        or annotation.get("detail_ref")
    )
    if left is not None and right is not None:
        return left == right
    regions = context.get("detail_regions") or ()
    if not regions:
        return True
    left_hits = _regions_for(beam, regions)
    right_hits = _regions_for(annotation, regions)
    if not left_hits and not right_hits:
        return True
    return bool(left_hits & right_hits)


def _regions_for(record: Mapping[str, Any], regions: Sequence[Any]) -> set[str]:
    hits: set[str] = set()
    record_id = _record_id(record)
    point = _annotation_anchor(record) if record.get("bbox") or record.get("leader_end") else None
    if point is None:
        start, end = _beam_ends(record)
        if start is not None and end is not None:
            point = (0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1]))
    for region in regions:
        if isinstance(region, Mapping):
            region_id = str(region.get("region_id") or region.get("id") or "")
            members = {str(item) for item in region.get("member_refs") or ()}
            bbox = _as_bbox(region.get("bbox"))
        else:
            region_id = str(getattr(region, "region_id", "") or "")
            members = {str(item) for item in getattr(region, "member_refs", ()) or ()}
            bbox = _as_bbox(getattr(region, "bbox", None))
        if record_id and record_id in members:
            hits.add(region_id)
            continue
        if point is not None and bbox is not None and _point_in_bbox(point, bbox, pad=200.0):
            hits.add(region_id)
    return hits


def _same_layer_role(beam: Mapping[str, Any], annotation: Mapping[str, Any]) -> bool:
    left = _optional_text(beam.get("layer_role"))
    right = _optional_text(annotation.get("layer_role"))
    if left is None or right is None:
        return True
    return left == right


def _bbox_projection_overlap(
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
    start: tuple[float, float] | None,
    end: tuple[float, float] | None,
) -> float:
    bbox = _as_bbox(annotation.get("bbox"))
    if bbox is None or start is None or end is None:
        return 0.0
    orientation = _axis_orientation(beam)
    if orientation == "h":
        a0, a1 = bbox[0], bbox[2]
        b0, b1 = (start[0], end[0]) if start[0] <= end[0] else (end[0], start[0])
    else:
        a0, a1 = bbox[1], bbox[3]
        b0, b1 = (start[1], end[1]) if start[1] <= end[1] else (end[1], start[1])
    lo, hi = max(a0, b0), min(a1, b1)
    if hi <= lo:
        return 0.0
    denom = max(min(a1 - a0, b1 - b0), 1e-9)
    return max(0.0, min(1.0, (hi - lo) / denom))


def _crosses_other_beam(
    beam: Mapping[str, Any],
    annotation: Mapping[str, Any],
    others: Sequence[Mapping[str, Any]],
    *,
    leader_connected: bool,
) -> bool:
    if leader_connected:
        return False
    point = _annotation_anchor(annotation)
    start, end = _beam_ends(beam)
    if point is None or start is None or end is None:
        return False
    closest = _closest_on_segment(point, start, end)
    beam_id = _record_id(beam)
    for other in others:
        if _record_id(other) == beam_id:
            continue
        other_start, other_end = _beam_ends(other)
        if other_start is None or other_end is None:
            continue
        if _segment_hits_beam(point, closest, other, other_start, other_end):
            return True
    return False


def _segment_hits_beam(
    p0: tuple[float, float],
    p1: tuple[float, float],
    beam: Mapping[str, Any],
    start: tuple[float, float],
    end: tuple[float, float],
) -> bool:
    """True only when another beam body lies strictly between the endpoints."""

    mid = (0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1]))
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return False
    t = ((mid[0] - p0[0]) * dx + (mid[1] - p0[1]) * dy) / length2
    if t <= 0.08 or t >= 0.92:
        return False
    closest = (p0[0] + t * dx, p0[1] + t * dy)
    half = _beam_half_width(beam)
    dist = _point_to_segment(closest[0], closest[1], start[0], start[1], end[0], end[1])
    if dist > half:
        return False
    across, along, lo, hi = _beam_frame(closest, start, end, beam)
    return abs(across) <= half and lo <= along <= hi


def _mark_pattern_match(beam: Mapping[str, Any], annotation: Mapping[str, Any]) -> bool:
    beam_mark = _normalize_mark(
        beam.get("mark") or beam.get("member_mark") or beam.get("member_mark_text")
    )
    ann_mark = _normalize_mark(annotation.get("mark"))
    if not ann_mark:
        text = str(annotation.get("text") or "")
        match = _MARK_RE.search(text)
        ann_mark = _normalize_mark(match.group(0) if match else "")
    if beam_mark and ann_mark:
        return beam_mark == ann_mark
    if ann_mark:
        return True
    text = str(annotation.get("text") or "")
    return bool(_MARK_RE.search(text) or text.strip())


def _width_compatible(beam: Mapping[str, Any], annotation: Mapping[str, Any]) -> bool | None:
    """Drawn double-line width vs pingfa section width. None if either is missing."""

    drawn = _optional_width(beam.get("width") or beam.get("double_line_width"))
    section = annotation.get("section") or annotation.get("section_mm")
    annotated = None
    if isinstance(section, Sequence) and not isinstance(section, (str, bytes)) and section:
        annotated = _optional_width(section[0])
    if annotated is None:
        profile = _extract_profile(section or annotation.get("text"))
        annotated = float(profile[0]) if profile else None
    if drawn is None or annotated is None:
        return None
    return abs(drawn - annotated) <= _WIDTH_TOL_MM


def _annotation_span_fields(annotation: Mapping[str, Any]) -> dict[str, Any]:
    parse = annotation.get("parse") if isinstance(annotation.get("parse"), Mapping) else {}
    parsed = parse_mark_span_text(str(annotation.get("text") or ""))
    return {
        "span_count": _optional_span(
            annotation.get("span_count")
            or parse.get("span_count")
            or (parsed or {}).get("span_count")
        ),
        "cantilever": normalize_cantilever(
            annotation.get("cantilever")
            or parse.get("cantilever")
            or (parsed or {}).get("cantilever")
        ),
    }


def _annotation_span(annotation: Mapping[str, Any]) -> int | None:
    return _annotation_span_fields(annotation)["span_count"]


def _annotation_cantilever(annotation: Mapping[str, Any]) -> str:
    return str(_annotation_span_fields(annotation)["cantilever"])


def _span_compatible(beam: Mapping[str, Any], annotation: Mapping[str, Any]) -> bool | None:
    """Drawn segment count vs 平法跨数. Cantilever labels stay a bit looser."""

    beam_spans = _optional_span(beam.get("span_count") or beam.get("span_count_from_lines"))
    ann_spans = _annotation_span(annotation)
    if beam_spans is None or ann_spans is None:
        return None
    limit = (
        _CANTILEVER_SPAN_MISMATCH_MIN
        if _annotation_cantilever(annotation) != "none"
        else _SPAN_MISMATCH_MIN
    )
    return abs(beam_spans - ann_spans) < limit


def _optional_width(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _optional_span(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _profile_pattern_match(beam: Mapping[str, Any], annotation: Mapping[str, Any]) -> bool:
    ann_profile = _extract_profile(
        annotation.get("section") or annotation.get("profile") or annotation.get("text")
    )
    beam_profile = _extract_profile(
        beam.get("section")
        or beam.get("profile")
        or _wh_profile(beam.get("width"), beam.get("height"))
    )
    if beam_profile and ann_profile:
        return beam_profile == ann_profile
    if ann_profile:
        return True
    return not bool(str(annotation.get("section") or "").strip())


def _extract_profile(value: Any) -> tuple[int, int] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        width = value.get("width") or value.get("b")
        height = value.get("height") or value.get("h") or value.get("depth")
        pair = _wh_profile(width, height)
        return _extract_profile(pair) if pair else None
    match = _PROFILE_RE.search(str(value))
    if match is None:
        return None
    first, second = int(match.group(1)), int(match.group(2))
    return (min(first, second), max(first, second))


def _wh_profile(width: Any, height: Any) -> str | None:
    if width in (None, "") or height in (None, ""):
        return None
    return f"{width}x{height}"


def _normalize_mark(value: Any) -> str:
    text = str(value or "").strip().upper().replace(" ", "").replace("-", "")
    return text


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
        return DEFAULT_HALF_WIDTH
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


def _point_to_segment(
    px: float, py: float, x0: float, y0: float, x1: float, y1: float
) -> float:
    dx, dy = x1 - x0, y1 - y0
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return math.hypot(px - x0, py - y0)
    t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / length2))
    return math.hypot(px - (x0 + t * dx), py - (y0 + t * dy))


def _closest_on_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> tuple[float, float]:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return start
    t = max(
        0.0,
        min(1.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length2),
    )
    return (start[0] + t * dx, start[1] + t * dy)


def _segment_length(
    start: tuple[float, float] | None,
    end: tuple[float, float] | None,
) -> float:
    if start is None or end is None:
        return 0.0
    return math.hypot(end[0] - start[0], end[1] - start[1])


def _point_in_bbox(
    point: tuple[float, float],
    bbox: tuple[float, float, float, float],
    *,
    pad: float = 0.0,
) -> bool:
    return (bbox[0] - pad) <= point[0] <= (bbox[2] + pad) and (
        bbox[1] - pad
    ) <= point[1] <= (bbox[3] + pad)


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


def _evidence_refs(*records: Mapping[str, Any]) -> tuple[str, ...]:
    refs: list[str] = []
    for record in records:
        for ref in record.get("evidence_refs") or ():
            text = str(ref)
            if text and text not in refs:
                refs.append(text)
        for key in ("id", "ref"):
            value = record.get(key)
            if value not in (None, ""):
                text = str(value)
                if text not in refs:
                    refs.append(text)
                break
    return tuple(refs)
