"""TCH_DIMENSION2：位流铺成逐段区间，不再只吐一个总值。"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import is_point, point_in_bbox
from cdm_ir.spatial.dimension_evidence import compact_refs, record_id_for


def expand_tch_records(
    records: Sequence[Mapping[str, Any]],
    view_bbox: tuple[float, float, float, float],
    revision_key: str = "",
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in records:
        start = item.get("start")
        rotation = item.get("rotation")
        if not is_point(start) or rotation is None:
            continue
        if not point_in_bbox(float(start[0]), float(start[1]), view_bbox):
            continue
        values = [float(value) for value in item.get("values") or [] if _finite(value)]
        if not values:
            continue
        handle = str(item.get("handle") or "")
        axis = _orientation(float(rotation))
        cursor = (float(start[0]), float(start[1]))
        direction = (math.cos(float(rotation)), math.sin(float(rotation)))
        parts: list[dict[str, Any]] = []
        for value in values:
            nxt = (cursor[0] + value * direction[0], cursor[1] + value * direction[1])
            parts.append(
                _segment(
                    handle=handle,
                    revision_key=revision_key,
                    value=value,
                    start=cursor,
                    end=nxt,
                    rotation=float(rotation),
                    offset_mm=item.get("offset_mm"),
                    axis=axis,
                    role="part" if len(values) > 1 else "single",
                    values=values,
                )
            )
            cursor = nxt
        result.extend(parts)
        if len(values) > 1:
            result.append(
                _segment(
                    handle=handle,
                    revision_key=revision_key,
                    value=sum(values),
                    start=(float(start[0]), float(start[1])),
                    end=cursor,
                    rotation=float(rotation),
                    offset_mm=item.get("offset_mm"),
                    axis=axis,
                    role="total",
                    values=values,
                )
            )
    return result


def _segment(
    *,
    handle: str,
    revision_key: str,
    value: float,
    start: tuple[float, float],
    end: tuple[float, float],
    rotation: float,
    offset_mm: Any,
    axis: str,
    role: str,
    values: Sequence[float],
) -> dict[str, Any]:
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    record_id = record_id_for(revision_key, handle)
    return {
        "value": value,
        "values": list(values),
        "kind": "linear",
        "method": "tch_dimension2",
        "evidence_state": "evidenced_direct",
        "start": list(start),
        "end": list(end),
        "length": length,
        "orientation": axis,
        "rotation": rotation,
        "offset_mm": offset_mm,
        "handle": handle,
        "source_record_id": record_id or None,
        "chain_id": f"tch:{handle}",
        "chain_role": role,
        "evidence_refs": compact_refs(
            f"tch-dimension2:{handle}" if handle else None,
            record_id,
        ),
    }


def _orientation(rotation: float) -> str:
    return "h" if abs(math.cos(rotation)) >= abs(math.sin(rotation)) else "v"


def _finite(value: Any) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0
