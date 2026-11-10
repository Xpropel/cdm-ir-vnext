"""集中标注行栈：同层、行高一致、竖向相邻、左对齐或居中对齐。

配对单位是组，不是单字。原位短字、板心编号仍是单字组。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence


ROW_GAP_RATIO = 1.2
ALIGN_RATIO = 0.45


def attach_unpaired_stack_neighbors(annotations: Sequence[Any]) -> list[Any]:
    """已配路径的行栈吸收几何续行的未配字，共享同一条字端→对象端路径。

    配对仍按原字盒做，避免并盒抢走邻梁引线。未配字不得另找路径。
    """

    from cdm_ir.primitives.annotation_analyzer import Annotation

    items = list(annotations)
    absorbed: set[int] = set()
    updated: dict[int, Any] = {}
    bound_indexes = [
        index
        for index, item in enumerate(items)
        if getattr(item, "companion_path", None) is not None
    ]
    for guest_index, guest in enumerate(items):
        if guest.companion_path is not None:
            continue
        guest_mark = guest.mark if isinstance(guest.mark, Mapping) else None
        if guest_mark is None:
            continue
        host_index = _bound_stack_host(guest, guest_mark, bound_indexes, items, updated)
        if host_index is None:
            continue
        host = updated.get(host_index, items[host_index])
        merged_mark = _merge_stack_marks(host.mark, guest_mark)
        union = _union_boxes(host.text_bbox, guest.text_bbox)
        updated[host_index] = Annotation(
            mark=merged_mark,
            companion_path=host.companion_path,
            basis=host.basis,
            text_bbox=union,
            text_center=((union[0] + union[2]) / 2.0, (union[1] + union[3]) / 2.0),
            text_size=host.text_size,
            layer_leaf=host.layer_leaf,
            text_end=host.text_end,
            object_end=host.object_end,
            polarity=host.polarity,
            style=host.style,
            segment=host.segment,
            candidate_segments=host.candidate_segments,
        )
        absorbed.add(guest_index)
    return [
        updated.get(index, item)
        for index, item in enumerate(items)
        if index not in absorbed
    ]


def _bound_stack_host(
    guest: Any,
    guest_mark: Mapping[str, Any],
    bound_indexes: Sequence[int],
    items: Sequence[Any],
    updated: Mapping[int, Any],
) -> int | None:
    from cdm_ir.primitives import leaders

    for host_index in bound_indexes:
        host = updated.get(host_index, items[host_index])
        host_mark = host.mark if isinstance(host.mark, Mapping) else None
        if host_mark is None or host.companion_path is None:
            continue
        if not _continues_bound_stack(host_mark, guest_mark):
            continue
        union = _union_boxes(host.text_bbox, guest.text_bbox)
        pad = max(float(host.text_size), float(guest.text_size), 50.0) * 0.5
        if leaders.path_text_end_touches(host.companion_path, union, pad=pad):
            return host_index
    return None


def _continues_bound_stack(
    host: Mapping[str, Any],
    guest: Mapping[str, Any],
) -> bool:
    host_lines = list(host.get("lines") or [host])
    guest_lines = list(guest.get("lines") or [guest])
    for first in (*host_lines, host):
        for second in (*guest_lines, guest):
            if _stack_geometry(first, second, allow_cross_layer=True):
                return True
    return False


def _merge_stack_marks(
    host: Mapping[str, Any],
    guest: Mapping[str, Any],
) -> dict[str, Any]:
    combined = [
        *(host.get("lines") or [host]),
        *(guest.get("lines") or [guest]),
    ]
    combined.sort(key=lambda item: (-_center(item)[1], _center(item)[0]))
    return _group_record(combined)


def _union_boxes(
    first: Sequence[float],
    second: Sequence[float],
) -> tuple[float, float, float, float]:
    a = _as_bbox(first)
    b = _as_bbox(second)
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _stack_geometry(
    first: Mapping[str, Any],
    second: Mapping[str, Any],
    *,
    allow_cross_layer: bool,
) -> bool:
    if allow_cross_layer:
        if not _stackable_layers(first, second):
            return False
    elif _layer(first) != _layer(second):
        return False
    if _orientation(first) != _orientation(second):
        return False
    first_box = _as_bbox(first["bbox"])
    second_box = _as_bbox(second["bbox"])
    height = max(_line_height(first), _line_height(second), 1.0)
    if _orientation(first) == "v":
        return _vertical_text_stack(
            first_box,
            second_box,
            height,
            allow_bottom=allow_cross_layer and _layer(first) != _layer(second),
        )
    left_gap = abs(first_box[0] - second_box[0])
    center_gap = abs(_center(first)[0] - _center(second)[0])
    if min(left_gap, center_gap) > height * ALIGN_RATIO:
        return False
    gap = min(abs(first_box[1] - second_box[3]), abs(second_box[1] - first_box[3]))
    return gap <= height * ROW_GAP_RATIO


def group_annotation_rows(texts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """把可配对身份字收成行栈；输入应已去掉家具 / 表 / 说明。"""

    remaining = list(texts)
    remaining.sort(key=lambda item: (-_center(item)[1], _center(item)[0]))
    used: set[int] = set()
    groups: list[dict[str, Any]] = []
    for index, seed in enumerate(remaining):
        if index in used:
            continue
        stack = [seed]
        used.add(index)
        last = seed
        for other_index, other in enumerate(remaining):
            if other_index in used:
                continue
            if not _same_stack(last, other):
                continue
            stack.append(other)
            used.add(other_index)
            last = other
        groups.append(_group_record(stack))
    return groups


def _same_stack(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    return _stack_geometry(first, second, allow_cross_layer=False)


def _vertical_text_stack(
    first: Sequence[float],
    second: Sequence[float],
    height: float,
    *,
    allow_bottom: bool = False,
) -> bool:
    top_gap = abs(first[3] - second[3])
    mid_gap = abs(((first[1] + first[3]) / 2.0) - ((second[1] + second[3]) / 2.0))
    align_gap = min(top_gap, mid_gap)
    if allow_bottom:
        align_gap = min(align_gap, abs(first[1] - second[1]))
    if align_gap > height * ALIGN_RATIO:
        return False
    gap = min(abs(first[0] - second[2]), abs(second[0] - first[2]))
    return gap <= height * ROW_GAP_RATIO


def _group_record(lines: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    boxes = [_as_bbox(item["bbox"]) for item in lines]
    union = (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )
    values = [str(item.get("value") or "") for item in lines]
    kinds = [str(item.get("kind") or "other") for item in lines]
    kind = kinds[0]
    if "member_mark" in kinds:
        kind = "member_mark"
    elif "rebar_note" in kinds:
        kind = "rebar_note"
    return {
        "role": "row_stack" if len(lines) > 1 else "singleton",
        "kind": kind,
        "value": " | ".join(values),
        "lines": [dict(item) for item in lines],
        "bbox": list(union),
        "center": ((union[0] + union[2]) / 2.0, (union[1] + union[3]) / 2.0),
        "height": _line_height(lines[0]),
        "line_height": _line_height(lines[0]),
        "layer_name": lines[0].get("layer_name"),
        "rotation": lines[0].get("rotation"),
        "source_record_id": lines[0].get("source_record_id"),
        "occurrence_id": lines[0].get("occurrence_id"),
        "cad_object_ref": lines[0].get("cad_object_ref"),
    }


def _orientation(item: Mapping[str, Any]) -> str:
    box = _as_bbox(item.get("bbox") or (0, 0, 1, 1))
    width = max(box[2] - box[0], 1.0)
    tall = max(box[3] - box[1], 1.0)
    return "v" if tall > width * 1.6 else "h"


def _line_height(item: Mapping[str, Any]) -> float:
    height = item.get("height") or item.get("line_height")
    try:
        if height is not None and float(height) > 1.0:
            return float(height)
    except (TypeError, ValueError):
        pass
    box = _as_bbox(item.get("bbox") or (0, 0, 1, 1))
    return min(max(box[2] - box[0], 1.0), max(box[3] - box[1], 1.0))


def _layer(item: Mapping[str, Any]) -> str:
    return str(item.get("layer_name") or "").rsplit("$", 1)[-1]


def _stackable_layers(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """同行栈：同层，或都是文字层（梁号 TEXT 与箍筋 REIN-TEXT 共一引线）。"""

    left = _layer(first)
    right = _layer(second)
    if left == right:
        return True
    return _text_layer_leaf(left) and _text_layer_leaf(right)


def _text_layer_leaf(leaf: str) -> bool:
    upper = str(leaf or "").upper()
    return any(token in upper for token in ("TEXT", "号", "文字"))


def _center(item: Mapping[str, Any]) -> tuple[float, float]:
    center = item.get("center")
    if isinstance(center, Sequence) and len(center) >= 2:
        return float(center[0]), float(center[1])
    box = _as_bbox(item.get("bbox") or (0, 0, 0, 0))
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _as_bbox(value: Any) -> tuple[float, float, float, float]:
    return (
        float(value[0]),
        float(value[1]),
        float(value[2]),
        float(value[3]),
    )
