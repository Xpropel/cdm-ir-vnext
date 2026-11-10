"""墙身（建施平面双线墙厚，不是房间虚线框）。

一道墙身成立，当且仅当图形是两条平行的墙面线，间距是墙厚带。
墙厚带是剖到的墙身，不是开间空框，不是图框，不是结施板轮廓。

禁止：把封闭虚线四边形当成墙；按图层名 ``WALL`` / ``A-WALL`` 认墙；
把 ``slab_identity`` 改成“墙=虚线框”；用房间空区继承墙厚。

四层特权：本模块只钉第 1 层图面语法（双线=墙厚带）。墙身详图索引、
立面材料做法、院内墙图层进出版审查卡。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.source.units import (
    millimeters_to_native,
    native_to_millimeters,
    normalise_unit_context,
)

RULE_ID = "wall_leaf"

MANIFEST = {
    "id": "wall_leaf_extractor",
    "title": "墙身双线厚带",
    "discipline": "architecture",
    "grammar_layer": "gb_linework",
    "depends_on": (
        "axis_extractor",
        "dimension_extractor",
        "opening_symbol_extractor",
    ),
    "consumes": ("axis_extractor", "dimension_extractor"),
    "emits": ("wall_leaf", "wall_resolution"),
    "code_paths": (
        "cdm_ir.disciplines.architecture.extractors.wall_leaf",
        "cdm_ir.disciplines.architecture.extractors.wall_leaf_resolver",
    ),
    "overlay": "wall_leaf_overlay_items",
    "in_default_pipeline": True,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_wall_leaves",
}

#: 墙厚带。再宽就是房间或图框，不是墙身。
MIN_THICKNESS = 80.0
MAX_THICKNESS = 600.0
#: 墙身沿走向必须明显长于墙厚，否则是柱墩或符号。
MIN_LENGTH_RATIO = 2.0
MIN_LENGTH = 400.0
#: 两线平行与纵向重叠的门槛。线型名、虚实不是身份。
PARALLEL_COSINE = 0.98
MIN_OVERLAP_RATIO = 0.60
#: 共线碎段先拼再认墙。家具小框的最长边到不了房间边。
MERGE_GAP = 400.0
CONNECT_TOL = 400.0
#: 组件是否具有“长墙锚点”只看长度/自身厚度，不用项目墙厚或绝对墙长。
NETWORK_ANCHOR_LENGTH_RATIO = 6.0
#: 墙中线近共线容差与局部墙厚同比，不把平行偏置的家具双线并入墙网。
CENTERLINE_JOIN_OFFSET_RATIO = 0.10
#: 同一墙段的多次量缝只允许小比例厚度偏差，不做 20 mm 量化分桶。
MERGE_THICKNESS_RELATIVE_TOLERANCE = 0.02
#: T/L 墙可以止于另一道墙的墙面，故交会容差由两墙厚度推导。
JUNCTION_HALF_THICKNESS_RATIO = 0.50

_LEGACY_MM_UNITS = {
    "name": "millimeter",
    "status": "declared",
    "scale_to_meters": 0.001,
    "basis": "legacy_wall_rule_contract",
}


@dataclass(frozen=True)
class WallLeaf:
    """规则命中的一道墙身：平行双线夹出的墙厚带。"""

    thickness: float
    centerline: tuple[tuple[float, float], tuple[float, float]]
    source: Mapping[str, Any]
    evidence_refs: tuple[str, ...] = ()
    basis: str = RULE_ID
    primary_face_refs: tuple[str, ...] = ()
    primary_face_keys: tuple[str, ...] = ()
    length_unit: str | None = None
    coordinate_unit_status: str = "unresolved"
    unit_scale_to_meters: float | None = None
    unit_conversion_basis: str | None = None
    thickness_mm: float | None = None

    def unit_context(self) -> dict[str, Any]:
        if (
            self.length_unit is None
            and self.unit_scale_to_meters is None
            and self.coordinate_unit_status == "unresolved"
        ):
            return dict(_LEGACY_MM_UNITS)
        return normalise_unit_context(
            {
                "name": self.length_unit,
                "status": self.coordinate_unit_status,
                "scale_to_meters": self.unit_scale_to_meters,
                "basis": self.unit_conversion_basis,
            }
        )

    def as_record(self) -> dict[str, Any]:
        start, end = self.centerline
        refs = list(self.evidence_refs) or _evidence_from(self.source)
        units = self.unit_context()
        measured_mm = self.thickness_mm
        if measured_mm is None:
            measured_mm = native_to_millimeters(self.thickness, units)
        return {
            "kind": "wall_leaf",
            "thickness": round(measured_mm, 3) if measured_mm is not None else None,
            "thickness_native": self.thickness,
            "thickness_mm": round(measured_mm, 3) if measured_mm is not None else None,
            "basis": self.basis,
            "center": ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0),
            "centerline": [list(start), list(end)],
            "source_record_id": refs[0] if refs else None,
            "occurrence_id": next(
                (ref for ref in refs if str(ref).startswith("occurrence:")),
                None,
            ),
            "evidence_refs": refs,
            "primary_face_refs": list(self.primary_face_refs),
            "primary_face_keys": list(self.primary_face_keys),
            "length_unit": units.get("name"),
            "coordinate_unit_status": units.get("status"),
            "unit_scale_to_meters": units.get("scale_to_meters"),
            "unit_conversion_basis": units.get("basis"),
            "thickness_conversion": (
                {
                    "source_value": self.thickness,
                    "source_unit": units.get("name"),
                    "target_unit": "mm",
                    "scale": float(units["scale_to_meters"]) * 1000.0,
                    "basis": units.get("basis"),
                }
                if measured_mm is not None and units.get("scale_to_meters") is not None
                else None
            ),
        }


def identify_wall_leaves(
    leaves: Sequence[Mapping[str, Any]],
) -> list[WallLeaf]:
    """执行墙身规则。房间空框、单线、不平行、超厚带，都不成立。"""

    found: list[WallLeaf] = []
    for item in leaves:
        if _looks_like_room_box(item):
            continue
        pair = _line_pair(item)
        if pair is None:
            continue
        (a0, a1), (b0, b1) = pair
        leaf = _leaf_from_pair(a0, a1, b0, b1, item)
        if leaf is not None:
            found.append(leaf)
    found = _keep_room_networks(_merge_collinear(found))
    found = _attach_band_fragments(found, leaves)
    found.sort(key=lambda item: (item.centerline[0][1], item.centerline[0][0]))
    return found


def _leaf_from_pair(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
    source: Mapping[str, Any],
) -> WallLeaf | None:
    units = _source_unit_context(source)
    minimum_thickness = millimeters_to_native(MIN_THICKNESS, units)
    maximum_thickness = millimeters_to_native(MAX_THICKNESS, units)
    minimum_length = millimeters_to_native(MIN_LENGTH, units)
    if None in (minimum_thickness, maximum_thickness, minimum_length):
        return None
    ua = _unit(_sub(a1, a0))
    ub = _unit(_sub(b1, b0))
    if ua is None or ub is None:
        return None
    if abs(ua[0] * ub[0] + ua[1] * ub[1]) < PARALLEL_COSINE:
        return None
    if (ua[0] * ub[0] + ua[1] * ub[1]) < 0:
        b0, b1 = b1, b0
        ub = (-ub[0], -ub[1])
    normal = (-ua[1], ua[0])
    thickness = abs(_dot(_sub(b0, a0), normal))
    assert minimum_thickness is not None and maximum_thickness is not None
    assert minimum_length is not None
    if thickness < minimum_thickness or thickness > maximum_thickness:
        return None
    a_len = _dist(a0, a1)
    b_len = _dist(b0, b1)
    if min(a_len, b_len) < max(minimum_length, MIN_LENGTH_RATIO * thickness):
        return None
    a_span = _project_span(a0, a1, a0, ua)
    b_span = _project_span(b0, b1, a0, ua)
    overlap = min(a_span[1], b_span[1]) - max(a_span[0], b_span[0])
    if overlap < MIN_OVERLAP_RATIO * min(a_len, b_len):
        return None
    start_s = max(a_span[0], b_span[0])
    end_s = min(a_span[1], b_span[1])
    shift = _dot(_sub(b0, a0), normal) / 2.0
    origin = (a0[0] + normal[0] * shift, a0[1] + normal[1] * shift)
    start = (origin[0] + ua[0] * start_s, origin[1] + ua[1] * start_s)
    end = (origin[0] + ua[0] * end_s, origin[1] + ua[1] * end_s)
    measured_mm = native_to_millimeters(thickness, units)
    if measured_mm is None:
        return None
    rounded_mm = round(measured_mm, 3)
    rounded_native = millimeters_to_native(rounded_mm, units)
    if rounded_native is None:
        return None
    return WallLeaf(
        thickness=round(rounded_native, 12),
        centerline=(start, end),
        source=source,
        evidence_refs=tuple(_evidence_from(source)),
        primary_face_refs=tuple(_primary_face_refs_from(source)),
        primary_face_keys=tuple(_physical_face_keys_from(source)),
        length_unit=str(units.get("name") or "") or None,
        coordinate_unit_status=str(units.get("status") or "unresolved"),
        unit_scale_to_meters=units.get("scale_to_meters"),
        unit_conversion_basis=str(units.get("basis") or "") or None,
        thickness_mm=rounded_mm,
    )


def _merge_collinear(walls: Sequence[WallLeaf]) -> list[WallLeaf]:
    if not walls:
        return []

    ordered = sorted(walls, key=_wall_merge_sort_key)
    adjacency: list[set[int]] = [set() for _wall in ordered]
    for left_index, left in enumerate(ordered):
        for right_index in range(left_index + 1, len(ordered)):
            if not _collinear_merge_compatible(left, ordered[right_index]):
                continue
            adjacency[left_index].add(right_index)
            adjacency[right_index].add(left_index)

    remaining = set(range(len(ordered)))
    merged: list[WallLeaf] = []
    while remaining:
        start = min(remaining)
        remaining.remove(start)
        stack = [start]
        component: list[int] = []
        while stack:
            current = stack.pop()
            component.append(current)
            linked = adjacency[current].intersection(remaining)
            remaining.difference_update(linked)
            stack.extend(sorted(linked, reverse=True))
        component.sort()
        complete = all(
            right in adjacency[left]
            for position, left in enumerate(component)
            for right in component[position + 1 :]
        )
        if len(component) > 1 and complete:
            merged.append(_merge_wall_component([ordered[index] for index in component]))
        else:
            # A-B、B-C 可合而 A-C 不可合时，整个非传递链保留原段。
            # 不用遍历顺序在链上任意选一对。
            merged.extend(ordered[index] for index in component)
    return sorted(merged, key=_wall_merge_sort_key)


def _collinear_merge_compatible(left: WallLeaf, right: WallLeaf) -> bool:
    if not _same_wall_units(left, right):
        return False
    thickness_scale = max(left.thickness, right.thickness, 1e-9)
    if (
        abs(left.thickness - right.thickness) / thickness_scale
        > MERGE_THICKNESS_RELATIVE_TOLERANCE
    ):
        return False
    left_start, left_end = left.centerline
    right_start, right_end = right.centerline
    left_axis = _unit(_sub(left_end, left_start))
    right_axis = _unit(_sub(right_end, right_start))
    if left_axis is None or right_axis is None:
        return False
    if abs(_dot(left_axis, right_axis)) < PARALLEL_COSINE:
        return False
    offset_tolerance = (
        CENTERLINE_JOIN_OFFSET_RATIO * min(left.thickness, right.thickness)
    )
    if (
        _maximum_line_offset(left_start, left_end, right_start, right_end)
        > offset_tolerance
    ):
        return False
    merge_gap = _native_mm_for_wall(left, MERGE_GAP)
    if merge_gap is None:
        return False
    return max(
        _parallel_interval_gap(left_start, left_end, right_start, right_end),
        _parallel_interval_gap(right_start, right_end, left_start, left_end),
    ) <= merge_gap


def _merge_wall_component(walls: Sequence[WallLeaf]) -> WallLeaf:
    ordered = sorted(walls, key=_wall_merge_sort_key)
    points = [point for wall in ordered for point in wall.centerline]
    center = (
        sum(point[0] for point in points) / len(points),
        sum(point[1] for point in points) / len(points),
    )
    covariance_xx = sum((point[0] - center[0]) ** 2 for point in points)
    covariance_xy = sum(
        (point[0] - center[0]) * (point[1] - center[1]) for point in points
    )
    covariance_yy = sum((point[1] - center[1]) ** 2 for point in points)
    angle = 0.5 * math.atan2(
        2.0 * covariance_xy,
        covariance_xx - covariance_yy,
    )
    axis = (math.cos(angle), math.sin(angle))
    projections = [_dot(_sub(point, center), axis) for point in points]
    start_s, end_s = min(projections), max(projections)
    start = (center[0] + axis[0] * start_s, center[1] + axis[1] * start_s)
    end = (center[0] + axis[0] * end_s, center[1] + axis[1] * end_s)

    evidence_refs = _aggregate_wall_refs(
        ordered,
        lambda wall: wall.evidence_refs or tuple(_evidence_from(wall.source)),
    )
    primary_face_refs = _aggregate_wall_refs(
        ordered,
        lambda wall: wall.primary_face_refs
        or tuple(_primary_face_refs_from(wall.source)),
    )
    primary_face_keys = _aggregate_wall_refs(
        ordered,
        lambda wall: wall.primary_face_keys
        or tuple(_physical_face_keys_from(wall.source)),
    )
    thicknesses = sorted(float(wall.thickness) for wall in ordered)
    middle = len(thicknesses) // 2
    thickness = (
        thicknesses[middle]
        if len(thicknesses) % 2
        else (thicknesses[middle - 1] + thicknesses[middle]) / 2.0
    )
    source = {
        "merged_wall_leaf": True,
        "member_count": len(ordered),
        "evidence_refs": list(evidence_refs),
        "primary_face_refs": list(primary_face_refs),
        "primary_face_keys": list(primary_face_keys),
        "length_unit": ordered[0].length_unit,
        "coordinate_unit_status": ordered[0].coordinate_unit_status,
        "unit_scale_to_meters": ordered[0].unit_scale_to_meters,
        "unit_conversion_basis": ordered[0].unit_conversion_basis,
    }
    thicknesses_mm = sorted(
        float(value)
        for value in (wall.thickness_mm for wall in ordered)
        if value is not None
    )
    thickness_mm = (
        thicknesses_mm[len(thicknesses_mm) // 2]
        if len(thicknesses_mm) % 2
        else (
            thicknesses_mm[len(thicknesses_mm) // 2 - 1]
            + thicknesses_mm[len(thicknesses_mm) // 2]
        )
        / 2.0
        if thicknesses_mm
        else None
    )
    rounded_thickness_mm = round(thickness_mm, 3) if thickness_mm is not None else None
    canonical_native = (
        millimeters_to_native(rounded_thickness_mm, ordered[0].unit_context())
        if rounded_thickness_mm is not None
        else None
    )
    return WallLeaf(
        thickness=round(canonical_native if canonical_native is not None else thickness, 12),
        centerline=(start, end),
        source=source,
        evidence_refs=evidence_refs,
        primary_face_refs=primary_face_refs,
        primary_face_keys=primary_face_keys,
        basis=min(str(wall.basis) for wall in ordered),
        length_unit=ordered[0].length_unit,
        coordinate_unit_status=ordered[0].coordinate_unit_status,
        unit_scale_to_meters=ordered[0].unit_scale_to_meters,
        unit_conversion_basis=ordered[0].unit_conversion_basis,
        thickness_mm=rounded_thickness_mm,
    )


def _aggregate_wall_refs(
    walls: Sequence[WallLeaf],
    getter: Any,
) -> tuple[str, ...]:
    refs: list[str] = []
    seen: set[str] = set()
    for wall in walls:
        for value in getter(wall):
            ref = str(value or "").strip()
            if not ref or ref in seen:
                continue
            seen.add(ref)
            refs.append(ref)
    return tuple(refs)


def _wall_merge_sort_key(wall: WallLeaf) -> tuple[Any, ...]:
    evidence_refs = tuple(sorted(wall.evidence_refs or _evidence_from(wall.source)))
    primary_refs = tuple(
        sorted(wall.primary_face_refs or _primary_face_refs_from(wall.source))
    )
    primary_keys = tuple(
        sorted(wall.primary_face_keys or _physical_face_keys_from(wall.source))
    )
    source_refs = tuple(
        sorted(
            ref
            for ref in _evidence_from(wall.source)
            if str(ref or "").strip()
        )
    )
    return (
        evidence_refs,
        primary_refs,
        primary_keys,
        source_refs,
        round(float(wall.thickness), 6),
        wall.length_unit or "",
        wall.coordinate_unit_status,
        wall.unit_scale_to_meters or 0.0,
        round(_wall_length(wall), 6),
    )


def _attach_band_fragments(
    walls: Sequence[WallLeaf],
    pairs: Sequence[Mapping[str, Any]],
) -> list[WallLeaf]:
    """同一墙厚带上已收集的平行碎段都进 evidence。不新造墙，不收房间空框。"""

    if not walls or not pairs:
        return list(walls)
    enriched: list[WallLeaf] = []
    for wall in walls:
        refs = list(wall.evidence_refs)
        seen = set(refs)
        for pair in pairs:
            if _looks_like_room_box(pair) or not _pair_on_wall_band(pair, wall):
                continue
            for ref in _evidence_from(pair):
                if ref in seen:
                    continue
                seen.add(ref)
                refs.append(ref)
        enriched.append(
            WallLeaf(
                thickness=wall.thickness,
                centerline=wall.centerline,
                source=wall.source,
                evidence_refs=tuple(refs),
                primary_face_refs=wall.primary_face_refs,
                primary_face_keys=wall.primary_face_keys,
                basis=wall.basis,
                length_unit=wall.length_unit,
                coordinate_unit_status=wall.coordinate_unit_status,
                unit_scale_to_meters=wall.unit_scale_to_meters,
                unit_conversion_basis=wall.unit_conversion_basis,
                thickness_mm=wall.thickness_mm,
            )
        )
    return enriched


def _pair_on_wall_band(pair: Mapping[str, Any], wall: WallLeaf) -> bool:
    axis, normal, _start_s, _end_s, origin = _wall_axis(wall)
    if axis is None or normal is None or origin is None:
        return False
    try:
        thickness = float(pair.get("thickness") or 0.0)
    except (TypeError, ValueError):
        thickness = 0.0
    absolute_tolerance = _native_mm_for_wall(wall, 40.0)
    merge_gap = _native_mm_for_wall(wall, MERGE_GAP)
    if absolute_tolerance is None or merge_gap is None:
        return False
    if thickness and abs(thickness - wall.thickness) > max(
        absolute_tolerance,
        0.25 * wall.thickness,
    ):
        return False
    faces: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for start_key, end_key in (("start_a", "end_a"), ("start_b", "end_b")):
        start = _xy(pair, start_key)
        end = _xy(pair, end_key)
        if start is not None and end is not None:
            faces.append((start, end))
    if not faces:
        return False
    half = wall.thickness / 2.0 + absolute_tolerance
    wall_len = _wall_length(wall)
    on_band = False
    for start, end in faces:
        if not _nearly_parallel(start, end, wall.centerline[0], wall.centerline[1]):
            return False
        mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        if abs(_dot(_sub(mid, origin), normal)) > half:
            continue
        span = _project_span(start, end, origin, axis)
        overlap = min(wall_len, span[1]) - max(0.0, span[0])
        if overlap < 0.0 and span[0] > wall_len + merge_gap:
            continue
        if overlap < 0.0 and span[1] < -merge_gap:
            continue
        on_band = True
    return on_band


def _nearly_parallel(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> bool:
    ua = _unit(_sub(a1, a0))
    ub = _unit(_sub(b1, b0))
    if ua is None or ub is None:
        return False
    return abs(abs(ua[0] * ub[0] + ua[1] * ub[1]) - 1.0) <= (1.0 - PARALLEL_COSINE)


def _keep_room_networks(walls: Sequence[WallLeaf]) -> list[WallLeaf]:
    """家具小框、图签短双线不成网。房间边或与房间边相连的隔墙留下。"""

    if not walls:
        return []
    parent = list(range(len(walls)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    for i, left in enumerate(walls):
        for j, right in enumerate(walls[i + 1 :], start=i + 1):
            if wall_bands_join(left, right):
                union(i, j)

    components: dict[int, list[WallLeaf]] = defaultdict(list)
    for index, wall in enumerate(walls):
        components[find(index)].append(wall)
    kept: list[WallLeaf] = []
    for group in components.values():
        if max(
            _wall_length(item) / max(item.thickness, 1e-9)
            for item in group
        ) <= NETWORK_ANCHOR_LENGTH_RATIO:
            continue
        # 一旦组件由可靠长墙锚定，所有已通过双线带规则的相连短墙都保留。
        # 门垛、卫生间短隔墙等不是因为绝对长度较短就失去墙身份。
        kept.extend(group)
    return kept


def wall_bands_join(left: WallLeaf, right: WallLeaf) -> bool:
    """两道已验证双线墙厚带是否具有墙网连接。

    拐角处墙中线常各自止于对方墙面，中线端点会相差两道墙的
    半厚度。因此非共线连接按两个物理墙带是否接触判断，不用固定墙厚
    或绝对坐标。
    """

    if not _same_wall_units(left, right):
        return False
    left_start, left_end = left.centerline
    right_start, right_end = right.centerline
    left_axis = _unit(_sub(left_end, left_start))
    right_axis = _unit(_sub(right_end, right_start))
    if left_axis is None or right_axis is None:
        return False

    cosine = abs(_dot(left_axis, right_axis))
    minimum_thickness = min(left.thickness, right.thickness)
    if cosine >= PARALLEL_COSINE:
        # 同向墙段只有近共线才能经端部缝隙连成一条墙。
        # 两条平行带在法向上很近，仍不等于它们具有墙拓扑。
        centerline_tolerance = CENTERLINE_JOIN_OFFSET_RATIO * minimum_thickness
        if _maximum_line_offset(
            left_start,
            left_end,
            right_start,
            right_end,
        ) <= centerline_tolerance:
            absolute_connect_tolerance = _native_mm_for_wall(left, CONNECT_TOL)
            if absolute_connect_tolerance is None:
                return False
            gap_tolerance = max(
                absolute_connect_tolerance,
                1.5 * max(left.thickness, right.thickness),
            )
            return (
                _parallel_interval_gap(
                    left_start,
                    left_end,
                    right_start,
                    right_end,
                )
                <= gap_tolerance
            )

        # 小角度折墙若真实相交仍是连接；完全平行的偏置线永不因
        # CONNECT_TOL 的“距离近”而连接。
        if abs(_cross(left_axis, right_axis)) <= 1e-9:
            return False
        return _segments_intersect(left_start, left_end, right_start, right_end)

    junction_tolerance = (
        JUNCTION_HALF_THICKNESS_RATIO * (left.thickness + right.thickness)
        + CENTERLINE_JOIN_OFFSET_RATIO * minimum_thickness
    )
    return (
        _segment_distance(left_start, left_end, right_start, right_end)
        <= junction_tolerance
    )


def _walls_join(left: WallLeaf, right: WallLeaf) -> bool:
    """内部兼容别名；新消费者应使用 :func:`wall_bands_join`。"""

    return wall_bands_join(left, right)


def _maximum_line_offset(
    left_start: tuple[float, float],
    left_end: tuple[float, float],
    right_start: tuple[float, float],
    right_end: tuple[float, float],
) -> float:
    left_axis = _unit(_sub(left_end, left_start))
    right_axis = _unit(_sub(right_end, right_start))
    if left_axis is None or right_axis is None:
        return math.inf
    left_normal = (-left_axis[1], left_axis[0])
    right_normal = (-right_axis[1], right_axis[0])
    return max(
        *(abs(_dot(_sub(point, left_start), left_normal)) for point in (right_start, right_end)),
        *(abs(_dot(_sub(point, right_start), right_normal)) for point in (left_start, left_end)),
    )


def _parallel_interval_gap(
    left_start: tuple[float, float],
    left_end: tuple[float, float],
    right_start: tuple[float, float],
    right_end: tuple[float, float],
) -> float:
    axis = _unit(_sub(left_end, left_start))
    if axis is None:
        return math.inf
    left_span = sorted((_dot(left_start, axis), _dot(left_end, axis)))
    right_span = sorted((_dot(right_start, axis), _dot(right_end, axis)))
    return max(
        0.0,
        max(left_span[0], right_span[0]) - min(left_span[1], right_span[1]),
    )


def _segment_distance(
    left_start: tuple[float, float],
    left_end: tuple[float, float],
    right_start: tuple[float, float],
    right_end: tuple[float, float],
) -> float:
    if _segments_intersect(left_start, left_end, right_start, right_end):
        return 0.0
    return min(
        _point_to_segment(left_start, right_start, right_end),
        _point_to_segment(left_end, right_start, right_end),
        _point_to_segment(right_start, left_start, left_end),
        _point_to_segment(right_end, left_start, left_end),
    )


def _segments_intersect(
    left_start: tuple[float, float],
    left_end: tuple[float, float],
    right_start: tuple[float, float],
    right_end: tuple[float, float],
) -> bool:
    left_vector = _sub(left_end, left_start)
    right_vector = _sub(right_end, right_start)
    denominator = _cross(left_vector, right_vector)
    scale = max(_dist(left_start, left_end) * _dist(right_start, right_end), 1.0)
    if abs(denominator) <= 1e-12 * scale:
        return False
    delta = _sub(right_start, left_start)
    left_parameter = _cross(delta, right_vector) / denominator
    right_parameter = _cross(delta, left_vector) / denominator
    tolerance = 1e-9
    return (
        -tolerance <= left_parameter <= 1.0 + tolerance
        and -tolerance <= right_parameter <= 1.0 + tolerance
    )


def _wall_axis(
    wall: WallLeaf,
) -> tuple[
    tuple[float, float] | None,
    tuple[float, float] | None,
    float,
    float,
    tuple[float, float] | None,
]:
    start, end = wall.centerline
    axis = _unit(_sub(end, start))
    if axis is None:
        return None, None, 0.0, 0.0, None
    if axis[0] < 0 or (abs(axis[0]) <= 1e-9 and axis[1] < 0):
        axis = (-axis[0], -axis[1])
        start, end = end, start
    normal = (-axis[1], axis[0])
    origin = start
    return axis, normal, 0.0, _dist(start, end), origin


def _wall_length(wall: WallLeaf) -> float:
    return _dist(wall.centerline[0], wall.centerline[1])


def _point_to_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    axis = _unit(_sub(end, start))
    if axis is None:
        return _dist(point, start)
    span = _dist(start, end)
    t = _dot(_sub(point, start), axis)
    t = min(max(t, 0.0), span)
    closest = (start[0] + axis[0] * t, start[1] + axis[1] * t)
    return _dist(point, closest)


def _looks_like_room_box(item: Mapping[str, Any]) -> bool:
    """封闭房间/图框尺度的四边形不是墙身。虚线只是画法，不是身份。"""

    if item.get("closed_quad") or item.get("room_box"):
        return True
    units = _source_unit_context(item)
    maximum_thickness = millimeters_to_native(MAX_THICKNESS, units)
    if maximum_thickness is None:
        return True
    box = item.get("bbox") or item.get("quad")
    if isinstance(box, Sequence) and not isinstance(box, (str, bytes)) and len(box) >= 4:
        width = abs(float(box[2]) - float(box[0]))
        depth = abs(float(box[3]) - float(box[1]))
        if (
            min(width, depth) > maximum_thickness
            and max(width, depth) > maximum_thickness
        ):
            return True
    return False


def _line_pair(
    item: Mapping[str, Any],
) -> tuple[tuple[tuple[float, float], tuple[float, float]], tuple[tuple[float, float], tuple[float, float]]] | None:
    a0 = _xy(item, "start_a")
    a1 = _xy(item, "end_a")
    b0 = _xy(item, "start_b")
    b1 = _xy(item, "end_b")
    if a0 and a1 and b0 and b1:
        return (a0, a1), (b0, b1)
    return None


def _evidence_from(item: Mapping[str, Any] | None) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if not text or text in seen:
            return
        if not (
            text.startswith("source-record:")
            or text.startswith("occurrence:")
            or text.startswith("cad:")
        ):
            return
        seen.add(text)
        refs.append(text)

    if not isinstance(item, Mapping):
        return refs
    add(item.get("source_record_id"))
    add(item.get("occurrence_id"))
    extra = item.get("evidence_refs")
    if isinstance(extra, Sequence) and not isinstance(extra, (str, bytes)):
        for value in extra:
            add(value)
    for side in ("left", "right"):
        segment = item.get(side)
        if isinstance(segment, Mapping):
            add(segment.get("source_record_id"))
            add(segment.get("occurrence_id"))
    return refs


def _primary_face_refs_from(item: Mapping[str, Any] | None) -> list[str]:
    """保留双线候选的主墙面身份，不把后续吸附证据当成主墙面。"""

    if not isinstance(item, Mapping):
        return []
    refs: list[str] = []
    seen: set[str] = set()
    explicit = item.get("primary_face_refs")
    if isinstance(explicit, Sequence) and not isinstance(explicit, (str, bytes)):
        for value in explicit:
            text = str(value or "").strip()
            if text and text not in seen:
                seen.add(text)
                refs.append(text)
    for side in ("left", "right"):
        face = item.get(side)
        if not isinstance(face, Mapping):
            continue
        for key in ("source_record_id", "cad_entity_id", "entity_id", "occurrence_id"):
            text = str(face.get(key) or "").strip()
            if not text:
                continue
            if text not in seen:
                seen.add(text)
                refs.append(text)
            break
    return refs


def _physical_face_keys_from(item: Mapping[str, Any] | None) -> list[str]:
    """返回块实例内具体线段的物理键。

    ``source_record_id`` 只标识块定义实体；同一定义在多个 occurrence 中复用，
    或一条多段线贡献多个 segment 时，都不能只靠该引用判成同一墙面。
    """

    if not isinstance(item, Mapping):
        return []
    explicit = item.get("primary_face_keys")
    if isinstance(explicit, Sequence) and not isinstance(explicit, (str, bytes)):
        values = [str(value).strip() for value in explicit if str(value or "").strip()]
        if values:
            return list(dict.fromkeys(values))

    keys: list[str] = []
    for side, start_key, end_key in (
        ("left", "start_a", "end_a"),
        ("right", "start_b", "end_b"),
    ):
        face = item.get(side)
        if not isinstance(face, Mapping):
            continue
        key = wall_face_physical_key(
            face,
            start=_xy(item, start_key),
            end=_xy(item, end_key),
        )
        if key is not None:
            keys.append(key)
    return list(dict.fromkeys(keys))


def wall_face_physical_key(
    face: Mapping[str, Any],
    *,
    start: tuple[float, float] | None = None,
    end: tuple[float, float] | None = None,
) -> str | None:
    """墙面线的实例级键：块定义、occurrence 与无向线段缺一不可。"""

    source_ref = next(
        (
            str(face.get(key) or "").strip()
            for key in ("source_record_id", "cad_entity_id", "entity_id")
            if str(face.get(key) or "").strip()
        ),
        "",
    )
    occurrence_ref = str(face.get("occurrence_id") or "").strip()
    resolved_start = _xy(face, "start") or start
    resolved_end = _xy(face, "end") or end
    if (
        not source_ref
        or not occurrence_ref
        or resolved_start is None
        or resolved_end is None
    ):
        return None
    endpoints = sorted(
        (
            tuple(round(float(value), 6) for value in resolved_start),
            tuple(round(float(value), 6) for value in resolved_end),
        )
    )
    payload = {
        "occurrence_id": occurrence_ref,
        "source_record_id": source_ref,
        "segment_endpoints": endpoints,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return "wall-face-instance:" + hashlib.sha256(encoded).hexdigest()[:24]


def _source_unit_context(source: Mapping[str, Any]) -> dict[str, Any]:
    has_explicit_context = any(
        source.get(key) not in (None, "")
        for key in (
            "length_unit",
            "coordinate_unit_status",
            "unit_status",
            "unit_scale_to_meters",
            "scale_to_meters",
        )
    )
    return normalise_unit_context(source if has_explicit_context else _LEGACY_MM_UNITS)


def _native_mm_for_wall(wall: WallLeaf, value_mm: float) -> float | None:
    return millimeters_to_native(value_mm, wall.unit_context())


def _same_wall_units(left: WallLeaf, right: WallLeaf) -> bool:
    left_units = left.unit_context()
    right_units = right.unit_context()
    left_scale = left_units.get("scale_to_meters")
    right_scale = right_units.get("scale_to_meters")
    return (
        left_scale is not None
        and right_scale is not None
        and math.isclose(float(left_scale), float(right_scale), rel_tol=0.0, abs_tol=1e-15)
    )


def _xy(item: Mapping[str, Any], *keys: str) -> tuple[float, float] | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2:
            return float(value[0]), float(value[1])
    return None


def _sub(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return a[0] - b[0], a[1] - b[1]


def _dot(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _cross(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _unit(vector: tuple[float, float]) -> tuple[float, float] | None:
    length = math.hypot(vector[0], vector[1])
    if length <= 1e-9:
        return None
    return vector[0] / length, vector[1] / length


def _project_span(
    start: tuple[float, float],
    end: tuple[float, float],
    origin: tuple[float, float],
    axis: tuple[float, float],
) -> tuple[float, float]:
    s0 = _dot(_sub(start, origin), axis)
    s1 = _dot(_sub(end, origin), axis)
    return (s0, s1) if s0 <= s1 else (s1, s0)


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每道已选定墙身一条世界坐标中线。不交墙厚数字。"""

    from cdm_ir.disciplines.architecture.extractors.preview import wall_leaf_preview_geometry

    return wall_leaf_preview_geometry(observation, sheet=sheet)
