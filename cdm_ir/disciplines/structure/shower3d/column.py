"""Column run/design-segment facts to an exact profile extrusion scene object."""

from __future__ import annotations

import math
from typing import Any, Mapping

from cdm_ir.disciplines.structure.shower3d.catalog import (
    StructureCatalog,
    candidate_group_ids,
    display_clip,
    evidence_refs,
    mark_and_status,
    nested_evidence,
    number,
    object_status,
    point_m,
    profile_mm,
    storey_refs,
    traceability,
    z_dimension_status,
    z_values,
)
from cdm_ir.disciplines.structure.shower3d.dimensions import dimension, elevation_anchors
from cdm_ir.preview.shower3d_adapters import AdapterInput
from cdm_ir.preview.shower3d_scene import SceneObject


class ColumnSceneAdapter:
    extractor_id = "column_extractor"
    solid_type = "column"

    def adapt(self, source: AdapterInput) -> SceneObject | None:
        solid_id = str(source.solid.get("solid_id") or "").strip()
        if not solid_id or source.solid_type != self.solid_type:
            return None
        catalog = StructureCatalog.from_input(source)
        segment = catalog.unique("ColumnDesignSegment")
        run = catalog.unique("ColumnRun")
        column_type = catalog.unique("ColumnType")
        candidate = source.candidate
        origin, rotation, placement_refs, placement_basis = _placement(
            source, segment, run
        )
        profile, profile_refs, profile_basis = _profile(
            source, column_type, candidate
        )
        bottom, top, z_status = z_values(source.solid)
        z_refs = evidence_refs(source.solid, segment)
        mark, identity_status, rejected_run_mark = _column_mark(run, candidate)
        all_refs = evidence_refs(source.solid, candidate, segment, run, column_type)
        candidate_ids = candidate_group_ids(source)
        building_ids = catalog.building_object_ids(source)
        trace, trace_missing = traceability(source, catalog)

        missing: list[str] = []
        if origin is None:
            missing.append("placement")
        if profile is None:
            missing.append("profile")
        if bottom is None:
            missing.append("bottom_elevation")
        if top is None:
            missing.append("top_elevation")
        if not all_refs:
            missing.append("evidence_refs")
        if rejected_run_mark and mark is None:
            missing.append("mark")
        missing.extend(trace_missing)
        geometry_status = str(source.solid.get("geometry_status") or "unresolved")
        complete = (
            origin is not None
            and profile is not None
            and bottom is not None
            and top is not None
            and top > bottom
            and geometry_status in {"complete", "parameterized"}
            and not trace_missing
            and bool(all_refs)
        )
        if complete:
            base_render_mode = "solid"
        elif trace_missing or not all_refs:
            base_render_mode = "ghost" if origin is not None else "skip"
        else:
            base_render_mode = "outline" if origin is not None and profile else "skip"
        clip, no_overlap, clip_refs = display_clip(
            source, z_bottom=bottom, z_top=top
        )
        render_mode = "skip" if no_overlap else base_render_mode
        if no_overlap:
            missing.append("display_clip_overlap")

        width_mm = profile.get("width_mm") if profile is not None else None
        depth_mm = profile.get("depth_mm") if profile is not None else None
        diameter_mm = profile.get("diameter_mm") if profile is not None else None
        geometry = {
            "shape": "profile_extrusion",
            "length_unit": "m",
            "origin_m": list(origin) if origin is not None else None,
            "rotation_radians": rotation,
            "profile": {
                "shape": (profile or {}).get("shape"),
                "width_m": width_mm / 1000.0 if isinstance(width_mm, (int, float)) else None,
                "depth_m": depth_mm / 1000.0 if isinstance(depth_mm, (int, float)) else None,
                "diameter_m": (
                    diameter_mm / 1000.0
                    if isinstance(diameter_mm, (int, float))
                    else None
                ),
            },
            "source_z_range_m": [bottom, top],
            "placement_basis": placement_basis,
            "profile_basis": profile_basis,
        }
        dims = list(
            _dimensions(
                origin=origin,
                rotation=rotation,
                profile=profile,
                bottom=bottom,
                top=top,
                z_status=z_status,
                profile_refs=profile_refs,
                z_refs=z_refs,
                placement_refs=placement_refs,
            )
        )
        if clip is not None:
            height = float(clip["z_top_m"]) - float(clip["z_bottom_m"])
            dims.append(
                dimension(
                    "display_height",
                    "Hdisplay",
                    height,
                    "m",
                    status=("derived_from_storey_map" if clip_refs else "degraded"),
                    evidence_refs=clip_refs,
                    anchors=(
                        (
                            origin[0],
                            origin[1],
                            float(clip["z_bottom_m"]),
                        ),
                        (origin[0], origin[1], float(clip["z_top_m"])),
                    )
                    if origin is not None
                    else (),
                    derivation="display_only_intersection_with_exact_storey_z_range",
                )
            )
        return SceneObject(
            scene_object_id=f"scene-object:{source.project_ref}:{solid_id}",
            project_ref=source.project_ref,
            discipline="structure",
            extractor_id=self.extractor_id,
            solid_id=solid_id,
            solid_type=self.solid_type,
            candidate_group_ids=candidate_ids,
            building_object_ids=building_ids,
            storey_refs=storey_refs(source, segment, run, derive_from_z=True),
            geometry=geometry,
            dimensions=tuple(dims),
            z_bottom_m=bottom,
            z_top_m=top,
            geometry_status=geometry_status,
            z_status=z_status,
            identity_status=identity_status,
            render_mode=render_mode,
            status=(
                "degraded"
                if trace_missing and identity_status != "conflict"
                else object_status(
                    render_mode=base_render_mode,
                    z_status=z_status,
                    identity_status=identity_status,
                )
            ),
            evidence_refs=all_refs,
            missing_fields=tuple(missing),
            conflicts=(
                ({"field": "mark", "status": "conflict", "evidence_refs": list(all_refs)},)
                if identity_status == "conflict"
                else ()
            ),
            display_clip=clip,
            display={
                "mark": mark,
                "clip_status": "no_z_overlap" if no_overlap else ("clipped" if clip else "full"),
                "placeholder_reason": (
                    "missing_trace_or_evidence"
                    if (trace_missing or not all_refs) and not complete
                    else None
                ),
                "rejected_run_mark": rejected_run_mark,
                "traceability": trace,
            },
        )


