"""尺寸端短突：ISO 128 / GB/T 50001 的 45° 斜短划。

规则在图形，不在块名、图层、颜色。原生 DIMENSION 的显示块是
``dimension_graphics_block_ref`` → *D；短突是 *D 里那两枚 45° 笔画
INSERT。块名 ``_ArchTick`` 只是院内/软件方言，CAD-IR 缺几何时才作保底。

纸面长度 = 定义局部长 × |INSERT sx| / 出图比例。宜 2–3 mm，不是唯一门槛。
短突只互证，不代替跨度 ≈ 测量值，也不代替详图 P/D。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.block_census import insert_definition_ref

TICK_ANGLE_TOL_DEG = 3.0
TICK_LOCAL_LEN_MIN = 1.2
TICK_LOCAL_LEN_MAX = 2.5
TICK_PAPER_MM_MIN = 1.0
TICK_PAPER_MM_MAX = 3.5
ARCH_TICK_SUFFIX = "_ArchTick"
_NON_STROKE_DXF = frozenset({"", "BLOCK", "ENDBLK", "DICTIONARY"})


def is_arch_tick_name(name: str) -> bool:
    return str(name or "").endswith(ARCH_TICK_SUFFIX)


def graphics_block_ref(entity: Mapping[str, Any]) -> str:
    """DIMENSION → *D。CAD-IR 写 dimension_graphics_block_ref；definition_ref 常空。"""

    return str(
        entity.get("dimension_graphics_block_ref") or entity.get("definition_ref") or ""
    )


def paper_tick_mm(local_length: float, scale_x: float, sheet_denom: float) -> float | None:
    if local_length <= 0 or sheet_denom <= 0:
        return None
    return float(local_length) * abs(float(scale_x)) / float(sheet_denom)


def paper_symbol_ok(paper_mm: float | None) -> bool:
    if paper_mm is None or not math.isfinite(paper_mm):
        return False
    return TICK_PAPER_MM_MIN <= paper_mm <= TICK_PAPER_MM_MAX


def load_insert_payloads(records: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """handle → INSERT 插入点 / 缩放。纸面毫米要用 sx。"""

    result: dict[str, dict[str, Any]] = {}
    for record in records:
        payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
        if payload.get("kind") != "InsertPayload":
            continue
        handle = str(record.get("handle") or "")
        if not handle:
            continue
        scale = payload.get("scale") if isinstance(payload.get("scale"), Sequence) else ()
        scale_x = float(scale[0]) if scale else 1.0
        result[handle] = {
            "handle": handle,
            "insertion_point": payload.get("insertion_point"),
            "scale": list(scale) if scale else None,
            "scale_x": scale_x,
            "rotation": payload.get("rotation"),
        }
    return result


def tick_definition_map(
    objects: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """块定义 → 短突指纹。优先 45° 两顶点开多段线；几何读不到才认块名后缀。"""

    by_owner: dict[str, list[Mapping[str, Any]]] = {}
    for item in objects:
        owner = item.get("owner_ref")
        if owner:
            by_owner.setdefault(str(owner), []).append(item)
    result: dict[str, dict[str, Any]] = {}
    for item in objects:
        if item.get("object_type") != "block":
            continue
        source_id = str(item.get("source_id") or "")
        if not source_id:
            continue
        name = str(item.get("name") or "")
        if geometries is None:
            if is_arch_tick_name(name):
                result[source_id] = {"basis": "name_fallback"}
            continue
        stroke = _shape_tick(by_owner.get(source_id, ()), geometries)
        if stroke is not None:
            result[source_id] = {**stroke, "basis": "paper_stroke"}
            continue
        if _has_readable_polyline(by_owner.get(source_id, ()), geometries):
            continue
        if is_arch_tick_name(name):
            result[source_id] = {"basis": "name_fallback"}
    return result


def enrich_tick(
    tick: Mapping[str, Any],
    *,
    definition: str,
    definitions: Mapping[str, Mapping[str, Any]],
    insert_payloads: Mapping[str, Mapping[str, Any]] | None = None,
    sheet_denom: float | None = None,
) -> dict[str, Any]:
    record = dict(tick)
    metrics = definitions.get(definition) or {}
    record["tick_basis"] = metrics.get("basis")
    local = metrics.get("local_length")
    if local is not None:
        record["local_length"] = local
    payload = (insert_payloads or {}).get(str(tick.get("handle") or "")) or {}
    scale_x = payload.get("scale_x")
    if local is not None and scale_x is not None and sheet_denom:
        paper = paper_tick_mm(float(local), float(scale_x), float(sheet_denom))
        record["paper_mm"] = paper
        record["paper_symbol_ok"] = paper_symbol_ok(paper)
    return record


def _shape_tick(
    children: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    drawing = [
        child
        for child in children
        if str(child.get("dxf") or "") not in _NON_STROKE_DXF
    ]
    if any(str(child.get("dxf") or "") not in {"LWPOLYLINE", "POLYLINE", "POINT"} for child in drawing):
        return None
    strokes: list[dict[str, Any]] = []
    for child in drawing:
        if str(child.get("dxf") or "") not in {"LWPOLYLINE", "POLYLINE"}:
            continue
        metrics = _stroke_metrics(_polyline_points(child, geometries))
        if metrics is not None:
            strokes.append(metrics)
    if len(strokes) != 1:
        return None
    return strokes[0]


def _has_readable_polyline(
    children: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
) -> bool:
    return any(
        _polyline_points(child, geometries) is not None
        for child in children
        if str(child.get("dxf") or "") in {"LWPOLYLINE", "POLYLINE"}
    )


def _polyline_points(
    child: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
) -> Sequence[Any] | None:
    geometry = geometries.get(str(child.get("geometry_ref") or ""))
    if not isinstance(geometry, Mapping):
        return None
    data = geometry.get("data") if isinstance(geometry.get("data"), Mapping) else {}
    if data.get("closed"):
        return None
    points = data.get("points") or data.get("vertices") or ()
    if not isinstance(points, Sequence) or len(points) != 2:
        return None
    return points


def _stroke_metrics(points: Sequence[Any] | None) -> dict[str, Any] | None:
    if points is None or len(points) != 2:
        return None
    start, end = points[0], points[1]
    try:
        dx = float(end[0]) - float(start[0])
        dy = float(end[1]) - float(start[1])
    except (TypeError, ValueError, IndexError):
        return None
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return None
    if not (TICK_LOCAL_LEN_MIN <= length <= TICK_LOCAL_LEN_MAX):
        return None
    angle = abs(math.degrees(math.atan2(dy, dx))) % 90.0
    if abs(angle - 45.0) > TICK_ANGLE_TOL_DEG:
        return None
    return {"local_length": length, "angle_deg": math.degrees(math.atan2(dy, dx))}


__all__ = [
    "ARCH_TICK_SUFFIX",
    "enrich_tick",
    "graphics_block_ref",
    "insert_definition_ref",
    "is_arch_tick_name",
    "load_insert_payloads",
    "paper_symbol_ok",
    "paper_tick_mm",
    "tick_definition_map",
]
