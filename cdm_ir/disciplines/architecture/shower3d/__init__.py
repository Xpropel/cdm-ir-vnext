"""Architecture adapters for the deterministic 3D_Shower scene contract.

The adapters only join records explicitly supplied through :class:`AdapterInput`.
They do not reopen DWG files, run extractors, infer nearest hosts, or manufacture
units and vertical values.  Door/window scene objects deliberately carry two
representations: a physical ``opening_void`` and an unthickened fill face.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.structure.shower3d.catalog import display_clip
from cdm_ir.preview.shower3d_adapters import AdapterInput, AdapterRegistry
from cdm_ir.preview.shower3d_scene import DimensionRecord, SceneObject


WALL_DIMENSIONS = (
    ("length", "L"),
    ("thickness", "t"),
    ("height", "H"),
    ("bottom_elevation", "Zb"),
    ("top_elevation", "Zt"),
)
OPENING_DIMENSIONS = (
    ("width", "W"),
    ("height", "H"),
    ("sill_height", "S"),
    ("bottom_elevation", "Zb"),
    ("top_elevation", "Zt"),
    ("host_wall_thickness", "tw"),
)

_UNIT_SCALE_TO_M = {
    "m": 1.0,
    "meter": 1.0,
    "meters": 1.0,
    "metre": 1.0,
    "metres": 1.0,
    "mm": 0.001,
    "millimeter": 0.001,
    "millimeters": 0.001,
    "millimetre": 0.001,
    "millimetres": 0.001,
}
_EVIDENCE_PREFIXES = (
    "source-record:",
    "occurrence:",
    "assertion:",
    "observation:",
    "assembly-edge:",
    "storey:",
)


@dataclass(frozen=True, slots=True)
class WallSceneAdapter:
    extractor_id: str = "wall_leaf_extractor"
    solid_type: str = "wall_leaf"

    def adapt(self, source: AdapterInput) -> SceneObject | None:
        candidate_ids = _candidate_ids(source)
        trace_candidate_ids = _traceable_candidate_ids(source, candidate_ids)
        wall = _unique_building_object(
            source,
            object_type="WallRun",
            candidate_ids=candidate_ids,
        )
        wall_record = wall or {}
        wall_id = _object_id(wall_record)
        solid_id = str(source.solid.get("solid_id") or "").strip()
        if not solid_id:
            return None
        # L6 WallRun may merge many selected leaves. Scene identity is the
        # solid, not the run; reuse of wall_id here produced duplicate
        # scene_object_ids (212 unique in 254 Y-7 objects).
        scene_object_id = _scene_object_id(source.project_ref, solid_id)

        identity_status = _wall_identity_status(source.candidate)
        axis, thickness_m, unit_resolved = _wall_geometry(source.solid)
        wall_evidence = _refs(source.solid, source.candidate, wall_record)
        z_bottom, z_top, z_status = _wall_vertical(source.solid, wall_record)
        z_evidence = _refs(source.solid, wall_record, source.vertical_system)

        length_m = _axis_length(axis)
        height_m = _positive_difference(z_top, z_bottom)
        anchored_height_m = height_m if axis is not None else None
        anchored_bottom_m = z_bottom if axis is not None else None
        anchored_top_m = z_top if axis is not None else None
        dimensions = (
            _dimension(
                "length",
                "L",
                length_m,
                evidence=wall_evidence,
                anchors=_axis_anchors(axis, z_bottom),
                derivation="wall axis end-to-end distance",
            ),
            _dimension(
                "thickness",
                "t",
                thickness_m,
                evidence=wall_evidence,
                anchors=_thickness_anchors(axis, thickness_m, z_bottom),
                derivation="selected wall-leaf band thickness",
            ),
            _dimension(
                "height",
                "H",
                anchored_height_m,
                evidence=z_evidence,
                anchors=_height_anchors(axis, z_bottom, z_top),
                derivation="top elevation minus bottom elevation",
                preferred_status=_z_dimension_status(z_status),
            ),
            _dimension(
                "bottom_elevation",
                "Zb",
                anchored_bottom_m,
                evidence=z_evidence,
                anchors=_elevation_anchor(axis, z_bottom),
                derivation="wall bottom elevation",
                preferred_status=_z_dimension_status(z_status),
            ),
            _dimension(
                "top_elevation",
                "Zt",
                anchored_top_m,
                evidence=z_evidence,
                anchors=_elevation_anchor(axis, z_top),
                derivation="wall top elevation",
                preferred_status=_z_dimension_status(z_status),
            ),
        )
        missing = list(_missing_dimensions(dimensions))
        if not trace_candidate_ids:
            missing.append("candidate_record")
        if not wall_id:
            missing.append("building_object")

        fully_resolved = (
            identity_status == "selected"
            and bool(trace_candidate_ids)
            and bool(wall_id)
            and unit_resolved
            and axis is not None
            and thickness_m is not None
            and height_m is not None
        )
        if fully_resolved:
            render_mode = "solid"
            geometry_status = "parameterized"
        elif identity_status == "selected" and unit_resolved and axis is not None:
            render_mode = "outline"
            geometry_status = "recorded_plan"
        else:
            render_mode = "skip"
            geometry_status = "unresolved"

        wall_conflicts: tuple[Mapping[str, Any], ...] = ()
        if identity_status == "ambiguous":
            wall_conflicts = (
                {
                    "field": "wall_identity",
                    "status": "conflict",
                    "evidence_refs": list(wall_evidence),
                },
            )
            object_status = "conflict"
        elif not trace_candidate_ids and not wall_id:
            object_status = "unresolved"
        elif not trace_candidate_ids or not wall_id:
            object_status = "degraded"
        elif fully_resolved:
            object_status = (
                "evidenced"
                if z_status == "evidenced"
                else "derived_from_storey_map"
                if z_status == "derived_from_storey_map"
                else "derived_from_geometry"
            )
        else:
            object_status = "unresolved"

        clip, no_overlap, _clip_refs = display_clip(
            source, z_bottom=z_bottom, z_top=z_top
        )
        if no_overlap:
            render_mode = "skip"
            missing.append("display_clip_overlap")

        geometry = (
            {
                "kind": "wall_axis_extrusion",
                "length_unit": "m",
                "axis": _axis_dict(axis),
                "thickness_m": thickness_m,
                "z_bottom_m": z_bottom,
                "z_top_m": z_top,
                "representations": [
                    {
                        "role": "wall_fill",
                        "kind": "axis_extrusion",
                        "axis": _axis_dict(axis),
                        "depth_m": thickness_m,
                        "z_bottom_m": z_bottom,
                        "z_top_m": z_top,
                        "status": "solid" if fully_resolved else "outline",
                    }
                ],
            }
            if unit_resolved
            else {
                "kind": "unresolved",
                "length_unit": "unresolved",
                "representations": [],
            }
        )
        return SceneObject(
            scene_object_id=scene_object_id,
            project_ref=source.project_ref,
            discipline="architecture",
            extractor_id=self.extractor_id,
            solid_id=solid_id,
            solid_type=self.solid_type,
            candidate_group_ids=trace_candidate_ids,
            building_object_ids=(wall_id,) if wall_id else (),
            storey_refs=_augment_storey_refs(
                source, z_bottom, z_top, _storey_refs(source.solid, wall_record)
            ),
            geometry=geometry,
            dimensions=dimensions,
            z_bottom_m=z_bottom,
            z_top_m=z_top,
            geometry_status=geometry_status,
            z_status=z_status,
            identity_status=identity_status,
            render_mode=render_mode,
            status=object_status,
            evidence_refs=wall_evidence + tuple(
                item for item in z_evidence if item not in wall_evidence
            ),
            missing_fields=tuple(sorted(set(missing))),
            conflicts=wall_conflicts,
            display_clip=clip,
            display={
                "label": str(wall_record.get("member_mark") or scene_object_id),
                "dimension_kinds": [item[0] for item in WALL_DIMENSIONS],
                "source_candidate_group_ids": list(candidate_ids),
                "clip_status": (
                    "no_z_overlap" if no_overlap else ("clipped" if clip else "full")
                ),
            },
        )


@dataclass(frozen=True, slots=True)
class OpeningSceneAdapter:
    extractor_id: str
    solid_type: str
    fill_object_type: str
    fill_role: str

    def adapt(self, source: AdapterInput) -> SceneObject | None:
        candidate_ids = _candidate_ids(source)
        trace_candidate_ids = _traceable_candidate_ids(source, candidate_ids)
        fill = _unique_building_object(
            source,
            object_type=self.fill_object_type,
            candidate_ids=candidate_ids,
        )
        fill_record = fill or {}
        fill_id = _object_id(fill_record)
        solid_id = str(source.solid.get("solid_id") or "").strip()
        if not solid_id:
            return None
        scene_object_id = _scene_object_id(source.project_ref, solid_id)

        opening = _opening_for_fill(source, fill_id, candidate_ids)
        opening_id = _object_id(opening) if opening is not None else ""
        host, host_conflict = _unique_host_wall(
            source, fill_record, opening, candidate_ids
        )
        host_id = _object_id(host) if host is not None else None
        height_record = _opening_height_record(source.bindings, candidate_ids)
        style = _opening_style_record(source.bindings, fill_record)

        axis, unit_resolved = _opening_axis(source.solid)
        axis_width_m = _axis_length(axis)
        fill_evidence = _refs(source.solid, source.candidate, fill_record, opening)
        width_m, width_evidence, width_conflict = _opening_width(
            fill_record,
            source.building_objects,
            axis_width_m,
            fill_evidence,
            opening=opening,
        )
        height_m, height_evidence = _opening_height(
            fill_record, source.building_objects
        )
        vertical = _opening_vertical(
            source.solid, height_record, fill_record, opening
        )
        z_bottom, z_top, sill_m, z_status, vertical_evidence = vertical
        if height_m is None:
            height_m = _positive_difference(z_top, z_bottom)
            if height_m is not None:
                height_evidence = vertical_evidence
        placed_height_m = (
            height_m
            if axis is not None and z_bottom is not None and z_top is not None
            else None
        )
        placed_width_m = None if width_conflict or axis is None else width_m
        placed_sill_m = sill_m if axis is not None else None
        placed_bottom_m = z_bottom if axis is not None else None
        placed_top_m = z_top if axis is not None else None

        host_thickness_m = _host_thickness(host)
        host_evidence = _refs(host) if host is not None else ()
        host_resolved = host is not None and not host_conflict
        opening_ready = (
            unit_resolved
            and axis is not None
            and width_m is not None
            and height_m is not None
            and z_bottom is not None
            and z_top is not None
            and host_resolved
            and host_thickness_m is not None
            and bool(trace_candidate_ids)
            and bool(fill_id)
        )

        dimensions = (
            _dimension(
                "width",
                "W",
                placed_width_m,
                evidence=width_evidence,
                anchors=_axis_anchors(axis, z_bottom),
                derivation=(
                    "conflicting L6 size and physical opening width"
                    if width_conflict
                    else "door/window opening width"
                ),
            ),
            _dimension(
                "height",
                "H",
                placed_height_m,
                evidence=height_evidence,
                anchors=_height_anchors(axis, z_bottom, z_top),
                derivation="door/window scheduled or evidenced opening height",
            ),
            _dimension(
                "sill_height",
                "S",
                placed_sill_m,
                evidence=vertical_evidence,
                anchors=_sill_anchors(axis, sill_m, z_bottom),
                derivation="exact opening-height object-end binding",
                preferred_status="evidenced",
            ),
            _dimension(
                "bottom_elevation",
                "Zb",
                placed_bottom_m,
                evidence=vertical_evidence,
                anchors=_elevation_anchor(axis, z_bottom),
                derivation="exact opening bottom elevation",
                preferred_status="evidenced",
            ),
            _dimension(
                "top_elevation",
                "Zt",
                placed_top_m,
                evidence=vertical_evidence,
                anchors=_elevation_anchor(axis, z_top),
                derivation="exact opening top elevation",
                preferred_status="evidenced",
            ),
            _dimension(
                "host_wall_thickness",
                "tw",
                host_thickness_m if axis is not None else None,
                evidence=host_evidence,
                anchors=_thickness_anchors(axis, host_thickness_m, z_bottom),
                derivation="uniquely bound host WallRun thickness",
            ),
        )
        missing = list(_missing_dimensions(dimensions))
        if not trace_candidate_ids:
            missing.append("candidate_record")
        if not fill_id:
            missing.append("building_object")
        if not opening_id:
            missing.append("opening_ref")
        if not host_resolved:
            missing.append("host_wall_ref")
        if not unit_resolved:
            missing.append("resolved_length_unit")

        void_representation = {
            "role": "opening_void",
            "kind": "axis_extrusion",
            "axis": _axis_dict(axis),
            "depth_m": host_thickness_m,
            "z_bottom_m": z_bottom,
            "z_top_m": z_top,
            "host_wall_ref": host_id,
            "status": "void" if opening_ready else "outline",
        }
        fill_representation = {
            "role": self.fill_role,
            "kind": "face_panel",
            "axis": _axis_dict(axis),
            "width_m": None if width_conflict else width_m,
            "height_m": height_m,
            "depth_m": None,
            "status": "outline" if axis is not None else "unresolved",
            "style_status": str((style or {}).get("style_status") or "unresolved"),
        }
        geometry = (
            {
                "kind": "opening_assembly",
                "length_unit": "m",
                "axis": _axis_dict(axis),
                "width_m": None if width_conflict else width_m,
                "host_wall_ref": host_id,
                "representations": [void_representation, fill_representation],
            }
            if unit_resolved
            else {
                "kind": "unresolved",
                "length_unit": "unresolved",
                "representations": [],
            }
        )

        if opening_ready:
            render_mode = "void"
            geometry_status = "parameterized"
        elif unit_resolved and axis is not None:
            render_mode = "outline"
            geometry_status = "recorded_plan"
        else:
            render_mode = "skip"
            geometry_status = "unresolved"

        identity_status = "selected"
        if not fill_id:
            identity_status = "unresolved_building_object"
        elif not trace_candidate_ids:
            identity_status = "unresolved_candidate"
        elif not opening_id:
            identity_status = "unresolved_opening"
        elif host_conflict:
            identity_status = "host_conflict"
        elif not host_resolved:
            identity_status = "unresolved_host"

        conflicts: list[Mapping[str, Any]] = []
        if width_conflict:
            conflicts.append(
                {
                    "field": "width",
                    "status": "conflict",
                    "alternatives_m": [width_m, axis_width_m],
                    "evidence_refs": list(width_evidence),
                }
            )
        if host_conflict:
            conflicts.append(
                {
                    "field": "host_wall_ref",
                    "status": "conflict",
                    "evidence_refs": list(fill_evidence),
                }
            )
        trace_missing = int(not trace_candidate_ids) + int(not fill_id)
        if trace_missing == 2:
            object_status = "unresolved"
        elif trace_missing == 1:
            object_status = "degraded"
        elif conflicts:
            object_status = "conflict"
        elif opening_ready:
            object_status = "evidenced"
        else:
            object_status = "unresolved"

        clip, no_overlap, _clip_refs = display_clip(
            source, z_bottom=z_bottom, z_top=z_top
        )
        if no_overlap:
            render_mode = "skip"
            missing.append("display_clip_overlap")

        building_ids = (
            tuple(item for item in (fill_id, opening_id) if item) if fill_id else ()
        )
        all_evidence = _merge_refs(
            fill_evidence,
            width_evidence,
            height_evidence,
            vertical_evidence,
            host_evidence,
            _refs(style),
        )
        return SceneObject(
            scene_object_id=scene_object_id,
            project_ref=source.project_ref,
            discipline="architecture",
            extractor_id=self.extractor_id,
            solid_id=solid_id,
            solid_type=self.solid_type,
            candidate_group_ids=trace_candidate_ids,
            building_object_ids=building_ids,
            storey_refs=_augment_storey_refs(
                source,
                z_bottom,
                z_top,
                _storey_refs(source.solid, height_record, fill, opening),
            ),
            geometry=geometry,
            dimensions=dimensions,
            z_bottom_m=z_bottom,
            z_top_m=z_top,
            geometry_status=geometry_status,
            z_status=z_status,
            identity_status=identity_status,
            render_mode=render_mode,
            status=object_status,
            evidence_refs=all_evidence,
            missing_fields=tuple(sorted(set(missing))),
            conflicts=tuple(conflicts),
            display_clip=clip,
            display={
                "label": str(fill_record.get("member_mark") or scene_object_id),
                "mark": fill_record.get("member_mark"),
                "opening_object_id": opening_id or None,
                "host_wall_ref": host_id,
                "dimension_kinds": [item[0] for item in OPENING_DIMENSIONS],
                "representation_roles": ["opening_void", self.fill_role],
                "width_conflict": width_conflict,
                "host_conflict": host_conflict,
                "fill_depth_status": "unresolved",
                "source_candidate_group_ids": list(candidate_ids),
                "clip_status": (
                    "no_z_overlap" if no_overlap else ("clipped" if clip else "full")
                ),
            },
        )


DOOR_ADAPTER = OpeningSceneAdapter(
    extractor_id="door_extractor",
    solid_type="door_void",
    fill_object_type="DoorInstance",
    fill_role="door_fill",
)
WINDOW_ADAPTER = OpeningSceneAdapter(
    extractor_id="window_extractor",
    solid_type="window_void",
    fill_object_type="WindowInstance",
    fill_role="window_fill",
)
WALL_ADAPTER = WallSceneAdapter()
ADAPTERS = (WALL_ADAPTER, DOOR_ADAPTER, WINDOW_ADAPTER)


def register_adapters(registry: AdapterRegistry) -> None:
    for adapter in ADAPTERS:
        registry.register(adapter)


def _candidate_ids(source: AdapterInput) -> tuple[str, ...]:
    found: list[str] = []
    for value in (
        source.solid.get("candidate_group_id"),
        *(source.solid.get("candidate_group_ids") or ()),
        (source.candidate or {}).get("candidate_group_id"),
    ):
        token = str(value or "").strip()
        if token and token not in found:
            found.append(token)
    return tuple(sorted(found))


def _traceable_candidate_ids(
    source: AdapterInput, candidate_ids: Sequence[str]
) -> tuple[str, ...]:
    """Only a present candidate record closes the candidate traceability leg."""

    if not isinstance(source.candidate, Mapping):
        return ()
    token = str(source.candidate.get("candidate_group_id") or "").strip()
    if not token or token not in set(candidate_ids):
        return ()
    return (token,)


def _scene_object_id(project_ref: str, solid_id: str) -> str:
    return f"scene-object:{project_ref}:{solid_id}"


def _object_id(record: Mapping[str, Any] | None) -> str:
    if not record:
        return ""
    for key in (
        "object_id",
        "wall_run_id",
        "opening_instance_id",
        "door_instance_id",
        "window_instance_id",
        "door_type_id",
        "window_type_id",
        "opening_type_id",
    ):
        token = str(record.get(key) or "").strip()
        if token:
            return token
    return ""


def _object_type(record: Mapping[str, Any]) -> str:
    return str(record.get("object_type") or "")


def _unique_building_object(
    source: AdapterInput,
    *,
    object_type: str,
    candidate_ids: Sequence[str],
) -> Mapping[str, Any] | None:
    candidate_set = set(candidate_ids)
    bound_ids = {
        str(binding.get("instance_ref") or "").strip()
        for binding in source.bindings
        if str(binding.get("candidate_group_ref") or "").strip() in candidate_set
        and str(binding.get("instance_ref") or "").strip()
    }
    matches = [
        item
        for item in source.building_objects
        if _object_type(item) == object_type
        and (
            str(item.get("candidate_group_ref") or "").strip() in candidate_set
            or _object_id(item) in bound_ids
        )
    ]
    return matches[0] if len(matches) == 1 else None


def _opening_for_fill(
    source: AdapterInput,
    fill_id: str,
    candidate_ids: Sequence[str],
) -> Mapping[str, Any] | None:
    relation_targets = {
        str(item.get("target_ref") or "").strip()
        for item in source.bindings
        if str(item.get("relation_type") or "") == "fills_opening"
        and str(item.get("source_ref") or "").strip() == fill_id
        and str(item.get("target_ref") or "").strip()
    }
    candidate_set = set(candidate_ids)
    matches = [
        item
        for item in source.building_objects
        if _object_type(item) == "OpeningInstance"
        and (
            _object_id(item) in relation_targets
            or str(item.get("candidate_group_ref") or "").strip() in candidate_set
        )
    ]
    if relation_targets:
        exact = [item for item in matches if _object_id(item) in relation_targets]
        return exact[0] if len(exact) == 1 else None
    return matches[0] if len(matches) == 1 else None


def _unique_host_wall(
    source: AdapterInput,
    fill: Mapping[str, Any],
    opening: Mapping[str, Any] | None,
    candidate_ids: Sequence[str],
) -> tuple[Mapping[str, Any] | None, bool]:
    walls = [item for item in source.building_objects if _object_type(item) == "WallRun"]
    by_id = {_object_id(item): item for item in walls if _object_id(item)}
    by_candidate: dict[str, list[Mapping[str, Any]]] = {}
    for wall in walls:
        token = str(wall.get("candidate_group_ref") or "").strip()
        if token:
            by_candidate.setdefault(token, []).append(wall)

    raw_refs: set[str] = set()
    for value in (
        fill.get("hosted_by"),
        (opening or {}).get("host_wall_ref"),
        source.solid.get("host_wall_ref"),
    ):
        token = str(value or "").strip()
        if token:
            raw_refs.add(token)
    fill_id = _object_id(fill)
    opening_id = _object_id(opening)
    for relation in source.bindings:
        relation_type = str(relation.get("relation_type") or "")
        source_ref = str(relation.get("source_ref") or "").strip()
        target_ref = str(relation.get("target_ref") or "").strip()
        if relation_type == "voids_wall" and source_ref == opening_id and target_ref:
            raw_refs.add(target_ref)
        if relation_type == "hosted_by" and source_ref == fill_id and target_ref:
            raw_refs.add(target_ref)
        if str(relation.get("edge_type") or "") == "opening_to_wall_host" and str(
            relation.get("status") or ""
        ) == "bound":
            left = relation.get("left") if isinstance(relation.get("left"), Mapping) else {}
            right = relation.get("right") if isinstance(relation.get("right"), Mapping) else {}
            left_ref = str(left.get("candidate_group_id") or "").strip()
            right_ref = str(right.get("candidate_group_id") or "").strip()
            if left_ref in set(candidate_ids) and right_ref:
                raw_refs.add(right_ref)

    resolved: dict[str, Mapping[str, Any]] = {}
    unresolved_refs: set[str] = set()
    ambiguous_ref = False
    for ref in raw_refs:
        if ref in by_id:
            resolved[ref] = by_id[ref]
            continue
        candidates = by_candidate.get(ref, ())
        if len(candidates) == 1:
            resolved[_object_id(candidates[0])] = candidates[0]
        elif len(candidates) > 1:
            ambiguous_ref = True
        else:
            unresolved_refs.add(ref)
    if len(resolved) == 1 and not unresolved_refs and not ambiguous_ref:
        return next(iter(resolved.values())), False
    return None, len(resolved) > 1 or len(raw_refs) > 1 or ambiguous_ref


def _wall_identity_status(candidate: Mapping[str, Any] | None) -> str:
    if not isinstance(candidate, Mapping):
        return "unresolved"
    identity = candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
    resolution = (
        identity.get("wall_resolution")
        if isinstance(identity.get("wall_resolution"), Mapping)
        else candidate.get("wall_resolution")
        if isinstance(candidate.get("wall_resolution"), Mapping)
        else {}
    )
    return str(resolution.get("status") or "unresolved")


def _unit_scale(unit: Any) -> float | None:
    return _UNIT_SCALE_TO_M.get(str(unit or "").strip().lower())


def _point2(value: Any, scale: float) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 2:
        return None
    x = _number(value[0])
    y = _number(value[1])
    if x is None or y is None:
        return None
    return (x * scale, y * scale)


def _wall_geometry(
    solid: Mapping[str, Any],
) -> tuple[tuple[tuple[float, float], tuple[float, float]] | None, float | None, bool]:
    footprint = solid.get("footprint") if isinstance(solid.get("footprint"), Mapping) else {}
    scale = _unit_scale(footprint.get("length_unit"))
    if scale is None or str(footprint.get("kind") or "") != "centerline_thickness":
        return None, None, False
    points = footprint.get("points") or ()
    if len(points) < 2:
        return None, None, True
    start = _point2(points[0], scale)
    end = _point2(points[1], scale)
    thickness = _number(footprint.get("thickness"))
    thickness_m = thickness * scale if thickness is not None and thickness > 0 else None
    axis = (start, end) if start is not None and end is not None and start != end else None
    return axis, thickness_m, True


def _opening_axis(
    solid: Mapping[str, Any],
) -> tuple[tuple[tuple[float, float], tuple[float, float]] | None, bool]:
    footprint = solid.get("footprint") if isinstance(solid.get("footprint"), Mapping) else {}
    scale = _unit_scale(footprint.get("length_unit"))
    if scale is None:
        return None, False
    points = footprint.get("points") or ()
    if len(points) < 2:
        return None, True
    start = _point2(points[0], scale)
    end = _point2(points[1], scale)
    axis = (start, end) if start is not None and end is not None and start != end else None
    return axis, True


def _wall_vertical(
    solid: Mapping[str, Any], wall: Mapping[str, Any]
) -> tuple[float | None, float | None, str]:
    status = str(solid.get("z_status") or wall.get("z_status") or "unresolved")
    bottom = _number(solid.get("z_bottom"))
    top = _number(solid.get("z_top"))
    if bottom is None:
        bottom = _number(wall.get("bottom_elevation_m"))
    if top is None:
        top = _number(wall.get("top_elevation_m"))
    if bottom is None or top is None or top <= bottom or status == "unresolved":
        return None, None, "unresolved"
    return bottom, top, status


def _opening_height_record(
    bindings: Sequence[Mapping[str, Any]], candidate_ids: Sequence[str]
) -> Mapping[str, Any] | None:
    wanted = set(candidate_ids)
    matches = [
        item
        for item in bindings
        if str(item.get("schema_id") or "") == "cdm.opening_height/0.1.0"
        and str(item.get("candidate_group_id") or "") in wanted
    ]
    return matches[0] if len(matches) == 1 else None


def _opening_style_record(
    bindings: Sequence[Mapping[str, Any]], fill: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    mark = str(fill.get("member_mark") or "").strip()
    if not mark:
        return None
    matches: list[Mapping[str, Any]] = []
    for item in bindings:
        if str(item.get("schema_id") or "") != "cdm.opening_style/0.1.0":
            continue
        if str(item.get("kind") or "") == "opening_style" and str(item.get("mark") or "") == mark:
            matches.append(item)
        for style in item.get("styles") or ():
            if isinstance(style, Mapping) and str(style.get("mark") or "") == mark:
                matches.append(style)
    return matches[0] if len(matches) == 1 else None


def _opening_vertical(
    solid: Mapping[str, Any],
    height: Mapping[str, Any] | None,
    fill: Mapping[str, Any],
    opening: Mapping[str, Any] | None,
) -> tuple[float | None, float | None, float | None, str, tuple[str, ...]]:
    if height is not None and not _has_assumed_900(height):
        evidence = _refs(height)
        sill = _number(height.get("sill_mm"))
        bottom = _number(height.get("z_bottom"))
        top = _number(height.get("z_top"))
        if (
            str(height.get("sill_status") or "") == "evidenced"
            and sill is not None
            and bottom is not None
            and top is not None
            and top > bottom
            and evidence
        ):
            return bottom, top, sill / 1000.0, "evidenced", evidence
    if _has_assumed_900(fill) or _has_assumed_900(opening):
        return None, None, None, "unresolved", ()
    if str(solid.get("z_status") or "") == "evidenced" and not _has_assumed_900(solid):
        bottom = _number(solid.get("z_bottom"))
        top = _number(solid.get("z_top"))
        evidence = _refs(solid)
        if bottom is not None and top is not None and top > bottom and evidence:
            return bottom, top, None, "evidenced", evidence
    schedule = _schedule_fill_vertical(fill)
    if schedule is not None:
        return schedule
    return None, None, None, "unresolved", ()


def _schedule_fill_vertical(
    fill: Mapping[str, Any],
) -> tuple[float | None, float | None, float | None, str, tuple[str, ...]] | None:
    """Copy L6 door/window schedule elevations. No assumed sill, no 900."""

    if not fill or _has_assumed_900(fill):
        return None
    if str(fill.get("size_source") or "").strip() != "schedule":
        return None
    bottom = _number(fill.get("bottom_elevation_m"))
    top = _number(fill.get("top_elevation_m"))
    evidence = _refs(fill)
    if bottom is None or top is None or top <= bottom or not evidence:
        return None
    return bottom, top, None, "evidenced", evidence


def _opening_width(
    fill: Mapping[str, Any],
    objects: Sequence[Mapping[str, Any]],
    axis_width_m: float | None,
    fallback_evidence: Sequence[str],
    opening: Mapping[str, Any] | None = None,
) -> tuple[float | None, tuple[str, ...], bool]:
    # door_void/window_void width is the opening, not the leaf/type mark.
    # Comparing M1122 1100 mm to a 1072.5 mm OpeningInstance was a category
    # error and zeroed every live door.
    type_record = _type_record(fill, objects)
    width_mm = _number((opening or {}).get("width_mm")) if opening else None
    source_record: Mapping[str, Any] | None = opening if width_mm is not None and width_mm > 0 else None
    if width_mm is None or width_mm <= 0:
        width_mm = _number(fill.get("width_mm"))
        source_record = fill
    if (width_mm is None or width_mm <= 0) and type_record is not None:
        width_mm = _number(type_record.get("width_mm"))
        source_record = type_record
    width_m = width_mm / 1000.0 if width_mm is not None and width_mm > 0 else None
    evidence = _refs(source_record) or tuple(fallback_evidence)
    conflict = (
        width_m is not None
        and axis_width_m is not None
        and abs(width_m - axis_width_m) > 0.005
    )
    if width_m is None:
        width_m = axis_width_m
        evidence = tuple(fallback_evidence)
    return width_m, tuple(evidence), conflict


def _opening_height(
    fill: Mapping[str, Any], objects: Sequence[Mapping[str, Any]]
) -> tuple[float | None, tuple[str, ...]]:
    type_record = _type_record(fill, objects)
    height_mm = _number(fill.get("height_mm"))
    source_record = fill
    if height_mm is None and type_record is not None:
        height_mm = _number(type_record.get("height_mm"))
        source_record = type_record
    if height_mm is None or height_mm <= 0:
        return None, ()
    return height_mm / 1000.0, _refs(source_record)


def _type_record(
    fill: Mapping[str, Any], objects: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    type_ref = str(fill.get("door_type_ref") or fill.get("window_type_ref") or "").strip()
    matches = [item for item in objects if _object_id(item) == type_ref]
    return matches[0] if len(matches) == 1 else None


def _host_thickness(host: Mapping[str, Any] | None) -> float | None:
    if host is None:
        return None
    value = _number(host.get("thickness_mm"))
    if value is None:
        value = _number(host.get("measured_thickness_mm"))
    return value / 1000.0 if value is not None and value > 0 else None


def _has_assumed_900(record: Mapping[str, Any] | None) -> bool:
    if not record:
        return False
    tokens = " ".join(
        str(record.get(key) or "").lower()
        for key in ("sill_source", "vertical_basis", "sill_origin", "z_status")
    )
    return "assumed_900" in tokens or "sill_assumed_900" in tokens


def _dimension(
    kind: str,
    symbol: str,
    value: float | None,
    *,
    evidence: Sequence[str],
    anchors: Sequence[Sequence[float]],
    derivation: str,
    preferred_status: str | None = None,
) -> DimensionRecord:
    refs = _clean_field_refs(evidence)
    if value is None:
        status = "unresolved"
        refs = ()
        clean_anchors: tuple[tuple[float, ...], ...] = ()
    else:
        status = preferred_status or "derived_from_geometry"
        if status in {
            "evidenced",
            "derived_from_geometry",
            "derived_from_storey_map",
            "adopted",
            "conflict",
        } and not refs:
            status = "degraded"
        clean_anchors = tuple(tuple(float(number) for number in point) for point in anchors)
    return DimensionRecord(
        kind=kind,
        symbol=symbol,
        value=value,
        unit="m",
        status=status,
        evidence_refs=refs,
        anchors=clean_anchors,
        derivation=derivation,
    )


def _refs(*records: Mapping[str, Any] | None) -> tuple[str, ...]:
    found: set[str] = set()
    for record in records:
        if not isinstance(record, Mapping):
            continue
        blocks = [record]
        identity = record.get("identity")
        if isinstance(identity, Mapping):
            blocks.append(identity)
        for block in blocks:
            for key in (
                "evidence_refs",
                "source_entity_refs",
                "assertion_refs",
                "observation_refs",
            ):
                for value in block.get(key) or ():
                    token = str(value or "").strip()
                    if token:
                        found.add(token)
            for key in ("source_record_id", "occurrence_id", "assembly_edge_id"):
                token = str(block.get(key) or "").strip()
                if token:
                    found.add(token)
    return _clean_field_refs(found)


def _merge_refs(*groups: Iterable[str]) -> tuple[str, ...]:
    return _clean_field_refs(item for group in groups for item in group)


def _clean_field_refs(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                str(item).strip()
                for item in values
                if str(item).strip().startswith(_EVIDENCE_PREFIXES)
            }
        )
    )


def _augment_storey_refs(
    source: AdapterInput,
    z_bottom: float | None,
    z_top: float | None,
    base: Sequence[str],
) -> tuple[str, ...]:
    found = {str(item).strip() for item in base if str(item).strip()}
    if z_bottom is None or z_top is None or z_top <= z_bottom:
        return tuple(sorted(found))
    for item in (source.vertical_system or {}).get("storeys") or ():
        if not isinstance(item, Mapping):
            continue
        raw = item.get("z_range")
        if not isinstance(raw, Sequence) or len(raw) < 2:
            continue
        low, high = _number(raw[0]), _number(raw[1])
        if low is None or high is None or high <= low:
            continue
        if max(z_bottom, low) < min(z_top, high):
            token = str(item.get("storey_id") or "").strip()
            if token:
                found.add(token)
    return tuple(sorted(found))


def _storey_refs(*records: Mapping[str, Any] | None) -> tuple[str, ...]:
    found: set[str] = set()
    for record in records:
        if not isinstance(record, Mapping):
            continue
        token = str(record.get("storey_ref") or "").strip()
        if token:
            found.add(token)
        scope = record.get("level_scope")
        if isinstance(scope, Mapping):
            for key in ("storey_ref", "storey_scope_ref"):
                token = str(scope.get(key) or "").strip()
                if token:
                    found.add(token)
    return tuple(sorted(found))


def _axis_dict(
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
) -> Mapping[str, Any] | None:
    if axis is None:
        return None
    return {"start": list(axis[0]), "end": list(axis[1])}


def _axis_length(
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
) -> float | None:
    if axis is None:
        return None
    return math.hypot(axis[1][0] - axis[0][0], axis[1][1] - axis[0][1])


def _positive_difference(top: float | None, bottom: float | None) -> float | None:
    if top is None or bottom is None or top <= bottom:
        return None
    return top - bottom


def _axis_anchors(
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
    z: float | None,
) -> tuple[tuple[float, ...], ...]:
    if axis is None:
        return ()
    if z is None:
        return (axis[0], axis[1])
    return ((axis[0][0], axis[0][1], z), (axis[1][0], axis[1][1], z))


def _thickness_anchors(
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
    thickness: float | None,
    z: float | None,
) -> tuple[tuple[float, ...], ...]:
    if axis is None or thickness is None:
        return ()
    dx = axis[1][0] - axis[0][0]
    dy = axis[1][1] - axis[0][1]
    length = math.hypot(dx, dy)
    if length <= 0:
        return ()
    mx = (axis[0][0] + axis[1][0]) * 0.5
    my = (axis[0][1] + axis[1][1]) * 0.5
    nx = -dy / length * thickness * 0.5
    ny = dx / length * thickness * 0.5
    if z is None:
        return ((mx - nx, my - ny), (mx + nx, my + ny))
    return ((mx - nx, my - ny, z), (mx + nx, my + ny, z))


def _height_anchors(
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
    bottom: float | None,
    top: float | None,
) -> tuple[tuple[float, ...], ...]:
    if axis is None or bottom is None or top is None:
        return ()
    return ((axis[0][0], axis[0][1], bottom), (axis[0][0], axis[0][1], top))


def _elevation_anchor(
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
    value: float | None,
) -> tuple[tuple[float, ...], ...]:
    if axis is None or value is None:
        return ()
    return ((axis[0][0], axis[0][1], value),)


def _sill_anchors(
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
    sill: float | None,
    bottom: float | None,
) -> tuple[tuple[float, ...], ...]:
    if axis is None or sill is None or bottom is None:
        return ()
    return (
        (axis[0][0], axis[0][1], bottom - sill),
        (axis[0][0], axis[0][1], bottom),
    )


def _missing_dimensions(dimensions: Sequence[DimensionRecord]) -> tuple[str, ...]:
    return tuple(sorted(item.kind for item in dimensions if item.value is None))


def _z_dimension_status(z_status: str) -> str:
    if z_status == "evidenced":
        return "evidenced"
    if z_status == "derived_from_storey_map":
        return "derived_from_storey_map"
    return "derived_from_geometry"


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


__all__ = [
    "ADAPTERS",
    "DOOR_ADAPTER",
    "OPENING_DIMENSIONS",
    "WALL_ADAPTER",
    "WALL_DIMENSIONS",
    "WINDOW_ADAPTER",
    "OpeningSceneAdapter",
    "WallSceneAdapter",
    "register_adapters",
]