def _placement(
    source: AdapterInput,
    segment: Mapping[str, Any] | None,
    run: Mapping[str, Any] | None,
) -> tuple[tuple[float, float] | None, float, tuple[str, ...], str]:
    footprint = source.solid.get("footprint")
    if isinstance(footprint, Mapping):
        points = footprint.get("points") or ()
        if points:
            origin = point_m(points[0], unit=footprint.get("length_unit"))
            if origin is not None:
                return origin, 0.0, evidence_refs(source.solid), "solid.footprint_point"
    for record in (segment, run):
        if not isinstance(record, Mapping):
            continue
        placement = record.get("placement")
        if not isinstance(placement, Mapping):
            continue
        origin = point_m(
            placement.get("origin"),
            unit=placement.get("unit"),
            unit_scale_to_meters=placement.get("unit_scale_to_meters"),
        )
        if origin is not None:
            rotation = number(placement.get("rotation_radians")) or 0.0
            return origin, rotation, nested_evidence(record, "placement"), "building_object.placement"
    return None, 0.0, (), "unresolved"


def _column_mark(
    run: Mapping[str, Any] | None,
    candidate: Mapping[str, Any] | None,
) -> tuple[str | None, str, str | None]:
    """Mark only from the current candidate. Do not inherit ColumnRun marks.

    A shared run can bind a marked W01 column and an unmarked B01 footprint.
    Inheriting the run mark would label the unmarked geometry as KZ*.
    """

    mark, status = mark_and_status(candidate)
    run_mark, _run_status = mark_and_status(run)
    rejected = None
    if mark is None and run_mark is not None:
        rejected = run_mark
    return mark, status, rejected


def _profile(
    source: AdapterInput,
    column_type: Mapping[str, Any] | None,
    candidate: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, tuple[str, ...], str]:
    footprint = source.solid.get("footprint")
    if isinstance(footprint, Mapping):
        raw = footprint.get("profile")
        profile = profile_mm(
            raw if isinstance(raw, Mapping) else None,
            inherited_unit=footprint.get("length_unit"),
        )
        if profile is not None:
            return profile, evidence_refs(source.solid), "solid.footprint.profile"
    if isinstance(column_type, Mapping):
        raw = column_type.get("profile")
        profile = profile_mm(raw if isinstance(raw, Mapping) else None)
        if profile is not None:
            return profile, nested_evidence(column_type, "profile"), "column_type.profile"
    if isinstance(candidate, Mapping):
        raw = candidate.get("profile_candidate")
        profile = profile_mm(
            raw if isinstance(raw, Mapping) else None,
            inherited_unit=candidate.get("length_unit"),
        )
        if profile is not None:
            refs = tuple(raw.get("evidence_refs") or ()) or evidence_refs(candidate)
            return profile, refs, "candidate.profile_candidate"
    return None, (), "unresolved"


