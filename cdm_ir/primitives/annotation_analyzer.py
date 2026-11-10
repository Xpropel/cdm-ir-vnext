"""标注分析器：认出指示路径、分清头尾极性、只用对象端绑宿主。

图层名和 DXF 类型只是编码。禁止就近文字 / 就近对象回退。
短横是钩形画法的一种共识型，不是整页门槛。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Sequence

from cdm_ir.primitives import leaders
from cdm_ir.primitives.leaders import ViewLine

RULE_ID = "annotation_polarity"

POLARITY_START_IS_TEXT = "start_is_text"
POLARITY_END_IS_TEXT = "end_is_text"


@dataclass(frozen=True)
class AnnotationSegment:
    """一条已分清头尾的指示路径。"""

    path: ViewLine
    text_end: tuple[float, float]
    object_end: tuple[float, float]
    polarity: str
    style: str
    basis: str
    signature: str = ""


@dataclass(frozen=True)
class Annotation:
    """一条已拼好的标注：文字，以及可选的一对一伴生路径。"""

    mark: Any
    companion_path: ViewLine | None
    basis: str
    text_bbox: tuple[float, float, float, float]
    text_center: tuple[float, float]
    text_size: float
    layer_leaf: str = ""
    text_end: tuple[float, float] | None = None
    object_end: tuple[float, float] | None = None
    polarity: str | None = None
    style: str | None = None
    segment: AnnotationSegment | None = None
    candidate_segments: tuple[AnnotationSegment, ...] = ()


def resolve_polarity(
    path: ViewLine,
    text_bbox: Sequence[float],
    *,
    text_tol: float | None = None,
) -> AnnotationSegment:
    """只看几何：哪一端更贴字，哪一端就是对象端。"""

    box = _as_bbox(text_bbox)
    text_end = leaders.indicator_text_end(path, box)
    object_end = leaders.leader_object_anchor(path, box)
    polarity = (
        POLARITY_START_IS_TEXT if text_end == path.start else POLARITY_END_IS_TEXT
    )
    tol = _signature_tol(box, text_tol)
    signature = leaders.path_topology_signature(path, box, text_tol=tol)
    style = signature_style(signature)
    return AnnotationSegment(
        path=path,
        text_end=text_end,
        object_end=object_end,
        polarity=polarity,
        style=style,
        basis="path_end_polarity",
        signature=signature,
    )


def signature_style(signature: str) -> str:
    """拓扑签名落到画法族：钩（含贴字短横）或直引线。"""

    parts = str(signature).split(":")
    bar = bool(parts) and parts[-1] == "bar"
    try:
        vertices = int(parts[1])
    except (IndexError, ValueError):
        vertices = 2
    if bar or vertices >= 3:
        return "hook"
    return "straight"


def identify_annotation_segments(
    marks: Sequence[Any],
    paths: Sequence[ViewLine],
    *,
    text_bbox_fn: Callable[[Any], Sequence[float]],
    layer_fn: Callable[[Any], str],
    text_center_fn: Callable[[Any], Sequence[float]] | None = None,
    text_height_fn: Callable[[Any], float | None] | None = None,
    text_tol: float | None = None,
    path_layer_ok: Callable[[str], bool] | None = None,
) -> list[Annotation]:
    """先认近旁线段，再按本页重复的型配一字一路。

    短横是钩形加分 / 一种共识型，不是全局门槛。竖向直引线没有
    贴字短横时，只要同页多条重复出现，仍能一对一配对。
    """

    pair_items: list[tuple[int, tuple[float, float, float, float], str, list[ViewLine]]] = []
    assembled: dict[int, tuple[Any, tuple[float, float, float, float], tuple[float, float], float, str]] = {}
    item_tols: dict[int, float] = {}
    item_sizes: dict[int, float] = {}
    for mark in marks:
        bbox = _as_bbox(text_bbox_fn(mark))
        height = text_height_fn(mark) if text_height_fn is not None else _mapping_height(mark)
        size = leaders.text_characteristic_size(bbox, height)
        box_size = leaders.text_characteristic_size(bbox)
        window = (
            float(text_tol)
            if text_tol is not None
            else leaders.indicator_text_tol(max(size, box_size))
        )
        center = (
            _as_point(text_center_fn(mark))
            if text_center_fn is not None
            else ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)
        )
        layer_leaf = str(layer_fn(mark) or "")
        max_extent = leaders.indicator_max_extent(max(size, box_size))
        nearby = leaders.indicators_near_text(
            paths,
            bbox,
            text_tol=window,
            max_extent=max_extent,
        )
        search_tol = window
        touch_pad = size * 0.5
        if _door_window_text_layer(layer_leaf):
            search_tol = max(window, leaders.annotation_layer_text_tol(max(size, box_size)))
            band_pad = max(size, box_size) * 0.25
            pool = []
            for path in paths:
                if not _annotation_like_layer(path.layer_leaf):
                    continue
                if leaders.path_extent(path) > max_extent:
                    continue
                distance = leaders.leader_text_distance(path, bbox)
                if distance > search_tol:
                    continue
                if distance > window and not leaders.path_in_text_band(
                    path, bbox, pad=band_pad
                ):
                    continue
                pool.append(path)
            seed = list(pool)
            seed.extend(_exploded_leader_partners(seed, paths, max_extent=max_extent))
            nearby = list(seed)
            for index, first in enumerate(seed):
                for second in seed[index + 1 :]:
                    hooked = leaders.compose_shared_endpoint_leaders(first, second)
                    if hooked is not None:
                        nearby.append(hooked)
        else:
            nearby = _structure_nearby_paths(
                nearby,
                paths,
                bbox,
                max_extent=max_extent,
                touch_pad=touch_pad,
                path_layer_ok=path_layer_ok,
            )
        assembled[id(mark)] = (mark, bbox, center, size, layer_leaf)
        item_tols[id(mark)] = search_tol
        item_sizes[id(mark)] = size
        pair_items.append((id(mark), bbox, layer_leaf, nearby))
    ranked = rank_companion_segments(
        pair_items, text_tol=text_tol, item_tols=item_tols, item_sizes=item_sizes
    )
    companions = assign_companion_paths(
        ranked,
        {mark_id: bbox for mark_id, bbox, _layer, _leaders in pair_items},
        sizes=item_sizes,
    )
    annotations: list[Annotation] = []
    for mark, bbox, center, size, layer_leaf in assembled.values():
        candidates = tuple(ranked.get(id(mark), ()))
        path = companions.get(id(mark))
        segment = next((item for item in candidates if item.path is path), None)
        if segment is None and path is not None:
            segment = resolve_polarity(path, bbox, text_tol=item_tols[id(mark)])
        annotations.append(
            Annotation(
                mark=mark,
                companion_path=path,
                basis="companion_path" if path is not None else "unpaired",
                text_bbox=bbox,
                text_center=center,
                text_size=size,
                layer_leaf=layer_leaf,
                text_end=None if segment is None else segment.text_end,
                object_end=None if segment is None else segment.object_end,
                polarity=None if segment is None else segment.polarity,
                style=None if segment is None else segment.style,
                segment=segment,
                candidate_segments=candidates,
            )
        )
    return annotations


def pair_annotation_companions(
    items: Sequence[tuple[int, Sequence[float], str, Sequence[ViewLine]]],
    *,
    text_tol: float | None = None,
    item_tols: dict[int, float] | None = None,
) -> dict[int, ViewLine]:
    """按本页重复的拓扑型一对一配对；钩与直引线可并存。"""

    ranked = rank_companion_segments(items, text_tol=text_tol, item_tols=item_tols)
    bboxes = {mark_id: _as_bbox(bbox) for mark_id, bbox, _layer, _leaders in items}
    return assign_companion_paths(ranked, bboxes)


def rank_companion_segments(
    items: Sequence[tuple[int, Sequence[float], str, Sequence[ViewLine]]],
    *,
    text_tol: float | None = None,
    item_tols: dict[int, float] | None = None,
    item_sizes: dict[int, float] | None = None,
) -> dict[int, list[AnnotationSegment]]:
    """给每条标注的近旁路径按极性/本页型排序，不在这里丢掉直引线。"""

    prepared: list[tuple[int, Sequence[float], str, Sequence[ViewLine], float]] = []
    mark_signatures: dict[int, set[str]] = {}
    mark_styles: dict[int, set[str]] = {}
    for mark_id, text_bbox, layer_leaf, nearby in items:
        box = _as_bbox(text_bbox)
        item_tol = (item_tols or {}).get(mark_id)
        if item_tol is None:
            item_tol = _item_text_tol(box, text_tol)
        signatures = {
            leaders.path_topology_signature(leader, box, text_tol=item_tol)
            for leader in nearby
        }
        mark_signatures[mark_id] = signatures
        mark_styles[mark_id] = {signature_style(item) for item in signatures}
        prepared.append((mark_id, box, layer_leaf, nearby, item_tol))
    eligible_styles = _eligible_keys(mark_styles)
    dominant_styles = leaders.sheet_indicator_consensus(mark_styles)
    dominant_signatures = leaders.sheet_indicator_consensus(mark_signatures)
    scored: list[tuple[float, float, float, float, float, float, float, float, int, AnnotationSegment]] = []
    for mark_id, text_bbox, layer_leaf, nearby, item_tol in prepared:
        own_signatures = mark_signatures.get(mark_id, set())
        for leader in nearby:
            segment = resolve_polarity(leader, text_bbox, text_tol=item_tol)
            style = segment.style
            signature = segment.signature
            size = (item_sizes or {}).get(mark_id)
            if size is None:
                size = leaders.text_characteristic_size(text_bbox)
            touches = leaders.path_text_end_touches(
                leader,
                text_bbox,
                pad=max(size * 0.5, 50.0),
            )
            if (
                eligible_styles
                and style not in eligible_styles
                and not _annotation_like_layer(leader.layer_leaf)
                and not touches
            ):
                continue
            prefer_hook_shape = (not dominant_styles) or dominant_styles == frozenset(
                {"hook"}
            )
            object_span = leaders.bbox_point_distance(
                _as_bbox(text_bbox), segment.object_end
            )
            scored.append(
                (
                    0.0 if touches else 1.0,
                    0.0 if _is_polarized(segment, text_bbox, item_tol) else 1.0,
                    0.0 if (not dominant_styles or style in dominant_styles) else 1.0,
                    0.0
                    if (
                        (layer_leaf and leader.layer_leaf == layer_leaf)
                        or _annotation_like_layer(leader.layer_leaf)
                    )
                    else 1.0,
                    -object_span,
                    0.0
                    if (not prefer_hook_shape or len(leader.vertices()) >= 3)
                    else 1.0,
                    0.0
                    if (
                        not dominant_signatures
                        or signature in dominant_signatures
                        or signature in own_signatures
                    )
                    else 1.0,
                    leaders.leader_text_distance(leader, text_bbox),
                    mark_id,
                    segment,
                )
            )
    scored.sort(
        key=lambda item: (
            item[0],
            item[1],
            item[2],
            item[3],
            item[4],
            item[5],
            item[6],
            item[7],
            item[8],
        )
    )
    ranked: dict[int, list[AnnotationSegment]] = {}
    seen: dict[int, set[str]] = {}
    for (
        _touch,
        _polar,
        _style,
        _layer,
        _span,
        _hook,
        _signature,
        _distance,
        mark_id,
        segment,
    ) in scored:
        handles = seen.setdefault(mark_id, set())
        if segment.path.handle in handles:
            continue
        handles.add(segment.path.handle)
        ranked.setdefault(mark_id, []).append(segment)
    return ranked


def assign_companion_paths(
    ranked: dict[int, list[AnnotationSegment]],
    bboxes: dict[int, Sequence[float]],
    sizes: dict[int, float] | None = None,
) -> dict[int, ViewLine]:
    """一字一路、一路一字；成功配对 ≥2 时距离须落在中位数 2.5 倍内。

    先给更近的字端认路，避免炸开钩的远端字抢走共端点路径。
    """

    remaining = {
        mark_id: list(segments)
        for mark_id, segments in ranked.items()
        if segments
    }
    assigned: dict[int, ViewLine] = {}
    used_parts: set[str] = set()
    while remaining:
        best_mark: int | None = None
        best_segment: AnnotationSegment | None = None
        best_distance: float | None = None
        for mark_id, segments in remaining.items():
            chosen = next(
                (
                    segment
                    for segment in segments
                    if not (
                        leaders.leader_part_handles(segment.path.handle) & used_parts
                    )
                ),
                None,
            )
            if chosen is None:
                continue
            distance = leaders.leader_text_distance(chosen.path, bboxes[mark_id])
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best_mark = mark_id
                best_segment = chosen
        if best_mark is None or best_segment is None:
            break
        assigned[best_mark] = best_segment.path
        used_parts.update(leaders.leader_part_handles(best_segment.path.handle))
        remaining.pop(best_mark)
    if len(assigned) < 2:
        return assigned
    distances = [
        leaders.leader_text_distance(path, bboxes[mark_id])
        for mark_id, path in assigned.items()
    ]
    median = sorted(distances)[len(distances) // 2]
    limit = max(median * 2.5, leaders.LEADER_TEXT_TOL)
    kept: dict[int, ViewLine] = {}
    for mark_id, path in assigned.items():
        distance = leaders.leader_text_distance(path, bboxes[mark_id])
        size = (sizes or {}).get(mark_id) or leaders.text_characteristic_size(
            bboxes[mark_id]
        )
        if leaders.path_text_end_touches(
            path, bboxes[mark_id], pad=max(size * 0.5, 50.0)
        ) or distance <= limit:
            kept[mark_id] = path
    return kept


def bind_object_end(
    segment: AnnotationSegment,
    hosts: Sequence[Any],
    hits_fn: Callable[[tuple[float, float]], Sequence[Any]],
    *,
    disambiguate_fn: Callable[[AnnotationSegment, Sequence[Any]], Any | None]
    | None = None,
) -> Any | None:
    """只用 object_end 坐标找唯一宿主；text_end 落在同一宿主则拒绝。"""

    object_hits = list(hits_fn(segment.object_end))
    if len(object_hits) == 1:
        host = object_hits[0]
    elif len(object_hits) > 1 and disambiguate_fn is not None:
        host = disambiguate_fn(segment, object_hits)
        if host is None:
            return None
    else:
        return None
    if host in hits_fn(segment.text_end):
        return None
    return host


def object_end_approach_vector(
    segment: AnnotationSegment,
) -> tuple[float, float] | None:
    """对象端末段：从邻点指向 object_end。不是字端到对象端的整段折线。"""

    vertices = list(segment.path.vertices())
    if len(vertices) < 2:
        return None
    obj = (float(segment.object_end[0]), float(segment.object_end[1]))
    if _near_point(obj, vertices[0]):
        start, end = vertices[1], vertices[0]
    elif _near_point(obj, vertices[-1]):
        start, end = vertices[-2], vertices[-1]
    else:
        return None
    dx = float(end[0]) - float(start[0])
    dy = float(end[1]) - float(start[1])
    if abs(dx) < 1.0 and abs(dy) < 1.0:
        return None
    return (dx, dy)


def disambiguate_hosts_by_approach(
    segment: AnnotationSegment,
    hits: Sequence[Any],
    *,
    orientation_fn: Callable[[Any], str],
) -> Any | None:
    """交叉口上用对象端末段走向消歧：竖向进入水平宿主，横向进入竖直宿主。

    不能唯一选出则返回 None。禁止就近宿主回退。
    """

    vector = object_end_approach_vector(segment)
    if vector is None:
        return None
    dx, dy = vector
    want = "h" if abs(dy) >= abs(dx) else "v"
    matched = [host for host in hits if orientation_fn(host) == want]
    if len(matched) == 1:
        return matched[0]
    return None


def _near_point(
    first: Sequence[float],
    second: Sequence[float],
    *,
    tol: float = 1.0,
) -> bool:
    return abs(float(first[0]) - float(second[0])) <= tol and abs(
        float(first[1]) - float(second[1])
    ) <= tol


def _eligible_keys(mark_keys: dict[int, set[str]], *, minimum_support: int = 2) -> frozenset[str]:
    """所有达到支持数的键，可并存；不足则不做共识。"""

    if len(mark_keys) < minimum_support:
        return frozenset()
    support: dict[str, int] = {}
    for keys in mark_keys.values():
        for key in keys:
            support[key] = support.get(key, 0) + 1
    return frozenset(key for key, count in support.items() if count >= minimum_support)


def _is_polarized(
    segment: AnnotationSegment,
    text_bbox: Sequence[float],
    text_tol: float,
) -> bool:
    box = _as_bbox(text_bbox)
    text_distance = leaders.bbox_point_distance(box, segment.text_end)
    object_distance = leaders.bbox_point_distance(box, segment.object_end)
    return text_distance <= float(text_tol) and object_distance > max(
        text_distance, float(text_tol) * 0.5
    )


def _item_text_tol(
    text_bbox: Sequence[float],
    text_tol: float | None,
) -> float:
    if text_tol is None or text_tol == leaders.LEADER_TEXT_TOL:
        return leaders.indicator_text_tol(leaders.text_characteristic_size(text_bbox))
    return float(text_tol)


def _signature_tol(
    text_bbox: Sequence[float],
    text_tol: float | None,
) -> float:
    return _item_text_tol(text_bbox, text_tol)


def _structure_nearby_paths(
    nearby: Sequence[ViewLine],
    paths: Sequence[ViewLine],
    text_bbox: Sequence[float],
    *,
    max_extent: float,
    touch_pad: float,
    path_layer_ok: Callable[[str], bool] | None,
) -> list[ViewLine]:
    """结施近旁路径：白名单仍按窗口；非白名单只收字端贴盒的短开口。"""

    box = _as_bbox(text_bbox)
    kept: list[ViewLine] = []
    seen: set[str] = set()
    for path in nearby:
        if path.handle in seen:
            continue
        if not _path_admissible(
            path, box, touch_pad=touch_pad, path_layer_ok=path_layer_ok
        ):
            continue
        kept.append(path)
        seen.add(path.handle)
    for path in paths:
        if path.handle in seen:
            continue
        if leaders.path_extent(path) > max_extent:
            continue
        if not leaders.path_text_end_touches(path, box, pad=touch_pad):
            continue
        if not _path_admissible(
            path, box, touch_pad=touch_pad, path_layer_ok=path_layer_ok
        ):
            continue
        kept.append(path)
        seen.add(path.handle)
    seed = list(kept)
    seed.extend(
        _exploded_leader_partners(
            seed,
            paths,
            max_extent=max_extent,
            text_bbox=box,
            text_tol=max(touch_pad, 50.0),
        )
    )
    composed = list(seed)
    for index, first in enumerate(seed):
        for second in seed[index + 1 :]:
            hooked = leaders.compose_shared_endpoint_leaders(first, second)
            if hooked is not None and leaders.path_text_end_touches(
                hooked, box, pad=touch_pad
            ):
                composed.append(hooked)
    return composed


def _path_admissible(
    path: ViewLine,
    text_bbox: Sequence[float],
    *,
    touch_pad: float,
    path_layer_ok: Callable[[str], bool] | None,
) -> bool:
    if path_layer_ok is None:
        return True
    if path_layer_ok(path.layer_leaf) or _annotation_like_layer(path.layer_leaf):
        return True
    return leaders.path_text_end_touches(path, text_bbox, pad=touch_pad)


def _exploded_leader_partners(
    pool: Sequence[ViewLine],
    paths: Sequence[ViewLine],
    *,
    max_extent: float,
    text_bbox: Sequence[float] | None = None,
    text_tol: float | None = None,
) -> list[ViewLine]:
    """炸开引线的另一段：共端点，且接点在字端，不按距离另找对象。"""

    seen = {path.handle for path in pool}
    extra: list[ViewLine] = []
    join_box = _as_bbox(text_bbox) if text_bbox is not None else None
    join_tol = float(text_tol) if text_tol is not None else 50.0
    for path in paths:
        if path.handle in seen:
            continue
        if text_bbox is None and not _annotation_like_layer(path.layer_leaf):
            continue
        if leaders.path_extent(path) > max_extent:
            continue
        if not any(
            _partner_joins_at_text_end(item, path, join_box, join_tol)
            for item in pool
        ):
            continue
        extra.append(path)
        seen.add(path.handle)
    return extra


def _partner_joins_at_text_end(
    seed: ViewLine,
    partner: ViewLine,
    text_bbox: tuple[float, float, float, float] | None,
    text_tol: float,
) -> bool:
    hooked = leaders.compose_shared_endpoint_leaders(seed, partner)
    if hooked is None:
        return False
    if text_bbox is None:
        return True
    join = hooked.vertices()[1]
    return leaders.bbox_point_distance(text_bbox, join) <= text_tol


def _annotation_like_layer(leaf: str) -> bool:
    """图层名只作弱加分：文字/引线层更像标注段，不是门槛。"""

    upper = str(leaf or "").upper()
    return any(
        token in upper
        for token in ("TEXT", "号", "LEADER", "LEAD", "引", "MARK", "ANNO", "PUB_DIM")
    )


def _door_window_text_layer(leaf: str) -> bool:
    """门窗文字层上的字只配引线层路径，不配风管/轴网/墙柱线。"""

    upper = str(leaf or "").upper()
    return any(token in upper for token in ("WIND", "DOOR")) and "TEXT" in upper


def _as_bbox(value: Sequence[float]) -> tuple[float, float, float, float]:
    return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))


def _as_point(value: Sequence[float]) -> tuple[float, float]:
    return (float(value[0]), float(value[1]))


def _mapping_height(mark: Any) -> float | None:
    if not isinstance(mark, dict):
        return None
    height = mark.get("height") or mark.get("text_height")
    if height is None:
        return None
    try:
        return float(height)
    except (TypeError, ValueError):
        return None
