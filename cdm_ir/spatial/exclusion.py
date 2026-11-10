"""Claimed rectangles are subtracted from later channels.

An extractor publishes axis-aligned paper rectangles. Later extractors
drop objects whose center falls inside. Pad is 宜 — slightly larger than
the proven box so spilled grid rules are gone too.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from cdm_ir.spatial.sheet_regions.geometry import center, point_in_box

REGION_PAD_MM = 3.0


def pad_box(
    box: Sequence[float],
    pad: float = REGION_PAD_MM,
    clip: Sequence[float] | None = None,
) -> list[float]:
    """Grow a rectangle by ``pad`` mm, then clip to the sheet if given."""

    x0, y0, x1, y1 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    out = [x0 - pad, y0 - pad, x1 + pad, y1 + pad]
    if clip is not None and len(clip) >= 4:
        out = [
            max(float(clip[0]), out[0]),
            max(float(clip[1]), out[1]),
            min(float(clip[2]), out[2]),
            min(float(clip[3]), out[3]),
        ]
    if out[2] <= out[0] or out[3] <= out[1]:
        return [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]
    return [round(value, 1) for value in out]


def object_in_regions(
    box: Sequence[float] | None,
    regions: Sequence[Sequence[float]],
) -> bool:
    if not box or len(box) < 4 or not regions:
        return False
    xy = center(box)
    return any(len(region) >= 4 and point_in_box(xy, region) for region in regions)


def subtract_entities(
    entities: Sequence[Mapping],
    regions: Sequence[Sequence[float]],
    *,
    bbox_key: str = "bbox_sheet_mm",
) -> list[dict]:
    """Drop objects whose center sits in a claimed rectangle."""

    if not regions:
        return [dict(item) for item in entities]
    return [
        dict(item)
        for item in entities
        if not object_in_regions(item.get(bbox_key), regions)
    ]


def claimed_boxes(records: Sequence[Mapping], key: str = "bbox") -> list[list[float]]:
    boxes: list[list[float]] = []
    for item in records:
        box = item.get(key) if isinstance(item, Mapping) else item
        if box and len(box) >= 4:
            boxes.append([float(box[0]), float(box[1]), float(box[2]), float(box[3])])
    return boxes