def _dimensions(
    *,
    origin: tuple[float, float] | None,
    rotation: float,
    profile: Mapping[str, Any] | None,
    bottom: float | None,
    top: float | None,
    z_status: str,
    profile_refs: tuple[str, ...],
    z_refs: tuple[str, ...],
    placement_refs: tuple[str, ...],
) -> tuple[Any, ...]:
    width_mm = profile.get("width_mm") if profile is not None else None
    depth_mm = profile.get("depth_mm") if profile is not None else None
    diameter_mm = profile.get("diameter_mm") if profile is not None else None
    height = top - bottom if bottom is not None and top is not None and top > bottom else None
    z_anchor = bottom
    width_anchors = _profile_anchors(origin, rotation, width_mm, z_anchor, transverse=False)
    depth_anchors = _profile_anchors(origin, rotation, depth_mm, z_anchor, transverse=True)
    diameter_anchors = _profile_anchors(
        origin, rotation, diameter_mm, z_anchor, transverse=False
    )
    vertical_anchors = (
        ((origin[0], origin[1], bottom), (origin[0], origin[1], top))
        if origin is not None and bottom is not None and top is not None
        else ()
    )
    dimensions = []
    if diameter_mm is not None or (profile or {}).get("shape") == "circle":
        dimensions.append(
            dimension(
                "diameter",
                "D",
                float(diameter_mm) if isinstance(diameter_mm, (int, float)) else None,
                "mm",
                status="evidenced",
                evidence_refs=profile_refs,
                anchors=diameter_anchors,
                derivation="formal_column_profile_diameter",
            )
        )
    else:
        dimensions.extend(
            (
                dimension(
                    "section_width",
                    "b",
                    float(width_mm) if isinstance(width_mm, (int, float)) else None,
                    "mm",
                    status="evidenced",
                    evidence_refs=profile_refs,
                    anchors=width_anchors,
                    derivation="formal_column_profile_width",
                ),
                dimension(
                    "section_depth",
                    "h",
                    float(depth_mm) if isinstance(depth_mm, (int, float)) else None,
                    "mm",
                    status="evidenced",
                    evidence_refs=profile_refs,
                    anchors=depth_anchors,
                    derivation="formal_column_profile_depth",
                ),
            )
        )
    dimensions.extend(
        (
            dimension(
                "segment_height",
                "H",
                height,
                "m",
                status="derived_from_geometry",
                evidence_refs=tuple((*z_refs, *placement_refs)),
                anchors=vertical_anchors,
                derivation="source_segment_z_top_minus_z_bottom",
            ),
            dimension(
                "bottom_elevation",
                "Zb",
                bottom,
                "m",
                status=z_dimension_status(z_status, bottom),
                evidence_refs=z_refs,
                anchors=elevation_anchors(origin, bottom),
                derivation="solid_object_bottom_elevation",
            ),
            dimension(
                "top_elevation",
                "Zt",
                top,
                "m",
                status=z_dimension_status(z_status, top),
                evidence_refs=z_refs,
                anchors=elevation_anchors(origin, top),
                derivation="solid_object_top_elevation",
            ),
        )
    )
    return tuple(dimensions)


def _profile_anchors(
    origin: tuple[float, float] | None,
    rotation: float,
    value_mm: Any,
    z: float | None,
    *,
    transverse: bool,
) -> tuple[tuple[float, ...], ...]:
    if origin is None or not isinstance(value_mm, (int, float)):
        return ()
    angle = rotation + (math.pi / 2.0 if transverse else 0.0)
    dx = math.cos(angle) * float(value_mm) / 2000.0
    dy = math.sin(angle) * float(value_mm) / 2000.0
    if z is None:
        return (
            (origin[0] - dx, origin[1] - dy),
            (origin[0] + dx, origin[1] + dy),
        )
    return (
        (origin[0] - dx, origin[1] - dy, z),
        (origin[0] + dx, origin[1] + dy, z),
    )


__all__ = ["ColumnSceneAdapter"]
