"""建筑平面的墙—洞口拓扑。

本模块只使用图面几何和坐标作用域：编号可以说明填充物类型，
但不参与选择宿主墙。所有尺寸门槛均来自当前符号或墙带，
不依赖项目图层、固定墙厚、图号或坐标。
"""

from __future__ import annotations

import math
from statistics import median
from typing import Any, Mapping, Sequence

from cdm_ir.source.units import (
    millimeters_to_native,
    native_to_millimeters,
    normalise_unit_context,
    resolved_unit_scale,
)


PARALLEL_COSINE = 0.965
MIN_INTERVAL_OVERLAP = 0.50
_LEGACY_MM_UNITS = {
    "name": "millimeter",
    "status": "declared",
    "scale_to_meters": 0.001,
    "basis": "legacy_direct_collector_contract",
}
_EXPLICIT_UNIT_KEYS = (
    "length_unit",
    "unit_name",
    "source_length_unit",
    "coordinate_unit_status",
    "unit_status",
    "source_unit_status",
    "unit_scale_to_meters",
    "scale_to_meters",
)
_UNIT_STATUS_VALUES = frozenset(
    {
        "declared",
        "resolved_from_evidence",
        "unitless",
        "unknown_code",
        "unresolved",
        "dwg_insunits_is_unitless",
    }
)


