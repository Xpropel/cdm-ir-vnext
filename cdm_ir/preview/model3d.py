"""Lightweight 3D demo renderer: compiled building model → PNG views.

Reads ``building_objects.jsonl`` plus optional L7 ``parametric_geometries.jsonl``
/ ``placements.jsonl``. Never re-parses DWG. Missing vertical ranges are skipped,
not invented.

CLI::

    python -m cdm_ir.preview.model3d --project <project> \\
        --out outputs/<project>/geometry/demo/
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Polygon as PolygonPatch
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

from cdm_ir.core.io import iter_jsonl, write_json
from cdm_ir.pipeline.context import PROJECT_ROOT, resolve_output_root
from cdm_ir.preview.style import chinese_font

DEFAULT_DPI = 300
ISO_ELEV = 28.0
ISO_AZIM = -58.0
# Display-only: sit opening faces 1 mm outside the host wall so they are not
# coplanar with wall faces in matplotlib's painter (not a modelled thickness).
OPENING_DISPLAY_OFFSET_M = 0.001

WALL_FACE = (0.78, 0.78, 0.78, 0.92)
WALL_EDGE = (0.45, 0.45, 0.45, 1.0)
WINDOW_FACE = (0.275, 0.510, 0.706, 0.90)  # steel-blue
DOOR_FACE = (0.627, 0.322, 0.176, 0.90)  # sienna
OPENING_FACE = (0.53, 0.81, 0.92, 0.35)
KIND_FACE = {
    "wall": WALL_FACE,
    "window": WINDOW_FACE,
    "door": DOOR_FACE,
    "opening": OPENING_FACE,
}
KIND_LABEL = {"wall": "墙", "window": "窗", "door": "门", "opening": "洞口"}

INSTANCE_TYPES = {
    "WallRun": "wall",
    "DoorInstance": "door",
    "WindowInstance": "window",
    "OpeningInstance": "opening",
}
SKIP_MISSING_VERTICAL = "missing_vertical_range"
SKIP_MISSING_AXIS = "missing_plan_axis"
SKIP_MISSING_THICKNESS = "missing_thickness"
SKIP_MISSING_HOST = "missing_host_wall"
SKIP_DEGENERATE = "degenerate_axis"

_SLUG_SAFE = re.compile(r"[^\w\u4e00-\u9fff.\-]+", re.UNICODE)


@dataclass(frozen=True)
class Solid:
    object_id: str
    kind: str
    storey: str
    corners: tuple[tuple[float, float], ...]
    z0: float
    z1: float
    display_offset: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True)
class Skipped:
    object_id: str
    kind: str
    storey: str | None
    reason: str


@dataclass
class CompiledModel:
    objects: list[dict[str, Any]]
    geometries: dict[str, dict[str, Any]]
    placements: dict[str, dict[str, Any]]
    input_stamps: dict[str, dict[str, Any]]
    types: dict[str, dict[str, Any]] = field(default_factory=dict)
    walls: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    level_names: dict[str, str] = field(default_factory=dict)


def load_compiled_model(
    building_model_dir: str | Path,
    geometry_dir: str | Path | None = None,
) -> CompiledModel:
    model_dir = Path(building_model_dir)
    objects_path = model_dir / "building_objects.jsonl"
    objects = [item for item in iter_jsonl(objects_path) if isinstance(item, dict)]
    stamps = {"building_objects": _file_stamp(objects_path)}

    geometries: dict[str, dict[str, Any]] = {}
    placements: dict[str, dict[str, Any]] = {}
    if geometry_dir is not None:
        geo_dir = Path(geometry_dir)
        geo_path = geo_dir / "parametric_geometries.jsonl"
        place_path = geo_dir / "placements.jsonl"
        for item in iter_jsonl(geo_path):
            if not isinstance(item, dict):
                continue
            ref = str(item.get("building_object_ref") or item.get("run_ref") or "")
            if ref:
                geometries[ref] = item
        stamps["parametric_geometries"] = _file_stamp(geo_path)
        for item in iter_jsonl(place_path):
            if not isinstance(item, dict):
                continue
            ref = str(item.get("building_object_ref") or "")
            if ref:
                placements[ref] = item
        stamps["placements"] = _file_stamp(place_path)

    types: dict[str, dict[str, Any]] = {}
    walls: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    level_names: dict[str, str] = {}
    for item in objects:
        object_id = _instance_id(item)
        if object_id:
            by_id[object_id] = item
        type_id = _type_id(item)
        if type_id:
            types[type_id] = item
        if item.get("object_type") == "WallRun":
            wall_id = str(item.get("wall_run_id") or item.get("object_id") or "")
            if wall_id:
                walls[wall_id] = item
            name = _scope_name(item.get("level_scope"))
            ref = _scope_ref(item.get("level_scope"))
            if ref and name:
                level_names[ref] = name
    return CompiledModel(
        objects=objects,
        geometries=geometries,
        placements=placements,
        input_stamps=stamps,
        types=types,
        walls=walls,
        by_id=by_id,
        level_names=level_names,
    )


def solids_from_model(model: CompiledModel) -> tuple[list[Solid], list[Skipped]]:
    solids: list[Solid] = []
    skipped: list[Skipped] = []
    for item in model.objects:
        object_type = str(item.get("object_type") or "")
        kind = INSTANCE_TYPES.get(object_type)
        if kind is None:
            continue
        object_id = _instance_id(item)
        storey = _storey_name(item, model)
        geom = model.geometries.get(object_id)
        placement = model.placements.get(object_id)
        if kind == "wall":
            solid, reason = _wall_solid(item, geom, placement, storey)
        else:
            solid, reason = _opening_solid(item, kind, geom, placement, storey, model)
        if solid is not None:
            solids.append(solid)
        else:
            skipped.append(
                Skipped(object_id=object_id, kind=kind, storey=storey, reason=reason or SKIP_DEGENERATE)
            )
    return solids, skipped


def render_building_demo(
    *,
    building_model_dir: str | Path,
    out_dir: str | Path,
    geometry_dir: str | Path | None = None,
    dpi: int = DEFAULT_DPI,
    project: str | None = None,
) -> dict[str, Any]:
    model = load_compiled_model(building_model_dir, geometry_dir)
    solids, skipped = solids_from_model(model)
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)

    outputs: list[str] = []
    iso_building = destination / "iso-building.png"
    _render_isometric(solids, iso_building, dpi=dpi, title="整楼轴测", label_storeys=True)
    outputs.append(iso_building.name)

    storeys = _storey_order(solids)
    for storey in storeys:
        slug = _storey_slug(storey)
        subset = [item for item in solids if item.storey == storey]
        iso_path = destination / f"iso-{slug}.png"
        _render_isometric(subset, iso_path, dpi=dpi, title=f"{storey} 轴测", label_storeys=False)
        outputs.append(iso_path.name)
        plan_path = destination / f"plan3d-{slug}.png"
        _render_plan(subset, plan_path, dpi=dpi, title=f"{storey} 三维模型平面")
        outputs.append(plan_path.name)

    outputs.append("demo-manifest.json")
    manifest = _manifest(
        project=project,
        model=model,
        solids=solids,
        skipped=skipped,
        outputs=outputs,
        out_dir=destination,
    )
    write_json(destination / "demo-manifest.json", manifest)
    keep = set(outputs)
    for path in destination.iterdir():
        if path.suffix == ".png" and path.name not in keep:
            path.unlink()
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m cdm_ir.preview.model3d",
        description="从已编译建筑模型出轻量 3D PNG，不重跑提取、不读 DWG。",
    )
    parser.add_argument("--project", help="outputs/ 下的项目名")
    parser.add_argument("--output-root", type=Path, help="项目 outputs 根目录")
    parser.add_argument("--out", type=Path, help="PNG 与 manifest 输出目录")
    parser.add_argument("--dpi", type=int, default=DEFAULT_DPI)
    args = parser.parse_args(argv)
    output_root = resolve_output_root(project=args.project, output_root=args.output_root)
    building_model_dir = output_root / "building-model"
    geometry_dir = output_root / "geometry"
    if not building_model_dir.is_dir():
        parser.error(f"找不到 building-model: {building_model_dir}")
    out_dir = args.out
    if out_dir is None:
        out_dir = geometry_dir / "demo"
    elif not out_dir.is_absolute():
        candidate = (Path.cwd() / out_dir).resolve()
        out_dir = candidate if candidate.parent.exists() else (PROJECT_ROOT / out_dir).resolve()
    if not geometry_dir.is_dir():
        geometry_dir = None
    manifest = render_building_demo(
        building_model_dir=building_model_dir,
        geometry_dir=geometry_dir,
        out_dir=out_dir,
        dpi=args.dpi,
        project=args.project or output_root.name,
    )
    print(json.dumps({"out": str(out_dir), "counts": manifest.get("counts")}, ensure_ascii=False, indent=2))
    return 0


def _wall_solid(
    item: Mapping[str, Any],
    geom: Mapping[str, Any] | None,
    placement: Mapping[str, Any] | None,
    storey: str,
) -> tuple[Solid | None, str | None]:
    axis = _plan_axis(item, placement, type_record=None)
    if axis is None:
        return None, SKIP_MISSING_AXIS
    start, end, _scale = axis
    thickness = _thickness_m(item, None)
    if thickness is None:
        return None, SKIP_MISSING_THICKNESS
    vertical = _vertical_range(item, geom)
    if vertical is None:
        return None, SKIP_MISSING_VERTICAL
    corners = _footprint(start, end, thickness)
    if corners is None:
        return None, SKIP_DEGENERATE
    z0, z1 = vertical
    return (
        Solid(
            object_id=_instance_id(item),
            kind="wall",
            storey=storey,
            corners=corners,
            z0=z0,
            z1=z1,
        ),
        None,
    )


def _opening_solid(
    item: Mapping[str, Any],
    kind: str,
    geom: Mapping[str, Any] | None,
    placement: Mapping[str, Any] | None,
    storey: str,
    model: CompiledModel,
) -> tuple[Solid | None, str | None]:
    vertical = _vertical_range(item, geom)
    if vertical is None:
        return None, SKIP_MISSING_VERTICAL
    host_ref = str(item.get("host_wall_ref") or item.get("hosted_by") or "") or None
    host = model.walls.get(host_ref or "")
    type_record = model.types.get(
        str(
            item.get("opening_type_ref")
            or item.get("door_type_ref")
            or item.get("window_type_ref")
            or ""
        )
    )
    axis = _plan_axis(item, placement, type_record=type_record)
    if axis is None:
        return None, SKIP_MISSING_AXIS
    start, end, _scale = axis
    thickness = _thickness_m(item, host)
    if thickness is None:
        return None, SKIP_MISSING_HOST if host is None else SKIP_MISSING_THICKNESS
    corners = _footprint(start, end, thickness)
    if corners is None:
        return None, SKIP_DEGENERATE
    offset = _normal_offset(start, end)
    z0, z1 = vertical
    return (
        Solid(
            object_id=_instance_id(item),
            kind=kind,
            storey=storey,
            corners=corners,
            z0=z0,
            z1=z1,
            display_offset=offset,
        ),
        None,
    )


def _plan_axis(
    item: Mapping[str, Any],
    placement: Mapping[str, Any] | None,
    type_record: Mapping[str, Any] | None,
) -> tuple[tuple[float, float], tuple[float, float], float] | None:
    plan = item.get("plan_geometry") if isinstance(item.get("plan_geometry"), Mapping) else {}
    axis = item.get("axis") if isinstance(item.get("axis"), Mapping) else None
    if axis is None and isinstance(plan, Mapping):
        nested = plan.get("axis")
        axis = nested if isinstance(nested, Mapping) else plan
    scale = _length_scale(item, axis if isinstance(axis, Mapping) else None, placement, plan)
    start = end = None
    if isinstance(axis, Mapping):
        start = _xy(axis.get("start"), scale)
        end = _xy(axis.get("end"), scale)
    if start is None:
        start = _xy(plan.get("start"), scale) if isinstance(plan, Mapping) else None
    if end is None:
        end = _xy(plan.get("end"), scale) if isinstance(plan, Mapping) else None
    if start is not None and end is not None:
        return start, end, scale

    origin, rotation = _placement_xy(item, placement, scale)
    width = _number(item.get("width_m"))
    if width is None:
        width_mm = _number(item.get("width_mm"))
        if width_mm is None and type_record is not None:
            width_mm = _number(type_record.get("width_mm"))
        if width_mm is not None:
            width = width_mm / 1000.0
    if origin is None or width is None or width <= 0.0:
        return None
    half = width / 2.0
    ux, uy = math.cos(rotation), math.sin(rotation)
    start = (origin[0] - ux * half, origin[1] - uy * half)
    end = (origin[0] + ux * half, origin[1] + uy * half)
    return start, end, scale


def _length_scale(
    item: Mapping[str, Any],
    axis: Mapping[str, Any] | None,
    placement: Mapping[str, Any] | None,
    plan: Mapping[str, Any] | None,
) -> float:
    for blob in (axis, plan, item.get("placement") if isinstance(item.get("placement"), Mapping) else None, placement):
        if not isinstance(blob, Mapping):
            continue
        unit = str(blob.get("unit") or "").strip().lower()
        if unit in {"m", "meter", "metre", "meters"}:
            return 1.0
        if unit in {"mm", "millimeter", "millimetre", "millimeters"}:
            return 0.001
        declared = _number(blob.get("unit_scale_to_meters"))
        if declared is not None and declared > 0.0:
            return declared
    source = placement.get("source_value") if isinstance(placement, Mapping) else None
    if isinstance(source, Mapping):
        declared = _number(source.get("unit_scale_to_meters"))
        if declared is not None and declared > 0.0:
            return declared
    return 0.001


def _placement_xy(
    item: Mapping[str, Any],
    placement: Mapping[str, Any] | None,
    scale: float,
) -> tuple[tuple[float, float] | None, float]:
    if isinstance(placement, Mapping):
        origin_m = placement.get("origin_m")
        xy = _xy(origin_m, 1.0)
        rotation = _number(placement.get("rotation_radians")) or 0.0
        if xy is not None:
            return xy, rotation
        source = placement.get("source_value")
        if isinstance(source, Mapping):
            xy = _xy(source.get("origin"), _number(source.get("unit_scale_to_meters")) or scale)
            rotation = _number(source.get("rotation_radians")) or rotation
            if xy is not None:
                return xy, rotation
    raw = item.get("placement")
    if isinstance(raw, Mapping):
        xy = _xy(raw.get("origin"), _number(raw.get("unit_scale_to_meters")) or scale)
        rotation = _number(raw.get("rotation_radians")) or 0.0
        return xy, rotation
    return None, 0.0


def _thickness_m(item: Mapping[str, Any], host: Mapping[str, Any] | None) -> float | None:
    for blob in (item, host):
        if blob is None:
            continue
        metres = _number(blob.get("thickness_m"))
        if metres is not None and metres > 0.0:
            return metres
        millimetres = _number(blob.get("thickness_mm"))
        if millimetres is None:
            millimetres = _number(blob.get("measured_thickness_mm"))
        if millimetres is not None and millimetres > 0.0:
            return millimetres / 1000.0
    return None


def _vertical_range(
    item: Mapping[str, Any],
    geom: Mapping[str, Any] | None,
) -> tuple[float, float] | None:
    bottom = _number(item.get("bottom_elevation_m"))
    top = _number(item.get("top_elevation_m"))
    height = _number(item.get("height_m"))
    if geom is not None:
        if bottom is None:
            bottom = _number(geom.get("bottom_elevation_m"))
        if top is None:
            top = _number(geom.get("top_elevation_m"))
        if height is None:
            height = _number(geom.get("height_m"))
    if bottom is not None and top is None and height is not None and height > 0.0:
        top = bottom + height
    if top is not None and bottom is None and height is not None and height > 0.0:
        bottom = top - height
    if bottom is None or top is None or top <= bottom:
        return None
    return float(bottom), float(top)


def _footprint(
    start: tuple[float, float],
    end: tuple[float, float],
    thickness: float,
) -> tuple[tuple[float, float], ...] | None:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9 or thickness <= 0.0:
        return None
    nx = -dy / length * thickness / 2.0
    ny = dx / length * thickness / 2.0
    return (
        (start[0] + nx, start[1] + ny),
        (start[0] - nx, start[1] - ny),
        (end[0] - nx, end[1] - ny),
        (end[0] + nx, end[1] + ny),
    )


def _normal_offset(start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return (0.0, 0.0)
    return (-dy / length * OPENING_DISPLAY_OFFSET_M, dx / length * OPENING_DISPLAY_OFFSET_M)


def _box_faces(solid: Solid) -> list[list[tuple[float, float, float]]]:
    ox, oy = solid.display_offset
    corners = [(x + ox, y + oy) for x, y in solid.corners]
    z0, z1 = solid.z0, solid.z1
    bottom = [(x, y, z0) for x, y in corners]
    top = [(x, y, z1) for x, y in corners]
    faces = [top]
    if solid.kind != "wall":
        faces.append(bottom)
    for index in range(4):
        nxt = (index + 1) % 4
        faces.append(
            [
                (corners[index][0], corners[index][1], z0),
                (corners[nxt][0], corners[nxt][1], z0),
                (corners[nxt][0], corners[nxt][1], z1),
                (corners[index][0], corners[index][1], z1),
            ]
        )
    return faces


def _render_isometric(
    solids: Sequence[Solid],
    path: Path,
    *,
    dpi: int,
    title: str,
    label_storeys: bool,
) -> None:
    fig = plt.figure(figsize=(11.0, 8.5), dpi=dpi)
    axis = fig.add_subplot(111, projection="3d")
    axis.set_proj_type("ortho")
    axis.view_init(elev=ISO_ELEV, azim=ISO_AZIM)
    fig.patch.set_facecolor("white")
    axis.set_facecolor("white")

    faces: list[list[tuple[float, float, float]]] = []
    colors: list[tuple[float, float, float, float]] = []
    edges: list[tuple[float, float, float, float]] = []
    for solid in solids:
        face_color = KIND_FACE[solid.kind]
        edge = WALL_EDGE if solid.kind == "wall" else face_color
        for face in _box_faces(solid):
            faces.append(face)
            colors.append(face_color)
            edges.append(edge)
    if faces:
        order = _depth_order(faces, elev=ISO_ELEV, azim=ISO_AZIM)
        faces = [faces[i] for i in order]
        colors = [colors[i] for i in order]
        edges = [edges[i] for i in order]
        collection = Poly3DCollection(
            faces,
            facecolors=colors,
            edgecolors=edges,
            linewidths=0.25,
            shade=False,
        )
        collection.set_zsort("min")
        axis.add_collection3d(collection)

    bounds = _bounds(solids)
    xmin, xmax, ymin, ymax, zmin, zmax = bounds
    axis.set_xlim(xmin, xmax)
    axis.set_ylim(ymin, ymax)
    axis.set_zlim(zmin, zmax)
    dx, dy, dz = max(xmax - xmin, 1e-3), max(ymax - ymin, 1e-3), max(zmax - zmin, 1e-3)
    axis.set_box_aspect((dx, dy, dz))
    font = chinese_font(8, light=True)
    axis.set_xlabel("X (m)", fontproperties=font)
    axis.set_ylabel("Y (m)", fontproperties=font)
    axis.set_zlabel("Z (m)", fontproperties=font)
    axis.tick_params(labelsize=7, colors="#555555")
    axis.xaxis.pane.set_facecolor((1, 1, 1, 1))
    axis.yaxis.pane.set_facecolor((1, 1, 1, 1))
    axis.zaxis.pane.set_facecolor((1, 1, 1, 1))
    axis.grid(True, linestyle=":", linewidth=0.3, color="#cccccc")
    axis.set_title(title, fontproperties=chinese_font(11, light=True), pad=8)
    if label_storeys:
        _annotate_storeys(axis, solids, xmax, ymax)
    _add_legend(axis, solids)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=dpi, facecolor="white")
    plt.close(fig)


def _render_plan(solids: Sequence[Solid], path: Path, *, dpi: int, title: str) -> None:
    fig, axis = plt.subplots(figsize=(10.0, 10.0), dpi=dpi)
    fig.patch.set_facecolor("white")
    axis.set_facecolor("white")
    for solid in sorted(solids, key=lambda item: 0 if item.kind == "wall" else 1):
        color = KIND_FACE[solid.kind]
        axis.add_patch(
            PolygonPatch(
                list(solid.corners),
                closed=True,
                facecolor=color,
                edgecolor=WALL_EDGE if solid.kind == "wall" else color,
                linewidth=0.4,
                alpha=color[3],
            )
        )
    xmin, xmax, ymin, ymax, _, _ = _bounds(solids)
    pad = max(max(xmax - xmin, ymax - ymin) * 0.05, 0.5)
    axis.set_xlim(xmin - pad, xmax + pad)
    axis.set_ylim(ymin - pad, ymax + pad)
    axis.set_aspect("equal")
    font = chinese_font(8, light=True)
    axis.set_xlabel("X (m)", fontproperties=font)
    axis.set_ylabel("Y (m)", fontproperties=font)
    axis.set_title(title, fontproperties=chinese_font(11, light=True))
    axis.grid(True, linestyle=":", linewidth=0.3, color="#dddddd")
    _add_legend(axis, solids)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=dpi, facecolor="white")
    plt.close(fig)


def _annotate_storeys(axis, solids: Sequence[Solid], xmax: float, ymax: float) -> None:
    by_storey: dict[str, list[Solid]] = defaultdict(list)
    for solid in solids:
        by_storey[solid.storey].append(solid)
    font = chinese_font(8, light=True)
    for storey, items in by_storey.items():
        z0 = min(item.z0 for item in items)
        z1 = max(item.z1 for item in items)
        axis.text(
            xmax,
            ymax,
            (z0 + z1) / 2.0,
            f" {storey}\n {z0:.2f}–{z1:.2f} m",
            fontproperties=font,
            color="#333333",
        )


def _add_legend(axis, solids: Sequence[Solid]) -> None:
    present = {item.kind for item in solids}
    handles = [
        Line2D(
            [0],
            [0],
            marker="s",
            linestyle="None",
            markersize=8,
            markerfacecolor=KIND_FACE[kind],
            markeredgecolor=WALL_EDGE,
            label=KIND_LABEL[kind],
        )
        for kind in ("wall", "window", "door", "opening")
        if kind in present or kind == "wall"
    ]
    axis.legend(
        handles=handles,
        loc="upper left",
        framealpha=0.92,
        prop=chinese_font(8, light=True),
        fontsize=8,
    )


def _depth_order(
    faces: Sequence[Sequence[tuple[float, float, float]]],
    *,
    elev: float,
    azim: float,
) -> list[int]:
    el = math.radians(elev)
    az = math.radians(azim)
    cam = (
        math.cos(el) * math.cos(az),
        math.cos(el) * math.sin(az),
        math.sin(el),
    )
    scored: list[tuple[float, int]] = []
    for index, face in enumerate(faces):
        cx = sum(p[0] for p in face) / len(face)
        cy = sum(p[1] for p in face) / len(face)
        cz = sum(p[2] for p in face) / len(face)
        scored.append((cx * cam[0] + cy * cam[1] + cz * cam[2], index))
    scored.sort()
    return [index for _, index in scored]


def _bounds(solids: Sequence[Solid]) -> tuple[float, float, float, float, float, float]:
    if not solids:
        return (0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    xs = [x for solid in solids for x, _y in solid.corners]
    ys = [y for solid in solids for _x, y in solid.corners]
    zs0 = [solid.z0 for solid in solids]
    zs1 = [solid.z1 for solid in solids]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    zmin, zmax = min(zs0), max(zs1)
    if xmax <= xmin:
        xmax = xmin + 1.0
    if ymax <= ymin:
        ymax = ymin + 1.0
    if zmax <= zmin:
        zmax = zmin + 1.0
    return xmin, xmax, ymin, ymax, zmin, zmax


def _storey_order(solids: Sequence[Solid]) -> list[str]:
    z_by_name: dict[str, float] = {}
    for solid in solids:
        z_by_name[solid.storey] = min(z_by_name.get(solid.storey, solid.z0), solid.z0)
    return sorted(z_by_name, key=lambda name: (z_by_name[name], name))


def _storey_name(item: Mapping[str, Any], model: CompiledModel) -> str:
    name = _scope_name(item.get("level_scope"))
    if name:
        return name
    ref = _scope_ref(item.get("level_scope"))
    if ref and ref in model.level_names:
        return model.level_names[ref]
    identity = item.get("identity_key")
    payload = _parse_identity(identity)
    scope = payload.get("storey_scope") if isinstance(payload.get("storey_scope"), Mapping) else {}
    ref = _scope_ref(scope) or str(payload.get("level_ref") or "") or None
    if ref and ref in model.level_names:
        return model.level_names[ref]
    location = payload.get("location") if isinstance(payload.get("location"), Mapping) else {}
    opening_ref = str(location.get("opening_ref") or "")
    opening = model.by_id.get(opening_ref)
    if opening is not None and opening is not item:
        nested = _scope_name(opening.get("level_scope"))
        if nested:
            return nested
        nested_ref = _scope_ref(opening.get("level_scope"))
        if nested_ref and nested_ref in model.level_names:
            return model.level_names[nested_ref]
        opening_identity = _parse_identity(opening.get("identity_key"))
        opening_scope = (
            opening_identity.get("storey_scope")
            if isinstance(opening_identity.get("storey_scope"), Mapping)
            else {}
        )
        nested_ref = _scope_ref(opening_scope)
        if nested_ref and nested_ref in model.level_names:
            return model.level_names[nested_ref]
    host_ref = str(item.get("host_wall_ref") or item.get("hosted_by") or "")
    host = model.walls.get(host_ref)
    if host is not None:
        return _storey_name(host, model)
    bottom = _number(item.get("bottom_elevation_m"))
    geom = model.geometries.get(_instance_id(item))
    if bottom is None and geom is not None:
        bottom = _number(geom.get("bottom_elevation_m"))
    if bottom is not None:
        return f"Z={bottom:g}m"
    return "unscoped"


def _scope_name(scope: Any) -> str | None:
    if isinstance(scope, str) and scope.strip():
        return scope.strip()
    if not isinstance(scope, Mapping):
        return None
    for key in ("source_expression", "name", "label"):
        value = scope.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    expressions = scope.get("source_expressions")
    if isinstance(expressions, Sequence) and expressions and isinstance(expressions[0], str):
        text = expressions[0].strip()
        return text or None
    return None


def _scope_ref(scope: Any) -> str | None:
    if not isinstance(scope, Mapping):
        return None
    for key in ("level_ref",):
        value = scope.get(key)
        if value:
            return str(value)
    refs = scope.get("level_refs")
    if isinstance(refs, Sequence) and refs:
        return str(refs[0])
    return None


def _storey_slug(name: str) -> str:
    slug = _SLUG_SAFE.sub("-", name).strip("-")
    return slug or "storey"


def _instance_id(item: Mapping[str, Any]) -> str:
    for key in (
        "wall_run_id",
        "door_instance_id",
        "window_instance_id",
        "opening_instance_id",
        "object_id",
    ):
        value = item.get(key)
        if value:
            return str(value)
    return ""


def _type_id(item: Mapping[str, Any]) -> str | None:
    field = {
        "WallType": "wall_type_id",
        "DoorType": "door_type_id",
        "WindowType": "window_type_id",
        "OpeningType": "opening_type_id",
    }.get(str(item.get("object_type") or ""))
    if not field or not item.get(field):
        return None
    return str(item[field])


def _parse_identity(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.startswith("{"):
        try:
            payload = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return payload if isinstance(payload, dict) else {}
    return {}


def _xy(value: Any, scale: float) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 2:
        return None
    x = _number(value[0])
    y = _number(value[1])
    if x is None or y is None:
        return None
    return (float(x) * scale, float(y) * scale)


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _file_stamp(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"path": str(path), "exists": False}
    stat = path.stat()
    return {
        "path": str(path),
        "exists": True,
        "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        "size": stat.st_size,
    }


def _manifest(
    *,
    project: str | None,
    model: CompiledModel,
    solids: Sequence[Solid],
    skipped: Sequence[Skipped],
    outputs: Sequence[str],
    out_dir: Path,
) -> dict[str, Any]:
    by_type: dict[str, Counter[str]] = defaultdict(Counter)
    by_storey: dict[str, Counter[str]] = defaultdict(Counter)
    totals = Counter(item.get("object_type") for item in model.objects if item.get("object_type") in INSTANCE_TYPES)
    for kind, count in (
        ("wall", totals.get("WallRun", 0)),
        ("door", totals.get("DoorInstance", 0)),
        ("window", totals.get("WindowInstance", 0)),
        ("opening", totals.get("OpeningInstance", 0)),
    ):
        by_type[kind]["total"] = int(count)
    for solid in solids:
        by_type[solid.kind]["rendered"] += 1
        by_storey[solid.storey]["rendered"] += 1
        by_storey[solid.storey][solid.kind] += 1
    skip_reasons: Counter[str] = Counter()
    for item in skipped:
        by_type[item.kind]["skipped"] += 1
        skip_reasons[item.reason] += 1
        if item.storey:
            by_storey[item.storey]["skipped"] += 1
    return {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-model3d-demo",
        "project": project,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inputs": model.input_stamps,
        "out_dir": str(out_dir),
        "counts": {
            "rendered": len(solids),
            "skipped": len(skipped),
            "by_type": {kind: dict(counter) for kind, counter in by_type.items()},
            "by_storey": {name: dict(counter) for name, counter in sorted(by_storey.items())},
            "skipped_reasons": dict(skip_reasons),
        },
        "rendered": [
            {
                "object_id": solid.object_id,
                "kind": solid.kind,
                "storey": solid.storey,
                "z0": solid.z0,
                "z1": solid.z1,
            }
            for solid in solids
        ],
        "skipped": [
            {
                "object_id": item.object_id,
                "kind": item.kind,
                "storey": item.storey,
                "reason": item.reason,
            }
            for item in skipped
        ],
        "outputs": list(outputs),
    }


if __name__ == "__main__":
    raise SystemExit(main())
