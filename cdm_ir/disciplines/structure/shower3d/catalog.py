"""Small, exact-record helpers for structure 3D presentation adapters."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.preview.shower3d_adapters import AdapterInput


TYPE_OBJECTS = frozenset({"BeamType", "SlabType", "ColumnType"})
ID_KEYS = (
    "object_id",
    "beam_instance_id",
    "beam_design_segment_id",
    "slab_instance_id",
    "column_run_id",
    "column_design_segment_id",
)


@dataclass(frozen=True, slots=True)
class StructureCatalog:
    records: tuple[Mapping[str, Any], ...]

    @classmethod
    def from_input(cls, source: AdapterInput) -> StructureCatalog:
        return cls(tuple(item for item in source.building_objects if isinstance(item, Mapping)))

    def unique(self, object_type: str) -> Mapping[str, Any] | None:
        matches = [item for item in self.records if item.get("object_type") == object_type]
        return matches[0] if len(matches) == 1 else None

    def building_object_ids(self, source: AdapterInput) -> tuple[str, ...]:
        values: list[str] = []
        solid = source.solid
        values.extend(_tokens((solid.get("building_object_ref"),)))
        values.extend(_tokens(solid.get("building_object_refs") or ()))
        for item in self.records:
            if item.get("object_type") in TYPE_OBJECTS:
                continue
            for key in ID_KEYS:
                token = str(item.get(key) or "").strip()
                if token:
                    values.append(token)
                    break
        return _tokens(values)


def candidate_group_ids(source: AdapterInput) -> tuple[str, ...]:
    values = [source.solid.get("candidate_group_id")]
    values.extend(source.solid.get("candidate_group_ids") or ())
    if source.candidate is not None:
        values.append(source.candidate.get("candidate_group_id"))
    for binding in source.bindings:
        values.append(binding.get("candidate_group_ref"))
    return _tokens(values)


def evidence_refs(*records: Mapping[str, Any] | None) -> tuple[str, ...]:
    values: list[Any] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        values.extend(record.get("evidence_refs") or ())
    return _tokens(values)


def nested_evidence(record: Mapping[str, Any] | None, field: str) -> tuple[str, ...]:
    if not isinstance(record, Mapping):
        return ()
    nested = record.get(field)
    values: list[Any] = []
    if isinstance(nested, Mapping):
        values.extend(nested.get("evidence_refs") or ())
    states = record.get("property_states")
    if isinstance(states, Mapping):
        state = states.get(field)
        if isinstance(state, Mapping):
            values.extend(state.get("evidence_refs") or ())
            values.extend(state.get("assertion_refs") or ())
    return _tokens((*values, *evidence_refs(record)))


def mark_and_status(*records: Mapping[str, Any] | None) -> tuple[str | None, str]:
    marks: list[str] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        for key in ("member_mark", "mark"):
            token = str(record.get(key) or "").strip()
            if token:
                marks.append(token)
        marks.extend(_tokens(record.get("member_marks") or ()))
        for item in record.get("member_mark_candidates") or ():
            if isinstance(item, Mapping):
                token = str(item.get("value") or "").strip()
                if token:
                    marks.append(token)
    unique = _tokens(marks)
    if len(unique) == 1:
        return unique[0], "evidenced"
    if len(unique) > 1:
        return None, "conflict"
    return None, "unresolved"


def point_m(
    value: Any,
    *,
    unit: Any = None,
    unit_scale_to_meters: Any = None,
) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 2:
        return None
    scale = _scale(unit=unit, unit_scale_to_meters=unit_scale_to_meters)
    if scale is None:
        return None
    x, y = number(value[0]), number(value[1])
    if x is None or y is None:
        return None
    return (x * scale, y * scale)


def points_m(values: Any, *, unit: Any) -> tuple[tuple[float, float], ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        return ()
    result: list[tuple[float, float]] = []
    for value in values:
        point = point_m(value, unit=unit)
        if point is None:
            return ()
        result.append(point)
    return tuple(result)


def profile_mm(
    profile: Mapping[str, Any] | None,
    *,
    inherited_unit: Any = None,
) -> dict[str, float | str | None] | None:
    if not isinstance(profile, Mapping):
        return None
    unit = profile.get("unit") or inherited_unit
    scale = _scale_to_mm(unit)
    if scale is None:
        return None
    shape = str(profile.get("kind") or profile.get("shape") or "").strip()
    width = number(profile.get("width"))
    depth = number(profile.get("depth"))
    radius = number(profile.get("radius"))
    diameter = number(profile.get("diameter"))
    if diameter is None and radius is not None:
        diameter = 2.0 * radius
    payload: dict[str, float | str | None] = {
        "shape": shape or ("circle" if diameter is not None else "rectangle"),
        "width_mm": width * scale if width is not None else None,
        "depth_mm": depth * scale if depth is not None else None,
        "diameter_mm": diameter * scale if diameter is not None else None,
    }
    if payload["diameter_mm"] is not None:
        return payload
    if payload["width_mm"] is None or payload["depth_mm"] is None:
        return None
    return payload


def z_values(solid: Mapping[str, Any]) -> tuple[float | None, float | None, str]:
    status = str(solid.get("z_status") or "unresolved")
    if status == "unresolved":
        return None, None, status
    bottom = number(solid.get("z_bottom"))
    top = number(solid.get("z_top"))
    return bottom, top, status


def z_dimension_status(z_status: str, value: float | None) -> str:
    if value is None:
        return "unresolved"
    if z_status == "evidenced":
        return "evidenced"
    if z_status == "derived_from_storey_map":
        return "derived_from_storey_map"
    return "degraded"


def object_status(*, render_mode: str, z_status: str, identity_status: str) -> str:
    if identity_status == "conflict":
        return "conflict"
    if render_mode == "solid":
        if z_status == "derived_from_storey_map":
            return "derived_from_storey_map"
        return "evidenced" if z_status == "evidenced" else "adopted"
    if render_mode in {"outline", "ghost"}:
        return "degraded"
    return "unresolved"


def traceability(
    source: AdapterInput,
    catalog: StructureCatalog,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    candidate_ids = candidate_group_ids(source)
    building_ids = catalog.building_object_ids(source)
    has_building_record = any(
        item.get("object_type") not in TYPE_OBJECTS for item in catalog.records
    )
    missing: list[str] = []
    if source.candidate is None:
        missing.append("candidate_record")
    if not has_building_record:
        missing.append("building_object_record")
    if not candidate_ids:
        missing.append("candidate_group_id")
    if not building_ids:
        missing.append("building_object_id")
    return (
        {
            "status": "complete" if not missing else "degraded",
            "solid_id": str(source.solid.get("solid_id") or ""),
            "candidate_group_ids": list(candidate_ids),
            "building_object_ids": list(building_ids),
            "missing": missing,
        },
        tuple(missing),
    )


def storey_refs(
    source: AdapterInput,
    *records: Mapping[str, Any] | None,
    derive_from_z: bool = False,
) -> tuple[str, ...]:
    values: list[Any] = []
    for record in (source.solid, *records):
        if not isinstance(record, Mapping):
            continue
        values.append(record.get("storey_ref"))
        values.extend(record.get("storey_refs") or ())
        values.extend(record.get("storey_ids") or ())
    if derive_from_z:
        bottom, top, _status = z_values(source.solid)
        if bottom is not None and top is not None and top > bottom:
            for item in (source.vertical_system or {}).get("storeys") or ():
                if not isinstance(item, Mapping):
                    continue
                raw = item.get("z_range")
                if not isinstance(raw, Sequence) or len(raw) < 2:
                    continue
                low, high = number(raw[0]), number(raw[1])
                if low is None or high is None or high <= low:
                    continue
                if max(bottom, low) < min(top, high):
                    values.append(item.get("storey_id"))
    return _tokens(values)


def display_clip(
    source: AdapterInput,
    *,
    z_bottom: float | None,
    z_top: float | None,
) -> tuple[dict[str, Any] | None, bool, tuple[str, ...]]:
    requested = source.display_clip_z_range_m
    if requested is None:
        return None, False, ()
    low, high = number(requested[0]), number(requested[1])
    if low is None or high is None or high <= low:
        return None, True, ()
    if z_bottom is None or z_top is None:
        return None, False, ()
    clip_bottom, clip_top = max(z_bottom, low), min(z_top, high)
    if clip_top <= clip_bottom:
        return None, True, ()
    refs = requested_storey_refs(source)
    evidence = storey_evidence(source.vertical_system, refs)
    return (
        {
            "z_bottom_m": clip_bottom,
            "z_top_m": clip_top,
            "basis": "exact_storey_range_z_overlap",
            "storey_refs": list(refs),
            "evidence_refs": list(evidence),
        },
        False,
        evidence,
    )


def requested_storey_refs(source: AdapterInput) -> tuple[str, ...]:
    request = source.request
    if request is None or not request.storey_from_ref or not request.storey_to_ref:
        return ()
    order = [
        str(item.get("storey_id") or "")
        for item in (source.vertical_system or {}).get("storeys") or ()
        if isinstance(item, Mapping) and item.get("storey_id")
    ]
    try:
        start = order.index(request.storey_from_ref)
        end = order.index(request.storey_to_ref)
    except ValueError:
        return ()
    if start > end:
        return ()
    return tuple(order[start : end + 1])


def storey_evidence(vertical: Mapping[str, Any] | None, refs: Iterable[str]) -> tuple[str, ...]:
    wanted = set(refs)
    values: list[Any] = []
    for item in (vertical or {}).get("storeys") or ():
        if not isinstance(item, Mapping) or item.get("storey_id") not in wanted:
            continue
        values.extend(item.get("evidence_refs") or ())
    return _tokens(values)


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def length_mm(value: Any, *, unit: Any) -> float | None:
    numeric = number(value)
    scale = _scale_to_mm(unit)
    if numeric is None or scale is None:
        return None
    return numeric * scale


def _scale(*, unit: Any, unit_scale_to_meters: Any) -> float | None:
    explicit = number(unit_scale_to_meters)
    if explicit is not None and explicit > 0:
        return explicit
    token = str(unit or "").strip().casefold()
    if token in {"m", "meter", "metre", "meters", "metres"}:
        return 1.0
    if token in {"mm", "millimeter", "millimetre", "millimeters", "millimetres"}:
        return 0.001
    return None


def _scale_to_mm(unit: Any) -> float | None:
    scale = _scale(unit=unit, unit_scale_to_meters=None)
    return None if scale is None else scale * 1000.0


def _tokens(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(item).strip() for item in values if str(item or "").strip()}))


__all__ = [
    "StructureCatalog",
    "candidate_group_ids",
    "display_clip",
    "evidence_refs",
    "mark_and_status",
    "length_mm",
    "nested_evidence",
    "number",
    "object_status",
    "point_m",
    "points_m",
    "profile_mm",
    "storey_refs",
    "traceability",
    "z_dimension_status",
    "z_values",
]
