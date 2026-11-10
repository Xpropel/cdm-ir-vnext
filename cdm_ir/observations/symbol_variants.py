"""图例图形变体目录：页角样品 + 平面重复，不是 empty/filled 二元开关。

制图约定：有图例时，样品落在图幅左下或右下，旁边堆解释文字；
同一页上被图例代表的图形会大量原样重复。目录由「页角样品」命名，
由「平面重复」确认，特征签名只描述图形差，不写某张图的图层或编号。
"""

from __future__ import annotations

import math
from collections.abc import Mapping as MappingABC
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Iterator, Mapping, Sequence

RULE_ID = "legend_variants"

VariantSignature = frozenset[str]

ASPECT_SQUARE = 0.85
FILL_CORNER_RATIO = (0.25, 0.75)
FILL_FULL_RATIO = 0.85
KERNEL_RATIO = 0.30
DISTANCE_MULTIPLIER = 15.0
DISTANCE_MIN = 500.0
DISTANCE_MAX = 8000.0
DEFAULT_AXIS_TOL = 400.0
CORNER_FRACTION = 0.30
CORNER_REACH_IN_SYMBOLS = 20.0
CORNER_REACH_MIN = 8000.0
CORNER_REACH_MAX = 20000.0
MIN_CORNER_TEXTS = 2
MIN_PLAN_REPEAT = 2


@dataclass(frozen=True)
class Catalog(MappingABC):
    """签名 → 图例文字候选的双射。建不成时调用方拿到 None，不猜。"""

    entries: Mapping[VariantSignature, Mapping[str, Any]]

    def __getitem__(self, key: VariantSignature) -> Mapping[str, Any]:
        return self.entries[key]

    def __iter__(self) -> Iterator[VariantSignature]:
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)


def host_key(host: Mapping[str, Any]) -> Any:
    occurrence = host.get("occurrence") or {}
    path = occurrence.get("occurrence_path")
    if path:
        return str(path)
    return id(host)


def mark_characteristic_size(mark: Mapping[str, Any]) -> float:
    """字高优先，否则文字框短边。"""

    height = mark.get("height") or mark.get("text_height")
    try:
        if height is not None and float(height) > 1.0:
            return float(height)
    except (TypeError, ValueError):
        pass
    bbox = mark.get("bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        short = min(
            abs(float(bbox[2]) - float(bbox[0])),
            abs(float(bbox[3]) - float(bbox[1])),
        )
        if short > 1.0:
            return short
    return DISTANCE_MIN / DISTANCE_MULTIPLIER


def legend_max_distance(
    marks: Sequence[Mapping[str, Any]],
    *,
    multiplier: float = DISTANCE_MULTIPLIER,
    minimum: float = DISTANCE_MIN,
    maximum: float = DISTANCE_MAX,
) -> float:
    sizes = [mark_characteristic_size(mark) for mark in marks]
    if not sizes:
        return minimum
    return min(maximum, max(minimum, multiplier * max(sizes)))


def signature_basis(signature: VariantSignature) -> str:
    if not signature:
        return "legend_symbol_variant"
    return "legend_symbol_variant:" + ":".join(sorted(signature))


def legend_mark_indices(
    marks: Sequence[Mapping[str, Any]],
    *,
    axis_tol: float = DEFAULT_AXIS_TOL,
) -> set[int]:
    """竖列（x 对齐）或横行（y 对齐）、至少两个不同编号值 → 图例/表，不是平面逐对象标记。"""

    if len(marks) < 2:
        return set()
    drop: set[int] = set()
    for index, item in enumerate(marks):
        center = item.get("center") or ()
        if len(center) < 2:
            continue
        column = [
            other
            for other, candidate in enumerate(marks)
            if len(candidate.get("center") or ()) >= 2
            and abs(float(candidate["center"][0]) - float(center[0])) <= axis_tol
        ]
        column_values = {str(marks[other]["value"]).upper() for other in column}
        if len(column) >= 2 and len(column_values) >= 2:
            drop.update(column)
        row = [
            other
            for other, candidate in enumerate(marks)
            if len(candidate.get("center") or ()) >= 2
            and abs(float(candidate["center"][1]) - float(center[1])) <= axis_tol
        ]
        row_values = {str(marks[other]["value"]).upper() for other in row}
        if len(row) >= 2 and len(row_values) >= 2:
            drop.update(row)
    return drop