def normalise_opening_candidate(
    candidate: Mapping[str, Any],
    *,
    transform: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把有号门窗和无号开启符号收成同一几何契约。"""

    identity = (
        candidate.get("identity")
        if isinstance(candidate.get("identity"), Mapping)
        else {}
    )
    geometry = (
        identity.get("opening_geometry")
        if isinstance(identity.get("opening_geometry"), Mapping)
        else identity
    )
    units = _geometry_unit_context(candidate, identity, geometry)
    kind = str(candidate.get("candidate_kind") or identity.get("kind") or "").lower()
    symbol_kind = str(geometry.get("symbol_kind") or "").lower()
    if symbol_kind:
        # 填充物可以是门，但物理画法仍是推拉扇线；显式几何类型必须优先，
        # 否则会把合法 window_sash 当成缺铰链的 door_swing 拒绝。
        is_door = symbol_kind == "door_swing"
        is_window = symbol_kind == "window_sash"
    else:
        is_door = kind in {"door", "quarter_swing"}
        is_window = kind in {"window", "window_sash"}

    hinge: tuple[float, float] | None = None
    leaf_end: tuple[float, float] | None = None
    swing_end: tuple[float, float] | None = None
    radial_ends: list[tuple[float, float]] = []
    if is_door:
        hinge = _point(geometry.get("hinge")) or _point(identity.get("hinge"))
        leaf_segment = geometry.get("leaf_segment")
        leaf_end = (
            _point((leaf_segment or {}).get("end"))
            if isinstance(leaf_segment, Mapping)
            else None
        )
        leaf_end = leaf_end or _point(geometry.get("leaf_end")) or _point(
            identity.get("leaf_end")
        )
        swing_segment = geometry.get("swing_segment")
        swing_end = (
            _point((swing_segment or {}).get("end"))
            if isinstance(swing_segment, Mapping)
            else None
        )
        swing_end = swing_end or _point(geometry.get("swing_end")) or _point(
            identity.get("swing_end")
        )
        radial_ends = _radial_endpoints(geometry, identity, leaf_end, swing_end)
        start, end = hinge, leaf_end or (radial_ends[0] if radial_ends else None)
        kind_hint = "door_swing"
    elif is_window:
        start = _point(geometry.get("start")) or _point(identity.get("start"))
        end = _point(geometry.get("end")) or _point(identity.get("end"))
        kind_hint = "window_sash"
    else:
        start = end = None
        kind_hint = "unknown"

    if start is not None and transform is not None:
        start = _transform_point(start, transform) or start
    if end is not None and transform is not None:
        end = _transform_point(end, transform) or end
    if hinge is not None and transform is not None:
        hinge = _transform_point(hinge, transform) or hinge
    if swing_end is not None and transform is not None:
        swing_end = _transform_point(swing_end, transform) or swing_end
    if radial_ends and transform is not None:
        radial_ends = [
            _transform_point(point, transform) or point for point in radial_ends
        ]
    if is_door and hinge is not None and radial_ends:
        # 兼容 start/end/swing_end 也必须稳定，但其顺序不参与宿主判定。
        start, end = hinge, radial_ends[0]
        swing_end = radial_ends[1] if len(radial_ends) > 1 else None

    cut_segments: list[dict[str, Any]] = []
    if is_door and hinge is not None:
        for radial_end in radial_ends:
            if _distance(hinge, radial_end) <= 1e-6:
                continue
            cut_segments.append(
                {"start": list(hinge), "end": list(radial_end), "role": "door_radial"}
            )
    elif start is not None and end is not None and _distance(start, end) > 1e-6:
        cut_segments.append(
            {"start": list(start), "end": list(end), "role": "window_sash"}
        )

    valid = bool(cut_segments) and resolved_unit_scale(units) is not None
    center = (
        ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        if valid and start is not None and end is not None
        else _point(candidate.get("center_local"))
        or _point(candidate.get("center"))
        or _point(identity.get("center"))
    )
    if center is not None and transform is not None and not valid:
        center = _transform_point(center, transform) or center
    widths = [
        _distance(segment_start, segment_end)
        for segment in cut_segments
        if (segment_start := _point(segment.get("start"))) is not None
        and (segment_end := _point(segment.get("end"))) is not None
    ]
    width_native = median(widths) if widths else None
    width_mm = (
        native_to_millimeters(width_native, units)
        if width_native is not None
        else None
    )
    refs = _refs(candidate, identity, geometry)
    mark = str(candidate.get("mark") or identity.get("mark") or "").strip() or None
    source_frame_ref = (
        candidate.get("source_coordinate_frame_ref")
        or geometry.get("source_coordinate_frame_ref")
        or candidate.get("coordinate_frame_ref")
        or geometry.get("coordinate_frame_ref")
    )
    target_frame_ref = (
        (transform or {}).get("target_frame_ref")
        or (transform or {}).get("coordinate_frame_ref")
        or candidate.get("building_coordinate_frame_ref")
        if transform is not None
        else candidate.get("coordinate_frame_ref")
        or geometry.get("coordinate_frame_ref")
    )
    return {
        "candidate_ref": str(
            candidate.get("candidate_group_id") or candidate.get("candidate_id") or ""
        ),
        "candidate_kind": kind,
        "view_ref": str(candidate.get("view_ref") or "") or None,
        "sheet_ref": str(candidate.get("sheet_ref") or "") or None,
        "observation_ref": str(candidate.get("observation_ref") or "") or None,
        "building_ref": str(candidate.get("building_ref") or "") or None,
        "level_scope": (
            dict(candidate.get("level_scope") or identity.get("level_scope") or {})
            if isinstance(
                candidate.get("level_scope") or identity.get("level_scope"), Mapping
            )
            else None
        ),
        "storey_ref": candidate.get("storey_ref") or identity.get("storey_ref"),
        "level_ref": candidate.get("level_ref") or identity.get("level_ref"),
        "kind_hint": kind_hint,
        "mark": mark,
        "start": list(start) if start is not None else None,
        "end": list(end) if end is not None else None,
        "hinge": list(hinge) if hinge is not None else None,
        "swing_end": list(swing_end) if swing_end is not None else None,
        "radial_ends": [list(point) for point in radial_ends],
        "cut_segments": cut_segments,
        "center": list(center) if center is not None else None,
        "width_native": width_native,
        "width_mm": round(width_mm, 3) if width_mm is not None else None,
        "length_unit": units.get("name"),
        "coordinate_unit_status": units.get("status"),
        "unit_scale_to_meters": units.get("scale_to_meters"),
        "unit_conversion_basis": units.get("basis"),
        "geometry_status": (
            "resolved"
            if valid
            else "unresolved_coordinate_unit"
            if cut_segments
            else "rejected_missing_cut_geometry"
        ),
        "geometry_basis": (
            "door_unordered_radial_segments"
            if valid and is_door
            else "window_sash_segment"
            if valid and is_window
            else None
        ),
        "coordinate_frame_ref": target_frame_ref,
        "source_coordinate_frame_ref": source_frame_ref,
        "coordinate_transform_applied": transform is not None,
        "source_entity_refs": refs,
        "evidence_refs": refs,
        "candidate": candidate,
    }


def cluster_opening_geometries(
    openings: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """把同一物理洞口的弧、两射线或多条窗扇线去重。"""

    items = [dict(item) for item in openings]
    parent = list(range(len(items)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left_index, left in enumerate(items):
        if left.get("geometry_status") != "resolved":
            continue
        for right_index in range(left_index + 1, len(items)):
            right = items[right_index]
            if right.get("geometry_status") != "resolved":
                continue
            if _same_opening(left, right):
                parent[find(right_index)] = find(left_index)

    grouped: dict[int, list[dict[str, Any]]] = {}
    for index, item in enumerate(items):
        grouped.setdefault(find(index), []).append(item)

    result: list[dict[str, Any]] = []
    for members in grouped.values():
        members.sort(
            key=lambda item: (
                0 if item.get("mark") else 1,
                0 if item.get("geometry_status") == "resolved" else 1,
                str(item.get("candidate_ref") or ""),
            )
        )
        primary = dict(members[0])
        marks = sorted({str(item["mark"]) for item in members if item.get("mark")})
        primary["candidate_refs"] = _unique(
            item.get("candidate_ref") for item in members
        )
        primary["member_candidates"] = members
        primary["marks"] = marks
        primary["mark_status"] = (
            "missing" if not marks else "resolved" if len(marks) == 1 else "conflict"
        )
        primary["mark"] = marks[0] if len(marks) == 1 else None
        primary["source_entity_refs"] = _unique(
            ref for item in members for ref in item.get("source_entity_refs") or ()
        )
        primary["evidence_refs"] = _unique(
            ref for item in members for ref in item.get("evidence_refs") or ()
        )
        result.append(primary)
    result.sort(
        key=lambda item: (
            _scope_sort_key(item),
            str(item.get("kind_hint") or ""),
            tuple(item.get("center") or ()),
            tuple(item.get("candidate_refs") or ()),
        )
    )
    return result


def group_logical_walls(
    walls: Sequence[Mapping[str, Any]],
    openings: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """把本页已 selected 的共线同厚碎段收成一条厚带。

    小缝（≤ 墙厚 + 40mm 图面量子）直接拼接；较大断口必须有明确开启几何
    桥接。法向必须落在对方厚带内，禁止把 525mm 外的平行墙拼进来。
    rejected / ambiguous / hull 不当成 selected 碎段。
    """

    items = [
        dict(item)
        for item in walls
        if isinstance(item.get("axis"), Mapping) and not _wall_is_rejected_or_ambiguous(item)
    ]
    parent = list(range(len(items)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left_index, left in enumerate(items):
        for right_index in range(left_index + 1, len(items)):
            right = items[right_index]
            if not _wall_pair_compatible(left, right):
                continue
            gap = _wall_axis_gap(left, right)
            thicknesses = [
                value
                for item in (left, right)
                if (value := _wall_thickness(item)) is not None
            ]
            if not thicknesses:
                continue
            absolute_tolerance = _millimeters_in_native(left, 40.0)
            if absolute_tolerance is None:
                continue
            join_tolerance = max(absolute_tolerance, median(thicknesses))
            if _along_axis_within(gap, join_tolerance, absolute_tolerance) or _opening_bridges_walls(
                left, right, openings, gap=gap
            ):
                parent[find(right_index)] = find(left_index)

    grouped: dict[int, list[dict[str, Any]]] = {}
    for index, item in enumerate(items):
        grouped.setdefault(find(index), []).append(item)
    result = [_wall_group(members) for members in grouped.values()]
    result.sort(
        key=lambda item: (
            _scope_sort_key(item),
            tuple((item.get("axis") or {}).get("start") or ()),
            tuple((item.get("axis") or {}).get("end") or ()),
            tuple(item.get("candidate_ids") or ()),
        )
    )
    return result


def resolve_opening_host(
    opening: Mapping[str, Any],
    walls: Sequence[Mapping[str, Any]],
    opening_cut_edges: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """用洞口切线与墙带的硬约束选宿主；门的两根径向线同权。

    门未入 selected 厚带时：铰/切线若落在 opening_cut，且该边与本页恰好一道
    selected 墙厚带共线，宿主是那道 selected 墙。0 或 2+ 不写。rejected 切边
    不当墙。窗不走这条。
    """

    cut_segments = _opening_cut_segments(opening)
    if not cut_segments:
        return {
            "status": "rejected_geometry",
            "host_wall_ref": None,
            "basis": "missing_opening_cut_segment",
            "candidates": [],
        }
    hits: list[dict[str, Any]] = []
    considered: list[dict[str, Any]] = []
    for start, end in cut_segments:
        segment_hits = _host_hits_for_cut(opening, start, end, walls)
        hits.extend(segment_hits)
        direct_hits = [
            item
            for item in segment_hits
            if item["basis"] == "opening_interval_in_wall_band"
        ]
        considered.extend(direct_hits or segment_hits)

    combinations: dict[tuple[tuple[float, ...], str], dict[str, Any]] = {}
    for item in considered:
        wall_ref = str(item.get("wall_ref") or "")
        if not wall_ref:
            continue
        segment = item.get("cut_segment") or {}
        start = _point(segment.get("start"))
        end = _point(segment.get("end"))
        if start is None or end is None:
            continue
        combinations.setdefault((_segment_key(start, end), wall_ref), item)
    hits.sort(
        key=lambda item: (
            _segment_key(
                _point((item.get("cut_segment") or {}).get("start")) or (0.0, 0.0),
                _point((item.get("cut_segment") or {}).get("end")) or (0.0, 0.0),
            ),
            str(item.get("wall_ref") or ""),
            str(item.get("basis") or ""),
        )
    )
    chosen = _unique_host_from_combinations(combinations)
    if chosen is not None:
        return {
            "status": "resolved_unique",
            "host_wall_ref": chosen["wall_ref"],
            "basis": chosen["basis"],
            "cut_segment": chosen["cut_segment"],
            "candidates": hits,
        }
    missing = {
        "status": "unresolved_host_missing" if not combinations else "unresolved_host_ambiguous",
        "host_wall_ref": None,
        "basis": "no_wall_satisfies_cut_constraints" if not combinations else "multiple_radial_wall_combinations_satisfy_cut_constraints",
        "candidates": hits,
    }
    if missing["status"] != "unresolved_host_missing":
        return missing
    fallback = _door_host_from_opening_cut_edge(opening, walls, opening_cut_edges)
    return fallback if fallback is not None else missing


def _unique_host_from_combinations(
    combinations: Mapping[tuple[tuple[float, ...], str], Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """多根切线落在同一道墙带上仍是唯一宿主；两道墙才算歧义。"""

    by_wall: dict[str, list[Mapping[str, Any]]] = {}
    for (_segment, wall_ref), item in combinations.items():
        by_wall.setdefault(wall_ref, []).append(item)
    if not by_wall:
        return None
    in_band = {
        wall_ref: items
        for wall_ref, items in by_wall.items()
        if any(item.get("basis") == "opening_interval_in_wall_band" for item in items)
    }
    pool = in_band or by_wall
    if len(pool) != 1:
        return None
    items = next(iter(pool.values()))
    return next(
        (item for item in items if item.get("basis") == "opening_interval_in_wall_band"),
        items[0],
    )


def _host_hits_for_cut(
    opening: Mapping[str, Any],
    start: tuple[float, float],
    end: tuple[float, float],
    walls: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    opening_axis = _unit(_subtract(end, start))
    if opening_axis is None:
        return []
    hits: list[dict[str, Any]] = []
    for wall in walls:
        if not _same_topology_scope(opening, wall):
            continue
        axis = wall.get("axis") if isinstance(wall.get("axis"), Mapping) else {}
        wall_start = _point(axis.get("start"))
        wall_end = _point(axis.get("end"))
        if wall_start is None or wall_end is None:
            continue
        wall_axis = _unit(_subtract(wall_end, wall_start))
        if wall_axis is None:
            continue
        cosine = abs(_dot(opening_axis, wall_axis))
        if cosine < PARALLEL_COSINE:
            continue
        thickness = _wall_thickness_native(wall)
        if thickness is None:
            continue
        absolute_tolerance = _millimeters_in_native(wall, 40.0)
        if absolute_tolerance is None:
            continue
        # 厚带 = 墙厚。完成面扇线可落在中线一侧整厚处；洞口打断端头缝 ≤ 一倍墙厚。
        # 40mm 只消化轴投影浮点与 CAD 闭合，不扩法向去吸就近墙。
        band_tolerance = max(absolute_tolerance, thickness)
        line_distance = max(
            _distance_to_line(start, wall_start, wall_end),
            _distance_to_line(end, wall_start, wall_end),
        )
        if line_distance > band_tolerance + 1e-9:
            continue
        wall_span = _span_on_axis(wall_start, wall_end, wall_start, wall_axis)
        opening_span = _span_on_axis(start, end, wall_start, wall_axis)
        overlap = _interval_overlap(wall_span, opening_span)
        opening_length = max(1e-9, opening_span[1] - opening_span[0])
        overlap_ratio = overlap / opening_length
        endpoint_gap = _interval_gap(wall_span, opening_span)
        direct = overlap_ratio >= MIN_INTERVAL_OVERLAP
        adjacent = _along_axis_within(
            endpoint_gap, band_tolerance, absolute_tolerance
        )
        if not direct and not adjacent:
            continue
        line_distance_mm = _native_distance_in_millimeters(wall, line_distance)
        endpoint_gap_mm = _native_distance_in_millimeters(wall, endpoint_gap)
        hits.append(
            {
                "wall_ref": str(
                    wall.get("run_ref")
                    or wall.get("candidate_id")
                    or wall.get("wall_run_id")
                    or wall.get("logical_wall_ref")
                    or ""
                ),
                "basis": (
                    "opening_interval_in_wall_band"
                    if direct
                    else "opening_interval_at_wall_end"
                ),
                "orientation_cosine": cosine,
                "line_distance_native": line_distance,
                "line_distance_mm": line_distance_mm,
                "interval_overlap_ratio": overlap_ratio,
                "endpoint_gap_native": endpoint_gap,
                "endpoint_gap_mm": endpoint_gap_mm,
                "wall_candidate_refs": list(wall.get("candidate_ids") or ()),
                "evidence_refs": list(wall.get("evidence_refs") or ()),
                "cut_segment": {"start": list(start), "end": list(end)},
            }
        )
    return hits


def _door_host_from_opening_cut_edge(
    opening: Mapping[str, Any],
    walls: Sequence[Mapping[str, Any]],
    opening_cut_edges: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """门铰/切线落在 opening_cut 且共线恰好一道 selected 厚带时，宿主是那道墙。"""

    if str(opening.get("kind_hint") or "") != "door_swing":
        return None
    if not opening_cut_edges:
        return None
    selected_ids = {_wall_ref(wall) for wall in walls}
    selected_ids.discard("")
    landed: list[Mapping[str, Any]] = []
    for cut in opening_cut_edges:
        cut_ref = _wall_ref(cut)
        if cut_ref and cut_ref in selected_ids:
            continue
        if _door_lands_on_opening_cut(opening, cut):
            landed.append(cut)
    if not landed:
        return None
    bands: dict[str, Mapping[str, Any]] = {}
    for cut in landed:
        for wall in walls:
            wall_ref = _wall_ref(wall)
            if not wall_ref or wall_ref not in selected_ids:
                continue
            if _opening_cut_collinear_selected_band(cut, wall):
                bands[wall_ref] = wall
    if len(bands) != 1:
        return None
    wall_ref, wall = next(iter(bands.items()))
    axis = wall.get("axis") if isinstance(wall.get("axis"), Mapping) else {}
    cut_axis = landed[0].get("axis") if isinstance(landed[0].get("axis"), Mapping) else {}
    start = _point(cut_axis.get("start")) or _point(opening.get("hinge"))
    end = _point(cut_axis.get("end")) or _point(opening.get("end"))
    if start is None or end is None:
        start = _point(axis.get("start"))
        end = _point(axis.get("end"))
    if start is None or end is None:
        return None
    return {
        "status": "resolved_unique",
        "host_wall_ref": wall_ref,
        "basis": "opening_cut_collinear_selected_band",
        "cut_segment": {"start": list(start), "end": list(end)},
        "candidates": [
            {
                "wall_ref": wall_ref,
                "basis": "opening_cut_collinear_selected_band",
                "cut_segment": {"start": list(start), "end": list(end)},
            }
        ],
    }


def _door_lands_on_opening_cut(
    opening: Mapping[str, Any], cut: Mapping[str, Any]
) -> bool:
    if not _same_topology_scope(opening, cut):
        return False
    hinge = _point(opening.get("hinge"))
    if hinge is not None and _point_on_opening_cut_segment(hinge, cut):
        return True
    for start, end in _opening_cut_segments(opening):
        if _host_hits_for_cut(opening, start, end, [cut]):
            return True
        if _point_on_opening_cut_segment(start, cut) or _point_on_opening_cut_segment(
            end, cut
        ):
            return True
    return False


def _point_on_opening_cut_segment(
    point: tuple[float, float], cut: Mapping[str, Any]
) -> bool:
    axis = cut.get("axis") if isinstance(cut.get("axis"), Mapping) else {}
    start = _point(axis.get("start"))
    end = _point(axis.get("end"))
    if start is None or end is None:
        return False
    direction = _unit(_subtract(end, start))
    if direction is None:
        return False
    thickness = _wall_thickness_native(cut)
    absolute_tolerance = _millimeters_in_native(cut, 40.0)
    if thickness is None or absolute_tolerance is None:
        return False
    band = max(absolute_tolerance, thickness)
    if _distance_to_line(point, start, end) > band + 1e-9:
        return False
    span = _span_on_axis(start, end, start, direction)
    projection = _dot(_subtract(point, start), direction)
    if span[0] <= projection <= span[1]:
        gap = 0.0
    else:
        gap = min(abs(projection - span[0]), abs(projection - span[1]))
    return _along_axis_within(gap, band, absolute_tolerance)


def _opening_cut_collinear_selected_band(
    cut: Mapping[str, Any], wall: Mapping[str, Any]
) -> bool:
    """opening_cut 与 selected 墙轴平行且法向落入该墙厚带。不沿轴就近，不扩厚带。"""

    if not _same_topology_scope(cut, wall):
        return False
    cut_axis = cut.get("axis") if isinstance(cut.get("axis"), Mapping) else {}
    wall_axis = wall.get("axis") if isinstance(wall.get("axis"), Mapping) else {}
    cut_start = _point(cut_axis.get("start"))
    cut_end = _point(cut_axis.get("end"))
    wall_start = _point(wall_axis.get("start"))
    wall_end = _point(wall_axis.get("end"))
    if cut_start is None or cut_end is None or wall_start is None or wall_end is None:
        return False
    cut_dir = _unit(_subtract(cut_end, cut_start))
    wall_dir = _unit(_subtract(wall_end, wall_start))
    if cut_dir is None or wall_dir is None:
        return False
    if abs(_dot(cut_dir, wall_dir)) < PARALLEL_COSINE:
        return False
    thickness = _wall_thickness_native(wall)
    absolute_tolerance = _millimeters_in_native(wall, 40.0)
    if thickness is None or absolute_tolerance is None:
        return False
    band = max(absolute_tolerance, thickness)
    line_distance = max(
        _distance_to_line(cut_start, wall_start, wall_end),
        _distance_to_line(cut_end, wall_start, wall_end),
    )
    return line_distance <= band + 1e-9


def _wall_ref(wall: Mapping[str, Any]) -> str:
    return str(
        wall.get("run_ref")
        or wall.get("candidate_id")
        or wall.get("wall_run_id")
        or wall.get("logical_wall_ref")
        or ""
    )


def _opening_cut_segments(
    opening: Mapping[str, Any],
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []

    def append(start: Any, end: Any) -> None:
        start_point, end_point = _point(start), _point(end)
        if (
            start_point is None
            or end_point is None
            or _distance(start_point, end_point) <= 1e-6
        ):
            return
        key = _segment_key(start_point, end_point)
        if any(_segment_key(existing_start, existing_end) == key for existing_start, existing_end in segments):
            return
        segments.append((start_point, end_point))

    raw_segments = opening.get("cut_segments")
    if isinstance(raw_segments, Sequence) and not isinstance(
        raw_segments, (str, bytes)
    ):
        for segment in raw_segments:
            if isinstance(segment, Mapping):
                append(segment.get("start"), segment.get("end"))
    hinge = _point(opening.get("hinge"))
    radial_ends = opening.get("radial_ends")
    if hinge is not None and isinstance(radial_ends, Sequence) and not isinstance(
        radial_ends, (str, bytes)
    ):
        for radial_end in radial_ends:
            append(hinge, radial_end)
    append(opening.get("start"), opening.get("end"))
    return segments


def _segment_key(
    start: tuple[float, float], end: tuple[float, float]
) -> tuple[float, ...]:
    start, end = _canonical_points(start, end)
    return tuple(round(value, 6) for value in (*start, *end))


def _same_topology_scope(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """只在可证明属于同一建筑图面坐标作用域时关联几何。"""

    left_view, left_view_conflict = _scope_ref(left, "view_ref")
    right_view, right_view_conflict = _scope_ref(right, "view_ref")
    left_sheet, left_sheet_conflict = _scope_ref(left, "sheet_ref")
    right_sheet, right_sheet_conflict = _scope_ref(right, "sheet_ref")
    if any(
        (
            left_view_conflict,
            right_view_conflict,
            left_sheet_conflict,
            right_sheet_conflict,
        )
    ):
        return False
    if left_view or right_view:
        if not left_view or not right_view or left_view != right_view:
            return False
        if left_sheet and right_sheet and left_sheet != right_sheet:
            return False
    elif not left_sheet or not right_sheet or left_sheet != right_sheet:
        return False

    left_building, left_building_conflict = _scope_ref(left, "building_ref")
    right_building, right_building_conflict = _scope_ref(right, "building_ref")
    if left_building_conflict or right_building_conflict:
        return False
    if left_building and right_building:
        if left_building != right_building:
            return False
    elif bool(left_building) != bool(right_building):
        missing = left if not left_building else right
        if not isinstance(missing.get("candidate"), Mapping):
            return False

    left_frame, left_frame_conflict = _scope_ref(left, "coordinate_frame_ref")
    right_frame, right_frame_conflict = _scope_ref(right, "coordinate_frame_ref")
    if left_frame_conflict or right_frame_conflict:
        return False
    if left_frame and right_frame:
        if left_frame != right_frame:
            return False
    elif bool(left_frame) != bool(right_frame):
        missing = left if not left_frame else right
        if not (
            left_view
            and right_view
            and bool(missing.get("coordinate_transform_applied"))
        ):
            return False
    left_storey, left_storey_conflict = _storey_scope_ref(left)
    right_storey, right_storey_conflict = _storey_scope_ref(right)
    if left_storey_conflict or right_storey_conflict:
        return False
    if left_storey and right_storey:
        if left_storey != right_storey:
            return False
    elif bool(left_storey) != bool(right_storey):
        if not left_view or not right_view:
            return False
    left_scale = resolved_unit_scale(_geometry_unit_context(left))
    right_scale = resolved_unit_scale(_geometry_unit_context(right))
    if left_scale is None or right_scale is None:
        return False
    return math.isclose(left_scale, right_scale, rel_tol=0.0, abs_tol=1e-15)


def _scope_ref(item: Mapping[str, Any], key: str) -> tuple[str | None, bool]:
    values: set[str] = set()
    value = str(item.get(key) or "").strip()
    if value:
        values.add(value)
    for nested_key in ("marked_items",):
        nested_items = item.get(nested_key)
        if not isinstance(nested_items, Sequence) or isinstance(
            nested_items, (str, bytes)
        ):
            continue
        for nested in nested_items:
            if not isinstance(nested, Mapping):
                continue
            nested_value = str(nested.get(key) or "").strip()
            if nested_value:
                values.add(nested_value)
    return (next(iter(values)), False) if len(values) == 1 else (None, len(values) > 1)


def _storey_scope_ref(
    item: Mapping[str, Any],
) -> tuple[tuple[str, ...] | None, bool]:
    nested_values = {
        value
        for nested in item.get("marked_items") or ()
        if isinstance(nested, Mapping)
        if (value := _storey_scope_key(nested)) is not None
    }
    direct_values = {
        value
        for value in (_storey_scope_key(item),)
        if value is not None
    }
    values = nested_values | direct_values
    return (next(iter(values)), False) if len(values) == 1 else (None, len(values) > 1)


def _storey_scope_key(item: Mapping[str, Any]) -> tuple[str, ...] | None:
    scope = item.get("level_scope")
    scope = scope if isinstance(scope, Mapping) else {}

    def refs(*keys: str) -> tuple[str, ...]:
        values: set[str] = set()
        for owner in (item, scope):
            for key in keys:
                value = owner.get(key)
                if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                    values.update(str(member).strip() for member in value if str(member).strip())
                else:
                    text = str(value or "").strip()
                    if text:
                        values.add(text)
        return tuple(sorted(values))

    single = refs("storey_ref", "storey_refs", "level_ref", "level_refs")
    bottom = refs("bottom_level_ref", "start_level_ref")
    top = refs("top_level_ref", "end_level_ref")
    if single or bottom or top:
        return ("refs", *single, "bottom", *bottom, "top", *top)
    labels = refs(
        "normalized_storey",
        "storey_label",
        "level_label",
        "source_expression",
    )
    return ("labels", *labels) if labels else None


def _scope_sort_key(item: Mapping[str, Any]) -> tuple[str, ...]:
    basic = tuple(
        _scope_ref(item, key)[0] or ""
        for key in ("building_ref", "view_ref", "sheet_ref", "coordinate_frame_ref")
    )
    storey = _storey_scope_ref(item)[0] or ()
    return (*basic, repr(storey))


def _same_opening(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if not _same_topology_scope(left, right):
        return False
    if left.get("kind_hint") != right.get("kind_hint"):
        return False
    if (
        left.get("mark")
        and right.get("mark")
        and _opening_geometry_identity(left) != _opening_geometry_identity(right)
    ):
        # 两个独立有号候选只有“近”而没有同一几何时，无法证明是同一洞口。
        # 保留两个未决几何，不让编号或 candidate_ref 选中一个主几何。
        return False
    left_start, left_end = _point(left.get("start")), _point(left.get("end"))
    right_start, right_end = _point(right.get("start")), _point(right.get("end"))
    if None in (left_start, left_end, right_start, right_end):
        return False
    assert left_start is not None and left_end is not None
    assert right_start is not None and right_end is not None
    left_length = _distance(left_start, left_end)
    right_length = _distance(right_start, right_end)
    if abs(left_length - right_length) > 0.20 * max(left_length, right_length):
        return False
    absolute_tolerance = _millimeters_in_native(left, 40.0)
    if absolute_tolerance is None:
        return False
    tolerance = max(absolute_tolerance, 0.10 * min(left_length, right_length))
    if left.get("kind_hint") == "door_swing":
        return _distance(left_start, right_start) <= tolerance
    left_axis = _unit(_subtract(left_end, left_start))
    right_axis = _unit(_subtract(right_end, right_start))
    if left_axis is None or right_axis is None or abs(_dot(left_axis, right_axis)) < PARALLEL_COSINE:
        return False
    eighty_mm = _millimeters_in_native(left, 80.0)
    if eighty_mm is None:
        return False
    if _distance_to_line(right_start, left_start, left_end) > max(
        eighty_mm,
        tolerance,
    ):
        return False
    left_span = _span_on_axis(left_start, left_end, left_start, left_axis)
    right_span = _span_on_axis(right_start, right_end, left_start, left_axis)
    return _interval_overlap(left_span, right_span) >= MIN_INTERVAL_OVERLAP * min(
        left_length, right_length
    )


def _opening_geometry_identity(item: Mapping[str, Any]) -> tuple[tuple[float, ...], ...]:
    return tuple(
        sorted(
            _segment_key(start, end)
            for start, end in _opening_cut_segments(item)
        )
    )


def _wall_is_rejected_or_ambiguous(item: Mapping[str, Any]) -> bool:
    """拼接只吃 selected。无 status 的测试墙叶按已入座碎段收。"""

    for status in (
        item.get("wall_status"),
        item.get("status"),
    ):
        text = str(status or "").strip().lower()
        if text in {"rejected", "ambiguous"}:
            return True
    candidate = item.get("candidate") if isinstance(item.get("candidate"), Mapping) else {}
    identity = (
        candidate.get("identity")
        if isinstance(candidate.get("identity"), Mapping)
        else item.get("identity")
        if isinstance(item.get("identity"), Mapping)
        else {}
    )
    resolution = (
        identity.get("wall_resolution")
        if isinstance(identity.get("wall_resolution"), Mapping)
        else {}
    )
    nested = str((resolution or {}).get("status") or "").strip().lower()
    return nested in {"rejected", "ambiguous"}


def _wall_pair_compatible(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if not _same_topology_scope(left, right):
        return False
    left_axis = left.get("axis") if isinstance(left.get("axis"), Mapping) else {}
    right_axis = right.get("axis") if isinstance(right.get("axis"), Mapping) else {}
    a0, a1 = _point(left_axis.get("start")), _point(left_axis.get("end"))
    b0, b1 = _point(right_axis.get("start")), _point(right_axis.get("end"))
    if None in (a0, a1, b0, b1):
        return False
    assert a0 is not None and a1 is not None and b0 is not None and b1 is not None
    ua, ub = _unit(_subtract(a1, a0)), _unit(_subtract(b1, b0))
    if ua is None or ub is None or abs(_dot(ua, ub)) < PARALLEL_COSINE:
        return False
    left_t, right_t = _wall_thickness(left), _wall_thickness(right)
    if left_t is None or right_t is None:
        return False
    if abs(left_t - right_t) > max(20.0, 0.15 * max(left_t, right_t)):
        return False
    # 同线：法向 ≤ max(30mm, 0.2×较薄墙厚)。525mm 平行墙出带，禁止拼进来。
    line_tolerance = max(30.0, 0.20 * min(left_t, right_t))
    return max(
        _distance_to_line(b0, a0, a1),
        _distance_to_line(b1, a0, a1),
    ) <= line_tolerance


def _wall_axis_gap(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    axis = left["axis"]
    origin = _point(axis.get("start"))
    end = _point(axis.get("end"))
    other = right["axis"]
    if origin is None or end is None:
        return math.inf
    direction = _unit(_subtract(end, origin))
    b0, b1 = _point(other.get("start")), _point(other.get("end"))
    if direction is None or b0 is None or b1 is None:
        return math.inf
    return _interval_gap(
        _span_on_axis(origin, end, origin, direction),
        _span_on_axis(b0, b1, origin, direction),
    )


def _opening_bridges_walls(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    openings: Sequence[Mapping[str, Any]],
    *,
    gap: float,
) -> bool:
    if gap <= 0:
        return True
    axis = left["axis"]
    origin, end = _point(axis.get("start")), _point(axis.get("end"))
    other = right["axis"]
    b0, b1 = _point(other.get("start")), _point(other.get("end"))
    if origin is None or end is None or b0 is None or b1 is None:
        return False
    direction = _unit(_subtract(end, origin))
    if direction is None:
        return False
    left_span = _span_on_axis(origin, end, origin, direction)
    right_span = _span_on_axis(b0, b1, origin, direction)
    gap_span = (
        min(left_span[1], right_span[1]), max(left_span[0], right_span[0])
    )
    if gap_span[1] <= gap_span[0]:
        return True
    thicknesses = [
        value
        for item in (left, right)
        if (value := _wall_thickness(item)) is not None
    ]
    if len(thicknesses) != 2:
        return False
    thickness = median(thicknesses)
    native_40 = _millimeters_in_native(left, 40.0)
    if native_40 is None:
        return False
    tolerance = max(native_40, thickness)
    clipped: list[tuple[float, float]] = []
    for opening in openings:
        if opening.get("geometry_status") != "resolved":
            continue
        if not _same_topology_scope(opening, left):
            continue
        for start, finish in _opening_cut_segments(opening):
            opening_direction = _unit(_subtract(finish, start))
            if (
                opening_direction is None
                or abs(_dot(direction, opening_direction)) < PARALLEL_COSINE
            ):
                continue
            if max(
                _distance_to_line(start, origin, end),
                _distance_to_line(finish, origin, end),
            ) > tolerance:
                continue
            opening_span = _span_on_axis(start, finish, origin, direction)
            lo = max(gap_span[0], opening_span[0])
            hi = min(gap_span[1], opening_span[1])
            if hi > lo:
                clipped.append((lo, hi))
    if not clipped:
        return False
    covered = _union_length(clipped)
    # 缝里有共线切线即桥接。50% 对 6m 洞口空档过严（M1530 扇 ~0.7m）。
    # 40mm 图面量子挡住噪声，不把 525mm 外平行墙拼进来。
    return covered >= native_40 or covered >= MIN_INTERVAL_OVERLAP * gap


def _wall_group(members: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    representative = min(
        members,
        key=lambda item: (
            -_axis_length(item.get("axis") or {}),
            _scope_sort_key(item),
            _canonical_axis_key(item.get("axis") or {}),
            str(item.get("candidate_id") or ""),
        ),
    )
    axis = representative["axis"]
    origin, end = _point(axis.get("start")), _point(axis.get("end"))
    assert origin is not None and end is not None
    origin, end = _canonical_points(origin, end)
    direction = _unit(_subtract(end, origin))
    assert direction is not None
    spans = []
    for item in members:
        item_axis = item["axis"]
        start, finish = _point(item_axis.get("start")), _point(item_axis.get("end"))
        if start is not None and finish is not None:
            spans.append(_span_on_axis(start, finish, origin, direction))
    start_s = min(span[0] for span in spans)
    end_s = max(span[1] for span in spans)
    start = [origin[0] + direction[0] * start_s, origin[1] + direction[1] * start_s, 0.0]
    finish = [origin[0] + direction[0] * end_s, origin[1] + direction[1] * end_s, 0.0]
    thicknesses = [
        float(value)
        for value in (_number(item.get("thickness_mm")) for item in members)
        if value is not None
    ]
    measured_thicknesses = [
        float(value)
        for value in (
            _number(item.get("measured_thickness_mm")) for item in members
        )
        if value is not None
    ]
    grouped = dict(representative)
    grouped["run_ref"] = (
        representative.get("run_ref") or representative.get("candidate_id")
    )
    grouped["candidate_id"] = grouped["run_ref"]
    grouped["axis"] = {
        "start": start,
        "end": finish,
        "length": end_s - start_s,
        "unit": axis.get("unit") or "mm",
        "basis": "logical_wall_collinear_fragments",
    }
    grouped["thickness_mm"] = median(thicknesses) if thicknesses else None
    grouped["measured_thickness_mm"] = (
        median(measured_thicknesses) if measured_thicknesses else None
    )
    grouped["candidate_ids"] = sorted(
        _unique(
            item.get("candidate_id") or item.get("run_ref") for item in members
        )
    )
    grouped["source_entity_refs"] = sorted(
        _unique(ref for item in members for ref in item.get("source_entity_refs") or ())
    )
    grouped["evidence_refs"] = sorted(
        _unique(ref for item in members for ref in item.get("evidence_refs") or ())
    )
    grouped["logical_wall_basis"] = (
        "single_wall_band" if len(members) == 1 else "collinear_wall_bands_with_explicit_gap_rules"
    )
    return grouped


def _transform_point(
    point: tuple[float, float], transform: Mapping[str, Any]
) -> tuple[float, float] | None:
    matrix = transform.get("matrix") or transform.get("matrix4x4") or transform.get(
        "matrix_4x4"
    )
    if isinstance(matrix, Sequence) and len(matrix) == 4 and all(
        isinstance(row, Sequence) and len(row) == 4 for row in matrix
    ):
        matrix = [value for row in matrix for value in row]
    if isinstance(matrix, Sequence) and len(matrix) == 16:
        return (
            float(matrix[0]) * point[0]
            + float(matrix[1]) * point[1]
            + float(matrix[3]),
            float(matrix[4]) * point[0]
            + float(matrix[5]) * point[1]
            + float(matrix[7]),
        )
    scale = _number(transform.get("scale")) or 1.0
    rotation = _number(transform.get("rotation_radians"))
    if rotation is None:
        rotation = math.radians(_number(transform.get("rotation_degrees")) or 0.0)
    translation = transform.get("translation") or transform.get("origin") or (0.0, 0.0)
    if not isinstance(translation, Sequence) or len(translation) < 2:
        return None
    cosine, sine = math.cos(rotation), math.sin(rotation)
    x, y = point[0] * scale, point[1] * scale
    return (
        x * cosine - y * sine + float(translation[0]),
        x * sine + y * cosine + float(translation[1]),
    )


def _radial_endpoints(
    geometry: Mapping[str, Any],
    identity: Mapping[str, Any],
    leaf_end: tuple[float, float] | None,
    swing_end: tuple[float, float] | None,
) -> list[tuple[float, float]]:
    """读取无序门扇径向端点；旧字段只作为同等候选兼容。"""

    points: list[tuple[float, float]] = []
    for owner in (geometry, identity):
        values = owner.get("radial_ends")
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            continue
        for value in values:
            point = _point(value)
            if point is None and isinstance(value, Mapping):
                point = _point(value.get("end"))
            if point is not None and not any(
                _distance(point, existing) <= 1e-6 for existing in points
            ):
                points.append(point)
    for point in (leaf_end, swing_end):
        if point is not None and not any(
            _distance(point, existing) <= 1e-6 for existing in points
        ):
            points.append(point)
    return sorted(points, key=lambda point: (round(point[0], 6), round(point[1], 6)))


def _refs(*items: Mapping[str, Any]) -> list[str]:
    return _unique(
        ref
        for item in items
        for ref in (
            item.get("source_record_id"),
            item.get("occurrence_id"),
            *(item.get("source_entity_refs") or ()),
            *(item.get("evidence_refs") or ()),
            *(item.get("geometry_refs") or ()),
        )
    )


def _unique(values: Any) -> list[str]:
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _point(value: Any) -> tuple[float, float] | None:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 2
    ):
        return None
    try:
        return float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _geometry_unit_context(*sources: Mapping[str, Any] | None) -> dict[str, Any]:
    """Collect declared drawing-unit metadata from a candidate or topology item.

    Callers pass either one topology record or ``(candidate, identity, geometry)``.
    Explicit unit fields win; otherwise the collector's legacy millimetre contract
    is used so paper-mm tests and unstamped CAD-IR keep a resolved scale.
    """

    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for owner in _unit_context_owners(source):
            if _has_explicit_unit_context(owner):
                return normalise_unit_context(_unit_context_payload(owner))
    return dict(_LEGACY_MM_UNITS)


def _unit_context_owners(source: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    owners: list[Mapping[str, Any]] = [source]
    nested_units = source.get("coordinate_units")
    if isinstance(nested_units, Mapping):
        owners.append(nested_units)
    for key in ("candidate", "identity"):
        nested = source.get(key)
        if not isinstance(nested, Mapping):
            continue
        owners.append(nested)
        geometry = nested.get("opening_geometry")
        if isinstance(geometry, Mapping):
            owners.append(geometry)
    geometry = source.get("opening_geometry")
    if isinstance(geometry, Mapping):
        owners.append(geometry)
    axis = source.get("axis")
    if isinstance(axis, Mapping) and axis.get("unit") not in (None, ""):
        owners.append({"length_unit": axis.get("unit")})
    placement = source.get("placement")
    if isinstance(placement, Mapping):
        owners.append(placement)
    return owners


def _has_explicit_unit_context(source: Mapping[str, Any]) -> bool:
    return any(source.get(key) not in (None, "") for key in _EXPLICIT_UNIT_KEYS)


def _unit_context_payload(source: Mapping[str, Any]) -> dict[str, Any]:
    scale = source.get("scale_to_meters")
    if scale is None:
        scale = source.get("unit_scale_to_meters")
    status = (
        source.get("coordinate_unit_status")
        or source.get("unit_status")
        or source.get("source_unit_status")
    )
    if status in (None, "") and str(source.get("status") or "") in _UNIT_STATUS_VALUES:
        status = source.get("status")
    basis = source.get("unit_conversion_basis") or source.get("unit_resolution_basis")
    if basis in (None, "") and (
        source.get("scale_to_meters") is not None
        or source.get("unit_scale_to_meters") is not None
    ):
        basis = source.get("basis")
    return {
        "name": source.get("name")
        or source.get("unit_name")
        or source.get("length_unit")
        or source.get("source_length_unit"),
        "status": status,
        "scale_to_meters": scale,
        "basis": basis,
    }


def _millimeters_in_native(item: Mapping[str, Any], value_mm: float) -> float | None:
    return millimeters_to_native(value_mm, _geometry_unit_context(item))


def _native_distance_in_millimeters(
    item: Mapping[str, Any], value: float
) -> float | None:
    return native_to_millimeters(value, _geometry_unit_context(item))


def _wall_thickness_native(wall: Mapping[str, Any]) -> float | None:
    native = _number(wall.get("thickness_native"))
    if native is not None and native > 0:
        return native
    thickness_mm = _wall_thickness(wall)
    if thickness_mm is None:
        return None
    return millimeters_to_native(thickness_mm, _geometry_unit_context(wall))


def _wall_thickness(wall: Mapping[str, Any]) -> float | None:
    for key in ("thickness_mm", "measured_thickness_mm"):
        value = _number(wall.get(key))
        if value is not None and value > 0:
            return value
    return None


def _subtract(
    left: tuple[float, float], right: tuple[float, float]
) -> tuple[float, float]:
    return left[0] - right[0], left[1] - right[1]


def _distance(left: tuple[float, float], right: tuple[float, float]) -> float:
    return math.hypot(left[0] - right[0], left[1] - right[1])


def _unit(value: tuple[float, float]) -> tuple[float, float] | None:
    length = math.hypot(value[0], value[1])
    if length <= 1e-9:
        return None
    return value[0] / length, value[1] / length


def _dot(left: tuple[float, float], right: tuple[float, float]) -> float:
    return left[0] * right[0] + left[1] * right[1]


def _distance_to_line(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    direction = _unit(_subtract(end, start))
    if direction is None:
        return _distance(point, start)
    return abs(_subtract(point, start)[0] * direction[1] - _subtract(point, start)[1] * direction[0])


def _span_on_axis(
    start: tuple[float, float],
    end: tuple[float, float],
    origin: tuple[float, float],
    direction: tuple[float, float],
) -> tuple[float, float]:
    first = _dot(_subtract(start, origin), direction)
    last = _dot(_subtract(end, origin), direction)
    return (first, last) if first <= last else (last, first)


def _interval_overlap(
    left: tuple[float, float], right: tuple[float, float]
) -> float:
    return max(0.0, min(left[1], right[1]) - max(left[0], right[0]))


def _interval_gap(left: tuple[float, float], right: tuple[float, float]) -> float:
    if _interval_overlap(left, right) > 0:
        return 0.0
    return max(0.0, max(left[0], right[0]) - min(left[1], right[1]))


def _along_axis_within(value: float, limit: float, paper_slack: float) -> bool:
    """沿轴比较。paper_slack 是 GB 40mm 图面量子，不是就近带宽。"""

    slack = paper_slack if paper_slack > 0 else 1e-9
    return value <= limit + slack


def _union_length(spans: Sequence[tuple[float, float]]) -> float:
    ordered = sorted(
        (min(start, end), max(start, end)) for start, end in spans if start != end
    )
    if not ordered:
        return 0.0
    total = 0.0
    cursor_start, cursor_end = ordered[0]
    for start, end in ordered[1:]:
        if start <= cursor_end:
            cursor_end = max(cursor_end, end)
            continue
        total += cursor_end - cursor_start
        cursor_start, cursor_end = start, end
    return total + cursor_end - cursor_start


def _axis_length(axis: Mapping[str, Any]) -> float:
    start, end = _point(axis.get("start")), _point(axis.get("end"))
    return _distance(start, end) if start is not None and end is not None else 0.0


def _canonical_points(
    start: tuple[float, float], end: tuple[float, float]
) -> tuple[tuple[float, float], tuple[float, float]]:
    return (start, end) if start <= end else (end, start)


def _canonical_axis_key(axis: Mapping[str, Any]) -> tuple[float, ...]:
    start, end = _point(axis.get("start")), _point(axis.get("end"))
    if start is None or end is None:
        return ()
    start, end = _canonical_points(start, end)
    return tuple(round(value, 6) for value in (*start, *end))
