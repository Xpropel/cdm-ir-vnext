"""结构柱/梁/板与建筑 selected 墙叶、门窗洞的 ``cdm.solid_object`` 投影。

墙叶只吃当前 L5 ``wall_resolution.status==selected``，不吃 L6 并段 WallRun，
不立 ambiguous/rejected，不拉回 outside_axis_hull。z 只读 ``vertical_system``
页→层，禁止抄结构绝对高程。门窗洞只记账：切线落入本页 selected 墙厚带
且唯一才立 ``door_void``/``window_void`` 并挂 ``boolean_voids``；未宿主
但平面 footprint 可画时立 ``recorded_plan`` 独立体块，不发明宿主。禁止就近墙。
洞口 z 只抄 ``opening_height`` 已 evidenced 的洞底/洞顶；无证据保持
unresolved，禁止用一层墙高、禁止 900 mm。
``applied_to_glb`` 恒 false。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.assembly.view import AssemblyView
from cdm_ir.disciplines.architecture.extractors.opening_height import (
    load_opening_heights,
)
from cdm_ir.disciplines.architecture.topology import (
    group_logical_walls,
    normalise_opening_candidate,
    resolve_opening_host,
)
from cdm_ir.evidence.compat import write_artifact_manifest
from cdm_ir.geometry.models import ParametricGeometry
from cdm_ir.solids.view import (
    SCHEMA_ID,
    SCHEMA_VERSION,
    SOLID_OBJECTS_REL,
    SolidView,
    absolute_z_overlay,
)
from cdm_ir.vertical.view import VerticalSystemView, Z_UNRESOLVED

OPENING_KINDS = {"door": "door_void", "window": "window_void"}
SKIP_MISSING_HOST = "missing_host_wall"
SKIP_HOST_AMBIGUOUS = "host_ambiguous"
SKIP_REJECTED_GEOMETRY = "rejected_opening_geometry"

STRUCTURE_CLASSES = frozenset({"column", "beam", "slab"})
L7_SKIP_MISSING = frozenset(
    {
        "unresolved_profile",
        "unresolved_placement",
        "unresolved_axis",
        "unresolved_thickness",
        "unresolved_boundary",
    }
)
EVIDENCE_PREFIXES = ("source-record:", "occurrence:", "candidate-group:", "storey:")
EXTRACTOR_ID = "solid_objects"
MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "建筑墙叶 / 门窗洞固体投影",
    "discipline": "architecture",
    "grammar_layer": "gb_linework",
    "depends_on": ("wall_leaf_extractor", "vertical_system"),
    "consumes": ("spatial_observations", "vertical_system"),
    "emits": ("solid_objects",),
    "code_paths": ("cdm_ir/solids/project.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "standalone",
    "entry": "run_project_solid_objects",
    "description": "只投影当前 selected 墙叶与门窗洞。不发明墙，不拉回 rejected。",
}


def run_project_solid_objects(destination: str | Path) -> dict[str, Any] | None:
    """建筑盘：按当前 selected 重放固体。无 selected 墙叶时不改结构盘。"""

    return write_architecture_wall_solids(destination)


def write_structure_solids(
    project_root: str | Path,
    building_objects: Sequence[Mapping[str, Any]],
    parametric: Sequence[ParametricGeometry],
    bindings: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    """把 L6/L7 结构构件投影成 solid 行。有墙叶的盘跳过（7-3）。"""

    objects = [dict(item) for item in building_objects]
    if any(item.get("object_type") == "WallRun" for item in objects):
        return None
    root = Path(project_root).expanduser().resolve()
    vertical = VerticalSystemView.open(root)
    rows = [
        _with_absolute_z(row, vertical)
        for row in _iter_structure_solids(objects, parametric, bindings)
    ]
    if not rows:
        return None
    return _write_solid_rows(root, rows)


def _iter_structure_solids(
    objects: Sequence[Mapping[str, Any]],
    parametric: Sequence[ParametricGeometry],
    bindings: Sequence[Mapping[str, Any]] = (),
) -> Iterable[dict[str, Any]]:
    by_id: dict[str, Mapping[str, Any]] = {}
    for item in objects:
        for key in (
            "object_id",
            "column_design_segment_id",
            "beam_design_segment_id",
            "beam_instance_id",
            "slab_instance_id",
            "column_type_id",
            "beam_type_id",
            "slab_type_id",
        ):
            token = str(item.get(key) or "")
            if token:
                by_id[token] = item
    column_bind = {
        str(item.get("column_design_segment_ref") or ""): str(
            item.get("candidate_group_ref") or ""
        )
        for item in bindings
        if item.get("column_design_segment_ref") and item.get("candidate_group_ref")
    }
    for geom in parametric:
        element = str(geom.element_class or "")
        if element not in STRUCTURE_CLASSES:
            continue
        source = by_id.get(str(geom.building_object_ref) or "") or {}
        candidate_id = _candidate_id(element, source, by_id, column_bind)
        if not candidate_id:
            continue
        z_status, z_bottom, z_top, storey_ref, datum_ref, evidence = _z_fields(
            element, source, geom, candidate_id
        )
        geometry_status, skip_reason = _geometry_status(geom, z_status, z_bottom, z_top)
        if geometry_status in {"complete", "parameterized"} and (
            not isinstance(z_bottom, (int, float))
            or not isinstance(z_top, (int, float))
            or z_bottom == z_top
        ):
            geometry_status = "skipped_legal"
            skip_reason = skip_reason or "zero_height_scope"
            z_status = "unresolved"
            z_bottom = None
            z_top = None
        if z_status == "unresolved":
            z_bottom = None
            z_top = None
        row = {
            "schema_id": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "solid_id": "solid:1:" + element + ":" + _digest(candidate_id),
            "solid_type": element,
            "discipline": "structure",
            "candidate_group_id": candidate_id,
            "assembly_edge_id": None,
            "footprint": _footprint(element, source, by_id),
            "z_bottom": z_bottom,
            "z_top": z_top,
            "z_status": z_status,
            "storey_ref": storey_ref,
            "datum_ref": datum_ref,
            "evidence_refs": evidence,
            "geometry_status": geometry_status,
            "boolean_voids": [],
        }
        if skip_reason:
            row["skip_reason"] = skip_reason
        yield row


def write_architecture_wall_solids(project_root: str | Path) -> dict[str, Any] | None:
    """从已提交 L5 selected 墙叶立 footprint 固体，并记账门窗洞。

    不读 L6 WallRun，不重跑识别。宿主只走切线进墙带，禁止就近。
    共线碎墙先按洞口打断并成厚带，再判唯一宿主。
    """

    root = Path(project_root).expanduser().resolve()
    vertical = VerticalSystemView.open(root)
    storey_edges = _member_to_storey_edge_ids(root)
    rows = [
        _with_absolute_z(row, vertical)
        for row in _iter_architecture_wall_solids(root, storey_edges)
    ]
    if not rows:
        return None
    voids = [
        _with_absolute_z(row, vertical)
        for row in _iter_architecture_opening_voids(root, rows)
    ]
    _attach_boolean_voids(rows, voids)
    extra = _wall_conservation_extra(rows)
    extra.update(_opening_conservation_extra(voids))
    return _write_solid_rows(root, list(rows) + voids, extra=extra)


def _with_absolute_z(
    row: Mapping[str, Any], vertical: VerticalSystemView
) -> dict[str, Any]:
    """相对 z 不改写。仅本盘 datum resolved 时叠 absolute_z = relative + offset。"""

    payload = dict(row)
    offset = vertical.absolute_offset_m
    payload["absolute_offset_m"] = offset
    payload["absolute_z"] = absolute_z_overlay(
        payload.get("z_bottom"), payload.get("z_top"), offset
    )
    return payload


def _write_solid_rows(
    root: Path,
    rows: Sequence[Mapping[str, Any]],
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    folder = root / SOLID_OBJECTS_REL
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "observations.jsonl"
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id="solid_objects",
        schema_ids=[SCHEMA_ID],
        artifact_path=path,
        extra={"id": "solid_objects", "status": "projected"},
        role="projection",
    )
    summary = SolidView.open(root).conservation_summary()
    if extra:
        summary.update(dict(extra))
    (folder / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    payload = {
        "solid_count": len(rows),
        "conservation_ok": summary.get("conservation_ok"),
        "stood_up": summary.get("stood_up"),
        "skipped_legal": summary.get("skipped_legal"),
        "skipped_missing": summary.get("skipped_missing"),
        "l5_denominator": summary.get("l5_denominator"),
    }
    if extra:
        payload.update(dict(extra))
    return payload


def _iter_architecture_wall_solids(
    root: Path, storey_edges: Mapping[str, str] | None = None
) -> Iterable[dict[str, Any]]:
    path = root / "spatial-observations" / "candidate_groups.jsonl"
    if not path.is_file():
        return
    vertical = VerticalSystemView.open(root)
    edges = dict(storey_edges or ())
    for row in _iter_jsonl(path):
        if str(row.get("candidate_kind") or "") != "wall_leaf":
            continue
        if _wall_status(row) != "selected":
            continue
        yield _wall_solid_from_candidate(row, vertical, edges)


def _member_to_storey_edge_ids(root: Path) -> dict[str, str]:
    """当前 selected/梁/柱/板的 member_to_storey。不读过期盘、不就近补边。"""

    from cdm_ir.assembly.harvest import _harvest_member_to_storey, _revision_key

    found: dict[str, str] = {}
    for edge in _harvest_member_to_storey(root, _revision_key(root)):
        if str(edge.get("status") or "") != "bound":
            continue
        member = str((edge.get("left") or {}).get("candidate_group_id") or "").strip()
        edge_id = str(edge.get("edge_id") or "").strip()
        if member.startswith("candidate-group:") and edge_id:
            found[member] = edge_id
    return found


def _wall_solid_from_candidate(
    candidate: Mapping[str, Any],
    vertical: VerticalSystemView,
    storey_edges: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    candidate_id = str(candidate.get("candidate_group_id") or "")
    drawing = _wall_drawing_number(candidate)
    footprint, missing = _wall_footprint(candidate)
    member_z = vertical.resolve_wall_span(drawing)
    z_status = member_z.z_status
    z_bottom = member_z.z_bottom
    z_top = member_z.z_top
    storey_ref = member_z.storey_ref
    datum_ref = member_z.datum_ref
    evidence = _evidence(list(member_z.evidence_refs) + [candidate_id])
    skip_reason: str | None = None
    if missing:
        geometry_status = "skipped_missing"
        skip_reason = missing
        z_status = Z_UNRESOLVED
        z_bottom = None
        z_top = None
        if footprint is None:
            footprint = {
                "kind": "profile_at_point",
                "points": [[0.0, 0.0]],
                "length_unit": "mm",
            }
    elif (
        z_status == Z_UNRESOLVED
        or not isinstance(z_bottom, (int, float))
        or not isinstance(z_top, (int, float))
        or z_bottom == z_top
    ):
        geometry_status = "skipped_legal"
        skip_reason = _wall_skip_reason(member_z.skip_reason, storey_ref, z_bottom, z_top)
        z_status = Z_UNRESOLVED
        z_bottom = None
        z_top = None
    else:
        geometry_status = "parameterized"
        if z_status not in {"evidenced", "derived_from_storey_map"}:
            z_status = "derived_from_storey_map"
        if not storey_ref or not datum_ref or not evidence:
            geometry_status = "skipped_legal"
            skip_reason = "missing_z_evidence"
            z_status = Z_UNRESOLVED
            z_bottom = None
            z_top = None
    payload = {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "solid_id": "solid:1:wall_leaf:" + _digest(candidate_id),
        "solid_type": "wall_leaf",
        "discipline": "architecture",
        "candidate_group_id": candidate_id,
        "assembly_edge_id": (storey_edges or {}).get(candidate_id),
        "footprint": footprint,
        "z_bottom": z_bottom,
        "z_top": z_top,
        "z_status": z_status,
        "storey_ref": storey_ref,
        "datum_ref": datum_ref,
        "evidence_refs": evidence,
        "geometry_status": geometry_status,
        "boolean_voids": [],
    }
    if skip_reason:
        payload["skip_reason"] = skip_reason
    return payload


def _wall_footprint(
    candidate: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    identity = candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
    points = _centerline_points(identity, candidate)
    thickness = _wall_thickness_mm(identity, candidate)
    if points is None:
        return None, "missing_centerline"
    if thickness is None:
        return None, "missing_thickness"
    unit = str(identity.get("length_unit") or candidate.get("length_unit") or "mm")
    if unit in {"millimeter", "millimetre"}:
        unit = "mm"
    return {
        "kind": "centerline_thickness",
        "points": points,
        "thickness": thickness,
        "length_unit": unit,
    }, None


def _centerline_points(
    identity: Mapping[str, Any], candidate: Mapping[str, Any]
) -> list[list[float]] | None:
    for source in (identity, candidate):
        raw = source.get("centerline")
        if isinstance(raw, list) and len(raw) >= 2:
            points: list[list[float]] = []
            for item in raw:
                point = _point2(item)
                if point is None:
                    return None
                points.append(point)
            if len(points) >= 2:
                return points
            continue
        parsed = _axis_pair(source.get("axis"))
        if parsed is not None:
            return parsed
    return None


def _axis_pair(value: Any) -> list[list[float]] | None:
    if not isinstance(value, Mapping):
        return None
    start = _point2(value.get("start"))
    end = _point2(value.get("end"))
    if start is None or end is None:
        return None
    return [start, end]


def _wall_thickness_mm(
    identity: Mapping[str, Any], candidate: Mapping[str, Any]
) -> float | None:
    for source in (identity, candidate):
        resolution = source.get("wall_resolution") if isinstance(source, Mapping) else None
        if isinstance(resolution, Mapping):
            for key in ("nominal", "nominal_mm", "measured", "measured_mm"):
                value = _number(resolution.get(key))
                if value is not None and value > 0:
                    return float(value)
        for key in ("thickness_mm", "thickness"):
            value = _number(source.get(key) if isinstance(source, Mapping) else None)
            if value is not None and value > 0:
                return float(value)
    return None


def _wall_status(row: Mapping[str, Any]) -> str:
    identity = row.get("identity") if isinstance(row.get("identity"), Mapping) else {}
    resolution = (
        identity.get("wall_resolution")
        if isinstance(identity.get("wall_resolution"), Mapping)
        else None
    )
    if not isinstance(resolution, Mapping):
        resolution = (
            row.get("wall_resolution")
            if isinstance(row.get("wall_resolution"), Mapping)
            else {}
        )
    return str((resolution or {}).get("status") or "")


def _wall_drawing_number(row: Mapping[str, Any]) -> str:
    raw = str(row.get("drawing_number") or "").strip()
    if raw:
        return raw.upper()
    group_id = str(row.get("candidate_group_id") or "")
    parts = group_id.split(":")
    if len(parts) >= 3 and parts[2]:
        return parts[2].upper()
    return ""


def _wall_skip_reason(
    skip_reason: str | None,
    storey_ref: str | None,
    z_bottom: float | None,
    z_top: float | None,
) -> str:
    if storey_ref == "storey:roof" or skip_reason == "storey_z_null":
        return "roof_no_height"
    if (
        isinstance(z_bottom, (int, float))
        and isinstance(z_top, (int, float))
        and z_bottom == z_top
    ):
        return "zero_height_scope"
    return skip_reason or "unresolved"


def _wall_conservation_extra(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_drawing: dict[str, int] = {}
    for row in rows:
        drawing = _wall_drawing_number(
            {"candidate_group_id": row.get("candidate_group_id")}
        )
        if drawing:
            by_drawing[drawing] = by_drawing.get(drawing, 0) + 1
    accounted = sum(
        1
        for row in rows
        if str(row.get("geometry_status") or "")
        in {
            "complete",
            "parameterized",
            "recorded_plan",
            "skipped_legal",
            "skipped_missing",
        }
    )
    return {
        "selected": len(rows),
        "selected_by_drawing": by_drawing,
        "dropped_selected": 0,
        "wall_conservation_ok": accounted == len(rows),
    }


def _iter_architecture_opening_voids(
    root: Path, wall_rows: Sequence[Mapping[str, Any]]
) -> Iterable[dict[str, Any]]:
    path = root / "spatial-observations" / "candidate_groups.jsonl"
    if not path.is_file():
        return
    walls_by_id = {
        str(row.get("candidate_group_id") or ""): row for row in wall_rows
    }
    leaves: list[dict[str, Any]] = []
    for record in _iter_topology_host_walls(root):
        payload = dict(record)
        payload["candidate_id"] = payload.get("run_ref")
        leaves.append(payload)
    opening_rows: list[dict[str, Any]] = []
    for row in _iter_jsonl(path):
        kind = str(row.get("candidate_kind") or "")
        if kind in OPENING_KINDS:
            opening_rows.append(row)
    topology_walls = group_logical_walls(
        leaves, [normalise_opening_candidate(row) for row in opening_rows]
    )
    opening_cut_edges = list(_iter_opening_cut_edges(root))
    mark_edges = _bound_mark_to_member(root)
    heights = load_opening_heights(root)
    for row in opening_rows:
        yield _opening_void_from_candidate(
            row,
            topology_walls,
            walls_by_id,
            mark_edges,
            heights,
            opening_cut_edges=opening_cut_edges,
        )


def _iter_topology_host_walls(root: Path) -> Iterable[dict[str, Any]]:
    path = root / "spatial-observations" / "candidate_groups.jsonl"
    if not path.is_file():
        return
    for row in _iter_jsonl(path):
        if str(row.get("candidate_kind") or "") != "wall_leaf":
            continue
        if _wall_status(row) != "selected":
            continue
        record = _topology_wall_record(row)
        if record is not None:
            yield record


def _iter_opening_cut_edges(root: Path) -> Iterable[dict[str, Any]]:
    """本页 rejected 的洞口边，只作切线落点，不当宿主墙。"""

    path = root / "spatial-observations" / "candidate_groups.jsonl"
    if not path.is_file():
        return
    for row in _iter_jsonl(path):
        if str(row.get("candidate_kind") or "") != "wall_leaf":
            continue
        if _wall_status(row) == "selected":
            continue
        identity = (
            row.get("identity") if isinstance(row.get("identity"), Mapping) else {}
        )
        resolution = (
            identity.get("wall_resolution")
            if isinstance(identity.get("wall_resolution"), Mapping)
            else {}
        )
        basis = str((resolution or {}).get("basis") or "")
        if "opening_cut" not in basis:
            continue
        record = _topology_wall_record(row)
        if record is None:
            continue
        record["candidate_id"] = record.get("run_ref")
        yield record


def _topology_wall_record(candidate: Mapping[str, Any]) -> dict[str, Any] | None:
    footprint, missing = _wall_footprint(candidate)
    if missing or footprint is None:
        return None
    points = list(footprint.get("points") or ())
    if len(points) < 2:
        return None
    identity = (
        candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
    )
    candidate_id = str(candidate.get("candidate_group_id") or "")
    unit = str(identity.get("length_unit") or candidate.get("length_unit") or "mm")
    if unit in {"millimeter", "millimetre"}:
        unit = "millimeter"
    return {
        "run_ref": candidate_id,
        "candidate_ids": [candidate_id],
        "candidate": candidate,
        "axis": {"start": points[0], "end": points[1], "unit": unit},
        "thickness_mm": footprint.get("thickness"),
        "view_ref": candidate.get("view_ref"),
        "sheet_ref": candidate.get("sheet_ref"),
        "building_ref": candidate.get("building_ref"),
        "coordinate_frame_ref": (
            candidate.get("coordinate_frame_ref")
            or identity.get("coordinate_frame_ref")
        ),
        "length_unit": unit,
        "wall_status": _wall_status(candidate),
        "unit_scale_to_meters": identity.get("unit_scale_to_meters") or 0.001,
        "coordinate_unit_status": identity.get("coordinate_unit_status") or "declared",
        "unit_conversion_basis": identity.get("unit_conversion_basis"),
        "coordinate_transform_applied": True,
    }


def _bound_mark_to_member(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    view = AssemblyView.open(root)
    for edge in view.by_type("mark_to_member"):
        if str(edge.get("status") or "") != "bound":
            continue
        member = str(edge.right.get("candidate_group_id") or "").strip()
        edge_id = str(edge.get("edge_id") or "").strip()
        if member and edge_id:
            found[member] = edge_id
    return found


def _opening_void_from_candidate(
    candidate: Mapping[str, Any],
    topology_walls: Sequence[Mapping[str, Any]],
    walls_by_id: Mapping[str, Mapping[str, Any]],
    mark_edges: Mapping[str, str],
    heights: Mapping[str, Mapping[str, Any]] | None = None,
    opening_cut_edges: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    candidate_id = str(candidate.get("candidate_group_id") or "")
    kind = str(candidate.get("candidate_kind") or "")
    solid_type = OPENING_KINDS[kind]
    opening = normalise_opening_candidate(candidate)
    host = resolve_opening_host(
        opening, topology_walls, opening_cut_edges=opening_cut_edges
    )
    host_status = str(host.get("status") or "")
    host_ref = str(host.get("host_wall_ref") or "").strip()
    host_wall = walls_by_id.get(host_ref)
    if host_wall is None and host_ref:
        for row in walls_by_id.values():
            if str(row.get("candidate_group_id") or "") == host_ref:
                host_wall = row
                break
    assembly_edge_id = mark_edges.get(candidate_id)
    footprint = _opening_footprint(candidate, opening)
    skip_reason: str | None = None
    hosted = host_status == "resolved_unique" and host_wall is not None
    height = _opening_height_for_candidate(candidate, heights)
    if hosted:
        geometry_status = "recorded_plan"
        z_bottom, z_top, z_status = _opening_height_z(height)
        storey_ref = host_wall.get("storey_ref")
        datum_ref = host_wall.get("datum_ref")
        evidence = _evidence(
            list(host_wall.get("evidence_refs") or ())
            + list(opening.get("evidence_refs") or ())
            + [candidate_id]
            + list((height or {}).get("evidence_refs") or (height or {}).get("evidence") or ())
        )
        if z_status == Z_UNRESOLVED:
            z_bottom = None
            z_top = None
    else:
        z_bottom, z_top, z_status = _opening_height_z(height)
        raw_storey = (height or {}).get("storey_ref") if isinstance(height, Mapping) else None
        storey_ref = raw_storey if str(raw_storey or "").startswith("storey:") else None
        datum_ref = None
        evidence = _evidence(
            [candidate_id]
            + list((height or {}).get("evidence_refs") or (height or {}).get("evidence") or ())
        )
        if _opening_has_drawable_footprint(footprint):
            # Standalone outline block. Do not invent a host wall.
            geometry_status = "recorded_plan"
            skip_reason = None
        else:
            geometry_status = "skipped_missing"
            z_status = Z_UNRESOLVED
            z_bottom = None
            z_top = None
            storey_ref = None
        if geometry_status == "skipped_missing":
            if host_status == "unresolved_host_ambiguous":
                skip_reason = SKIP_HOST_AMBIGUOUS
            elif host_status == "rejected_geometry":
                skip_reason = SKIP_REJECTED_GEOMETRY
            else:
                skip_reason = SKIP_MISSING_HOST
    payload = {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "solid_id": "solid:1:" + solid_type + ":" + _digest(candidate_id),
        "solid_type": solid_type,
        "discipline": "architecture",
        "candidate_group_id": candidate_id,
        "assembly_edge_id": assembly_edge_id,
        "footprint": footprint,
        "z_bottom": z_bottom,
        "z_top": z_top,
        "z_status": z_status,
        "storey_ref": storey_ref,
        "datum_ref": datum_ref,
        "evidence_refs": evidence,
        "geometry_status": geometry_status,
        "boolean_voids": [],
        "applied_to_glb": False,
        "host_wall_ref": host_ref or None,
        "host_basis": host.get("basis"),
        "cad_object_ref": _opening_cad_ref(candidate, opening),
    }
    if skip_reason:
        payload["skip_reason"] = skip_reason
    return payload


def _opening_height_for_candidate(
    candidate: Mapping[str, Any],
    heights: Mapping[str, Mapping[str, Any]] | None,
) -> Mapping[str, Any] | None:
    """按现网 CID 取洞高；CID 换号时只在同页同号、对象端 Z 唯一时接上。

    不发明 sill。冲突号或多条 Z 不一致保持 CID 原行。
    """

    table = heights or {}
    candidate_id = str(candidate.get("candidate_group_id") or "")
    direct = table.get(candidate_id)
    if direct and str(direct.get("sill_status") or "") == "evidenced":
        return direct
    drawing = str(candidate.get("drawing_number") or "").strip()
    mark = str(candidate.get("mark") or "").strip()
    identity = (
        candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
    )
    if not mark:
        mark = str(identity.get("mark") or "").strip()
    if not drawing or not mark:
        return direct
    evidenced = [
        row
        for row in table.values()
        if str(row.get("drawing_number") or row.get("drawing") or "").strip() == drawing
        and str(row.get("mark") or "").strip() == mark
        and str(row.get("sill_status") or "") == "evidenced"
    ]
    if not evidenced:
        return direct
    zs = {(row.get("z_bottom"), row.get("z_top")) for row in evidenced}
    if len(zs) != 1:
        return direct
    bottom, top = next(iter(zs))
    if (
        not isinstance(bottom, (int, float))
        or not isinstance(top, (int, float))
        or bottom == top
    ):
        return direct
    return evidenced[0]


def _opening_height_z(
    height: Mapping[str, Any] | None,
) -> tuple[float | None, float | None, str]:
    """只抄对象端 evidenced 洞底/洞顶。禁止墙全高、禁止 900。"""

    if not height or str(height.get("sill_status") or "") != "evidenced":
        return None, None, Z_UNRESOLVED
    bottom = height.get("z_bottom")
    top = height.get("z_top")
    if (
        not isinstance(bottom, (int, float))
        or not isinstance(top, (int, float))
        or bottom == top
    ):
        return None, None, Z_UNRESOLVED
    status = str(height.get("z_status") or "")
    if status == "evidenced":
        return float(bottom), float(top), "evidenced"
    # opening_height 对象端 provenance 落到固体契约只能是 evidenced，禁止抄一层墙高。
    if status in {"axis_elevation_object_end", ""}:
        return float(bottom), float(top), "evidenced"
    if status == "derived_from_storey_map":
        return None, None, Z_UNRESOLVED
    return float(bottom), float(top), "evidenced"


def _opening_footprint(
    candidate: Mapping[str, Any], opening: Mapping[str, Any]
) -> dict[str, Any]:
    identity = (
        candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
    )
    geometry = (
        identity.get("opening_geometry")
        if isinstance(identity.get("opening_geometry"), Mapping)
        else {}
    )
    points: list[list[float]] = []
    start = _point2(opening.get("start")) or _point2(geometry.get("start"))
    end = _point2(opening.get("end")) or _point2(geometry.get("end"))
    if start is not None and end is not None:
        points = [start, end]
    else:
        hinge = _point2(opening.get("hinge")) or _point2(geometry.get("hinge"))
        if hinge is not None:
            points.append(hinge)
        for item in opening.get("radial_ends") or ():
            point = _point2(item)
            if point is not None:
                points.append(point)
        if len(points) < 1:
            center = _point2(opening.get("center")) or _point2(geometry.get("center"))
            if center is not None:
                points = [center]
    if not points:
        points = [[0.0, 0.0]]
    unit = str(
        opening.get("length_unit")
        or geometry.get("length_unit")
        or identity.get("length_unit")
        or candidate.get("length_unit")
        or "mm"
    )
    if unit in {"millimeter", "millimetre"}:
        unit = "mm"
    kind = "outline_polyline" if len(points) >= 2 else "profile_at_point"
    return {"kind": kind, "points": points, "length_unit": unit}


def _opening_has_drawable_footprint(footprint: Mapping[str, Any]) -> bool:
    points = footprint.get("points") or ()
    if len(points) < 2:
        return False
    start = _point2(points[0])
    end = _point2(points[1])
    return start is not None and end is not None and start != end


def _opening_cad_ref(candidate: Mapping[str, Any], opening: Mapping[str, Any]) -> str | None:
    identity = (
        candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
    )
    geometry = (
        identity.get("opening_geometry")
        if isinstance(identity.get("opening_geometry"), Mapping)
        else {}
    )
    for source in (geometry, identity, candidate, opening):
        if not isinstance(source, Mapping):
            continue
        token = str(source.get("cad_object_ref") or "").strip()
        if token:
            return token
    return None


def _attach_boolean_voids(
    walls: Sequence[dict[str, Any]], voids: Sequence[Mapping[str, Any]]
) -> None:
    by_id = {str(row.get("candidate_group_id") or ""): row for row in walls}
    for void in voids:
        if str(void.get("geometry_status") or "") != "recorded_plan":
            continue
        host_ref = str(void.get("host_wall_ref") or "").strip()
        wall = by_id.get(host_ref)
        if wall is None:
            continue
        children = list(wall.get("boolean_voids") or [])
        children.append(
            {
                "solid_id": void.get("solid_id"),
                "opening_ref": void.get("candidate_group_id"),
                "applied_to_glb": False,
            }
        )
        wall["boolean_voids"] = children


def _opening_conservation_extra(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    hosted = [
        row
        for row in rows
        if str(row.get("geometry_status") or "") == "recorded_plan"
        and str(row.get("host_wall_ref") or "").strip()
    ]
    outline_unhosted = [
        row
        for row in rows
        if str(row.get("geometry_status") or "") == "recorded_plan"
        and not str(row.get("host_wall_ref") or "").strip()
    ]
    skipped = [
        row
        for row in rows
        if str(row.get("geometry_status") or "")
        in {"skipped_legal", "skipped_missing"}
    ]
    handles = []
    for row in hosted:
        token = str(row.get("cad_object_ref") or "").strip()
        if token and token not in handles:
            handles.append(token)
    by_type = {"door_void": 0, "window_void": 0}
    for row in rows:
        solid_type = str(row.get("solid_type") or "")
        if solid_type in by_type:
            by_type[solid_type] += 1
    return {
        "opening_l5": dict(by_type),
        "opening_hosted": len(hosted),
        "opening_outline_unhosted": len(outline_unhosted),
        "opening_skipped_missing": sum(
            1 for row in skipped if str(row.get("geometry_status") or "") == "skipped_missing"
        ),
        "opening_skipped_legal": sum(
            1 for row in skipped if str(row.get("geometry_status") or "") == "skipped_legal"
        ),
        "opening_conservation_ok": len(hosted) + len(outline_unhosted) + len(skipped)
        == len(rows),
        "hosted_handles": handles[:3],
        "applied_to_glb": False,
    }


def _iter_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return
    with handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                yield row


def _candidate_id(
    element: str,
    source: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
    column_bind: Mapping[str, str],
) -> str:
    if element == "column":
        return column_bind.get(str(source.get("column_design_segment_id") or ""), "")
    if element == "beam":
        instance = by_id.get(str(source.get("beam_instance_ref") or ""), {})
        return str(instance.get("candidate_group_ref") or "")
    return str(source.get("candidate_group_ref") or "")


def _z_fields(
    element: str,
    source: Mapping[str, Any],
    geom: ParametricGeometry,
    candidate_id: str,
) -> tuple[str, float | None, float | None, str | None, str | None, list[str]]:
    z_status = str(source.get("z_status") or "") or _status_from_basis(
        source.get("top_elevation_basis") or geom.vertical_basis
    )
    z_bottom = _number(geom.bottom_elevation_m)
    z_top = _number(geom.top_elevation_m)
    if z_bottom is None:
        z_bottom = _number(source.get("bottom_elevation_m"))
    if z_top is None:
        z_top = _number(source.get("top_elevation_m"))
    evidence = _evidence(
        list(source.get("evidence_refs") or ())
        + list(geom.evidence_refs)
        + [candidate_id]
    )
    storey_ref = str(source.get("storey_ref") or "").strip() or _first_prefix(
        evidence, "storey:"
    )
    datum_ref = str(source.get("datum_ref") or "").strip() or _first_prefix(
        evidence, "source-record:"
    )
    if storey_ref and storey_ref not in evidence:
        evidence.append(storey_ref)
    if datum_ref and datum_ref not in evidence:
        evidence.append(datum_ref)
    if z_status not in {"evidenced", "derived_from_storey_map", "unresolved", "degraded"}:
        if z_bottom is None and z_top is None:
            z_status = "unresolved"
        else:
            z_status = "derived_from_storey_map"
    if z_status in {"evidenced", "derived_from_storey_map"} and (
        not storey_ref or not datum_ref or not evidence
    ):
        z_status = "unresolved"
        z_bottom = None
        z_top = None
    if z_status == "unresolved":
        return z_status, None, None, storey_ref, datum_ref, evidence
    return z_status, z_bottom, z_top, storey_ref, datum_ref, evidence


def _status_from_basis(basis: Any) -> str:
    token = str(basis or "")
    if token == "column_ladder":
        return "evidenced"
    if token in {"sheet_map", "derived_from_storey_map"}:
        return "derived_from_storey_map"
    if token in {"unresolved", "unresolved_level_elevations", "zero_height_scope"}:
        return "unresolved"
    if token in {"level_scope_elevation", "level_scope_elevation_with_sheet_default_note"}:
        return "derived_from_storey_map"
    return ""


def _geometry_status(
    geom: ParametricGeometry,
    z_status: str,
    z_bottom: float | None,
    z_top: float | None,
) -> tuple[str, str | None]:
    status = str(geom.status or "")
    if status == "parameterized":
        return "parameterized", None
    if status in L7_SKIP_MISSING:
        return "skipped_missing", status
    if status == "unresolved_vertical_range":
        reason = "unresolved" if z_status == "unresolved" else status
        return "skipped_legal", reason
    if z_bottom is None or z_top is None:
        return "recorded_plan", status or "recorded_plan"
    return "skipped_missing", status or "skipped_missing"


def _footprint(
    element: str,
    source: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    if element == "column":
        placement = source.get("placement") if isinstance(source.get("placement"), Mapping) else {}
        origin = placement.get("origin") if isinstance(placement, Mapping) else None
        point = _point2(origin) or [0.0, 0.0]
        type_record = by_id.get(str(source.get("column_type_ref") or ""), {})
        profile = type_record.get("profile")
        if not isinstance(profile, Mapping):
            states = source.get("property_states") if isinstance(source.get("property_states"), Mapping) else {}
            raw = (states.get("profile") or {}).get("alternatives") or ()
            profile = raw[0] if raw and isinstance(raw[0], Mapping) else {}
        payload: dict[str, Any] = {
            "kind": "profile_at_point",
            "points": [point],
            "length_unit": "mm",
        }
        if isinstance(profile, Mapping) and profile:
            payload["profile"] = {
                "shape": profile.get("kind") or profile.get("shape"),
                "width": profile.get("width"),
                "depth": profile.get("depth"),
                "radius": profile.get("radius"),
            }
        return payload
    if element == "beam":
        instance = by_id.get(str(source.get("beam_instance_ref") or ""), {})
        axis = instance.get("axis") if isinstance(instance.get("axis"), Mapping) else {}
        start = _point2(axis.get("start"))
        end = _point2(axis.get("end"))
        points = [item for item in (start, end) if item]
        thickness = _beam_thickness_mm(source, by_id)
        if len(points) >= 2 and thickness is not None:
            return {
                "kind": "centerline_thickness",
                "points": points,
                "thickness": thickness,
                "length_unit": "mm",
            }
        placement = instance.get("placement") if isinstance(instance.get("placement"), Mapping) else {}
        origin = _point2((placement or {}).get("origin")) or (points[0] if points else [0.0, 0.0])
        return {
            "kind": "profile_at_point",
            "points": [origin],
            "length_unit": "mm",
        }
    boundary = source.get("boundary") if isinstance(source.get("boundary"), Mapping) else {}
    bbox = list(boundary.get("bbox") or ())
    points = _bbox_points(bbox)
    type_record = by_id.get(str(source.get("slab_type_ref") or ""), {})
    thickness = type_record.get("thickness_mm")
    return {
        "kind": "outline_polyline",
        "points": points or [[0.0, 0.0]],
        "thickness": thickness,
        "length_unit": str(boundary.get("unit") or "mm"),
    }


def _beam_thickness_mm(
    source: Mapping[str, Any], by_id: Mapping[str, Mapping[str, Any]]
) -> float | None:
    depth = source.get("section_depth_mm")
    if isinstance(depth, (int, float)) and depth > 0:
        return float(depth)
    type_record = by_id.get(str(source.get("beam_type_ref") or ""), {})
    profile = type_record.get("profile")
    if isinstance(profile, Mapping):
        value = profile.get("depth") or profile.get("width")
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return None


def _first_prefix(refs: Sequence[str], prefix: str) -> str | None:
    for item in refs:
        if item.startswith(prefix):
            return item
    return None


def _bbox_points(bbox: Sequence[Any]) -> list[list[float]]:
    if len(bbox) < 4:
        return []
    try:
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    except (TypeError, ValueError):
        return []
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _point2(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        return [float(value[0]), float(value[1])]
    except (TypeError, ValueError):
        return None


def _evidence(raw: Iterable[Any]) -> list[str]:
    seen: list[str] = []
    for item in raw:
        token = str(item or "").strip()
        if not token or token in seen:
            continue
        if token.startswith(EVIDENCE_PREFIXES):
            seen.append(token)
    return seen


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="按当前 selected 重放建筑 solid_objects，不进默认管线。"
    )
    parser.add_argument("--root", action="append", required=True, help="outputs/<project>，可重复")
    args = parser.parse_args(list(argv) if argv is not None else None)
    for raw in args.root:
        summary = run_project_solid_objects(raw)
        print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