def split_legend_and_plan_marks(
    marks: Sequence[Mapping[str, Any]],
    *,
    axis_tol: float = DEFAULT_AXIS_TOL,
    view_bbox: Sequence[float] | None = None,
    hosts: Sequence[Mapping[str, Any]] | None = None,
    all_texts: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if view_bbox is not None and hosts:
        selected = select_legend_corner(
            view_bbox,
            all_texts if all_texts is not None else marks,
            hosts,
        )
        if selected is not None:
            _name, window = selected
            legend = [
                dict(item)
                for item in marks
                if _center_in_window(_item_center(item), window)
            ]
            if legend:
                plan = [
                    dict(item)
                    for item in marks
                    if not _center_in_window(_item_center(item), window)
                ]
                return legend, plan
    drop = legend_mark_indices(marks, axis_tol=axis_tol)
    legend = [dict(item) for index, item in enumerate(marks) if index in drop]
    plan = [dict(item) for index, item in enumerate(marks) if index not in drop]
    return legend, plan


def sheet_corner_windows(
    view_bbox: Sequence[float],
    hosts: Sequence[Mapping[str, Any]] = (),
    *,
    fraction: float = CORNER_FRACTION,
) -> dict[str, tuple[float, float, float, float]]:
    """图幅左下 / 右下窗口。窗口随符号尺度封顶，避免大图把平面桩吃进页角。"""

    x0, y0, x1, y1 = (
        float(view_bbox[0]),
        float(view_bbox[1]),
        float(view_bbox[2]),
        float(view_bbox[3]),
    )
    width = max(x1 - x0, 1.0)
    height = max(y1 - y0, 1.0)
    sizes = [_host_short_side(host) for host in hosts]
    sizes = [size for size in sizes if size > 1.0]
    if sizes:
        sizes.sort()
        median = sizes[len(sizes) // 2]
        reach_cap = min(
            CORNER_REACH_MAX,
            max(CORNER_REACH_MIN, CORNER_REACH_IN_SYMBOLS * median),
        )
    else:
        reach_cap = CORNER_REACH_MAX
    reach_x = min(width * fraction, reach_cap)
    reach_y = min(height * fraction, reach_cap)
    return {
        "sw": (x0, y0, x0 + reach_x, y0 + reach_y),
        "se": (x1 - reach_x, y0, x1, y0 + reach_y),
    }


def select_legend_corner(
    view_bbox: Sequence[float],
    texts: Sequence[Mapping[str, Any]],
    hosts: Sequence[Mapping[str, Any]],
    *,
    fraction: float = CORNER_FRACTION,
) -> tuple[str, tuple[float, float, float, float]] | None:
    """有图例时必在左下或右下：解释文字成簇，旁边有代表元素。

    图签也在右下、也有字，但没有这类代表元素，不会入选。
    """

    best: tuple[str, tuple[float, float, float, float]] | None = None
    best_score: tuple[int, int] | None = None
    for name, window in sheet_corner_windows(
        view_bbox, hosts, fraction=fraction
    ).items():
        text_count = sum(
            1
            for item in texts
            if _center_in_window(_item_center(item), window)
        )
        host_count = sum(
            1
            for host in hosts
            if _center_in_window(_host_center(host), window)
        )
        if text_count < MIN_CORNER_TEXTS or host_count < 1:
            continue
        score = (text_count, host_count)
        if best is None or best_score is None or score > best_score:
            best = (name, window)
            best_score = score
    return best


def repeating_signatures(
    hosts: Sequence[Mapping[str, Any]],
    neighborhoods: Mapping[Any, Sequence[Mapping[str, Any]]],
    *,
    exclude_keys: Sequence[Any] = (),
    minimum: int = MIN_PLAN_REPEAT,
) -> set[VariantSignature]:
    """平面上大量原样重复的签名，才是图例正在代表的那一类元素。"""

    blocked = set(exclude_keys)
    counts: dict[VariantSignature, int] = {}
    for host in hosts:
        if host_key(host) in blocked:
            continue
        signature = extract_signature(host, _neighborhood_of(host, neighborhoods))
        counts[signature] = counts.get(signature, 0) + 1
    return {signature for signature, count in counts.items() if count >= minimum}


def collect_host_neighborhood(
    host: Mapping[str, Any],
    entities: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """同父 INSERT 子实体 ∪ 中心落在轮廓 bbox 内的实体。"""

    bbox = _host_bbox(host)
    parent = _parent_path(host)
    result: list[dict[str, Any]] = []
    seen: set[int] = set()
    for entity in entities:
        entity_id = id(entity)
        if entity_id in seen:
            continue
        same_parent = bool(parent) and _parent_path(entity) == parent
        center = _entity_center(entity)
        in_bbox = center is not None and _point_in_bbox(center, bbox)
        if not (same_parent or in_bbox):
            continue
        seen.add(entity_id)
        result.append(dict(entity))
    return result


def extract_signature(
    host: Mapping[str, Any],
    neighborhood: Sequence[Mapping[str, Any]],
) -> VariantSignature:
    bbox = _host_bbox(host)
    center = _host_center(host)
    width = max(bbox[2] - bbox[0], 0.0)
    height = max(bbox[3] - bbox[1], 0.0)
    short = min(width, height)
    long = max(width, height)
    side = long if long > 1e-9 else 1.0
    tags: set[str] = set()

    circular = _host_is_circle(host, neighborhood, center, long)
    if circular:
        tags.add("shape:circle")
    elif long > 1e-9 and short / long > ASPECT_SQUARE:
        tags.add("shape:square")

    solids = [
        entity
        for entity in neighborhood
        if _is_solid_hatch(entity) and _solid_touches_contour(entity, bbox)
    ]
    if not solids:
        tags.add("fill:none")
    else:
        if any(solid_is_corner_fill(entity, bbox, side) for entity in solids):
            tags.add("fill:corner")
        if any(solid_is_full_fill(entity, bbox, short) for entity in solids):
            tags.add("fill:full")

    if _has_crosshair(neighborhood, center, side):
        tags.add("mark:crosshair")
    return frozenset(tags)


def build_legend_catalog(
    legend_marks: Sequence[Mapping[str, Any]],
    hosts: Sequence[Mapping[str, Any]],
    neighborhoods: Mapping[Any, Sequence[Mapping[str, Any]]],
    *,
    max_distance: float,
) -> Catalog | None:
    return _catalog_from_mark_host_pairs(
        legend_marks,
        hosts,
        neighborhoods,
        max_distance=max_distance,
    )


def build_legend_catalog_from_sheet(
    view_bbox: Sequence[float],
    marks: Sequence[Mapping[str, Any]],
    hosts: Sequence[Mapping[str, Any]],
    neighborhoods: Mapping[Any, Sequence[Mapping[str, Any]]],
    *,
    all_texts: Sequence[Mapping[str, Any]] | None = None,
    max_distance: float | None = None,
    min_plan_repeat: int = MIN_PLAN_REPEAT,
) -> Catalog | None:
    """页角样品命名，平面重复确认。建不成目录时返回 None，不猜。"""

    if not marks or not hosts:
        return None
    selected = select_legend_corner(
        view_bbox,
        all_texts if all_texts is not None else marks,
        hosts,
    )
    if selected is None:
        return None
    _name, window = selected
    corner_marks = [
        mark for mark in marks if _center_in_window(_item_center(mark), window)
    ]
    corner_hosts = [
        host for host in hosts if _center_in_window(_host_center(host), window)
    ]
    if not corner_marks or not corner_hosts:
        return None
    plan_hosts = [
        host for host in hosts if not _center_in_window(_host_center(host), window)
    ]
    if not plan_hosts:
        return None
    repeating = repeating_signatures(
        plan_hosts,
        neighborhoods,
        minimum=min_plan_repeat,
    )
    if not repeating:
        repeating = repeating_signatures(
            plan_hosts,
            neighborhoods,
            minimum=1,
        )
    distance = (
        float(max_distance)
        if max_distance is not None
        else legend_max_distance(corner_marks)
    )
    catalog = _catalog_from_mark_host_pairs(
        corner_marks,
        corner_hosts,
        neighborhoods,
        max_distance=distance,
    )
    if catalog is None:
        return None
    if not any(signature in repeating for signature in catalog):
        return None
    return catalog


def _catalog_from_mark_host_pairs(
    legend_marks: Sequence[Mapping[str, Any]],
    hosts: Sequence[Mapping[str, Any]],
    neighborhoods: Mapping[Any, Sequence[Mapping[str, Any]]],
    *,
    max_distance: float,
) -> Catalog | None:
    if not legend_marks or not hosts:
        return None
    used: set[Any] = set()
    pairs: list[tuple[Mapping[str, Any], VariantSignature]] = []
    for mark in legend_marks:
        center = mark.get("center") or ()
        if len(center) < 2:
            return None
        nearest = _nearest_unused_host(center, hosts, used, max_distance)
        if nearest is None:
            return None
        used.add(host_key(nearest))
        signature = extract_signature(nearest, _neighborhood_of(nearest, neighborhoods))
        pairs.append((mark, signature))

    values = [str(mark["value"]).upper() for mark, _signature in pairs]
    signatures = [signature for _mark, signature in pairs]
    if len(set(values)) != len(values):
        return None
    if len(set(signatures)) != len(signatures):
        return None
    if len(values) != len(signatures):
        return None
    entries = {
        signature: _mark_candidate(mark, signature) for mark, signature in pairs
    }
    return Catalog(MappingProxyType(entries))


def assign_hosts(
    hosts: Sequence[Mapping[str, Any]],
    catalog: Catalog,
    neighborhoods: Mapping[Any, Sequence[Mapping[str, Any]]],
) -> dict[Any, dict[str, Any]]:
    assigned: dict[Any, dict[str, Any]] = {}
    for host in hosts:
        signature = extract_signature(host, _neighborhood_of(host, neighborhoods))
        hit = catalog.get(signature)
        if hit is None:
            continue
        candidate = dict(hit)
        extra_refs = [
            ref
            for entity in _neighborhood_of(host, neighborhoods)
            for ref in entity.get("evidence_refs") or []
            if ref
        ]
        candidate["evidence_refs"] = list(
            dict.fromkeys([*(candidate.get("evidence_refs") or []), *extra_refs])
        )
        assigned[host_key(host)] = candidate
    return assigned


def solid_is_corner_fill(
    entity: Mapping[str, Any],
    contour_bbox: Sequence[float],
    side: float,
) -> bool:
    bbox = _entity_bbox(entity)
    if bbox is None or side <= 1e-9:
        return False
    size = max(bbox[2] - bbox[0], bbox[3] - bbox[1])
    low, high = FILL_CORNER_RATIO
    if not (low * side <= size <= high * side):
        return False
    center = _entity_center(entity)
    if center is None:
        return False
    return _in_quadrant_outside_kernel(center, contour_bbox, side)


def solid_is_full_fill(
    entity: Mapping[str, Any],
    contour_bbox: Sequence[float],
    short_side: float,
) -> bool:
    bbox = _entity_bbox(entity)
    if bbox is None or short_side <= 1e-9:
        return False
    if not _bboxes_touch(bbox, contour_bbox):
        return False
    overlap_w = max(
        0.0,
        min(bbox[2], contour_bbox[2]) - max(bbox[0], contour_bbox[0]),
    )
    overlap_h = max(
        0.0,
        min(bbox[3], contour_bbox[3]) - max(bbox[1], contour_bbox[1]),
    )
    coverage = min(overlap_w, overlap_h) / short_side
    span = min(bbox[2] - bbox[0], bbox[3] - bbox[1]) / short_side
    return coverage >= FILL_FULL_RATIO or span >= FILL_FULL_RATIO


def corner_fill_hit(
    host: Mapping[str, Any],
    neighborhood: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    bbox = _host_bbox(host)
    side = max(bbox[2] - bbox[0], bbox[3] - bbox[1])
    for entity in neighborhood:
        if not _is_solid_hatch(entity):
            continue
        if not solid_is_corner_fill(entity, bbox, side):
            continue
        return {
            "bbox": entity.get("bbox") or _entity_bbox(entity),
            "center": _entity_center(entity),
            "evidence_refs": list(entity.get("evidence_refs") or []),
        }
    return None


def _mark_candidate(
    mark: Mapping[str, Any],
    signature: VariantSignature,
) -> dict[str, Any]:
    refs = [
        ref
        for ref in (mark.get("source_record_id"), mark.get("occurrence_id"))
        if ref
    ]
    return {
        "value": mark["value"],
        "role": "pile_mark",
        "basis": signature_basis(signature),
        "confidence": 1.0,
        "evidence_refs": refs,
        "signature": signature,
    }


def _nearest_unused_host(
    center: Sequence[float],
    hosts: Sequence[Mapping[str, Any]],
    used: set[Any],
    max_distance: float,
) -> Mapping[str, Any] | None:
    best: Mapping[str, Any] | None = None
    best_key: tuple[float, str] | None = None
    for host in hosts:
        key = host_key(host)
        if key in used:
            continue
        host_center = host.get("center_source") or _host_center(host)
        if host_center is None:
            continue
        distance = math.hypot(
            float(center[0]) - float(host_center[0]),
            float(center[1]) - float(host_center[1]),
        )
        if distance > max_distance:
            continue
        rank = (distance, str(key))
        if best is None or best_key is None or rank < best_key:
            best = host
            best_key = rank
    return best


def _neighborhood_of(
    host: Mapping[str, Any],
    neighborhoods: Mapping[Any, Sequence[Mapping[str, Any]]],
) -> Sequence[Mapping[str, Any]]:
    key = host_key(host)
    if key in neighborhoods:
        return neighborhoods[key]
    host_id = id(host)
    if host_id in neighborhoods:
        return neighborhoods[host_id]
    return ()


def _host_bbox(host: Mapping[str, Any]) -> tuple[float, float, float, float]:
    bbox = host.get("source_bbox") or host.get("bbox")
    if not isinstance(bbox, Sequence) or len(bbox) < 4:
        raise ValueError("host requires source_bbox")
    return (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))


def _host_center(host: Mapping[str, Any]) -> tuple[float, float]:
    center = host.get("center_source") or host.get("center")
    if isinstance(center, Sequence) and len(center) >= 2:
        return (float(center[0]), float(center[1]))
    bbox = _host_bbox(host)
    return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)


def _host_short_side(host: Mapping[str, Any]) -> float:
    try:
        bbox = _host_bbox(host)
    except ValueError:
        return 0.0
    return min(max(bbox[2] - bbox[0], 0.0), max(bbox[3] - bbox[1], 0.0))


def _item_center(item: Mapping[str, Any]) -> tuple[float, float] | None:
    center = item.get("center") or item.get("center_source")
    if isinstance(center, Sequence) and len(center) >= 2:
        return (float(center[0]), float(center[1]))
    bbox = item.get("bbox") or item.get("source_bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        return (
            (float(bbox[0]) + float(bbox[2])) / 2.0,
            (float(bbox[1]) + float(bbox[3])) / 2.0,
        )
    return None


def _center_in_window(
    center: Sequence[float] | None,
    window: Sequence[float],
) -> bool:
    if center is None or len(center) < 2:
        return False
    return _point_in_bbox(center, window)


def _parent_path(item: Mapping[str, Any]) -> str:
    if item.get("parent"):
        return str(item["parent"])
    occurrence = item.get("occurrence") or {}
    path = str(
        occurrence.get("occurrence_path")
        or item.get("occurrence_path")
        or ""
    )
    if "/" in path:
        return path.rsplit("/", 1)[0]
    return path


def _entity_center(entity: Mapping[str, Any]) -> tuple[float, float] | None:
    center = entity.get("center") or entity.get("center_source")
    if isinstance(center, Sequence) and len(center) >= 2:
        return (float(center[0]), float(center[1]))
    bbox = _entity_bbox(entity)
    if bbox is None:
        start, end = _entity_segment(entity)
        if start is not None and end is not None:
            return ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        return None
    return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)


def _entity_bbox(entity: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    bbox = entity.get("bbox") or entity.get("source_bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        return (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    start, end = _entity_segment(entity)
    if start is None or end is None:
        radius = entity.get("radius")
        center = entity.get("center")
        if radius is not None and isinstance(center, Sequence) and len(center) >= 2:
            radius_value = float(radius)
            return (
                float(center[0]) - radius_value,
                float(center[1]) - radius_value,
                float(center[0]) + radius_value,
                float(center[1]) + radius_value,
            )
        return None
    return (
        min(start[0], end[0]),
        min(start[1], end[1]),
        max(start[0], end[0]),
        max(start[1], end[1]),
    )


def _entity_segment(
    entity: Mapping[str, Any],
) -> tuple[tuple[float, float], tuple[float, float]] | tuple[None, None]:
    start = entity.get("start")
    end = entity.get("end")
    if _point_like(start) and _point_like(end):
        return (
            (float(start[0]), float(start[1])),
            (float(end[0]), float(end[1])),
        )
    points = entity.get("points")
    if (
        isinstance(points, Sequence)
        and len(points) == 2
        and _point_like(points[0])
        and _point_like(points[1])
    ):
        return (
            (float(points[0][0]), float(points[0][1])),
            (float(points[1][0]), float(points[1][1])),
        )
    return (None, None)


def _is_solid_hatch(entity: Mapping[str, Any]) -> bool:
    dxf = str(entity.get("dxf") or "").upper()
    if dxf and dxf != "HATCH":
        return False
    name = str(
        entity.get("name") or entity.get("pattern") or entity.get("pattern_name") or ""
    ).upper()
    return name == "SOLID"


def _solid_touches_contour(
    entity: Mapping[str, Any],
    contour_bbox: Sequence[float],
) -> bool:
    bbox = _entity_bbox(entity)
    if bbox is None:
        return False
    return _bboxes_touch(bbox, contour_bbox)


def _bboxes_touch(first: Sequence[float], second: Sequence[float]) -> bool:
    return not (
        first[2] < second[0]
        or second[2] < first[0]
        or first[3] < second[1]
        or second[3] < first[1]
    )


def _in_quadrant_outside_kernel(
    point: Sequence[float],
    bbox: Sequence[float],
    side: float,
) -> bool:
    if not _point_in_bbox(point, bbox):
        return False
    mid_x = (bbox[0] + bbox[2]) / 2.0
    mid_y = (bbox[1] + bbox[3]) / 2.0
    half_kernel = 0.5 * KERNEL_RATIO * side
    dx = float(point[0]) - mid_x
    dy = float(point[1]) - mid_y
    if abs(dx) <= half_kernel or abs(dy) <= half_kernel:
        return False
    return True


def _host_is_circle(
    host: Mapping[str, Any],
    neighborhood: Sequence[Mapping[str, Any]],
    center: Sequence[float],
    long: float,
) -> bool:
    source = host.get("source_object") or {}
    if str(source.get("dxf") or host.get("dxf") or "").upper() == "CIRCLE":
        return True
    profile = host.get("profile") or {}
    if str(profile.get("kind") or "").lower() == "circle" or profile.get("diameter"):
        return True
    points = host.get("local_points") or host.get("points") or ()
    if _points_look_circular(points, center):
        return True
    for entity in neighborhood:
        if str(entity.get("dxf") or "").upper() != "CIRCLE":
            continue
        entity_center = _entity_center(entity)
        if entity_center is None:
            return True
        if long <= 1e-9:
            return True
        if math.hypot(
            entity_center[0] - float(center[0]),
            entity_center[1] - float(center[1]),
        ) <= 0.25 * long:
            return True
    return False


def _points_look_circular(points: Sequence[Any], center: Sequence[float]) -> bool:
    cleaned = [
        (float(point[0]), float(point[1]))
        for point in points
        if _point_like(point)
    ]
    if len(cleaned) < 8:
        return False
    radii = [
        math.hypot(point[0] - float(center[0]), point[1] - float(center[1]))
        for point in cleaned
    ]
    mean = sum(radii) / len(radii)
    if mean <= 1e-6:
        return False
    return max(abs(radius - mean) / mean for radius in radii) <= 0.08


def _has_crosshair(
    neighborhood: Sequence[Mapping[str, Any]],
    center: Sequence[float],
    side: float,
) -> bool:
    if side <= 1e-9:
        return False
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for entity in neighborhood:
        start, end = _entity_segment(entity)
        if start is None or end is None:
            continue
        length = math.hypot(end[0] - start[0], end[1] - start[1])
        if length < 0.2 * side or length > 1.5 * side:
            continue
        if _point_to_segment_distance(center, start, end) > 0.15 * side:
            continue
        segments.append((start, end))
    for index, first in enumerate(segments):
        for second in segments[index + 1 :]:
            if not _nearly_orthogonal(first, second):
                continue
            crossing = _line_intersection(first[0], first[1], second[0], second[1])
            if crossing is None:
                continue
            if math.hypot(
                crossing[0] - float(center[0]),
                crossing[1] - float(center[1]),
            ) <= 0.2 * side:
                return True
    return False


def _nearly_orthogonal(
    first: tuple[tuple[float, float], tuple[float, float]],
    second: tuple[tuple[float, float], tuple[float, float]],
) -> bool:
    d1 = (first[1][0] - first[0][0], first[1][1] - first[0][1])
    d2 = (second[1][0] - second[0][0], second[1][1] - second[0][1])
    n1 = math.hypot(*d1)
    n2 = math.hypot(*d2)
    if n1 <= 1e-9 or n2 <= 1e-9:
        return False
    return abs(d1[0] * d2[0] + d1[1] * d2[1]) / (n1 * n2) <= 0.25


def _line_intersection(
    a1: Sequence[float],
    a2: Sequence[float],
    b1: Sequence[float],
    b2: Sequence[float],
) -> tuple[float, float] | None:
    x1, y1 = float(a1[0]), float(a1[1])
    x2, y2 = float(a2[0]), float(a2[1])
    x3, y3 = float(b1[0]), float(b1[1])
    x4, y4 = float(b2[0]), float(b2[1])
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) <= 1e-9:
        return None
    px = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom
    py = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom
    return (px, py)


def _point_to_segment_distance(
    point: Sequence[float],
    start: Sequence[float],
    end: Sequence[float],
) -> float:
    px, py = float(point[0]), float(point[1])
    x1, y1 = float(start[0]), float(start[1])
    x2, y2 = float(end[0]), float(end[1])
    dx, dy = x2 - x1, y2 - y1
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _point_in_bbox(point: Sequence[float], bbox: Sequence[float]) -> bool:
    return (
        float(bbox[0]) <= float(point[0]) <= float(bbox[2])
        and float(bbox[1]) <= float(point[1]) <= float(bbox[3])
    )


def _point_like(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) >= 2
    )
