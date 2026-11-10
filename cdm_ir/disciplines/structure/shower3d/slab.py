"""Slab facts to a boundary extrusion or explicit outline degradation."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.structure.shower3d.catalog import (
    StructureCatalog,
    candidate_group_ids,
    evidence_refs,
    length_mm,
    mark_and_status,
    nested_evidence,
    object_status,
    points_m,
    storey_refs,
    traceability,
    z_dimension_status,
    z_values,
)
from cdm_ir.disciplines.structure.shower3d.dimensions import dimension, elevation_anchors
from cdm_ir.preview.shower3d_adapters import AdapterInput
from cdm_ir.preview.shower3d_scene import SceneObject


class SlabSceneAdapter:
    extractor_id = "slab_extractor"
    solid_type = "slab"

    def adapt(self, source: AdapterInput) -> SceneObject | None:
        solid_id = str(source.solid.get("solid_id") or "").strip()
        if not solid_id or source.solid_type != self.solid_type:
            return None
        catalog = StructureCatalog.from_input(source)
        instance = catalog.unique("SlabInstance")
        slab_type = catalog.unique("SlabType")
        candidate = source.candidate
        boundary, boundary_kind, boundary_refs = _boundary(source, instance, candidate)
        thickness_mm, thickness_refs, thickness_basis = _thickness(
            source, slab_type, candidate
        )
        bottom, top, z_status = z_values(source.solid)
        z_refs = evidence_refs(source.solid, instance)
        mark, identity_status = mark_and_status(instance, slab_type, candidate)
        all_refs = evidence_refs(source.solid, candidate, instance, slab_type)
        candidate_ids = candidate_group_ids(source)
        building_ids = catalog.building_object_ids(source)
        trace, trace_missing = traceability(source, catalog)

        missing: list[str] = []
        if not boundary:
            missing.append("boundary")
        if thickness_mm is None:
            missing.append("thickness")
        if bottom is None:
            missing.append("bottom_elevation")
        if top is None:
            missing.append("top_elevation")
        if not all_refs:
            missing.append("evidence_refs")
        missing.extend(trace_missing)
        geometry_status = str(source.solid.get("geometry_status") or "unresolved")
        exact_boundary = boundary_kind == "solid_footprint"
        complete = (
            exact_boundary
            and thickness_mm is not None
            and bottom is not None
            and top is not None
            and top > bottom
            and geometry_status in {"complete", "parameterized"}
            and not trace_missing
            and bool(all_refs)
        )
        if complete:
            render_mode = "solid"
        elif trace_missing or not all_refs:
            render_mode = "ghost" if boundary else "skip"
        elif boundary:
            render_mode = "outline"
        else:
            render_mode = "skip"
        geometry = {
            "shape": "boundary_extrusion",
            "length_unit": "m",
            "boundary_kind": boundary_kind,
            "boundary_points_m": [list(point) for point in boundary],
            "thickness_m": thickness_mm / 1000.0 if thickness_mm is not None else None,
            "source_z_range_m": [bottom, top],
            "thickness_basis": thickness_basis,
        }
        dims = _dimensions(
            boundary=boundary,
            thickness_mm=thickness_mm,
            bottom=bottom,
            top=top,
            z_status=z_status,
            boundary_refs=boundary_refs,
            thickness_refs=thickness_refs,
            z_refs=z_refs,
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
            storey_refs=storey_refs(source, instance),
            geometry=geometry,
            dimensions=dims,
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
            display={
                "mark": mark,
                "boundary_note": (
                    "overall_span_only_not_true_boundary"
                    if boundary_kind == "bbox_extent"
                    else None
                ),
                "placeholder_reason": (
                    "missing_trace_or_evidence"
                    if (trace_missing or not all_refs) and not complete
                    else None
                ),
                "traceability": trace,
            },
        )


def _boundary(
    source: AdapterInput,
    instance: Mapping[str, Any] | None,
    candidate: Mapping[str, Any] | None,
) -> tuple[tuple[tuple[float, float], ...], str, tuple[str, ...]]:
    footprint = source.solid.get("footprint")
    if isinstance(footprint, Mapping):
        points = points_m(
            footprint.get("points") or (), unit=footprint.get("length_unit")
        )
        if len(points) >= 3:
            return points, "solid_footprint", evidence_refs(source.solid)
    for record, key, refs in (
        (instance, "boundary", nested_evidence(instance, "boundary")),
        (candidate, "boundary_candidate", nested_evidence(candidate, "boundary_candidate")),
    ):
        if not isinstance(record, Mapping):
            continue
        raw = record.get(key)
        if not isinstance(raw, Mapping):
            continue
        bbox = raw.get("bbox")
        if not isinstance(bbox, Sequence) or len(bbox) < 4:
            continue
        unit = raw.get("unit") or record.get("length_unit")
        points = points_m(
            (
                (bbox[0], bbox[1]),
                (bbox[2], bbox[1]),
                (bbox[2], bbox[3]),
                (bbox[0], bbox[3]),
            ),
            unit=unit,
        )
        if points:
            return points, "bbox_extent", refs
    return (), "unresolved", ()


def _thickness(
    source: AdapterInput,
    slab_type: Mapping[str, Any] | None,
    candidate: Mapping[str, Any] | None,
) -> tuple[float | None, tuple[str, ...], str]:
    footprint = source.solid.get("footprint")
    if isinstance(footprint, Mapping):
        value = length_mm(
            footprint.get("thickness"), unit=footprint.get("length_unit")
        )
        if value is not None and value > 0:
            return value, evidence_refs(source.solid), "solid.footprint.thickness"
    if isinstance(slab_type, Mapping):
        value = slab_type.get("thickness_mm")
        if isinstance(value, (int, float)) and value > 0:
            return float(value), nested_evidence(slab_type, "thickness"), "slab_type.thickness_mm"
    if isinstance(candidate, Mapping):
        raw = candidate.get("thickness_candidate")
        if isinstance(raw, Mapping):
            value = raw.get("value_mm")
            if isinstance(value, (int, float)) and value > 0:
                refs = tuple(raw.get("evidence_refs") or ()) or evidence_refs(candidate)
                return float(value), refs, "candidate.thickness_candidate"
    return None, (), "unresolved"


def _dimensions(
    *,
    boundary: tuple[tuple[float, float], ...],
    thickness_mm: float | None,
    bottom: float | None,
    top: float | None,
    z_status: str,
    boundary_refs: tuple[str, ...],
    thickness_refs: tuple[str, ...],
    z_refs: tuple[str, ...],
) -> tuple[Any, ...]:
    if boundary:
        xs = [point[0] for point in boundary]
        ys = [point[1] for point in boundary]
        xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
        span_x_mm = (xmax - xmin) * 1000.0
        span_y_mm = (ymax - ymin) * 1000.0
        z_anchor = top if top is not None else bottom
        if z_anchor is None:
            x_anchors = ((xmin, ymin), (xmax, ymin))
            y_anchors = ((xmin, ymin), (xmin, ymax))
        else:
            x_anchors = ((xmin, ymin, z_anchor), (xmax, ymin, z_anchor))
            y_anchors = ((xmin, ymin, z_anchor), (xmin, ymax, z_anchor))
        origin = (xmin, ymin)
    else:
        span_x_mm = span_y_mm = None
        x_anchors = y_anchors = ()
        origin = None
    vertical_anchors = (
        ((origin[0], origin[1], bottom), (origin[0], origin[1], top))
        if origin is not None and bottom is not None and top is not None
        else ()
    )
    return (
        dimension(
            "overall_span_x",
            "X",
            span_x_mm,
            "mm",
            status="derived_from_geometry",
            evidence_refs=boundary_refs,
            anchors=x_anchors,
            derivation="overall_x_extent_not_claimed_as_true_slab_width",
        ),
        dimension(
            "overall_span_y",
            "Y",
            span_y_mm,
            "mm",
            status="derived_from_geometry",
            evidence_refs=boundary_refs,
            anchors=y_anchors,
            derivation="overall_y_extent_not_claimed_as_true_slab_depth",
        ),
        dimension(
            "thickness",
            "t",
            thickness_mm,
            "mm",
            status="evidenced",
            evidence_refs=thickness_refs,
            anchors=vertical_anchors,
            derivation="formal_slab_thickness",
        ),
        dimension(
            "bottom_elevation",
            "Zb",
            bottom,
            "m",
            status=z_dimension_status(z_status, bottom),
            evidence_refs=z_refs,
            anchors=elevation_anchors(boundary[0] if boundary else None, bottom),
            derivation="solid_object_bottom_elevation",
        ),
        dimension(
            "top_elevation",
            "Zt",
            top,
            "m",
            status=z_dimension_status(z_status, top),
            evidence_refs=z_refs,
            anchors=elevation_anchors(boundary[0] if boundary else None, top),
            derivation="solid_object_top_elevation",
        ),
    )


__all__ = ["SlabSceneAdapter"]
