"""Replay a paginated sheet from CAD-IR in original plot style.

Draws CAD entities (not extractor overlays): original insertion points,
text height, rotation, decoded special characters, black linework.
Non-plot layers (ZTA-Asst / Defpoints / barcode) are omitted.
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.collections import LineCollection
from matplotlib.patches import Arc, Circle, PathPatch, Polygon
from matplotlib.text import TextPath
from matplotlib.transforms import Affine2D

from cdm_ir.spatial.axis_geometry import apply_matrix, bbox, is_point, line_endpoints

FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/PingFang.ttc",
)
NON_PLOT_MARKERS = ("ZTA-ASST", "DEFPOINTS", "BARCODE")
INK = "#111111"
_MTEXT_CODES = re.compile(
    r"\\[AQfFfHWwCcTt].*?;|\\px[^;]*;|\{|\}|\\L|\\l|\\O|\\o|\\K|\\k"
)


def _font_path() -> str | None:
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            return path
    return None


def _font_prop(size: float = 1.0):
    path = _font_path()
    if path:
        return font_manager.FontProperties(fname=path, size=size)
    return font_manager.FontProperties(size=size)


def _overlaps(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> bool:
    return not (
        first[2] < second[0]
        or second[2] < first[0]
        or first[3] < second[1]
        or second[3] < first[1]
    )


def _is_non_plot_layer(layer: str) -> bool:
    raw = layer.upper()
    return any(token in raw for token in NON_PLOT_MARKERS)


def _matrix_scale(matrix: Any) -> float:
    if not isinstance(matrix, Sequence) or len(matrix) < 2:
        return 1.0
    return math.hypot(float(matrix[0][0]), float(matrix[1][0]))


def _matrix_rotation_deg(matrix: Any) -> float:
    if not isinstance(matrix, Sequence) or len(matrix) < 2:
        return 0.0
    return math.degrees(math.atan2(float(matrix[1][0]), float(matrix[0][0])))


def decode_cad_text(raw: str) -> str:
    text = str(raw or "")
    text = text.replace("%%132", "φ").replace("%%c", "φ").replace("%%C", "φ")
    text = text.replace("%%d", "°").replace("%%p", "±").replace("%%u", "")
    text = text.replace("\\P", "\n").replace("\\~", " ")
    text = _MTEXT_CODES.sub("", text)
    return text.strip()


@lru_cache(maxsize=1)
def _reference_extents():
    path = TextPath((0.0, 0.0), "国", size=1.0, prop=_font_prop(1.0))
    return path.get_extents()


def _draw_cad_text(
    axis,
    *,
    text: str,
    origin: tuple[float, float],
    height: float,
    rotation_deg: float,
    attach: str = "baseline",
) -> None:
    value = decode_cad_text(text)
    if not value:
        return
    ref = _reference_extents()
    scale = height / max(ref.height, 1e-9)
    for index, line in enumerate(value.split("\n")):
        if not line:
            continue
        path = TextPath((0.0, 0.0), line, size=1.0, prop=_font_prop(1.0))
        extents = path.get_extents()
        y_shift = -extents.height if attach == "top" else 0.0
        y_shift -= index * height * 1.15
        transform = (
            Affine2D()
            .translate(-extents.x0, y_shift)
            .scale(scale)
            .rotate_deg(rotation_deg)
            .translate(origin[0], origin[1])
            + axis.transData
        )
        axis.add_patch(
            PathPatch(
                path,
                transform=transform,
                facecolor=INK,
                edgecolor="none",
                lw=0,
                zorder=6,
            )
        )


def _hatch_polygons(data: Mapping[str, Any], matrix: Any) -> list[list[tuple[float, float]]]:
    polygons: list[list[tuple[float, float]]] = []
    for path in data.get("paths") or ():
        points: list[tuple[float, float]] = []
        for seg in path.get("segs") or ():
            if int(seg.get("curve_type") or 0) != 1:
                continue
            start = seg.get("first_endpoint")
            end = seg.get("second_endpoint")
            if is_point(start):
                world = apply_matrix(start, matrix)
                point = (world[0], world[1])
                if not points or points[-1] != point:
                    points.append(point)
            if is_point(end):
                world = apply_matrix(end, matrix)
                point = (world[0], world[1])
                if not points or points[-1] != point:
                    points.append(point)
        if len(points) >= 3:
            polygons.append(points)
    return polygons


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def render_cad_sheet(
    *,
    cad_ir: Path,
    view_bbox: tuple[float, float, float, float],
    destination: Path,
    title: str,
    dpi: int = 200,
) -> dict[str, Any]:
    objects_by_ref = {
        str(item["source_id"]): item
        for item in _read_jsonl(cad_ir / "objects.jsonl")
        if item.get("source_id")
    }
    geometries = {
        str(item["geometry_id"]): item
        for item in _read_jsonl(cad_ir / "geometries.jsonl")
        if item.get("geometry_id")
    }
    transforms = {
        str(item["transform_id"]): item.get("matrix")
        for item in _read_jsonl(cad_ir / "transforms.jsonl")
        if item.get("transform_id")
    }

    sheet_area = max(view_bbox[2] - view_bbox[0], 1.0) * max(view_bbox[3] - view_bbox[1], 1.0)
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    polylines: list[list[tuple[float, float]]] = []
    circles: list[tuple[tuple[float, float], float]] = []
    arcs: list[tuple[tuple[float, float], float, float, float]] = []
    fills: list[list[tuple[float, float]]] = []
    labels: list[dict[str, Any]] = []
    skipped = {"non_plot": 0, "invisible": 0, "huge": 0}

    for occurrence in _read_jsonl(cad_ir / "occurrences.jsonl"):
        occ_bbox = bbox(occurrence.get("bbox"))
        if occ_bbox is None or not _overlaps(occ_bbox, view_bbox):
            continue
        occ_area = max(occ_bbox[2] - occ_bbox[0], 0.0) * max(occ_bbox[3] - occ_bbox[1], 0.0)
        if occ_area > 4.0 * sheet_area:
            skipped["huge"] += 1
            continue
        source = objects_by_ref.get(str(occurrence.get("object") or ""), {})
        layer = str(source.get("layer_name") or "")
        if _is_non_plot_layer(layer):
            skipped["non_plot"] += 1
            continue
        attrs = source.get("attributes") if isinstance(source.get("attributes"), Mapping) else {}
        if int(attrs.get("invisible") or 0):
            skipped["invisible"] += 1
            continue
        dxf = str(source.get("dxf") or "")
        matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
        scale = _matrix_scale(matrix)
        rotation = _matrix_rotation_deg(matrix)
        geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        data = data if isinstance(data, Mapping) else {}

        if dxf == "LINE":
            endpoints, _basis, _raw = line_endpoints(source, occurrence, geometries, transforms)
            if endpoints is not None:
                segments.append(endpoints)
        elif dxf == "LWPOLYLINE":
            points = data.get("points") or ()
            world = [
                (apply_matrix(point, matrix)[0], apply_matrix(point, matrix)[1])
                for point in points
                if is_point(point)
            ]
            if data.get("closed") and world:
                world.append(world[0])
            if len(world) >= 2:
                polylines.append(world)
        elif dxf == "CIRCLE" and is_point(data.get("center")) and data.get("radius") is not None:
            world = apply_matrix(data["center"], matrix)
            circles.append(((world[0], world[1]), float(data["radius"]) * scale))
        elif dxf == "ARC" and is_point(data.get("center")) and data.get("radius") is not None:
            world = apply_matrix(data["center"], matrix)
            arcs.append(
                (
                    (world[0], world[1]),
                    float(data["radius"]) * scale,
                    math.degrees(float(data.get("start_angle") or 0.0)) + rotation,
                    math.degrees(float(data.get("end_angle") or 0.0)) + rotation,
                )
            )
        elif dxf == "SOLID":
            corners = [
                apply_matrix(data[key], matrix)
                for key in ("corner1", "corner2", "corner4", "corner3")
                if is_point(data.get(key))
            ]
            if len(corners) >= 3:
                fills.append([(point[0], point[1]) for point in corners])
        elif dxf == "HATCH":
            fills.extend(_hatch_polygons(data, matrix))
        elif dxf in {"TEXT", "ATTRIB"}:
            ins = data.get("ins_pt")
            if not is_point(ins):
                continue
            world = apply_matrix(ins, matrix)
            labels.append(
                {
                    "text": source.get("text") or "",
                    "origin": (world[0], world[1]),
                    "height": float(data.get("height") or 300.0) * scale,
                    "rotation": rotation,
                    "attach": "baseline",
                }
            )
        elif dxf == "MTEXT":
            ins = data.get("ins_pt")
            if not is_point(ins):
                continue
            world = apply_matrix(ins, matrix)
            labels.append(
                {
                    "text": source.get("text") or "",
                    "origin": (world[0], world[1]),
                    "height": float(data.get("text_height") or data.get("height") or 300.0) * scale,
                    "rotation": rotation,
                    "attach": "top",
                }
            )

    width = view_bbox[2] - view_bbox[0]
    height = view_bbox[3] - view_bbox[1]
    aspect = width / max(height, 1.0)
    fig_w = 16.54 if aspect >= 1 else 11.69
    fig_h = fig_w / aspect
    fig, axis = plt.subplots(figsize=(fig_w, fig_h), dpi=dpi)
    axis.set_xlim(view_bbox[0], view_bbox[2])
    axis.set_ylim(view_bbox[1], view_bbox[3])
    axis.set_aspect("equal")
    axis.axis("off")
    fig.subplots_adjust(left=0, right=1, bottom=0, top=1)
    fig.patch.set_facecolor("white")
    axis.set_facecolor("white")

    if segments:
        axis.add_collection(
            LineCollection(segments, colors=INK, linewidths=0.35, zorder=2)
        )
    for points in polylines:
        axis.plot(
            [point[0] for point in points],
            [point[1] for point in points],
            color=INK,
            linewidth=0.4,
            solid_capstyle="round",
            zorder=2,
        )
    for center, radius in circles:
        axis.add_patch(
            Circle(center, radius, fill=False, edgecolor=INK, linewidth=0.4, zorder=3)
        )
    for center, radius, start, end in arcs:
        axis.add_patch(
            Arc(
                center,
                2.0 * radius,
                2.0 * radius,
                angle=0.0,
                theta1=start,
                theta2=end,
                color=INK,
                linewidth=0.4,
                zorder=3,
            )
        )
    for points in fills:
        axis.add_patch(
            Polygon(points, closed=True, facecolor=INK, edgecolor="none", zorder=1, alpha=0.9)
        )
    fig.canvas.draw()
    for item in labels:
        _draw_cad_text(
            axis,
            text=str(item["text"]),
            origin=item["origin"],
            height=float(item["height"]),
            rotation_deg=float(item["rotation"]),
            attach=str(item["attach"]),
        )

    caption = _font_prop(8)
    axis.text(
        view_bbox[0] + width * 0.01,
        view_bbox[3] - height * 0.018,
        title,
        fontproperties=caption,
        color="#334155",
        zorder=10,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(destination, bbox_inches="tight", pad_inches=0.04, facecolor="white")
    plt.close(fig)
    return {
        "png": str(destination),
        "text_count": len(labels),
        "line_count": len(segments),
        "polyline_count": len(polylines),
        "skipped": skipped,
    }
