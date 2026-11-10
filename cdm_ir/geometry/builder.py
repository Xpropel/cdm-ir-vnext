"""Compile L6 building objects into profiles, placements, BuildingDSL, and GLB."""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    SCHEMA_VERSION,
    BuildingDSLOperation,
    GeometryArtifact,
    ParametricGeometry,
    Placement,
    Profile,
)
from .meshing import PolygonError, prism_mesh
from .vertical_chain import solve_vertical_chains


RECTANGLE_RE = re.compile(r"(?P<a>\d+(?:\.\d+)?)\s*[xX×*]\s*(?P<b>\d+(?:\.\d+)?)")
CIRCLE_RE = re.compile(r"(?:[ΦØø]|D\s*=?)\s*(?P<d>\d+(?:\.\d+)?)", re.IGNORECASE)


def build_parametric_geometry(
    building_model_dir: str | Path,
    output_dir: str | Path,
    knowledge_dir: str | Path | None = None,
    assertion_resolution_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Create parameter records first, then compile only evidence-complete solids."""

    model_root = Path(building_model_dir).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    # 基础构件的竖向参数从知识层证据链求解（桩表逐字值 + 声明算式）。
    # knowledge 缺省取 building-model 的兄弟目录，老调用方不传参也能工作。
    knowledge_root = (
        Path(knowledge_dir).expanduser().resolve()
        if knowledge_dir is not None
        else model_root.parent / "knowledge"
    )
    resolution_root = (
        Path(assertion_resolution_dir).expanduser().resolve()
        if assertion_resolution_dir is not None
        else model_root.parent / "assertion-resolution"
    )
    documents_root = model_root.parent / "documents"
    vertical_chains: dict[str, dict[str, Any]] = (
        solve_vertical_chains(
            model_root,
            knowledge_root,
            resolution_root if resolution_root.is_dir() else None,
            documents_dir=documents_root if documents_root.is_dir() else None,
        )["results"]
        if knowledge_root.is_dir()
        else {}
    )
    building_objects = list(_read_jsonl(model_root / "building_objects.jsonl"))
    types = {
        type_id: item
        for item in building_objects
        if (type_id := _building_type_id(item)) is not None
    }
    runs = {
        str(item["column_run_id"]): item
        for item in building_objects
        if item.get("object_type") == "ColumnRun"
    }
    segments = [
        item for item in building_objects if item.get("object_type") == "ColumnDesignSegment"
    ]
    foundation_instances = [
        item
        for item in building_objects
        if item.get("object_type") in {"PileInstance", "PileCapInstance"}
    ]
    beam_instances = {
        str(item["beam_instance_id"]): item
        for item in building_objects
        if item.get("object_type") == "BeamInstance"
    }
    beam_segments = [
        item for item in building_objects if item.get("object_type") == "BeamDesignSegment"
    ]
    slab_instances = [
        item for item in building_objects if item.get("object_type") == "SlabInstance"
    ]
    wall_runs = [
        item for item in building_objects if item.get("object_type") == "WallRun"
    ]
    opening_instances = [
        item
        for item in building_objects
        if item.get("object_type")
        in {"OpeningInstance", "DoorInstance", "WindowInstance"}
    ]

    profile_groups: dict[str, dict[str, Any]] = {}
    type_profile_ref: dict[str, str] = {}
    for type_id, item in types.items():
        normalised = _normalise_profile(item.get("profile"))
        if normalised is None:
            continue
        key = _canonical(normalised)
        profile_id = "profile:" + _digest(key)
        type_profile_ref[type_id] = profile_id
        group = profile_groups.setdefault(
            key,
            {
                "profile_id": profile_id,
                "normalised": normalised,
                "source_value": item.get("profile"),
                "building_object_refs": [],
                "element_classes": [],
                "assertion_refs": [],
                "evidence_refs": [],
            },
        )
        group["building_object_refs"].append(type_id)
        group["element_classes"].append(_element_class(item))
        group["assertion_refs"].extend(item.get("assertion_refs") or [])
        group["evidence_refs"].extend(item.get("evidence_refs") or [])

    profiles: list[Profile] = []
    for group in profile_groups.values():
        normalised = group["normalised"]
        profiles.append(
            Profile(
                profile_id=group["profile_id"],
                shape=normalised["shape"],
                parameters_m=normalised["parameters_m"],
                source_value=group["source_value"],
                unit_interpretation=normalised["unit_interpretation"],
                building_object_refs=_strings(group["building_object_refs"]),
                assertion_refs=_strings(group["assertion_refs"]),
                evidence_refs=_strings(group["evidence_refs"]),
                status="parameterized",
            )
        )

    profile_by_id = {item.profile_id: item for item in profiles}
    placements: list[Placement] = []
    parametric: list[ParametricGeometry] = []
    dsl_operations: list[BuildingDSLOperation] = []
    renderables: list[dict[str, Any]] = []
    artifact_id = "geometry-artifact:" + _digest(str(model_root) + "|columns.glb")

    for segment in segments:
        segment_id = str(segment["column_design_segment_id"])
        run_ref = str(segment["column_run_ref"])
        type_ref = str(segment["column_type_ref"])
        run = runs.get(run_ref, {})
        profile_ref = type_profile_ref.get(type_ref)
        profile = profile_by_id.get(profile_ref or "")
        placement_id = "placement:" + _digest(segment_id)
        source_placement = segment.get("placement") or run.get("placement")
        origin, placement_unit, placement_status = _normalise_placement(
            source_placement,
            profile.unit_interpretation if profile else "unknown",
        )
        rotation = _rotation(source_placement)
        placement = Placement(
            placement_id=placement_id,
            building_object_ref=segment_id,
            coordinate_frame_ref=run.get("coordinate_frame_ref"),
            origin_m=origin,
            rotation_radians=rotation,
            source_value=source_placement,
            unit_interpretation=placement_unit,
            status=placement_status,
        )
        placements.append(placement)

        bottom, top, vertical_basis = _vertical_range(segment)
        if segment.get("z_source"):
            vertical_basis = str(segment["z_source"])
        elif segment.get("z_status") == "unresolved":
            vertical_basis = "unresolved"
        height = top - bottom if bottom is not None and top is not None and top > bottom else None
        missing_parameters = _strings(
            name
            for name, value in (
                ("bottom_elevation_m", bottom),
                ("top_elevation_m", top),
            )
            if value is None
        )
        parameter_requirements = {
            "required_for_true_3d": ["bottom_elevation_m", "top_elevation_m"],
            "missing": list(missing_parameters),
            "status": "parameters_incomplete" if missing_parameters else "complete",
        }
        geometry_status = "parameterized"
        if profile is None:
            geometry_status = "unresolved_profile"
        elif origin is None:
            geometry_status = "unresolved_placement"
        elif height is None:
            geometry_status = "unresolved_vertical_range"
        geometry_id = "parametric-geometry:" + _digest(segment_id)
        parametric.append(
            ParametricGeometry(
                parametric_geometry_id=geometry_id,
                building_object_ref=segment_id,
                element_class="column",
                type_ref=type_ref,
                run_ref=run_ref,
                column_run_ref=run_ref,
                column_type_ref=type_ref,
                profile_ref=profile_ref,
                placement_ref=placement_id,
                bottom_elevation_m=bottom,
                top_elevation_m=top,
                height_m=height,
                vertical_basis=vertical_basis,
                operation="extrude_profile_along_positive_z",
                geometry_artifact_ref=artifact_id if geometry_status == "parameterized" else None,
                parameter_requirements=parameter_requirements,
                missing_parameters=missing_parameters,
                assertion_refs=_strings(segment.get("assertion_refs") or ()),
                evidence_refs=_strings(segment.get("evidence_refs") or ()),
                status=geometry_status,
            )
        )
        dsl_operations.append(
            BuildingDSLOperation(
                operation_id="building-dsl-operation:" + _digest(segment_id),
                op="CreateColumnDesignSegment",
                object_ref=segment_id,
                parameters={
                    "column_run_ref": run_ref,
                    "column_type_ref": type_ref,
                    "profile_ref": profile_ref,
                    "placement_ref": placement_id,
                    "bottom_elevation_m": bottom,
                    "top_elevation_m": top,
                    "parameter_requirements": parameter_requirements,
                    "missing_parameters": list(missing_parameters),
                    "operation": "extrude_profile_along_positive_z",
                },
                source_object_refs=(segment_id, run_ref, type_ref),
                status=geometry_status,
            )
        )
        if geometry_status == "parameterized" and profile and origin and height is not None:
            parameters = profile.parameters_m
            if profile.shape in {"rectangle", "square"}:
                scale = [parameters["width"], parameters["depth"], height]
            elif profile.shape == "circle" and parameters.get("radius") is not None:
                scale = [parameters["radius"], parameters["radius"], height]
            else:
                scale = None
            if scale is not None:
                renderables.append(
                    {
                        "geometry_id": geometry_id,
                        "object_ref": segment_id,
                        "element_class": "column",
                        "shape": profile.shape,
                        "origin": (origin[0], origin[1], bottom),
                        "rotation": rotation,
                        "scale": scale,
                        "extras": {
                            "parametric_geometry_ref": geometry_id,
                            "column_design_segment_ref": segment_id,
                            "column_run_ref": run_ref,
                            "column_type_ref": type_ref,
                        },
                    }
                )

    for instance in foundation_instances:
        element_class = _element_class(instance)
        instance_id = _building_instance_id(instance)
        type_ref = _foundation_type_ref(instance)
        type_record = types.get(type_ref or "", {})
        profile_ref = type_profile_ref.get(type_ref or "")
        profile = profile_by_id.get(profile_ref or "")
        placement_id = "placement:" + _digest(instance_id)
        source_placement = instance.get("placement")
        origin, placement_unit, placement_status = _normalise_placement(
            source_placement,
            profile.unit_interpretation if profile else "unknown",
        )
        if origin is not None:
            placement_status = "resolved_plan_only"
        rotation = _rotation(source_placement)
        placements.append(
            Placement(
                placement_id=placement_id,
                building_object_ref=instance_id,
                coordinate_frame_ref=instance.get("coordinate_frame_ref"),
                origin_m=origin,
                rotation_radians=rotation,
                source_value=source_placement,
                unit_interpretation=placement_unit,
                status=placement_status,
            )
        )
        chain = vertical_chains.get(instance_id)
        chain_resolved = bool(chain) and chain["status"] == "resolved"
        if element_class == "pile":
            bottom = _number(chain.get("toe_elevation_m")) if chain else None
            top = _number(chain.get("head_elevation_m")) if chain else None
            height = _number(chain.get("length_m")) if chain else None
        else:
            bottom = _number(chain.get("bottom_elevation_m")) if chain else None
            top = _number(chain.get("top_elevation_m")) if chain else None
            height = _number(chain.get("thickness_m")) if chain else None
        missing_parameters = _strings(
            chain["missing_parameters"]
            if chain is not None
            else (
                instance.get("missing_parameters")
                or type_record.get("missing_parameters")
                or ()
            )
        )
        parameter_requirements = dict(
            instance.get("parameter_requirements")
            or type_record.get("parameter_requirements")
            or {}
        )
        parameter_requirements["missing"] = list(missing_parameters)
        parameter_requirements["status"] = (
            "parameters_incomplete" if missing_parameters else "complete"
        )
        geometry_status = "parameterized"
        if profile is None:
            geometry_status = "unresolved_profile"
        elif origin is None:
            geometry_status = "unresolved_placement"
        elif not chain_resolved:
            geometry_status = (
                "parameters_incomplete"
                if missing_parameters
                else "unresolved_vertical_range"
            )
        vertical_basis = (
            str(chain["vertical_basis"])
            if chain is not None and chain.get("vertical_basis")
            else "unresolved_missing_required_foundation_parameters"
        )
        chain_assertions = tuple(chain.get("assertion_refs") or ()) if chain else ()
        chain_evidence = tuple(chain.get("evidence_refs") or ()) if chain else ()
        operation = (
            "extrude_profile_between_resolved_head_and_toe"
            if element_class == "pile"
            else "extrude_profile_at_resolved_elevation_with_thickness"
        )
        geometry_id = "parametric-geometry:" + _digest(instance_id)
        parametric.append(
            ParametricGeometry(
                parametric_geometry_id=geometry_id,
                building_object_ref=instance_id,
                element_class=element_class,
                type_ref=type_ref,
                run_ref=None,
                column_run_ref=None,
                column_type_ref=None,
                profile_ref=profile_ref,
                placement_ref=placement_id,
                bottom_elevation_m=bottom,
                top_elevation_m=top,
                height_m=height,
                vertical_basis=vertical_basis,
                operation=operation,
                geometry_artifact_ref=(
                    artifact_id if geometry_status == "parameterized" else None
                ),
                parameter_requirements=parameter_requirements,
                missing_parameters=missing_parameters,
                assertion_refs=_strings(
                    (*(instance.get("assertion_refs") or ()), *chain_assertions)
                ),
                evidence_refs=_strings(
                    (*(instance.get("evidence_refs") or ()), *chain_evidence)
                ),
                status=geometry_status,
            )
        )
        explicit_vertical_parameters = (
            {
                "head_elevation_m": top,
                "toe_elevation_m": bottom,
                "length_m": height,
            }
            if element_class == "pile"
            else {
                "elevation_m": top,
                "vertical_thickness_m": height,
            }
        )
        dsl_operations.append(
            BuildingDSLOperation(
                operation_id="building-dsl-operation:" + _digest(instance_id),
                op="CreatePileInstance" if element_class == "pile" else "CreatePileCapInstance",
                object_ref=instance_id,
                parameters={
                    "element_class": element_class,
                    "type_ref": type_ref,
                    "profile_ref": profile_ref,
                    "placement_ref": placement_id,
                    **explicit_vertical_parameters,
                    "parameter_requirements": parameter_requirements,
                    "missing_parameters": list(missing_parameters),
                    "operation": operation,
                },
                source_object_refs=_strings((instance_id, type_ref)),
                status=geometry_status,
            )
        )
        if (
            geometry_status == "parameterized"
            and profile is not None
            and origin is not None
            and bottom is not None
            and height is not None
        ):
            parameters = profile.parameters_m
            renderable = {
                "geometry_id": geometry_id,
                "object_ref": instance_id,
                "element_class": element_class,
                "shape": profile.shape,
                "origin": (origin[0], origin[1], bottom),
                "rotation": rotation,
                "extras": {
                    "parametric_geometry_ref": geometry_id,
                    "building_object_ref": instance_id,
                    "type_ref": type_ref,
                    "vertical_basis": vertical_basis,
                },
            }
            if (
                element_class == "pile_cap"
                and profile.shape == "polygon"
                and parameters.get("vertices")
            ):
                renderable["vertices"] = [list(point) for point in parameters["vertices"]]
                renderable["height"] = height
                renderable["scale"] = [1.0, 1.0, 1.0]
                renderables.append(renderable)
            elif profile.shape in {"rectangle", "square"}:
                renderable["scale"] = [parameters["width"], parameters["depth"], height]
                renderables.append(renderable)
            elif profile.shape == "circle" and parameters.get("radius") is not None:
                renderable["scale"] = [
                    parameters["radius"],
                    parameters["radius"],
                    height,
                ]
                renderables.append(renderable)

    # ------------------------------------------------------------------
    # 梁：BeamDesignSegment 沿轴线拉伸矩形截面。
    # 截面宽/高来自平法集中标注（BeamType.profile，mm），跨长来自双线几何，
    # 顶/底标高来自设计段（显式标注或楼层标高−梁高）；任一缺失如实降级。
    # ------------------------------------------------------------------
    for segment in beam_segments:
        segment_id = str(segment["beam_design_segment_id"])
        instance_ref = str(segment["beam_instance_ref"])
        type_ref = str(segment["beam_type_ref"])
        instance = beam_instances.get(instance_ref, {})
        profile_ref = type_profile_ref.get(type_ref)
        profile = profile_by_id.get(profile_ref or "")
        placement_id = "placement:" + _digest(segment_id)
        source_placement = instance.get("placement")
        origin, placement_unit, placement_status = _normalise_placement(
            source_placement,
            profile.unit_interpretation if profile else "unknown",
        )
        rotation = _rotation(source_placement)
        placements.append(
            Placement(
                placement_id=placement_id,
                building_object_ref=segment_id,
                coordinate_frame_ref=instance.get("coordinate_frame_ref"),
                origin_m=origin,
                rotation_radians=rotation,
                source_value=source_placement,
                unit_interpretation=placement_unit,
                status=placement_status,
            )
        )
        bottom = _number(segment.get("bottom_elevation_m"))
        top = _number(segment.get("top_elevation_m"))
        height = (
            top - bottom
            if bottom is not None and top is not None and top > bottom
            else None
        )
        axis = instance.get("axis") if isinstance(instance.get("axis"), Mapping) else {}
        axis_length_m = _axis_length_m(axis, source_placement)
        missing_parameters = _strings(
            name
            for name, value in (
                ("bottom_elevation_m", bottom),
                ("top_elevation_m", top),
                ("axis_length_m", axis_length_m),
            )
            if value is None
        )
        parameter_requirements = {
            "required_for_true_3d": [
                "bottom_elevation_m",
                "top_elevation_m",
                "axis_length_m",
            ],
            "missing": list(missing_parameters),
            "status": "parameters_incomplete" if missing_parameters else "complete",
        }
        geometry_status = "parameterized"
        if profile is None:
            geometry_status = "unresolved_profile"
        elif origin is None:
            geometry_status = "unresolved_placement"
        elif height is None:
            geometry_status = "unresolved_vertical_range"
        elif axis_length_m is None:
            geometry_status = "unresolved_axis"
        geometry_id = "parametric-geometry:" + _digest(segment_id)
        parametric.append(
            ParametricGeometry(
                parametric_geometry_id=geometry_id,
                building_object_ref=segment_id,
                element_class="beam",
                type_ref=type_ref,
                run_ref=instance_ref,
                column_run_ref=None,
                column_type_ref=None,
                profile_ref=profile_ref,
                placement_ref=placement_id,
                bottom_elevation_m=bottom,
                top_elevation_m=top,
                height_m=height,
                vertical_basis=str(
                    segment.get("top_elevation_basis") or "unresolved_level_elevations"
                ),
                operation="extrude_rectangle_section_along_beam_axis",
                geometry_artifact_ref=(
                    artifact_id if geometry_status == "parameterized" else None
                ),
                parameter_requirements=parameter_requirements,
                missing_parameters=missing_parameters,
                assertion_refs=_strings(segment.get("assertion_refs") or ()),
                evidence_refs=_strings(segment.get("evidence_refs") or ()),
                status=geometry_status,
            )
        )
        dsl_operations.append(
            BuildingDSLOperation(
                operation_id="building-dsl-operation:" + _digest(segment_id),
                op="CreateBeamDesignSegment",
                object_ref=segment_id,
                parameters={
                    "beam_instance_ref": instance_ref,
                    "beam_type_ref": type_ref,
                    "profile_ref": profile_ref,
                    "placement_ref": placement_id,
                    "axis_orientation": axis.get("orientation"),
                    "axis_length_m": axis_length_m,
                    "bottom_elevation_m": bottom,
                    "top_elevation_m": top,
                    "parameter_requirements": parameter_requirements,
                    "missing_parameters": list(missing_parameters),
                    "operation": "extrude_rectangle_section_along_beam_axis",
                },
                source_object_refs=(segment_id, instance_ref, type_ref),
                status=geometry_status,
            )
        )
        if (
            geometry_status == "parameterized"
            and profile
            and origin
            and height is not None
            and axis_length_m is not None
        ):
            section_width_m = profile.parameters_m.get("width")
            along_x = str(axis.get("orientation") or "x") == "x"
            renderables.append(
                {
                    "geometry_id": geometry_id,
                    "object_ref": segment_id,
                    "element_class": "beam",
                    "shape": "rectangle",
                    "origin": (origin[0], origin[1], bottom),
                    "rotation": rotation,
                    "scale": (
                        [axis_length_m, section_width_m, height]
                        if along_x
                        else [section_width_m, axis_length_m, height]
                    ),
                    "extras": {
                        "parametric_geometry_ref": geometry_id,
                        "beam_design_segment_ref": segment_id,
                        "beam_instance_ref": instance_ref,
                        "beam_type_ref": type_ref,
                    },
                }
            )

    # ------------------------------------------------------------------
    # 板：SlabInstance 以板胞边界做板厚拉伸（板顶标高向下）。
    # ------------------------------------------------------------------
    for instance in slab_instances:
        instance_id = str(instance["slab_instance_id"])
        type_ref = str(instance.get("slab_type_ref") or "") or None
        type_record = types.get(type_ref or "", {})
        placement_id = "placement:" + _digest(instance_id)
        source_placement = instance.get("placement")
        origin, placement_unit, placement_status = _normalise_placement(
            source_placement,
            "declared_millimeter",
        )
        rotation = _rotation(source_placement)
        placements.append(
            Placement(
                placement_id=placement_id,
                building_object_ref=instance_id,
                coordinate_frame_ref=instance.get("coordinate_frame_ref"),
                origin_m=origin,
                rotation_radians=rotation,
                source_value=source_placement,
                unit_interpretation=placement_unit,
                status=placement_status,
            )
        )
        top = _number(instance.get("top_elevation_m"))
        thickness_mm = _number(type_record.get("thickness_mm"))
        thickness_m = (
            thickness_mm / 1000.0
            if thickness_mm is not None and thickness_mm > 0
            else None
        )
        bottom = (
            round(top - thickness_m, 9)
            if top is not None and thickness_m is not None
            else None
        )
        boundary = (
            instance.get("boundary")
            if isinstance(instance.get("boundary"), Mapping)
            else {}
        )
        plan_size_m = _boundary_size_m(boundary, source_placement)
        missing_parameters = _strings(
            name
            for name, value in (
                ("top_elevation_m", top),
                ("thickness_m", thickness_m),
                ("boundary", plan_size_m),
            )
            if value is None
        )
        parameter_requirements = {
            "required_for_true_3d": ["top_elevation_m", "thickness_m", "boundary"],
            "missing": list(missing_parameters),
            "status": "parameters_incomplete" if missing_parameters else "complete",
        }
        geometry_status = "parameterized"
        if plan_size_m is None:
            geometry_status = "unresolved_boundary"
        elif origin is None:
            geometry_status = "unresolved_placement"
        elif thickness_m is None:
            geometry_status = "unresolved_thickness"
        elif top is None:
            geometry_status = "unresolved_vertical_range"
        geometry_id = "parametric-geometry:" + _digest(instance_id)
        parametric.append(
            ParametricGeometry(
                parametric_geometry_id=geometry_id,
                building_object_ref=instance_id,
                element_class="slab",
                type_ref=type_ref,
                run_ref=None,
                column_run_ref=None,
                column_type_ref=None,
                profile_ref=None,
                placement_ref=placement_id,
                bottom_elevation_m=bottom,
                top_elevation_m=top,
                height_m=thickness_m,
                vertical_basis=str(
                    instance.get("top_elevation_basis")
                    or "unresolved_level_elevations"
                ),
                operation="extrude_cell_boundary_downward_by_thickness",
                geometry_artifact_ref=(
                    artifact_id if geometry_status == "parameterized" else None
                ),
                parameter_requirements=parameter_requirements,
                missing_parameters=missing_parameters,
                assertion_refs=_strings(instance.get("assertion_refs") or ()),
                evidence_refs=_strings(instance.get("evidence_refs") or ()),
                status=geometry_status,
            )
        )
        dsl_operations.append(
            BuildingDSLOperation(
                operation_id="building-dsl-operation:" + _digest(instance_id),
                op="CreateSlabInstance",
                object_ref=instance_id,
                parameters={
                    "slab_type_ref": type_ref,
                    "placement_ref": placement_id,
                    "boundary_bbox": list(boundary.get("bbox") or ()),
                    "boundary_unit": boundary.get("unit"),
                    "thickness_m": thickness_m,
                    "top_elevation_m": top,
                    "bottom_elevation_m": bottom,
                    "parameter_requirements": parameter_requirements,
                    "missing_parameters": list(missing_parameters),
                    "operation": "extrude_cell_boundary_downward_by_thickness",
                },
                source_object_refs=_strings((instance_id, type_ref)),
                status=geometry_status,
            )
        )
        if (
            geometry_status == "parameterized"
            and origin is not None
            and plan_size_m is not None
            and thickness_m is not None
            and bottom is not None
        ):
            renderables.append(
                {
                    "geometry_id": geometry_id,
                    "object_ref": instance_id,
                    "element_class": "slab",
                    "shape": "rectangle",
                    "origin": (origin[0], origin[1], bottom),
                    "rotation": rotation,
                    "scale": [plan_size_m[0], plan_size_m[1], thickness_m],
                    "extras": {
                        "parametric_geometry_ref": geometry_id,
                        "slab_instance_ref": instance_id,
                        "slab_type_ref": type_ref,
                    },
                }
            )

    # ------------------------------------------------------------------
    # 墙：有叶线才沿叶记录平面带；无层高不挤假 3D。
    # ------------------------------------------------------------------
    for instance in wall_runs:
        instance_id = str(instance["wall_run_id"])
        type_ref = str(instance.get("wall_type_ref") or "") or None
        type_record = types.get(type_ref or "", {})
        placement_id = "placement:" + _digest(instance_id)
        source_placement = instance.get("placement")
        axis = instance.get("axis") if isinstance(instance.get("axis"), Mapping) else {}
        origin, placement_unit, placement_status = _normalise_placement(
            source_placement,
            "declared_millimeter",
        )
        axis_rotation = _axis_rotation_radians(axis)
        rotation = (
            axis_rotation
            if axis_rotation is not None
            else _rotation(source_placement)
        )
        placements.append(
            Placement(
                placement_id=placement_id,
                building_object_ref=instance_id,
                coordinate_frame_ref=instance.get("coordinate_frame_ref"),
                origin_m=origin,
                rotation_radians=rotation,
                source_value=source_placement,
                unit_interpretation=placement_unit,
                status=placement_status,
            )
        )
        thickness_mm = _number(instance.get("thickness_mm"))
        if thickness_mm is None:
            thickness_mm = _number(type_record.get("thickness_mm"))
        thickness_m = thickness_mm / 1000.0 if thickness_mm is not None else None
        axis_length_m = _axis_length_m(axis, source_placement) if axis else None
        bottom, top, vertical_basis = _vertical_range(instance)
        if instance.get("vertical_basis"):
            vertical_basis = str(instance["vertical_basis"])
        storey_height_m = _number(instance.get("storey_height_m"))
        if storey_height_m is not None and storey_height_m <= 0.0:
            storey_height_m = None
        if bottom is None and storey_height_m is not None:
            if origin is not None and _placement_has_explicit_z(source_placement):
                bottom = origin[2]
                vertical_basis = str(
                    instance.get("vertical_basis")
                    or "resolved_storey_height_from_explicit_placement_z"
                )
        if bottom is not None and top is None and storey_height_m is not None:
            top = round(bottom + storey_height_m, 9)
            vertical_basis = str(
                instance.get("vertical_basis")
                or "resolved_bottom_elevation_plus_storey_height"
            )
        height = (
            top - bottom
            if bottom is not None and top is not None and top > bottom
            else None
        )
        missing_parameters = _strings(
            name
            for name, value in (
                ("thickness_m", thickness_m),
                ("axis_length_m", axis_length_m),
                ("bottom_elevation_m", bottom),
                ("top_elevation_m", top),
            )
            if value is None
        )
        parameter_requirements = {
            "required_for_true_3d": [
                "thickness_m",
                "axis_length_m",
                "bottom_elevation_m",
                "top_elevation_m",
            ],
            "missing": list(missing_parameters),
            "status": "parameters_incomplete" if missing_parameters else "complete",
        }
        geometry_status = "parameterized"
        if thickness_m is None:
            geometry_status = "unresolved_thickness"
        elif origin is None:
            geometry_status = "unresolved_placement"
        elif axis_length_m is None:
            geometry_status = "unresolved_leaf_axis"
        elif height is None:
            geometry_status = "unresolved_vertical_range"
        operation = (
            "extrude_wall_axis_by_height"
            if geometry_status == "parameterized"
            else "record_wall_leaf_plan"
        )
        geometry_id = "parametric-geometry:" + _digest(instance_id)
        parametric.append(
            ParametricGeometry(
                parametric_geometry_id=geometry_id,
                building_object_ref=instance_id,
                element_class="wall",
                type_ref=type_ref,
                run_ref=instance_id,
                column_run_ref=None,
                column_type_ref=None,
                profile_ref=None,
                placement_ref=placement_id,
                bottom_elevation_m=bottom,
                top_elevation_m=top,
                height_m=height,
                vertical_basis=vertical_basis,
                operation=operation,
                geometry_artifact_ref=(
                    artifact_id if geometry_status == "parameterized" else None
                ),
                parameter_requirements=parameter_requirements,
                missing_parameters=missing_parameters,
                assertion_refs=_strings(instance.get("assertion_refs") or ()),
                evidence_refs=_strings(instance.get("evidence_refs") or ()),
                status=geometry_status,
            )
        )
        dsl_operations.append(
            BuildingDSLOperation(
                operation_id="building-dsl-operation:" + _digest(instance_id),
                op="CreateWallRun",
                object_ref=instance_id,
                parameters={
                    "wall_type_ref": type_ref,
                    "placement_ref": placement_id,
                    "thickness_m": thickness_m,
                    "axis_length_m": axis_length_m,
                    "axis_orientation": axis.get("orientation") if axis else None,
                    "axis_rotation_radians": rotation,
                    "storey_height_m": storey_height_m,
                    "bottom_elevation_m": bottom,
                    "top_elevation_m": top,
                    "vertical_basis": vertical_basis,
                    "level_scope": instance.get("level_scope"),
                    "parameter_requirements": parameter_requirements,
                    "missing_parameters": list(missing_parameters),
                    "operation": operation,
                },
                source_object_refs=_strings((instance_id, type_ref)),
                status=geometry_status,
            )
        )
        if (
            geometry_status == "parameterized"
            and origin is not None
            and thickness_m is not None
            and axis_length_m is not None
            and bottom is not None
            and height is not None
        ):
            renderables.append(
                {
                    "geometry_id": geometry_id,
                    "object_ref": instance_id,
                    "element_class": "wall",
                    "shape": "rectangle",
                    "origin": (origin[0], origin[1], bottom),
                    "rotation": rotation,
                    "scale": [axis_length_m, thickness_m, height],
                    "extras": {
                        "parametric_geometry_ref": geometry_id,
                        "wall_run_ref": instance_id,
                        "wall_type_ref": type_ref,
                        "opening_cut_representation": "building_dsl_only",
                    },
                }
            )

    # ------------------------------------------------------------------
    # 物理洞口及旧门窗：信息完整时只发出墙体布尔扣除意图。
    # 当前 GLB 网格器不执行布尔运算，不能把未扣洞的墙伪装成已扣洞成品。
    # ------------------------------------------------------------------
    for instance in opening_instances:
        object_type = str(instance.get("object_type") or "")
        element_class = _element_class(instance)
        instance_id = _opening_instance_id(instance)
        type_ref = (
            str(
                instance.get("opening_type_ref")
                or instance.get("door_type_ref")
                or instance.get("window_type_ref")
                or ""
            )
            or None
        )
        type_record = types.get(type_ref or "", {})
        placement_id = "placement:" + _digest(instance_id)
        source_placement = instance.get("placement")
        origin, placement_unit, placement_status = _normalise_placement(
            source_placement,
            "declared_millimeter",
        )
        rotation = _rotation(source_placement)
        placements.append(
            Placement(
                placement_id=placement_id,
                building_object_ref=instance_id,
                coordinate_frame_ref=instance.get("coordinate_frame_ref"),
                origin_m=origin,
                rotation_radians=rotation,
                source_value=source_placement,
                unit_interpretation=placement_unit,
                status=placement_status,
            )
        )
        width_m = _number(instance.get("width_m"))
        if width_m is None:
            width_mm = _number(instance.get("width_mm"))
            if width_mm is None:
                width_mm = _number(type_record.get("width_mm"))
            width_m = width_mm / 1000.0 if width_mm is not None else None
        height_m = _number(instance.get("height_m"))
        if height_m is None:
            height_mm = _number(instance.get("height_mm"))
            if height_mm is None:
                height_mm = _number(type_record.get("height_mm"))
            height_m = height_mm / 1000.0 if height_mm is not None else None
        if width_m is not None and width_m <= 0.0:
            width_m = None
        if height_m is not None and height_m <= 0.0:
            height_m = None
        host_ref = str(
            instance.get("host_wall_ref") or instance.get("hosted_by") or ""
        ) or None
        bottom, top, vertical_basis = _vertical_range(instance)
        if instance.get("vertical_basis"):
            vertical_basis = str(instance["vertical_basis"])
        if bottom is not None and top is None and height_m is not None:
            top = round(bottom + height_m, 9)
            vertical_basis = str(
                instance.get("vertical_basis")
                or "resolved_opening_bottom_plus_height"
            )
        vertical_height_m = (
            top - bottom
            if bottom is not None and top is not None and top > bottom
            else None
        )
        if height_m is None and vertical_height_m is not None:
            height_m = vertical_height_m
        missing_parameters = _strings(
            name
            for name, value in (
                ("width_m", width_m),
                ("height_m", height_m),
                ("host_wall_ref", host_ref),
                ("bottom_elevation_m", bottom),
                ("top_elevation_m", top),
            )
            if value is None
        )
        parameter_requirements = {
            "required_for_wall_cut": [
                "host_wall_ref",
                "width_m",
                "height_m",
                "bottom_elevation_m",
                "top_elevation_m",
            ],
            "missing": list(missing_parameters),
            "status": "parameters_incomplete" if missing_parameters else "complete",
        }
        geometry_status = "parameterized_cut_intent"
        if origin is None:
            geometry_status = "unresolved_placement"
        elif width_m is None or height_m is None:
            geometry_status = "unresolved_opening_size"
        elif host_ref is None:
            geometry_status = "unresolved_host_wall"
        elif bottom is None or top is None or vertical_height_m is None:
            geometry_status = "unresolved_vertical_range"
        cut_ready = geometry_status == "parameterized_cut_intent"
        operation = (
            "cut_wall_opening_dsl_only"
            if cut_ready
            else (
                "record_opening_on_host_wall" if host_ref else "record_opening_plan"
            )
        )
        geometry_id = "parametric-geometry:" + _digest(instance_id)
        parametric.append(
            ParametricGeometry(
                parametric_geometry_id=geometry_id,
                building_object_ref=instance_id,
                element_class=element_class,
                type_ref=type_ref,
                run_ref=host_ref,
                column_run_ref=None,
                column_type_ref=None,
                profile_ref=None,
                placement_ref=placement_id,
                bottom_elevation_m=bottom,
                top_elevation_m=top,
                height_m=vertical_height_m or height_m,
                vertical_basis=vertical_basis,
                operation=operation,
                geometry_artifact_ref=None,
                parameter_requirements=parameter_requirements,
                missing_parameters=missing_parameters,
                assertion_refs=_strings(instance.get("assertion_refs") or ()),
                evidence_refs=_strings(instance.get("evidence_refs") or ()),
                status=geometry_status,
            )
        )
        create_op = {
            "OpeningInstance": "CreateOpeningInstance",
            "DoorInstance": "CreateDoorInstance",
            "WindowInstance": "CreateWindowInstance",
        }[object_type]
        plan_geometry = instance.get("plan_geometry") or instance.get("opening_geometry")
        if not isinstance(plan_geometry, Mapping):
            plan_geometry = None
        dsl_operations.append(
            BuildingDSLOperation(
                operation_id="building-dsl-operation:" + _digest(instance_id),
                op="CutWallOpening" if cut_ready else create_op,
                object_ref=instance_id,
                parameters={
                    "type_ref": type_ref,
                    "placement_ref": placement_id,
                    "host_wall_ref": host_ref,
                    "hosted_by": (
                        host_ref if object_type in {"DoorInstance", "WindowInstance"} else None
                    ),
                    "plan_geometry": dict(plan_geometry) if plan_geometry else None,
                    "width_m": width_m,
                    "height_m": vertical_height_m or height_m,
                    "bottom_elevation_m": bottom,
                    "top_elevation_m": top,
                    "vertical_basis": vertical_basis,
                    "level_scope": instance.get("level_scope"),
                    "applied_to_glb": False,
                    "parameter_requirements": parameter_requirements,
                    "missing_parameters": list(missing_parameters),
                    "operation": operation,
                },
                source_object_refs=_strings((instance_id, type_ref, host_ref)),
                status=geometry_status,
            )
        )

    destination.mkdir(parents=True, exist_ok=True)
    glb_path = destination / "columns.glb"
    artifact_hash: str | None = None
    if renderables:
        _write_glb(glb_path, renderables)
        artifact_hash = hashlib.sha256(glb_path.read_bytes()).hexdigest()
    elif glb_path.is_file():
        glb_path.unlink()
    artifact = GeometryArtifact(
        geometry_artifact_id=artifact_id,
        format="glb",
        relative_path=glb_path.name if renderables else None,
        content_hash=artifact_hash,
        object_refs=_strings(item["object_ref"] for item in renderables),
        status="compiled" if renderables else "not_generated_missing_parameters",
    )

    _write_jsonl(destination / "profiles.jsonl", (item.to_record() for item in profiles))
    _write_jsonl(destination / "placements.jsonl", (item.to_record() for item in placements))
    _write_jsonl(
        destination / "parametric_geometries.jsonl",
        (item.to_record() for item in parametric),
    )
    _write_jsonl(
        destination / "building_dsl.jsonl",
        (item.to_record() for item in dsl_operations),
    )
    _write_json(destination / "geometry_artifact.json", artifact.to_record())

    statuses = dict(sorted(Counter(item.status for item in parametric).items()))
    geometry_by_element_class = dict(
        sorted(Counter(item.element_class for item in parametric).items())
    )
    profiles_by_element_class = dict(
        sorted(
            Counter(
                element_class
                for group in profile_groups.values()
                for element_class in set(group["element_classes"])
            ).items()
        )
    )
    renderable_class_counts = Counter(
        str(item.get("element_class") or "unknown") for item in renderables
    )
    glb_nodes_by_element_class = {
        "column": renderable_class_counts.get("column", 0),
        "pile": renderable_class_counts.get("pile", 0),
        "pile_cap": renderable_class_counts.get("pile_cap", 0),
        "beam": renderable_class_counts.get("beam", 0),
        "slab": renderable_class_counts.get("slab", 0),
        "wall": renderable_class_counts.get("wall", 0),
        "opening": renderable_class_counts.get("opening", 0),
        "door": renderable_class_counts.get("door", 0),
        "window": renderable_class_counts.get("window", 0),
    }
    summary = {
        "schema_version": SCHEMA_VERSION,
        "profiles": len(profiles),
        "profiles_by_element_class": profiles_by_element_class,
        "placements": len(placements),
        "parametric_geometries": len(parametric),
        "parametric_geometries_by_element_class": geometry_by_element_class,
        "geometry_statuses": statuses,
        "building_dsl_operations": len(dsl_operations),
        "opening_cut_operations": sum(
            item.op == "CutWallOpening" and item.status == "parameterized_cut_intent"
            for item in dsl_operations
        ),
        "glb_nodes": len(renderables),
        "glb_nodes_by_element_class": glb_nodes_by_element_class,
        "foundation_glb_nodes": glb_nodes_by_element_class["pile"]
        + glb_nodes_by_element_class["pile_cap"],
        "geometry_artifact_status": artifact.status,
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-parametric-geometry",
        "inputs": {"building_model_dir": str(model_root)},
        "outputs": {
            "profiles": "profiles.jsonl",
            "placements": "placements.jsonl",
            "parametric_geometries": "parametric_geometries.jsonl",
            "building_dsl": "building_dsl.jsonl",
            "geometry_artifact": "geometry_artifact.json",
            "glb": glb_path.name if renderables else None,
            "summary": "summary.json",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    from cdm_ir.solids.project import write_structure_solids

    bindings = list(_read_jsonl(model_root / "object_bindings.jsonl"))
    solids_summary = write_structure_solids(
        model_root.parent,
        building_objects,
        parametric,
        bindings=bindings,
    )
    if solids_summary:
        summary["structure_solids"] = solids_summary
        manifest["content_summary"] = summary
        _write_json(destination / "summary.json", summary)
        _write_json(destination / "manifest.json", manifest)
    return manifest


def _normalise_profile(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    shape = ""
    width = depth = radius = diameter = None
    unit = ""
    if isinstance(value, Mapping):
        shape = str(
            value.get("shape")
            or value.get("profile_type")
            or value.get("geometry_type")
            or value.get("kind")
            or ""
        ).lower()
        unit = str(value.get("unit") or value.get("units") or "")
        dimensions = value.get("dimensions") or value.get("size")
        if isinstance(dimensions, Sequence) and not isinstance(dimensions, (str, bytes)):
            if len(dimensions) >= 2:
                width = _number(dimensions[0])
                depth = _number(dimensions[1])
        width = width or _first_number(value, ("width", "b", "size_x", "dimension_x", "dx"))
        depth = depth or _first_number(value, ("depth", "height", "h", "size_y", "dimension_y", "dy"))
        radius = _first_number(value, ("radius", "r"))
        diameter = _first_number(value, ("diameter", "d"))
        if not shape:
            if radius or diameter:
                shape = "circle"
            elif _mapping_vertices(value):
                shape = "polygon"
            elif width and depth:
                shape = "rectangle"
    elif isinstance(value, str):
        match = RECTANGLE_RE.search(value)
        circle = CIRCLE_RE.search(value)
        if match:
            shape = "rectangle"
            width = float(match.group("a"))
            depth = float(match.group("b"))
        elif circle:
            shape = "circle"
            diameter = float(circle.group("d"))
    if shape in {"polygon", "polygonal"}:
        vertices = _mapping_vertices(value) if isinstance(value, Mapping) else None
        if not vertices:
            return None
        if width is None or depth is None:
            xs = [point[0] for point in vertices]
            ys = [point[1] for point in vertices]
            width = width or (max(xs) - min(xs))
            depth = depth or (max(ys) - min(ys))
        representative = max(
            width or 0.0,
            depth or 0.0,
            max(abs(point[0]) for point in vertices),
            max(abs(point[1]) for point in vertices),
        )
        scale, interpretation = _length_scale(unit, representative)
        if scale is None:
            return None
        return {
            "shape": "polygon",
            "parameters_m": {
                "width": round((width or 0.0) * scale, 12),
                "depth": round((depth or 0.0) * scale, 12),
                "vertices": [
                    [round(point[0] * scale, 12), round(point[1] * scale, 12)]
                    for point in vertices
                ],
            },
            "unit_interpretation": interpretation,
        }
    if shape in {"square", "正方形"} and width and depth:
        scale, interpretation = _length_scale(unit, max(width, depth))
        if scale is None:
            return None
        return {
            "shape": "square",
            "parameters_m": {
                "width": round(width * scale, 12),
                "depth": round(depth * scale, 12),
            },
            "unit_interpretation": interpretation,
        }
    if shape in {"rect", "rectangular", "rectangle", "矩形"} and width and depth:
        scale, interpretation = _length_scale(unit, max(width, depth))
        if scale is None:
            return None
        return {
            "shape": "rectangle",
            "parameters_m": {
                "width": round(width * scale, 12),
                "depth": round(depth * scale, 12),
            },
            "unit_interpretation": interpretation,
        }
    if shape in {"circle", "circular", "round", "圆", "圆形"} and (radius or diameter):
        source_radius = radius or (diameter / 2.0 if diameter else None)
        if source_radius is None:
            return None
        scale, interpretation = _length_scale(unit, source_radius * 2.0)
        if scale is None:
            return None
        return {
            "shape": "circle",
            "parameters_m": {"radius": round(source_radius * scale, 12)},
            "unit_interpretation": interpretation,
        }
    return None


def _length_scale(unit: str, representative: float) -> tuple[float | None, str]:
    normalised = unit.strip().lower()
    if normalised in {"m", "meter", "metre", "米"}:
        return 1.0, "declared_meter"
    if normalised in {"mm", "millimeter", "millimetre", "毫米"}:
        return 0.001, "declared_millimeter"
    if normalised in {"cm", "centimeter", "centimetre", "厘米"}:
        return 0.01, "declared_centimeter"
    if representative > 20.0:
        return 0.001, "interpreted_millimeter_from_structural_dimension_range"
    return None, "unresolved_profile_unit_and_implausible_meter_dimension"


def _normalise_placement(
    value: Any,
    profile_unit_interpretation: str,
) -> tuple[tuple[float, float, float] | None, str, str]:
    if not isinstance(value, Mapping):
        return None, "unknown", "unresolved"
    origin = value.get("origin") or value.get("point")
    if not isinstance(origin, Sequence) or isinstance(origin, (str, bytes)) or len(origin) < 2:
        return None, "unknown", "unresolved"
    numbers = [_number(item) for item in origin[:3]]
    if any(item is None for item in numbers[:2]):
        return None, "unknown", "unresolved"
    while len(numbers) < 3:
        numbers.append(0.0)
    declared_scale = _number(value.get("unit_scale_to_meters"))
    if declared_scale is not None:
        if abs(declared_scale - 1.0) <= 1e-12 and max(
            abs(float(numbers[0])), abs(float(numbers[1]))
        ) > 100.0:
            return None, "placement_coords_implausible_for_meter_scale", "unresolved"
        scale = declared_scale
        interpretation = "declared_unit_scale_to_meters"
    elif "millimeter" in profile_unit_interpretation:
        scale = 0.001
        interpretation = "shared_profile_millimeter_interpretation"
    elif "centimeter" in profile_unit_interpretation:
        scale = 0.01
        interpretation = "shared_profile_centimeter_interpretation"
    elif "meter" in profile_unit_interpretation and max(
        abs(float(numbers[0])), abs(float(numbers[1]))
    ) > 100.0:
        return None, "placement_coords_implausible_for_meter_profile", "unresolved"
    else:
        scale = 1.0
        interpretation = "building_local_meters"
    return (
        (
            round(float(numbers[0]) * scale, 12),
            round(float(numbers[1]) * scale, 12),
            round(float(numbers[2] or 0.0) * scale, 12),
        ),
        interpretation,
        "resolved",
    )


def _vertical_range(segment: Mapping[str, Any]) -> tuple[float | None, float | None, str]:
    if str(segment.get("z_status") or "") == "unresolved":
        return None, None, "unresolved"
    bottom = _number(segment.get("bottom_elevation_m"))
    top = _number(segment.get("top_elevation_m"))
    basis = str(segment.get("z_source") or "")
    if bottom is not None and top is not None and top < bottom:
        return top, bottom, (basis + "_swapped") if basis else "resolved_level_elevations_swapped"
    if bottom is not None and top is not None:
        if top == bottom:
            return bottom, top, basis or "zero_height_scope"
        return bottom, top, basis or "resolved_level_elevations"
    return bottom, top, basis or "unresolved_level_elevations"


def _building_type_id(item: Mapping[str, Any]) -> str | None:
    field = {
        "ColumnType": "column_type_id",
        "PileType": "pile_type_id",
        "PileCapType": "pile_cap_type_id",
        "BeamType": "beam_type_id",
        "SlabType": "slab_type_id",
        "WallType": "wall_type_id",
        "OpeningType": "opening_type_id",
        "DoorType": "door_type_id",
        "WindowType": "window_type_id",
    }.get(str(item.get("object_type") or ""))
    if not field or not item.get(field):
        return None
    return str(item[field])


def _building_instance_id(item: Mapping[str, Any]) -> str:
    field = {
        "PileInstance": "pile_instance_id",
        "PileCapInstance": "pile_cap_instance_id",
    }[str(item.get("object_type"))]
    return str(item[field])


def _foundation_type_ref(item: Mapping[str, Any]) -> str | None:
    field = {
        "PileInstance": "pile_type_ref",
        "PileCapInstance": "pile_cap_type_ref",
    }.get(str(item.get("object_type") or ""))
    if not field or not item.get(field):
        return None
    return str(item[field])


def _element_class(item: Mapping[str, Any]) -> str:
    return {
        "ColumnType": "column",
        "ColumnDesignSegment": "column",
        "PileType": "pile",
        "PileInstance": "pile",
        "PileCapType": "pile_cap",
        "PileCapInstance": "pile_cap",
        "BeamType": "beam",
        "BeamInstance": "beam",
        "BeamDesignSegment": "beam",
        "SlabType": "slab",
        "SlabInstance": "slab",
        "WallType": "wall",
        "WallRun": "wall",
        "OpeningType": "opening",
        "OpeningInstance": "opening",
        "DoorType": "door",
        "DoorInstance": "door",
        "WindowType": "window",
        "WindowInstance": "window",
    }.get(str(item.get("object_type") or ""), "unknown")


def _opening_instance_id(item: Mapping[str, Any]) -> str:
    field = {
        "OpeningInstance": "opening_instance_id",
        "DoorInstance": "door_instance_id",
        "WindowInstance": "window_instance_id",
    }[str(item.get("object_type"))]
    return str(item[field])


def _rotation(value: Any) -> float:
    if isinstance(value, Mapping):
        return _number(value.get("rotation_radians")) or 0.0
    return 0.0


def _axis_rotation_radians(axis: Mapping[str, Any]) -> float | None:
    start = axis.get("start")
    end = axis.get("end")
    if (
        isinstance(start, Sequence)
        and not isinstance(start, (str, bytes))
        and len(start) >= 2
        and isinstance(end, Sequence)
        and not isinstance(end, (str, bytes))
        and len(end) >= 2
    ):
        start_x = _number(start[0])
        start_y = _number(start[1])
        end_x = _number(end[0])
        end_y = _number(end[1])
        if None not in {start_x, start_y, end_x, end_y}:
            delta_x = float(end_x) - float(start_x)
            delta_y = float(end_y) - float(start_y)
            if math.hypot(delta_x, delta_y) > 1e-12:
                return math.atan2(delta_y, delta_x)
    orientation = str(axis.get("orientation") or "").strip().lower()
    if orientation in {"x", "horizontal"}:
        return 0.0
    if orientation in {"y", "vertical"}:
        return math.pi / 2.0
    return None


def _placement_has_explicit_z(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    origin = value.get("origin") or value.get("point")
    return (
        isinstance(origin, Sequence)
        and not isinstance(origin, (str, bytes))
        and len(origin) >= 3
        and _number(origin[2]) is not None
    )


def _placement_scale_to_meters(placement: Any) -> float | None:
    if isinstance(placement, Mapping):
        return _number(placement.get("unit_scale_to_meters"))
    return None


def _unit_scale(value: Any) -> float | None:
    unit = str(value or "").strip().lower()
    return {
        "m": 1.0,
        "meter": 1.0,
        "metre": 1.0,
        "mm": 0.001,
        "millimeter": 0.001,
        "millimetre": 0.001,
        "cm": 0.01,
        "centimeter": 0.01,
        "centimetre": 0.01,
    }.get(unit)


def _axis_length_m(axis: Mapping[str, Any], placement: Any) -> float | None:
    """梁轴长（米）：轴线长度 × 单位比例。

    比例优先取 placement.unit_scale_to_meters；缺失时回退 axis.unit。
    双线配对中心线在图纸毫米系，再缺单位时按 0.001 换算，不发明长度。
    """

    length = _number(axis.get("length"))
    if length is None or length <= 0.0:
        return None
    scale = _placement_scale_to_meters(placement)
    if scale is None:
        scale = _unit_scale(axis.get("unit"))
    if scale is None and axis.get("basis") == "double_line_pairing_centerline":
        scale = 0.001
    if scale is None:
        return None
    return round(length * scale, 9)


def _boundary_size_m(
    boundary: Mapping[str, Any],
    placement: Any,
) -> tuple[float, float] | None:
    """板胞平面尺寸（米）：bbox 尺寸 × 放置声明的单位比例。"""

    bbox = boundary.get("bbox")
    scale = _placement_scale_to_meters(placement)
    if (
        scale is None
        or not isinstance(bbox, Sequence)
        or isinstance(bbox, (str, bytes))
        or len(bbox) != 4
    ):
        return None
    numbers = [_number(value) for value in bbox]
    if any(value is None for value in numbers):
        return None
    width = (numbers[2] - numbers[0]) * scale
    depth = (numbers[3] - numbers[1]) * scale
    if width <= 0.0 or depth <= 0.0:
        return None
    return (round(width, 9), round(depth, 9))


def _write_glb(path: Path, items: Sequence[Mapping[str, Any]]) -> None:
    binary = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    mesh_by_shape: dict[str, int] = {}
    nodes: list[dict[str, Any]] = []

    for item in items:
        rotation = float(item["rotation"])
        node = {
            "name": str(item["object_ref"]),
            "translation": list(item["origin"]),
            "rotation": [0.0, 0.0, math.sin(rotation / 2.0), math.cos(rotation / 2.0)],
            "extras": dict(item.get("extras") or {}),
        }
        if str(item["shape"]) == "polygon":
            mesh_index = _append_polygon_mesh(
                binary, buffer_views, accessors, meshes, item
            )
            if mesh_index is None:
                continue
            node["mesh"] = mesh_index
            node["scale"] = [1.0, 1.0, 1.0]
            nodes.append(node)
            continue
        mesh_key = str(item["shape"])
        if mesh_key not in mesh_by_shape:
            positions, indices = _primitive(mesh_key)
            position_accessor = _append_positions(binary, buffer_views, accessors, positions)
            index_accessor = _append_indices(binary, buffer_views, accessors, indices)
            mesh_by_shape[mesh_key] = len(meshes)
            meshes.append(
                {
                    "name": f"unit-{mesh_key}",
                    "primitives": [
                        {
                            "attributes": {"POSITION": position_accessor},
                            "indices": index_accessor,
                            "material": 0,
                        }
                    ],
                }
            )
        node["mesh"] = mesh_by_shape[mesh_key]
        node["scale"] = [float(value) for value in item["scale"]]
        nodes.append(node)

    gltf = {
        "asset": {"version": "2.0", "generator": "CDM-IR Compiler"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": [
            {
                "name": "structural-column",
                "doubleSided": True,
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.68, 0.72, 0.78, 1.0],
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.8,
                },
            }
        ],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    json_bytes = json.dumps(gltf, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    binary += b"\x00" * ((4 - len(binary) % 4) % 4)
    total_length = 12 + 8 + len(json_bytes) + 8 + len(binary)
    with path.open("wb") as stream:
        stream.write(struct.pack("<4sII", b"glTF", 2, total_length))
        stream.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))
        stream.write(json_bytes)
        stream.write(struct.pack("<II", len(binary), 0x004E4942))
        stream.write(binary)


def _append_polygon_mesh(
    binary: bytearray,
    buffer_views: list[dict[str, Any]],
    accessors: list[dict[str, Any]],
    meshes: list[dict[str, Any]],
    item: Mapping[str, Any],
) -> int | None:
    origin = item.get("origin") or (0.0, 0.0, 0.0)
    vertices = item.get("vertices") or []
    height = _number(item.get("height"))
    if height is None and isinstance(item.get("scale"), Sequence):
        height = _number(item["scale"][2]) if len(item["scale"]) >= 3 else None
    if height is None or height <= 0.0 or not vertices:
        return None
    local = [
        (float(point[0]) - float(origin[0]), float(point[1]) - float(origin[1]))
        for point in vertices
        if isinstance(point, Sequence) and len(point) >= 2
    ]
    try:
        positions, indices = prism_mesh(local, height)
    except (PolygonError, ValueError):
        return None
    position_accessor = _append_positions(binary, buffer_views, accessors, positions)
    index_accessor = _append_indices(binary, buffer_views, accessors, indices)
    meshes.append(
        {
            "name": str(item["object_ref"]),
            "primitives": [
                {
                    "attributes": {"POSITION": position_accessor},
                    "indices": index_accessor,
                    "material": 0,
                }
            ],
        }
    )
    return len(meshes) - 1


def _mapping_vertices(value: Mapping[str, Any]) -> list[list[float]] | None:
    raw = value.get("vertices")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return None
    vertices: list[list[float]] = []
    for point in raw:
        if not isinstance(point, Sequence) or isinstance(point, (str, bytes)) or len(point) < 2:
            return None
        x = _number(point[0])
        y = _number(point[1])
        if x is None or y is None:
            return None
        vertices.append([x, y])
    if len(vertices) < 3:
        return None
    return vertices


def _primitive(shape: str) -> tuple[list[tuple[float, float, float]], list[int]]:
    if shape == "circle":
        count = 24
        positions = [
            (math.cos(2.0 * math.pi * index / count), math.sin(2.0 * math.pi * index / count), z)
            for z in (0.0, 1.0)
            for index in range(count)
        ]
        positions.extend([(0.0, 0.0, 0.0), (0.0, 0.0, 1.0)])
        bottom_center = count * 2
        top_center = bottom_center + 1
        indices: list[int] = []
        for index in range(count):
            next_index = (index + 1) % count
            indices.extend([index, next_index, count + next_index, index, count + next_index, count + index])
            indices.extend([bottom_center, next_index, index])
            indices.extend([top_center, count + index, count + next_index])
        return positions, indices
    positions = [
        (-0.5, -0.5, 0.0),
        (0.5, -0.5, 0.0),
        (0.5, 0.5, 0.0),
        (-0.5, 0.5, 0.0),
        (-0.5, -0.5, 1.0),
        (0.5, -0.5, 1.0),
        (0.5, 0.5, 1.0),
        (-0.5, 0.5, 1.0),
    ]
    indices = [
        0, 2, 1, 0, 3, 2,
        4, 5, 6, 4, 6, 7,
        0, 1, 5, 0, 5, 4,
        1, 2, 6, 1, 6, 5,
        2, 3, 7, 2, 7, 6,
        3, 0, 4, 3, 4, 7,
    ]
    return positions, indices


def _append_positions(
    binary: bytearray,
    views: list[dict[str, Any]],
    accessors: list[dict[str, Any]],
    positions: Sequence[Sequence[float]],
) -> int:
    _align(binary)
    offset = len(binary)
    for point in positions:
        binary.extend(struct.pack("<fff", float(point[0]), float(point[1]), float(point[2])))
    views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(positions) * 12, "target": 34962})
    accessor = {
        "bufferView": len(views) - 1,
        "componentType": 5126,
        "count": len(positions),
        "type": "VEC3",
        "min": [min(point[index] for point in positions) for index in range(3)],
        "max": [max(point[index] for point in positions) for index in range(3)],
    }
    accessors.append(accessor)
    return len(accessors) - 1


def _append_indices(
    binary: bytearray,
    views: list[dict[str, Any]],
    accessors: list[dict[str, Any]],
    indices: Sequence[int],
) -> int:
    _align(binary)
    offset = len(binary)
    for index in indices:
        binary.extend(struct.pack("<I", index))
    views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(indices) * 4, "target": 34963})
    accessors.append(
        {
            "bufferView": len(views) - 1,
            "componentType": 5125,
            "count": len(indices),
            "type": "SCALAR",
            "min": [min(indices)],
            "max": [max(indices)],
        }
    )
    return len(accessors) - 1


def _align(binary: bytearray) -> None:
    binary.extend(b"\x00" * ((4 - len(binary) % 4) % 4))


def _first_number(value: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    for key in keys:
        number = _number(value.get(key))
        if number is not None:
            return number
    return None


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(value) for value in values if value not in (None, "")}))


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl as _read_jsonl,
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
