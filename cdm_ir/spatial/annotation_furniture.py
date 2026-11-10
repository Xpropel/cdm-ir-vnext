"""跨页图签家具：同一字面落在同一相对位置，就是图框家具。

不看图层名。换院也成立。家具不参与配对，不进标注计数。
图框外的图签栏字、幅面字、空图章 INSERT、图框接缝折线也是家具。
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Mapping, Sequence


REL_QUANTUM = 0.01
#: 图签栏字段名。字面是图框语法，不是某院图层。
_TITLE_FIELD_RE = re.compile(
    r"^(?:设计单位|设计日期|法定代表人|技术总负责人|项目总负责人|"
    r"注册建筑师|注册结构师|项目设计号|施工图设计|工程编号)"
)
_PAPER_SIZE_RE = re.compile(r"^A[0-4](?:\s*\+\s*\d/\d)?$")
#: 图框外的楼号大字，不是构件编号。
_SHEET_MARK_RE = re.compile(r"^[A-Z]-\d+#$")
EMPTY_TITLE_STAMP_NAMES = frozenset({"QM"})


def relative_position(
    center: Sequence[float],
    view_bbox: Sequence[float],
) -> tuple[float, float] | None:
    width = float(view_bbox[2]) - float(view_bbox[0])
    height = float(view_bbox[3]) - float(view_bbox[1])
    if width <= 1.0 or height <= 1.0:
        return None
    return (
        (float(center[0]) - float(view_bbox[0])) / width,
        (float(center[1]) - float(view_bbox[1])) / height,
    )


def quantize_relative(position: Sequence[float]) -> tuple[float, float]:
    return (
        round(round(float(position[0]) / REL_QUANTUM) * REL_QUANTUM, 2),
        round(round(float(position[1]) / REL_QUANTUM) * REL_QUANTUM, 2),
    )


def furniture_key(value: str, rel: Sequence[float]) -> tuple[str, float, float]:
    quantized = quantize_relative(rel)
    return (str(value), quantized[0], quantized[1])


def furniture_min_pages(sheet_count: int) -> int:
    """大多数页。页太少则要求全页，避免两页偶然重复被当成家具。"""

    if sheet_count < 2:
        return sheet_count + 1
    if sheet_count < 4:
        return sheet_count
    return max(3, (sheet_count * 3 + 4) // 5)


def lock_frame_furniture(
    sheets: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """``sheets`` 每项含 drawing_number 与 texts（已带 value / rel）。"""

    page_count = len(sheets)
    minimum = furniture_min_pages(page_count)
    hits: dict[tuple[str, float, float], set[str]] = defaultdict(set)
    for sheet in sheets:
        drawing = str(sheet.get("drawing_number") or "")
        seen: set[tuple[str, float, float]] = set()
        for item in sheet.get("texts") or []:
            rel = item.get("rel")
            value = str(item.get("value") or "")
            if not value or not isinstance(rel, Sequence) or len(rel) < 2:
                continue
            key = furniture_key(value, rel)
            if key in seen:
                continue
            seen.add(key)
            hits[key].add(drawing)
    items = []
    keys: set[tuple[str, float, float]] = set()
    for key, drawings in sorted(hits.items(), key=lambda pair: (-len(pair[1]), pair[0][0])):
        if len(drawings) < minimum:
            continue
        keys.add(key)
        items.append(
            {
                "value": key[0],
                "rel": [key[1], key[2]],
                "page_count": len(drawings),
                "drawing_numbers": sorted(drawings),
            }
        )
    return {
        "min_pages": minimum,
        "sheet_count": page_count,
        "item_count": len(items),
        "items": items,
        "keys": keys,
    }


def is_frame_furniture(
    item: Mapping[str, Any],
    lock: Mapping[str, Any] | None,
) -> bool:
    if not lock:
        return False
    keys = lock.get("keys") or set()
    rel = item.get("rel")
    value = str(item.get("value") or "")
    if not value or not isinstance(rel, Sequence) or len(rel) < 2:
        return False
    return furniture_key(value, rel) in keys


def is_title_field_text(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(text) and _TITLE_FIELD_RE.match(text) is not None


def is_paper_size_text(value: Any) -> bool:
    text = str(value or "").strip().replace(" ", "")
    return bool(text) and _PAPER_SIZE_RE.match(text) is not None


def is_sheet_mark_text(value: Any) -> bool:
    text = str(value or "").strip().replace(" ", "")
    return bool(text) and _SHEET_MARK_RE.match(text) is not None


def boxes_overlap(
    left: Sequence[float],
    right: Sequence[float],
    *,
    pad: float = 0.0,
) -> bool:
    if (
        not isinstance(left, Sequence)
        or not isinstance(right, Sequence)
        or len(left) < 4
        or len(right) < 4
    ):
        return False
    return not (
        float(left[2]) + pad < float(right[0])
        or float(right[2]) + pad < float(left[0])
        or float(left[3]) + pad < float(right[1])
        or float(right[3]) + pad < float(left[1])
    )


def lock_values(lock: Mapping[str, Any] | None) -> set[str]:
    if not lock:
        return set()
    values = {str(item.get("value") or "") for item in lock.get("items") or ()}
    keys = lock.get("keys") or set()
    values.update(str(key[0]) for key in keys if isinstance(key, Sequence) and key)
    return {item for item in values if item}


def center_in_any_box(
    point: Sequence[float],
    boxes: Sequence[Sequence[float]],
) -> bool:
    if not isinstance(point, Sequence) or len(point) < 2:
        return False
    x, y = float(point[0]), float(point[1])
    for box in boxes:
        if (
            isinstance(box, Sequence)
            and len(box) >= 4
            and float(box[0]) <= x <= float(box[2])
            and float(box[1]) <= y <= float(box[3])
        ):
            return True
    return False


def shares_sheet_edge(
    box: Sequence[float],
    sheets: Sequence[Sequence[float]],
    *,
    tol: float = 2.0,
) -> bool:
    """折线框贴在两张图框的接缝上：图框齐眉，不是平面轮廓。"""

    if not isinstance(box, Sequence) or len(box) < 4:
        return False
    left, bottom, right, top = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    for sheet in sheets:
        if not isinstance(sheet, Sequence) or len(sheet) < 4:
            continue
        sx0, sy0, sx1, sy1 = (
            float(sheet[0]),
            float(sheet[1]),
            float(sheet[2]),
            float(sheet[3]),
        )
        on_left = abs(left - sx0) <= tol and abs(right - sx0) > 10.0
        on_bottom = abs(bottom - sy0) <= tol or abs(top - sy0) <= tol
        on_top = abs(bottom - sy1) <= tol or abs(top - sy1) <= tol
        if on_left and (on_bottom or on_top):
            return True
    return False
