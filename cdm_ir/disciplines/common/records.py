"""把专业身份命中收成与结构通道同形的 CandidateGroup。"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence


_IDENTITY_GEOMETRY_FIELDS = (
    "center",
    "start",
    "end",
    "centerline",
    "axis",
    "bbox",
    "hinge",
    "leaf_end",
    "swing_end",
    "radial_ends",
    "cut_segments",
    "opening_geometry",
    "thickness",
    "diameter",
    "radius",
    "profile",
    "signature",
    "graphic",
    "primary_face_keys",
)

_PRIMARY_PHYSICAL_REF_GROUPS = {
    "source_record_ids": ("source_record_id", "source_record_ids"),
    "occurrence_ids": ("occurrence_id", "occurrence_ids"),
    "cad_object_refs": ("cad_object_ref", "cad_object_refs"),
    "geometry_refs": ("geometry_ref", "geometry_refs", "member_geometry_refs"),
    "primary_face_refs": ("primary_face_ref", "primary_face_refs"),
    "primary_face_keys": ("primary_face_key", "primary_face_keys"),
    "physical_keys": ("physical_key", "physical_keys"),
}


def wrap_identity_records(
    records: Sequence[Mapping[str, Any]],
    *,
    discipline: str,
    observation: Mapping[str, Any],
    context: Mapping[str, Any],
    revision_key: str,
) -> list[dict[str, Any]]:
    drawing = str(context.get("drawing_number") or "unknown")
    observation_id = str(observation.get("observation_id") or "")
    wrapped: list[dict[str, Any]] = []
    for record in records:
        kind = str(record.get("kind") or record.get("system") or discipline)
        mark = str(record.get("mark") or "")
        center = record.get("center") or record.get("start")
        evidence: list[str] = []
        for ref in (
            record.get("source_record_id"),
            record.get("occurrence_id"),
            *(record.get("evidence_refs") or ()),
        ):
            text = str(ref or "").strip()
            if text and text not in evidence:
                evidence.append(text)
        digest = _candidate_identity_digest(
            record,
            discipline=discipline,
            kind=kind,
            mark=mark,
            drawing=drawing,
            context=context,
        )
        row = {
            "schema_version": "0.1.0",
            "object_type": "CandidateGroup",
            "candidate_group_id": (
                f"candidate-group:{revision_key}:{drawing.lower()}:{kind}:{digest}"
            ),
            "revision": 1,
            "candidate_kind": kind,
            "discipline": discipline,
            "drawing_number": drawing,
            "mark": mark,
            "observation_ref": observation_id,
            "sheet_ref": context.get("sheet_id"),
            "view_ref": context.get("view_id"),
            "view_placement_ref": (
                f"view-placement:{revision_key}:{drawing.lower()}:building"
            ),
            "source_coordinate_frame_ref": context.get("coordinate_frame_ref"),
            "coordinate_frame_ref": context.get("coordinate_frame_ref"),
            "center": list(center) if isinstance(center, (list, tuple)) else None,
            "center_local": list(center) if isinstance(center, (list, tuple)) else None,
            "member_mark_candidates": (
                [{"value": mark, "role": f"{kind}_mark", "basis": record.get("basis")}]
                if mark
                else []
            ),
            "evidence_refs": evidence,
            "recognition_basis": {
                "method": record.get("basis") or discipline,
                "discipline": discipline,
            },
            "identity": dict(record),
            "status": "evidence_anchored_candidate",
        }
        radius = record.get("radius")
        nested = record.get("circle") if isinstance(record.get("circle"), Mapping) else None
        if radius is None and nested is not None:
            radius = nested.get("radius")
        try:
            if radius is not None and float(radius) > 0:
                row["radius"] = float(radius)
        except (TypeError, ValueError):
            pass
        from cdm_ir.evidence.compat import enrich_identity_record

        wrapped.append(enrich_identity_record(row))
    return wrapped


def _candidate_identity_digest(
    record: Mapping[str, Any],
    *,
    discipline: str,
    kind: str,
    mark: str,
    drawing: str,
    context: Mapping[str, Any],
) -> str:
    """用物理实例和真实视图作用域构造稳定 CandidateGroup 身份。"""

    geometry = _stable_identity_value(
        {
            key: record[key]
            for key in _IDENTITY_GEOMETRY_FIELDS
            if record.get(key) is not None
        },
        key="geometry",
    )
    wall_resolution = record.get("wall_resolution")
    if isinstance(wall_resolution, Mapping) and wall_resolution.get("candidate_key"):
        geometry["wall_candidate_key"] = str(wall_resolution["candidate_key"])
    payload = {
        "discipline": str(discipline),
        "kind": str(kind),
        "mark": str(mark),
        "basis": str(record.get("basis") or ""),
        "scope": {
            "drawing_number": str(drawing).strip().casefold(),
            "sheet_ref": _first_ref(context, "sheet_id", "sheet_ref"),
            "view_ref": _first_ref(context, "view_id", "view_ref"),
            "coordinate_frame_ref": _first_ref(
                context,
                "coordinate_frame_ref",
                "source_coordinate_frame_ref",
            ),
            "building_ref": _first_ref(context, "building_ref"),
        },
        "physical_refs": _primary_physical_refs(record),
        "geometry": geometry,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return _digest(encoded)


def _primary_physical_refs(record: Mapping[str, Any]) -> dict[str, list[Any]]:
    """只把原始物理成员纳入身份，补充证据可以持续丰富。"""

    grouped: dict[str, list[Any]] = {}
    for group, fields in _PRIMARY_PHYSICAL_REF_GROUPS.items():
        values: dict[str, Any] = {}
        for field in fields:
            raw = record.get(field)
            if raw is None:
                continue
            if field.endswith("s") and isinstance(raw, Sequence) and not isinstance(
                raw, (str, bytes)
            ):
                items = raw
            else:
                items = (raw,)
            for item in items:
                if item is None or (isinstance(item, str) and not item.strip()):
                    continue
                normalized = _stable_identity_value(item, key=field)
                values[_identity_sort_key(normalized)] = normalized
        if values:
            grouped[group] = [values[key] for key in sorted(values)]
    return grouped


def _stable_identity_value(value: Any, *, key: str = "") -> Any:
    if isinstance(value, Mapping):
        result = {
            str(name): _stable_identity_value(item, key=str(name))
            for name, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(name) not in {"evidence_refs", "source_entity_refs"}
        }
        for first_key, second_key in (
            ("start", "end"),
            ("leaf_end", "swing_end"),
            ("arc_start", "arc_end"),
            ("closed_end", "open_end"),
            ("leaf_segment", "swing_segment"),
        ):
            if first_key not in result or second_key not in result:
                continue
            values = sorted(
                (result.pop(first_key), result.pop(second_key)),
                key=_identity_sort_key,
            )
            result[f"{first_key}_{second_key}_unordered"] = values
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        items = [_stable_identity_value(item) for item in value]
        if key == "direction" and len(items) >= 2:
            numbers = _numeric_sequence(items)
            if numbers is not None and _first_nonzero(numbers) < 0.0:
                return [-item for item in numbers]
        if key.endswith("_refs") or key in {
            "centerline",
            "cut_segments",
            "primary_face_keys",
            "radial_ends",
        }:
            return sorted(items, key=_identity_sort_key)
        return items
    return value


def _identity_sort_key(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _numeric_sequence(values: Sequence[Any]) -> list[float] | None:
    try:
        return [float(value) for value in values]
    except (TypeError, ValueError):
        return None


def _first_nonzero(values: Sequence[float]) -> float:
    return next((value for value in values if abs(value) > 1e-12), 0.0)


def _first_ref(item: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
