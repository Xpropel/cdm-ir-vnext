"""表格区与说明段落：几何闸门，不读图层名，不依赖 LLM。

表格 = 短字在行列上形成矩阵。说明 = 长句且多行左对齐成段。
这两类字保留给下游，但禁止配伴生路径。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.spatial.annotation_kinds import (
    is_note_like_text,
    is_region_protected_kind,
)


MIN_TABLE_ROWS = 2
MIN_TABLE_COLS = 2
MIN_TABLE_CELLS = 4
NOTE_ALIGN_TOL_RATIO = 1.5
NOTE_GAP_RATIO = 1.8


def cluster_positions(values: Sequence[float], tolerance: float) -> list[list[int]]:
    ordered = sorted(range(len(values)), key=lambda index: values[index])
    if not ordered:
        return []
    groups: list[list[int]] = [[ordered[0]]]
    for index in ordered[1:]:
        if values[index] - values[groups[-1][-1]] <= tolerance:
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def detect_table_regions(
    texts: Sequence[Mapping[str, Any]],
    lattice_boxes: Sequence[Sequence[float]] | None = None,
) -> list[dict[str, Any]]:
    """Table gate: prefer line-first lattice boxes; else short-word ranks."""

    if lattice_boxes:
        return [
            {
                "kind": "table",
                "bbox": [float(box[0]), float(box[1]), float(box[2]), float(box[3])],
                "row_count": 0,
                "col_count": 0,
                "cell_count": 0,
            }
            for box in lattice_boxes
            if box and len(box) >= 4
        ]

    candidates = [
        item
        for item in texts
        if not is_region_protected_kind(str(item.get("kind") or ""))
        and not item.get("region")
        and not is_note_like_text(str(item.get("value") or ""))
    ]
    if len(candidates) < MIN_TABLE_CELLS:
        return []
    heights = [max(_box_height(item), 1.0) for item in candidates]
    typical = sorted(heights)[len(heights) // 2]
    xs = [_center(item)[0] for item in candidates]
    ys = [_center(item)[1] for item in candidates]
    x_groups = cluster_positions(xs, typical * 0.8)
    y_groups = cluster_positions(ys, typical * 0.6)
    if len(x_groups) < MIN_TABLE_COLS or len(y_groups) < MIN_TABLE_ROWS:
        return []
    x_of = {index: group_index for group_index, group in enumerate(x_groups) for index in group}
    y_of = {index: group_index for group_index, group in enumerate(y_groups) for index in group}
    occupied = {(x_of[index], y_of[index]) for index in range(len(candidates))}
    if len(occupied) < MIN_TABLE_CELLS:
        return []
    used_x = {cell[0] for cell in occupied}
    used_y = {cell[1] for cell in occupied}
    if len(used_x) < MIN_TABLE_COLS or len(used_y) < MIN_TABLE_ROWS:
        return []
    boxes = [_as_bbox(item["bbox"]) for item in candidates]
    region = _union(boxes)
    pad = typical * 0.6
    return [
        {
            "kind": "table",
            "bbox": [
                region[0] - pad,
                region[1] - pad,
                region[2] + pad,
                region[3] + pad,
            ],
            "row_count": len(used_y),
            "col_count": len(used_x),
            "cell_count": len(occupied),
        }
    ]


def detect_note_regions(texts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    notes = [
        item
        for item in texts
        if not is_region_protected_kind(str(item.get("kind") or ""))
        and not item.get("region")
        and is_note_like_text(str(item.get("value") or ""))
    ]
    if not notes:
        return []
    notes = sorted(notes, key=lambda item: (-_center(item)[1], _center(item)[0]))
    clusters: list[list[Mapping[str, Any]]] = []
    for item in notes:
        placed = False
        for cluster in clusters:
            if _same_paragraph(cluster[-1], item):
                cluster.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])
    regions = []
    for cluster in clusters:
        boxes = [_as_bbox(item["bbox"]) for item in cluster]
        region = _union(boxes)
        regions.append(
            {
                "kind": "note",
                "bbox": list(region),
                "line_count": len(cluster),
            }
        )
    return regions


def assign_regions(
    texts: Sequence[Mapping[str, Any]],
    regions: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result = []
    for item in texts:
        record = dict(item)
        if record.get("region"):
            result.append(record)
            continue
        center = _center(record)
        hit = next(
            (
                region
                for region in regions
                if _point_in_bbox(center, region["bbox"])
            ),
            None,
        )
        if hit is not None and not is_region_protected_kind(str(record.get("kind") or "")):
            record["region"] = str(hit.get("kind") or "")
        result.append(record)
    return result


def _same_paragraph(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    a = _as_bbox(first["bbox"])
    b = _as_bbox(second["bbox"])
    height = max(_box_height(first), _box_height(second), 1.0)
    left_gap = abs(a[0] - b[0])
    if left_gap > height * NOTE_ALIGN_TOL_RATIO:
        return False
    gap = min(abs(a[1] - b[3]), abs(b[1] - a[3]))
    if gap > height * NOTE_GAP_RATIO:
        return False
    return abs(_center(first)[1] - _center(second)[1]) <= height * (NOTE_GAP_RATIO + 1.0)


def _center(item: Mapping[str, Any]) -> tuple[float, float]:
    center = item.get("center")
    if isinstance(center, Sequence) and len(center) >= 2:
        return float(center[0]), float(center[1])
    box = _as_bbox(item.get("bbox") or (0, 0, 0, 0))
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _box_height(item: Mapping[str, Any]) -> float:
    box = _as_bbox(item.get("bbox") or (0, 0, 0, 0))
    return max(box[3] - box[1], 1.0)


def _as_bbox(value: Any) -> tuple[float, float, float, float]:
    return (
        float(value[0]),
        float(value[1]),
        float(value[2]),
        float(value[3]),
    )


def _union(boxes: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _point_in_bbox(point: Sequence[float], box: Sequence[float]) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]
