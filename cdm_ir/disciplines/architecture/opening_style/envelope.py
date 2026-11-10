"""B1 外框包络 + B2 框内闭合分格。无剖面不把厚度写成 evidenced；窗台禁止 900 mm。

测试挤出厚 ``TEST_THICKNESS_MM`` 只标 ``assumed_test``，来源是立面面内框宽量级。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.opening_style.identity import ClosedFrame
from cdm_ir.spatial.axis_geometry import bbox as coerce_bbox, inside

TRANSOM_HEIGHT_RATIO = 0.35
TRANSOM_NEAR_TOP_MM = 150.0
CHEVRON_POINTS = 3
SIZE_TOL_MM = 5.0
FACE_INSET_NOTE = "face-plane frame width, not extrusion thickness"
TEST_THICKNESS_MM = 50
TEST_THICKNESS_STATUS = "assumed_test"
PREVIEW_STYLE_STATUSES = frozenset({"elevation_bound", "schedule_envelope_only"})


def envelope_from_frame(frame: ClosedFrame) -> dict[str, Any]:
    return {
        "width_mm": frame.width_mm,
        "height_mm": frame.height_mm,
        "width_basis": "elevation_outer_closed_polyline",
        "height_basis": "elevation_outer_closed_polyline",
        "local_origin": "opening_bottom_left",
        "axes": {
            "u": "width",
            "v": "height",
            "t": "thickness_unresolved",
        },
    }


def schedule_envelope(width_mm: float, height_mm: float) -> dict[str, Any]:
    return {
        "width_mm": width_mm,
        "height_mm": height_mm,
        "width_basis": "schedule_row",
        "height_basis": "schedule_row",
        "local_origin": "opening_bottom_left",
        "axes": {
            "u": "width",
            "v": "height",
            "t": "thickness_unresolved",
        },
    }


def stamp_test_thickness(envelope: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """标明测试厚：axes.t=assumed_test。不是剖面证据。"""

    if envelope is None:
        return None
    payload = dict(envelope)
    axes = dict(payload.get("axes") or {})
    axes["t"] = TEST_THICKNESS_STATUS
    payload["axes"] = axes
    return payload


def attach_construction_parts(
    frame: ClosedFrame,
    polylines: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    nested = _nested_closed(frame, polylines)
    chevrons = _opening_chevrons(frame, polylines)
    parts: list[dict[str, Any]] = [
        {
            "part_kind": "frame",
            "role": "outer_frame",
            "status": "bound",
            "view_kind": "elevation",
            "width_mm": frame.width_mm,
            "height_mm": frame.height_mm,
            "bbox": list(frame.bbox),
            "source_record_id": frame.source_record_id,
            "occurrence_id": frame.occurrence_id,
            "cad_object_ref": frame.cad_object_ref,
            "thickness_status": "unresolved",
            "sill_status": "unresolved",
            "assumed": False,
            "evidence_refs": _refs(frame.source_record_id, frame.occurrence_id, frame.cad_object_ref),
        }
    ]
    inset = _face_inset(frame, nested)
    if inset is not None:
        parts[0]["face_inset"] = inset
    transoms = [item for item in nested if _is_transom(item["bbox"], frame.bbox)]
    sashes = [item for item in nested if item not in transoms]
    for item in sashes:
        part = _cell_part("sash", item)
        _attach_chevrons(part, item["bbox"], chevrons)
        parts.append(part)
    for item in transoms:
        parts.append(_cell_part("transom", item))
    leftover = [
        chev
        for chev in chevrons
        if not any(inside(chev["bbox"], item["bbox"]) for item in sashes)
    ]
    for chev in leftover:
        parts.append(
            {
                "part_kind": "opening_symbol",
                "status": "bound",
                "view_kind": "elevation",
                "role": "elevation_chevron",
                "bbox": list(chev["bbox"]),
                "source_record_id": chev.get("source_record_id"),
                "occurrence_id": chev.get("occurrence_id"),
                "cad_object_ref": chev.get("cad_object_ref"),
                "opening_direction": "unresolved",
                "assumed": False,
                "thickness_status": "unresolved",
                "evidence_refs": _refs(
                    chev.get("source_record_id"),
                    chev.get("occurrence_id"),
                    chev.get("cad_object_ref"),
                ),
            }
        )
    return parts, inset


def sizes_conflict(
    left_w: float | None,
    left_h: float | None,
    right_w: float | None,
    right_h: float | None,
    *,
    tol: float = SIZE_TOL_MM,
) -> bool:
    if None in (left_w, left_h, right_w, right_h):
        return False
    return abs(float(left_w) - float(right_w)) > tol or abs(float(left_h) - float(right_h)) > tol


def _nested_closed(
    frame: ClosedFrame,
    polylines: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in polylines:
        geometry = item.get("geometry") if isinstance(item.get("geometry"), Mapping) else {}
        if not geometry.get("closed"):
            continue
        handle = str(item.get("handle") or "")
        if handle and handle == frame.handle:
            continue
        box = _poly_bbox(item, geometry)
        if box is None or not inside(box, frame.bbox):
            continue
        if box == frame.bbox:
            continue
        record = _poly_record(item, geometry, box)
        record["contained_in"] = frame.cad_object_ref or frame.handle
        found.append(record)
    return found


def _opening_chevrons(
    frame: ClosedFrame,
    polylines: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in polylines:
        geometry = item.get("geometry") if isinstance(item.get("geometry"), Mapping) else {}
        if geometry.get("closed"):
            continue
        points = geometry.get("points") or ()
        if len(points) != CHEVRON_POINTS:
            continue
        box = _poly_bbox(item, geometry)
        if box is None or not inside(box, frame.bbox):
            continue
        found.append(_poly_record(item, geometry, box))
    return found


def _is_transom(
    cell: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    outer_h = outer[3] - outer[1]
    if outer_h <= 0:
        return False
    cell_h = cell[3] - cell[1]
    near_top = (outer[3] - cell[3]) <= TRANSOM_NEAR_TOP_MM
    return near_top and cell_h <= TRANSOM_HEIGHT_RATIO * outer_h


def _cell_part(kind: str, item: Mapping[str, Any]) -> dict[str, Any]:
    box = item["bbox"]
    return {
        "part_kind": kind,
        "status": "bound",
        "view_kind": "elevation",
        "width_mm": box[2] - box[0],
        "height_mm": box[3] - box[1],
        "bbox": list(box),
        "source_record_id": item.get("source_record_id"),
        "occurrence_id": item.get("occurrence_id"),
        "cad_object_ref": item.get("cad_object_ref"),
        "contained_in": item.get("contained_in"),
        "thickness_status": "unresolved",
        "sill_status": "unresolved",
        "assumed": False,
        "evidence_refs": _refs(
            item.get("source_record_id"),
            item.get("occurrence_id"),
            item.get("cad_object_ref"),
        ),
    }


def _attach_chevrons(
    part: dict[str, Any],
    cell: tuple[float, float, float, float],
    chevrons: Sequence[Mapping[str, Any]],
) -> None:
    inside_cell = [item for item in chevrons if inside(item["bbox"], cell)]
    if len(inside_cell) != 1:
        return
    chev = inside_cell[0]
    part["opening_symbol"] = {
        "source_record_id": chev.get("source_record_id"),
        "occurrence_id": chev.get("occurrence_id"),
        "cad_object_ref": chev.get("cad_object_ref"),
        "opening_direction": "unresolved",
    }


def _face_inset(
    frame: ClosedFrame,
    nested: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    if not nested:
        return None
    if len(nested) == 1:
        box = nested[0]["bbox"]
    else:
        xs0 = [item["bbox"][0] for item in nested]
        ys0 = [item["bbox"][1] for item in nested]
        xs1 = [item["bbox"][2] for item in nested]
        ys1 = [item["bbox"][3] for item in nested]
        box = (min(xs0), min(ys0), max(xs1), max(ys1))
    inset = {
        "left_mm": box[0] - frame.bbox[0],
        "bottom_mm": box[1] - frame.bbox[1],
        "right_mm": frame.bbox[2] - box[2],
        "top_mm": frame.bbox[3] - box[3],
        "status": "elevation_concentric_inset",
        "note": FACE_INSET_NOTE,
    }
    if any(value < -SIZE_TOL_MM for value in (inset["left_mm"], inset["bottom_mm"], inset["right_mm"], inset["top_mm"])):
        return None
    return inset


def _poly_record(
    item: Mapping[str, Any],
    geometry: Mapping[str, Any],
    box: tuple[float, float, float, float],
) -> dict[str, Any]:
    handle = str(item.get("handle") or "")
    return {
        "handle": handle,
        "bbox": box,
        "point_count": len(geometry.get("points") or ()),
        "source_record_id": item.get("source_record_id"),
        "occurrence_id": item.get("occurrence_id"),
        "cad_object_ref": item.get("cad_object_ref") or (f"cad:{handle}" if handle else None),
        "contained_in": None,
    }


def _poly_bbox(
    item: Mapping[str, Any],
    geometry: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    box = coerce_bbox(item.get("bbox"))
    if box is not None:
        return box
    xs: list[float] = []
    ys: list[float] = []
    for point in geometry.get("points") or ():
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        try:
            xs.append(float(point[0]))
            ys.append(float(point[1]))
        except (TypeError, ValueError):
            continue
    if len(xs) < 2:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _refs(*values: Any) -> list[str]:
    found: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in found:
            found.append(text)
    return found
