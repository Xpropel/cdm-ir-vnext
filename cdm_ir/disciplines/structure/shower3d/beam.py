"""Beam candidate/L6/solid facts to one evidence-preserving scene object."""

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

# Ground BeamType.property_states.profile.unresolved_reason.basis for B01
# beams whose section lives on an external drawing set (人防图纸). Copied
# onto display.unresolved_reason; never invented when Ground has no basis.
UNRESOLVED_REASON_DELEGATED_TO_EXTERNAL_DRAWING_SET = (
    "delegated_to_external_drawing_set"
)


class BeamSceneAdapter:
    extractor_id = "beam_extractor"
    solid_type = "beam"

    def adapt(self, source: AdapterInput) -> SceneObject | None:
        solid_id = str(source.solid.get("solid_id") or "").strip()
        if not solid_id or source.solid_type != self.solid_type:
            return None
        catalog = StructureCatalog.from_input(source)
        segment = catalog.unique("BeamDesignSegment")
        instance = catalog.unique("BeamInstance")
        beam_type = catalog.unique("BeamType")
        candidate = source.candidate

        axis, axis_refs, axis_basis = _axis(source, instance, candidate)
        profile, profile_refs, profile_basis = _profile(beam_type, candidate)
        bottom, top, z_status = z_values(source.solid)
        z_refs = evidence_refs(source.solid, segment)
        mark, identity_status = mark_and_status(instance, beam_type, candidate)
        building_ids = catalog.building_object_ids(source)
        candidate_ids = candidate_group_ids(source)
        all_refs = evidence_refs(source.solid, candidate, segment, instance, beam_type)
        trace, trace_missing = traceability(source, catalog)

        missing: list[str] = []
        if axis is None:
            missing.append("axis")
        if profile is None:
            missing.append("section")
        if bottom is None:
            missing.append("bottom_elevation")
        if top is None:
            missing.append("top_elevation")
        if not all_refs:
            missing.append("evidence_refs")
        missing.extend(trace_missing)

        geometry_status = str(source.solid.get("geometry_status") or "unresolved")
        complete = (
            axis is not None
            and profile is not None
            and bottom is not None
            and top is not None
            and top > bottom
            and geometry_status in {"complete", "parameterized"}
            and not trace_missing
            and bool(all_refs)
        )
        render_mode = "solid" if complete else ("ghost" if axis is not None else "skip")
        unresolved_reason = (
            _unresolved_reason(beam_type, segment) if profile is None else None
        )
        clip, no_overlap, clip_refs = display_clip(
            source, z_bottom=bottom, z_top=top
        )
        if no_overlap:
            render_mode = "skip"
            missing.append("display_clip_overlap")

        start, end = axis if axis is not None else (None, None)
        width_mm = profile.get("width_mm") if profile is not None else None
        depth_mm = profile.get("depth_mm") if profile is not None else None
        geometry = {
            "shape": "axis_extrusion",
            "length_unit": "m",
            "axis_start_m": list(start) if start is not None else None,
            "axis_end_m": list(end) if end is not None else None,
            "profile": {
                "shape": (profile or {}).get("shape") or "rectangle",
                "width_m": width_mm / 1000.0 if isinstance(width_mm, (int, float)) else None,
                "depth_m": depth_mm / 1000.0 if isinstance(depth_mm, (int, float)) else None,
            },
            "source_z_range_m": [bottom, top],
            "axis_basis": axis_basis,
            "profile_basis": profile_basis,
        }
        dims = list(
            _dimensions(
                axis=axis,
                profile=profile,
                bottom=bottom,
                top=top,
                z_status=z_status,
                axis_refs=axis_refs,
                profile_refs=profile_refs,
                z_refs=z_refs,
            )
        )
        if clip is not None:
            height = float(clip["z_top_m"]) - float(clip["z_bottom_m"])
            mid = (
                ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
                if start is not None and end is not None
                else None
            )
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
                            (mid[0], mid[1], float(clip["z_bottom_m"])),
                            (mid[0], mid[1], float(clip["z_top_m"])),
                        )
                        if mid is not None
                        else ()
                    ),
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
            storey_refs=storey_refs(source, segment, instance, derive_from_z=True),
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
                    render_mode=render_mode,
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
                "degraded_reason": missing or None,
                "placeholder_reason": (
                    "missing_trace_or_evidence"
                    if (trace_missing or not all_refs) and not complete
                    else None
                ),
                "unresolved_reason": unresolved_reason,
                "clip_status": (
                    "no_z_overlap" if no_overlap else ("clipped" if clip else "full")
                ),
                "traceability": trace,
            },
        )


def _axis(
    source: AdapterInput,
    instance: Mapping[str, Any] | None,
    candidate: Mapping[str, Any] | None,
) -> tuple[
    tuple[tuple[float, float], tuple[float, float]] | None,
    tuple[str, ...],
    str,
]:
    if isinstance(instance, Mapping):
        raw = instance.get("axis")
        if isinstance(raw, Mapping):
            unit = raw.get("unit") or raw.get("length_unit")
            start = point_m(raw.get("start"), unit=unit)
            end = point_m(raw.get("end"), unit=unit)
            if start is not None and end is not None and start != end:
                return (start, end), nested_evidence(instance, "axis"), "beam_instance.axis"
    if isinstance(candidate, Mapping):
        raw = candidate.get("beam_axis_candidate")
        if isinstance(raw, Mapping):
            unit = raw.get("unit") or candidate.get("length_unit")
            start = point_m(raw.get("start"), unit=unit)
            end = point_m(raw.get("end"), unit=unit)
            if start is not None and end is not None and start != end:
                refs = tuple(raw.get("evidence_refs") or ()) or evidence_refs(candidate)
                return (start, end), refs, "candidate.beam_axis_candidate"
    footprint = source.solid.get("footprint")
    if isinstance(footprint, Mapping):
        points = footprint.get("points") or ()
        unit = footprint.get("length_unit")
        if len(points) >= 2:
            start = point_m(points[0], unit=unit)
            end = point_m(points[1], unit=unit)
            if start is not None and end is not None and start != end:
                return (start, end), evidence_refs(source.solid), "solid.footprint_axis"
    return None, (), "unresolved"


