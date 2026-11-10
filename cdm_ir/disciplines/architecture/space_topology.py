"""Deterministic wall-centreline space topology for architecture plans.

The module consumes only materialized ``WallRun`` records: rejected or
ambiguous wall candidates never enter this boundary graph.  Door/window marks,
area notes, room names and layer names do not create space geometry.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from statistics import median
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.spatial.loops import SegmentInput, find_atomic_planar_faces


Point2 = tuple[float, float]


@dataclass(frozen=True)
class SpaceTopologyResult:
    cells: tuple[dict[str, Any], ...]
    opening_incidence: Mapping[str, tuple[str, ...]]
    scope_reports: tuple[dict[str, Any], ...]
    rejected_openings: tuple[dict[str, Any], ...]


def derive_space_cells(
    wall_runs: Sequence[Mapping[str, Any]],
    opening_instances: Sequence[Mapping[str, Any]] = (),
    *,
    snap_tol: float = 1e-6,
) -> SpaceTopologyResult:
    """Derive minimal bounded cells independently in every plan/storey scope.

    The boundary is explicitly a ``wall_centerline_reference_boundary``.
    ``snap_tol`` is numeric tolerance only.  Semantic corner repair derives its
    local limit from the two participating wall thicknesses, while a door gap
    is closed only by an ``OpeningInstance`` whose stored host resolution is
    ``resolved_unique``.
    """

    grouped: dict[tuple[str, str, str, str, str], list[Mapping[str, Any]]] = {}
    for wall in wall_runs:
        if not _eligible_wall_run(wall):
            continue
        scope = _scope_key(wall)
        grouped.setdefault(scope, []).append(wall)

    openings_by_host: dict[str, list[Mapping[str, Any]]] = {}
    for opening in opening_instances:
        host_ref = str(opening.get("host_wall_ref") or "")
        if host_ref:
            openings_by_host.setdefault(host_ref, []).append(opening)

    cells: list[dict[str, Any]] = []
    rejected_openings: list[dict[str, Any]] = []
    scope_reports: list[dict[str, Any]] = []
    incidence_members: dict[str, list[str]] = {}
    for scope, walls in sorted(grouped.items()):
        walls = sorted(walls, key=_wall_ref)
        base, repairs, ambiguous_repairs = _wall_boundary_segments(walls, snap_tol)
        wall_by_ref = {_wall_ref(item): item for item in walls}
        virtual: list[SegmentInput] = []
        virtual_intervals: list[dict[str, Any]] = []
        for host_ref, host in sorted(wall_by_ref.items()):
            for opening in sorted(
                openings_by_host.get(host_ref, ()),
                key=_opening_ref,
            ):
                interval, rejection = _opening_boundary_interval(
                    opening,
                    host,
                    scope,
                    snap_tol,
                )
                if rejection is not None:
                    rejected_openings.append(rejection)
                    continue
                assert interval is not None
                virtual_intervals.append(interval)
                virtual.append(
                    SegmentInput(
                        start=tuple(interval["start"]),
                        end=tuple(interval["end"]),
                        source_ref={
                            "boundary_kind": "opening_boundary_closure",
                            "opening_ref": interval["opening_ref"],
                            "host_wall_ref": host_ref,
                            "wall_ref": host_ref,
                            "evidence_refs": interval["evidence_refs"],
                        },
                    )
                )

        planar = find_atomic_planar_faces([*base, *virtual], snap_tol=snap_tol)
        scope_id = _scope_id(scope)
        group_cells: list[dict[str, Any]] = []
        topology_admissible = (
            not ambiguous_repairs
            and all(scope[:3])
            and _unit_scale_to_meters(scope[4]) is not None
        )
        for face in planar.faces:
            cell = _cell_from_face(
                face,
                scope,
                scope_id,
                wall_by_ref,
                repairs,
                virtual_intervals,
                topology_admissible=topology_admissible,
            )
            group_cells.append(cell)
        cells.extend(group_cells)
        for cell in group_cells:
            if not cell["topology_admissible"]:
                continue
            for opening_ref in cell["boundary_opening_refs"]:
                incidence_members.setdefault(opening_ref, []).append(cell["space_cell_id"])
        scope_reports.append(
            {
                "scope_id": scope_id,
                "building_ref": scope[0] or None,
                "view_ref": scope[1] or None,
                "coordinate_frame_ref": scope[2] or None,
                "storey_scope_key": scope[3] or None,
                "axis_unit": scope[4] or None,
                "wall_count": len(walls),
                "opening_closure_count": len(virtual_intervals),
                "junction_repairs": repairs,
                "ambiguous_junction_repairs": ambiguous_repairs,
                "planar_status": planar.status,
                "atomic_face_count": len(planar.faces),
                "sliver_face_count": sum(
                    cell["space_scale_admission"]["status"] == "rejected_sliver"
                    for cell in group_cells
                ),
                "pruned_edge_count": planar.pruned_edge_count,
                "pruned_edges": [edge.to_record() for edge in planar.pruned_edges],
                "invalid_walk_count": planar.invalid_walk_count,
                "invalid_component_count": planar.invalid_component_count,
                "topology_admissible": topology_admissible,
                "scope_complete": bool(
                    all(scope[:4]) and _unit_scale_to_meters(scope[4]) is not None
                ),
            }
        )

    opening_incidence = {
        opening_ref: tuple(sorted(set(space_refs)))
        for opening_ref, space_refs in sorted(incidence_members.items())
        if len(set(space_refs)) == 2
    }
    cells.sort(key=lambda item: item["space_cell_id"])
    rejected_openings.sort(
        key=lambda item: (str(item.get("opening_ref") or ""), item["basis"])
    )
    return SpaceTopologyResult(
        cells=tuple(cells),
        opening_incidence=opening_incidence,
        scope_reports=tuple(scope_reports),
        rejected_openings=tuple(rejected_openings),
    )


def _eligible_wall_run(wall: Mapping[str, Any]) -> bool:
    if str(wall.get("object_type") or "") != "WallRun":
        return False
    resolution = wall.get("wall_resolution")
    if isinstance(resolution, Mapping) and resolution.get("status") != "selected":
        return False
    return bool(_wall_ref(wall) and _axis(wall))


def _scope_key(wall: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    level_scope = wall.get("level_scope")
    if not isinstance(level_scope, Mapping):
        level_scope = {}
    storey = ""
    if level_scope.get("status") == "resolved":
        storey = str(
            level_scope.get("storey_scope_ref")
            or level_scope.get("level_ref")
            or _canonical(level_scope)
        )
    axis = wall.get("axis") if isinstance(wall.get("axis"), Mapping) else {}
    return (
        str(wall.get("building_ref") or ""),
        str(wall.get("view_ref") or ""),
        str(wall.get("coordinate_frame_ref") or ""),
        storey,
        str(axis.get("unit") or "").lower(),
    )


def _wall_boundary_segments(
    walls: Sequence[Mapping[str, Any]],
    snap_tol: float,
) -> tuple[list[SegmentInput], list[dict[str, Any]], list[dict[str, Any]]]:
    geometry: list[dict[str, Any]] = []
    for wall in walls:
        axis = _axis(wall)
        if axis is None:
            continue
        thickness = _thickness_in_axis_units(wall)
        geometry.append(
            {
                "wall": wall,
                "wall_ref": _wall_ref(wall),
                "start": axis[0],
                "end": axis[1],
                "thickness": thickness,
            }
        )

    proposals: dict[tuple[int, int], list[Point2]] = {}
    repairs: list[dict[str, Any]] = []
    for left_index, left in enumerate(geometry):
        for right_index in range(left_index + 1, len(geometry)):
            right = geometry[right_index]
            proposal = _junction_proposal(left, right, snap_tol)
            if proposal is None:
                continue
            intersection, left_endpoint, right_endpoint = proposal
            if left_endpoint is not None:
                proposals.setdefault((left_index, left_endpoint), []).append(intersection)
            if right_endpoint is not None:
                proposals.setdefault((right_index, right_endpoint), []).append(intersection)
            if left_endpoint is not None or right_endpoint is not None:
                repairs.append(
                    {
                        "basis": "wall_band_explained_centerline_junction",
                        "wall_refs": [left["wall_ref"], right["wall_ref"]],
                        "intersection": list(intersection),
                    }
                )

    ambiguous: list[dict[str, Any]] = []
    for (wall_index, endpoint), points in sorted(proposals.items()):
        distinct = _distinct_points(points, snap_tol)
        if len(distinct) == 1:
            key = "start" if endpoint == 0 else "end"
            geometry[wall_index][key] = distinct[0]
        else:
            ambiguous.append(
                {
                    "basis": "multiple_wall_band_junction_targets",
                    "wall_ref": geometry[wall_index]["wall_ref"],
                    "endpoint": "start" if endpoint == 0 else "end",
                    "alternatives": [list(point) for point in distinct],
                }
            )

    segments = [
        SegmentInput(
            start=item["start"],
            end=item["end"],
            source_ref={
                "boundary_kind": "wall_centerline",
                "wall_ref": item["wall_ref"],
                "evidence_refs": list(item["wall"].get("evidence_refs") or ()),
            },
        )
        for item in geometry
        if _distance(item["start"], item["end"]) > snap_tol
    ]
    repairs.sort(key=lambda item: (item["wall_refs"], item["intersection"]))
    return segments, repairs, ambiguous


def _junction_proposal(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    snap_tol: float,
) -> tuple[Point2, int | None, int | None] | None:
    left_thickness = left.get("thickness")
    right_thickness = right.get("thickness")
    if not isinstance(left_thickness, float) or not isinstance(right_thickness, float):
        return None
    a0, a1 = left["start"], left["end"]
    b0, b1 = right["start"], right["end"]
    r = (a1[0] - a0[0], a1[1] - a0[1])
    s = (b1[0] - b0[0], b1[1] - b0[1])
    denominator = _cross(r, s)
    left_length, right_length = math.hypot(*r), math.hypot(*s)
    if left_length <= snap_tol or right_length <= snap_tol:
        return None
    if abs(denominator) <= 1e-9 * left_length * right_length:
        return None
    delta = (b0[0] - a0[0], b0[1] - a0[1])
    left_t = _cross(delta, s) / denominator
    right_t = _cross(delta, r) / denominator
    left_extension, left_endpoint = _extension_distance(left_t, left_length)
    right_extension, right_endpoint = _extension_distance(right_t, right_length)
    if left_extension > right_thickness / 2.0 + snap_tol:
        return None
    if right_extension > left_thickness / 2.0 + snap_tol:
        return None
    intersection = (a0[0] + left_t * r[0], a0[1] + left_t * r[1])
    return intersection, left_endpoint, right_endpoint


def _extension_distance(parameter: float, length: float) -> tuple[float, int | None]:
    if parameter < 0.0:
        return -parameter * length, 0
    if parameter > 1.0:
        return (parameter - 1.0) * length, 1
    return 0.0, None


def _opening_boundary_interval(
    opening: Mapping[str, Any],
    host: Mapping[str, Any],
    scope: tuple[str, str, str, str, str],
    snap_tol: float,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    opening_ref = _opening_ref(opening)
    plan = opening.get("plan_geometry")
    plan = plan if isinstance(plan, Mapping) else {}
    resolution = plan.get("host_resolution")
    resolution = resolution if isinstance(resolution, Mapping) else {}
    if resolution.get("status") != "resolved_unique" or str(
        resolution.get("host_wall_ref") or ""
    ) != _wall_ref(host):
        return None, {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "basis": "opening_host_not_resolved_unique",
        }
    if _opening_scope_key(opening, host) != scope:
        return None, {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "basis": "opening_scope_mismatch",
        }
    start, end = _point(plan.get("start")), _point(plan.get("end"))
    host_axis = _axis(host)
    thickness = _thickness_in_axis_units(host)
    if start is None or end is None or host_axis is None or thickness is None:
        return None, {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "basis": "opening_interval_or_host_geometry_missing",
        }
    origin, finish = host_axis
    direction = _unit(origin, finish)
    if direction is None:
        return None, {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "basis": "degenerate_host_wall_axis",
        }
    host_length = _distance(origin, finish)
    start_distance = _distance_to_line(start, origin, direction)
    end_distance = _distance_to_line(end, origin, direction)
    if max(start_distance, end_distance) > thickness + snap_tol:
        return None, {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "basis": "opening_interval_outside_host_wall_band",
        }
    start_parameter = _dot((start[0] - origin[0], start[1] - origin[1]), direction)
    end_parameter = _dot((end[0] - origin[0], end[1] - origin[1]), direction)
    lower, upper = sorted((start_parameter, end_parameter))
    if lower < -thickness / 2.0 - snap_tol or upper > host_length + thickness / 2.0 + snap_tol:
        return None, {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "basis": "opening_interval_outside_host_wall_span",
        }
    lower = max(0.0, lower)
    upper = min(host_length, upper)
    projected_start = (origin[0] + lower * direction[0], origin[1] + lower * direction[1])
    projected_end = (origin[0] + upper * direction[0], origin[1] + upper * direction[1])
    if _distance(projected_start, projected_end) <= snap_tol:
        return None, {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "basis": "degenerate_projected_opening_interval",
        }
    evidence = _unique_strings(
        [
            *(opening.get("evidence_refs") or ()),
            *(host.get("evidence_refs") or ()),
        ]
    )
    return (
        {
            "opening_ref": opening_ref,
            "host_wall_ref": _wall_ref(host),
            "start": list(projected_start),
            "end": list(projected_end),
            "basis": "resolved_unique_host_opening_boundary_closure",
            "evidence_refs": list(evidence),
        },
        None,
    )


def _opening_scope_key(
    opening: Mapping[str, Any],
    host: Mapping[str, Any],
) -> tuple[str, str, str, str, str]:
    combined = dict(host)
    for key in ("building_ref", "view_ref", "coordinate_frame_ref", "level_scope"):
        if opening.get(key) is not None:
            combined[key] = opening[key]
    return _scope_key(combined)


def _cell_from_face(
    face: Any,
    scope: tuple[str, str, str, str, str],
    scope_id: str,
    walls: Mapping[str, Mapping[str, Any]],
    repairs: Sequence[Mapping[str, Any]],
    virtual_intervals: Sequence[Mapping[str, Any]],
    *,
    topology_admissible: bool,
) -> dict[str, Any]:
    boundary: list[dict[str, Any]] = []
    ordered_identity: list[dict[str, Any]] = []
    wall_refs: list[str] = []
    opening_refs: list[str] = []
    evidence_refs: list[str] = []
    for edge in face.boundary_edges:
        edge_walls = _unique_strings(
            ref.get("wall_ref")
            for ref in edge.source_refs
            if ref.get("wall_ref")
        )
        edge_openings = _unique_strings(
            ref.get("opening_ref")
            for ref in edge.source_refs
            if ref.get("opening_ref")
        )
        edge_evidence = _unique_strings(
            value
            for ref in edge.source_refs
            for value in ref.get("evidence_refs") or ()
        )
        wall_refs.extend(edge_walls)
        opening_refs.extend(edge_openings)
        evidence_refs.extend(edge_evidence)
        boundary.append(
            {
                "start": list(edge.start),
                "end": list(edge.end),
                "wall_refs": list(edge_walls),
                "opening_refs": list(edge_openings),
                "basis": (
                    "wall_centerline_with_opening_overlay"
                    if edge_openings
                    else "wall_centerline"
                ),
            }
        )
        ordered_identity.append(
            {
                "wall_refs": list(edge_walls),
            }
        )
    wall_refs_tuple = _unique_strings(wall_refs)
    opening_refs_tuple = _unique_strings(opening_refs)
    space_scale_admission = _space_scale_admission(
        face.vertices,
        (walls[ref] for ref in wall_refs_tuple if ref in walls),
        axis_unit=scope[4],
    )
    identity = _canonical(
        {
            "scope_id": scope_id,
            "ordered_boundary_refs": _canonical_boundary_refs(ordered_identity),
            "holes": len(face.holes),
        }
    )
    cell_id = "space-cell:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    unit_scale = _unit_scale_to_meters(scope[4])
    reference_area = face.area * unit_scale * unit_scale if unit_scale is not None else None
    storey_ref = _storey_ref_from_walls(walls.values())
    level_scope = _level_scope_from_walls(walls.values())
    vertical = _vertical_range(walls[ref] for ref in wall_refs_tuple if ref in walls)
    missing = []
    if not scope[0]:
        missing.append("building_ref")
    if not scope[1]:
        missing.append("view_ref")
    if not scope[2]:
        missing.append("coordinate_frame_ref")
    if not scope[3]:
        missing.append("storey_scope")
    if not scope[4] or unit_scale is None:
        missing.append("axis_unit")
    if storey_ref is None:
        missing.append("storey_ref")
    if reference_area is None:
        missing.append("reference_area_m2")
    if vertical[0] is None:
        missing.append("bottom_elevation_m")
    if vertical[1] is None:
        missing.append("top_elevation_m")
    admissible = topology_admissible and not any(
        name in missing
        for name in (
            "building_ref",
            "view_ref",
            "coordinate_frame_ref",
            "reference_area_m2",
        )
    ) and space_scale_admission["status"] == "admitted"
    return {
        "space_cell_id": cell_id,
        "identity_key": identity,
        "identity_basis": "ordered_wall_boundary_refs_in_isolated_plan_scope",
        "building_ref": scope[0] or None,
        "view_ref": scope[1] or None,
        "coordinate_frame_ref": scope[2] or None,
        "storey_scope_key": scope[3] or None,
        "storey_ref": storey_ref,
        "level_scope": level_scope,
        "boundary_kind": "wall_centerline_reference_boundary",
        "boundary": boundary,
        "vertices": [list(point) for point in face.vertices],
        "holes": [[list(point) for point in ring] for ring in face.holes],
        "boundary_wall_refs": list(wall_refs_tuple),
        "boundary_opening_refs": list(opening_refs_tuple),
        "reference_area_m2": reference_area,
        "space_kind": None,
        "space_kind_status": "unresolved",
        "bottom_elevation_m": vertical[0],
        "top_elevation_m": vertical[1],
        "space_scale_admission": space_scale_admission,
        "topology_admissible": admissible,
        "junction_repairs": [
            dict(item)
            for item in repairs
            if set(item.get("wall_refs") or ()).intersection(wall_refs_tuple)
        ],
        "opening_boundary_intervals": [
            dict(item)
            for item in virtual_intervals
            if item.get("opening_ref") in opening_refs_tuple
        ],
        "missing_parameters": missing,
        "completeness_status": (
            "unresolved_topology"
            if not admissible
            else "partial_scope"
            if storey_ref is None
            else "complete"
            if vertical[0] is not None and vertical[1] is not None
            else "partial_vertical"
        ),
        "evidence_refs": list(_unique_strings(evidence_refs)),
    }


def _storey_ref_from_walls(walls: Iterable[Mapping[str, Any]]) -> str | None:
    refs = {
        str(scope.get("storey_scope_ref"))
        for wall in walls
        for scope in [wall.get("level_scope")]
        if isinstance(scope, Mapping) and scope.get("storey_scope_ref")
    }
    return next(iter(refs)) if len(refs) == 1 else None


def _level_scope_from_walls(
    walls: Iterable[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    scopes = {
        _canonical(scope): dict(scope)
        for wall in walls
        for scope in [wall.get("level_scope")]
        if isinstance(scope, Mapping) and scope
    }
    return next(iter(scopes.values())) if len(scopes) == 1 else None


def _vertical_range(
    walls: Iterable[Mapping[str, Any]],
) -> tuple[float | None, float | None]:
    items = list(walls)

    def common(field: str) -> float | None:
        if not items or any(item.get(field) is None for item in items):
            return None
        values = {round(float(item[field]), 9) for item in items}
        return next(iter(values)) if len(values) == 1 else None

    return common("bottom_elevation_m"), common("top_elevation_m")


def _space_scale_admission(
    vertices: Sequence[Point2],
    boundary_walls: Iterable[Mapping[str, Any]],
    *,
    axis_unit: str,
) -> dict[str, Any]:
    """Reject bounded faces that cannot span more than their boundary walls."""

    clear_span = _minimum_feret_width(vertices)
    thicknesses = [
        value
        for wall in boundary_walls
        for value in [_reference_wall_thickness_in_axis_units(wall)]
        if value is not None
    ]
    reference_thickness = float(median(thicknesses)) if thicknesses else None
    ratio = (
        clear_span / reference_thickness
        if clear_span is not None and reference_thickness is not None
        else None
    )
    rejected = (
        clear_span is not None
        and reference_thickness is not None
        and clear_span <= reference_thickness
    )
    unresolved_basis = (
        "unresolved_clear_span"
        if clear_span is None
        else "missing_boundary_wall_thickness_reference"
        if reference_thickness is None
        else None
    )
    return {
        "status": (
            "rejected_sliver"
            if rejected
            else "admitted"
            if clear_span is not None and reference_thickness is not None
            else "unresolved"
        ),
        "basis": "convex_hull_minimum_feret_width_vs_median_boundary_wall_thickness",
        "rejection_basis": (
            "sliver:clear_span_not_greater_than_reference_wall_thickness"
            if rejected
            else unresolved_basis
        ),
        "metric": {
            "name": "minimum_feret_clear_span_to_reference_wall_thickness",
            "clear_span": clear_span,
            "reference_wall_thickness": reference_thickness,
            "clear_span_to_wall_thickness_ratio": ratio,
            "axis_unit": axis_unit or None,
            "boundary_wall_thickness_sample_count": len(thicknesses),
            "reference_wall_thickness_basis": (
                "median_measured_thickness_fallback_thickness"
            ),
        },
    }


def _axis(wall: Mapping[str, Any]) -> tuple[Point2, Point2] | None:
    axis = wall.get("axis")
    if not isinstance(axis, Mapping):
        return None
    start, end = _point(axis.get("start")), _point(axis.get("end"))
    if start is None or end is None or start == end:
        return None
    return start, end


def _thickness_in_axis_units(wall: Mapping[str, Any]) -> float | None:
    return _first_thickness_in_axis_units(
        wall,
        ("measured_thickness_mm", "thickness_mm"),
    )


def _reference_wall_thickness_in_axis_units(
    wall: Mapping[str, Any],
) -> float | None:
    return _first_thickness_in_axis_units(
        wall,
        ("measured_thickness_mm", "thickness_mm"),
    )


def _first_thickness_in_axis_units(
    wall: Mapping[str, Any],
    fields: Sequence[str],
) -> float | None:
    axis = wall.get("axis") if isinstance(wall.get("axis"), Mapping) else {}
    unit = str(axis.get("unit") or "").lower()
    for field in fields:
        try:
            thickness_mm = float(wall.get(field))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(thickness_mm) or thickness_mm <= 0.0:
            continue
        if unit in {"m", "meter", "metre", "meters", "metres"}:
            return thickness_mm / 1000.0
        if unit in {"cm", "centimeter", "centimetre"}:
            return thickness_mm / 10.0
        if unit in {"mm", "millimeter", "millimetre"}:
            return thickness_mm
    return None


def _unit_scale_to_meters(unit: str) -> float | None:
    return {
        "mm": 0.001,
        "millimeter": 0.001,
        "millimetre": 0.001,
        "cm": 0.01,
        "centimeter": 0.01,
        "centimetre": 0.01,
        "m": 1.0,
        "meter": 1.0,
        "metre": 1.0,
        "meters": 1.0,
        "metres": 1.0,
    }.get(unit)


def _wall_ref(wall: Mapping[str, Any]) -> str:
    return str(wall.get("wall_run_id") or wall.get("run_ref") or "")


def _opening_ref(opening: Mapping[str, Any]) -> str:
    return str(opening.get("opening_instance_id") or "")


def _point(value: Any) -> Point2 | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 2:
        return None
    try:
        point = (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None
    return point if all(math.isfinite(item) for item in point) else None


def _unit(start: Point2, end: Point2) -> Point2 | None:
    length = _distance(start, end)
    if length <= 0.0:
        return None
    return ((end[0] - start[0]) / length, (end[1] - start[1]) / length)


def _distance_to_line(point: Point2, origin: Point2, direction: Point2) -> float:
    return abs(_cross((point[0] - origin[0], point[1] - origin[1]), direction))


def _distance(left: Point2, right: Point2) -> float:
    return math.hypot(right[0] - left[0], right[1] - left[1])


def _minimum_feret_width(vertices: Sequence[Point2]) -> float | None:
    hull = _convex_hull(vertices)
    if len(hull) < 3:
        return None
    widths: list[float] = []
    for start, end in zip(hull, (*hull[1:], hull[0])):
        edge = (end[0] - start[0], end[1] - start[1])
        length = math.hypot(*edge)
        if length <= 0.0:
            continue
        projections = [
            _cross(edge, (point[0] - start[0], point[1] - start[1])) / length
            for point in hull
        ]
        widths.append(max(projections) - min(projections))
    if not widths:
        return None
    width = min(widths)
    return width if math.isfinite(width) and width > 0.0 else None


def _convex_hull(points: Sequence[Point2]) -> tuple[Point2, ...]:
    ordered = sorted(set(points))
    if len(ordered) <= 1:
        return tuple(ordered)

    def half(items: Iterable[Point2]) -> list[Point2]:
        result: list[Point2] = []
        for point in items:
            while len(result) >= 2 and _cross(
                (
                    result[-1][0] - result[-2][0],
                    result[-1][1] - result[-2][1],
                ),
                (point[0] - result[-1][0], point[1] - result[-1][1]),
            ) <= 0.0:
                result.pop()
            result.append(point)
        return result

    lower = half(ordered)
    upper = half(reversed(ordered))
    return tuple((*lower[:-1], *upper[:-1]))


def _cross(left: Point2, right: Point2) -> float:
    return left[0] * right[1] - left[1] * right[0]


def _dot(left: Point2, right: Point2) -> float:
    return left[0] * right[0] + left[1] * right[1]


def _distinct_points(points: Iterable[Point2], tolerance: float) -> list[Point2]:
    found: list[Point2] = []
    for point in sorted(points):
        if any(_distance(point, existing) <= tolerance for existing in found):
            continue
        found.append(point)
    return found


def _unique_strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(value) for value in values if str(value or "").strip()}))


def _scope_id(scope: tuple[str, str, str, str, str]) -> str:
    return "space-scope:" + hashlib.sha256(
        _canonical(scope).encode("utf-8")
    ).hexdigest()[:16]


def _canonical_boundary_refs(
    items: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Make a cyclic boundary identity independent of start and direction."""

    if not items:
        return []
    collapsed: list[str] = []
    for item in items:
        value = _canonical(item)
        if not collapsed or collapsed[-1] != value:
            collapsed.append(value)
    if len(collapsed) > 1 and collapsed[0] == collapsed[-1]:
        collapsed.pop()
    values = tuple(collapsed)
    reverse = tuple(reversed(values))
    variants = [
        values[index:] + values[:index]
        for index in range(len(values))
    ]
    variants.extend(
        reverse[index:] + reverse[:index]
        for index in range(len(reverse))
    )
    chosen = min(variants)
    return [json.loads(value) for value in chosen]


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
