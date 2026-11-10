"""原生 DIMENSION：从 source 层取测量值与界线点，变换到世界坐标后自证。

CAD-IR 的 objects.jsonl 不带 measurement。完整数据在
``source_records.jsonl`` 的 DimensionPayload。块内尺寸必须乘
occurrence 变换。

自证两档：跨度 ≈ 测量值（与页同比例）；或跨度 ≈ 测量值 × (页比例/详图比例)
（同页放大样，见 ``dimension_detail_scale``）。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import apply_matrix, is_point, point_in_bbox, source_record_id
from cdm_ir.spatial.dimension_evidence import compact_refs
from cdm_ir.spatial.dimension_detail_scale import (
    cluster_detail_scales,
    index_block_detail_denoms,
    nested_block_key,
    resolve_detail_scale,
    sheet_scale_denom,
)


NATIVE_DXF = {
    "DIMENSION",
    "DIMENSION_LINEAR",
    "DIMENSION_ALIGNED",
    "DIMENSION_ROTATED",
}
ANGULAR_SUBTYPES = {"angular", "angular_2_line", "angular_3_point"}
LENGTH_TOL_MM = 50.0
LENGTH_TOL_RATIO = 0.01


def load_dimension_payloads(records: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """handle → DimensionPayload 字段。"""

    result: dict[str, dict[str, Any]] = {}
    for record in records:
        payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
        if payload.get("kind") != "DimensionPayload":
            continue
        handle = str(record.get("handle") or "")
        if not handle:
            continue
        result[handle] = {
            "handle": handle,
            "subtype": payload.get("subtype") or "linear",
            "measurement": payload.get("measurement"),
            "dimension_text": payload.get("dimension_text") or "",
            "text_position": payload.get("text_position"),
            "definition_points": payload.get("definition_points") or {},
            "source_record_id": record.get("source_record_id"),
            "layer_name": _layer_name(record.get("layer")),
        }
    return result


def extract_native_dimensions(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    transforms: Mapping[str, Any],
    payloads_by_handle: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    view_bbox = _as_bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    sheet_denom = sheet_scale_denom(context)
    block_denoms = index_block_detail_denoms(objects, occurrences_by_object)
    result: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    for source_object in objects:
        if str(source_object.get("dxf") or "") not in NATIVE_DXF:
            continue
        handle = str(source_object.get("handle") or "")
        payload = payloads_by_handle.get(handle)
        if payload is None:
            continue
        if str(payload.get("subtype") or "") in ANGULAR_SUBTYPES:
            continue
        measurement = _finite_positive(payload.get("measurement"))
        if measurement is None:
            continue
        points = payload.get("definition_points") if isinstance(payload.get("definition_points"), Mapping) else {}
        x1, x2 = points.get("xline1_pt"), points.get("xline2_pt")
        if not is_point(x1) or not is_point(x2):
            continue
        for occurrence in occurrences_by_object.get(str(source_object.get("source_id") or ""), ()):
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            world_start = _xy(apply_matrix(x1, matrix))
            world_end = _xy(apply_matrix(x2, matrix))
            text = payload.get("text_position")
            world_text = _xy(apply_matrix(text, matrix)) if is_point(text) else None
            def_pt = points.get("def_pt")
            world_def = _xy(apply_matrix(def_pt, matrix)) if is_point(def_pt) else None
            if not _in_view(world_text, world_start, world_end, view_bbox):
                continue
            draft = {
                "source_object": source_object,
                "payload": payload,
                "handle": handle,
                "measurement": measurement,
                "occurrence": occurrence,
                "world_start": world_start,
                "world_end": world_end,
                "world_text": world_text,
                "world_def": world_def,
                "span": math.hypot(
                    world_end[0] - world_start[0],
                    world_end[1] - world_start[1],
                ),
                "block_key": nested_block_key(occurrence),
            }
            interval = corroborated_interval(world_start, world_end, measurement)
            if interval is not None:
                result.append(_native_record(draft, interval, revision_key, scale=None))
                continue
            scale = resolve_detail_scale(
                span=draft["span"],
                measurement=measurement,
                block_key=draft["block_key"],
                block_denoms=block_denoms,
                sheet_denom=sheet_denom,
            )
            if scale is None:
                pending.append(draft)
                continue
            interval = corroborated_interval(
                world_start, world_end, measurement, scale_ratio=scale["scale_ratio"]
            )
            if interval is None:
                pending.append(draft)
                continue
            result.append(_native_record(draft, interval, revision_key, scale=scale))
    clustered = cluster_detail_scales(pending, sheet_denom=sheet_denom)
    for index, draft in enumerate(pending):
        scale = clustered.get(index)
        if scale is None:
            continue
        interval = corroborated_interval(
            draft["world_start"],
            draft["world_end"],
            draft["measurement"],
            scale_ratio=scale["scale_ratio"],
        )
        if interval is None:
            continue
        result.append(_native_record(draft, interval, revision_key, scale=scale))
    return result


def corroborated_interval(
    start: tuple[float, float],
    end: tuple[float, float],
    measurement: float,
    *,
    scale_ratio: float = 1.0,
) -> tuple[tuple[float, float], tuple[float, float], float, str] | None:
    """两界线点在某一轴向的跨度必须 ≈ 测量值 × scale_ratio。"""

    if scale_ratio <= 0 or not math.isfinite(scale_ratio):
        return None
    dx = float(end[0]) - float(start[0])
    dy = float(end[1]) - float(start[1])
    span = math.hypot(dx, dy)
    adx, ady = abs(dx), abs(dy)
    value = abs(measurement) * scale_ratio
    if _length_matches(adx, value) and adx >= ady:
        return (start[0], start[1]), (end[0], start[1]), adx, "h"
    if _length_matches(ady, value) and ady >= adx:
        return (start[0], start[1]), (start[0], end[1]), ady, "v"
    if _length_matches(span, value):
        axis = "h" if adx >= ady else "v"
        return start, end, span, axis
    return None


def _native_record(
    draft: Mapping[str, Any],
    interval: tuple[tuple[float, float], tuple[float, float], float, str],
    revision_key: str,
    *,
    scale: Mapping[str, Any] | None,
) -> dict[str, Any]:
    start, end, length, axis = interval
    source_object = draft["source_object"]
    payload = draft["payload"]
    handle = str(draft["handle"])
    occurrence = draft["occurrence"]
    record_id = source_record_id(revision_key, handle)
    payload_id = payload.get("source_record_id")
    if isinstance(payload_id, str) and payload_id.startswith("source-record:libredwg:"):
        record_id = payload_id
    occurrence_id = f"occurrence:{occurrence.get('occurrence_path') or ''}"
    record = {
        "value": draft["measurement"],
        "raw_text": payload.get("dimension_text") or "",
        "kind": "linear",
        "method": "native_dimension",
        "evidence_state": (
            "evidenced_feature"
            if scale and scale.get("scale_basis") == "block_scale_cluster"
            else "evidenced_direct"
        ),
        "start": list(start),
        "end": list(end),
        "length": length,
        "orientation": axis,
        "text_center": list(draft["world_text"]) if draft.get("world_text") else None,
        "def_pt": list(draft["world_def"]) if draft.get("world_def") else None,
        "layer_leaf": str(source_object.get("layer_name") or "").rsplit("$", 1)[-1],
        "handle": handle,
        "chain_id": f"native:{handle}",
        "chain_role": "single",
        "source_record_id": record_id,
        "occurrence_id": occurrence_id,
        "evidence_refs": compact_refs(record_id, occurrence_id),
        "subtype": str(payload.get("subtype") or ""),
        "dxf": str(source_object.get("dxf") or ""),
    }
    if scale:
        record["model_scale_ratio"] = scale["scale_ratio"]
        record["detail_scale"] = scale["detail_scale"]
        record["scale_basis"] = scale["scale_basis"]
    return record


def _length_matches(length: float, value: float) -> bool:
    return abs(length - abs(value)) <= max(LENGTH_TOL_MM, LENGTH_TOL_RATIO * abs(value))


def _in_view(
    text: tuple[float, float] | None,
    start: tuple[float, float],
    end: tuple[float, float],
    view_bbox: tuple[float, float, float, float],
) -> bool:
    if text is not None and point_in_bbox(text[0], text[1], view_bbox):
        return True
    mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    return point_in_bbox(mid[0], mid[1], view_bbox)


def _xy(point: Sequence[float]) -> tuple[float, float]:
    return float(point[0]), float(point[1])


def _as_bbox(value: Any) -> tuple[float, float, float, float] | None:
    from cdm_ir.spatial.axis_geometry import bbox

    return bbox(value)


def _finite_positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _layer_name(layer: Any) -> str:
    if isinstance(layer, Mapping):
        return str(layer.get("name") or "")
    return str(layer or "")