def _profile(
    beam_type: Mapping[str, Any] | None,
    candidate: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, tuple[str, ...], str]:
    if isinstance(beam_type, Mapping):
        raw = beam_type.get("profile")
        profile = profile_mm(raw if isinstance(raw, Mapping) else None)
        if profile is not None:
            return profile, nested_evidence(beam_type, "profile"), "beam_type.profile"
    if isinstance(candidate, Mapping):
        raw = candidate.get("profile_candidate")
        profile = profile_mm(raw if isinstance(raw, Mapping) else None)
        if profile is not None:
            refs = tuple(raw.get("evidence_refs") or ()) or evidence_refs(candidate)
            return profile, refs, "candidate.profile_candidate"
    return None, (), "unresolved"


def _unresolved_reason(*records: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Copy Ground profile unresolved_reason; never invent a basis or note."""

    for record in records:
        if not isinstance(record, Mapping):
            continue
        states = record.get("property_states")
        if not isinstance(states, Mapping):
            continue
        profile_state = states.get("profile")
        if not isinstance(profile_state, Mapping):
            continue
        reason = profile_state.get("unresolved_reason")
        if not isinstance(reason, Mapping):
            continue
        basis = str(reason.get("basis") or "").strip()
        if not basis:
            continue
        note = str(reason.get("note_text") or "").strip()
        refs = [
            str(item).strip()
            for item in (reason.get("evidence_refs") or ())
            if str(item).strip()
        ]
        payload: dict[str, Any] = {"basis": basis}
        if note:
            payload["note_text"] = note
        if refs:
            payload["evidence_refs"] = refs
        if basis == UNRESOLVED_REASON_DELEGATED_TO_EXTERNAL_DRAWING_SET:
            payload["basis"] = UNRESOLVED_REASON_DELEGATED_TO_EXTERNAL_DRAWING_SET
        return payload
    return None


def _dimensions(
    *,
    axis: tuple[tuple[float, float], tuple[float, float]] | None,
    profile: Mapping[str, Any] | None,
    bottom: float | None,
    top: float | None,
    z_status: str,
    axis_refs: tuple[str, ...],
    profile_refs: tuple[str, ...],
    z_refs: tuple[str, ...],
) -> tuple[Any, ...]:
    start, end = axis if axis is not None else (None, None)
    length = math.dist(start, end) if start is not None and end is not None else None
    mid = (
        ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        if start is not None and end is not None
        else None
    )
    z_anchor = top if top is not None else bottom
    length_anchors = (
        (
            (start[0], start[1], z_anchor),
            (end[0], end[1], z_anchor),
        )
        if start is not None and end is not None and z_anchor is not None
        else ((start[0], start[1]), (end[0], end[1]))
        if start is not None and end is not None
        else ()
    )
    width_mm = profile.get("width_mm") if profile is not None else None
    depth_mm = profile.get("depth_mm") if profile is not None else None
    width_anchors: tuple[tuple[float, ...], ...] = ()
    if mid is not None and length and width_mm is not None:
        nx = -(end[1] - start[1]) / length
        ny = (end[0] - start[0]) / length
        half = float(width_mm) / 2000.0
        if z_anchor is None:
            width_anchors = (
                (mid[0] - nx * half, mid[1] - ny * half),
                (mid[0] + nx * half, mid[1] + ny * half),
            )
        else:
            width_anchors = (
                (mid[0] - nx * half, mid[1] - ny * half, z_anchor),
                (mid[0] + nx * half, mid[1] + ny * half, z_anchor),
            )
    depth_anchors = (
        ((mid[0], mid[1], bottom), (mid[0], mid[1], top))
        if mid is not None and bottom is not None and top is not None
        else ()
    )
    return (
        dimension(
            "axis_length",
            "L",
            length,
            "m",
            status="derived_from_geometry",
            evidence_refs=axis_refs,
            anchors=length_anchors,
            derivation="distance_between_evidenced_beam_axis_endpoints",
        ),
        dimension(
            "section_width",
            "b",
            float(width_mm) if isinstance(width_mm, (int, float)) else None,
            "mm",
            status="evidenced",
            evidence_refs=profile_refs,
            anchors=width_anchors,
            derivation="formal_beam_profile_width_not_solid_footprint_depth",
        ),
        dimension(
            "section_depth",
            "h",
            float(depth_mm) if isinstance(depth_mm, (int, float)) else None,
            "mm",
            status="evidenced",
            evidence_refs=profile_refs,
            anchors=depth_anchors,
            derivation="formal_beam_profile_depth",
        ),
        dimension(
            "bottom_elevation",
            "Zb",
            bottom,
            "m",
            status=z_dimension_status(z_status, bottom),
            evidence_refs=z_refs,
            anchors=elevation_anchors(start, bottom),
            derivation="solid_object_bottom_elevation",
        ),
        dimension(
            "top_elevation",
            "Zt",
            top,
            "m",
            status=z_dimension_status(z_status, top),
            evidence_refs=z_refs,
            anchors=elevation_anchors(start, top),
            derivation="solid_object_top_elevation",
        ),
    )


__all__ = ["BeamSceneAdapter"]
