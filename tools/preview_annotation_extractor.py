"""Overlay annotation-extractor results on a CAD-IR sheet preview."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.patches import Circle, FancyBboxPatch, Rectangle

from cdm_ir.spatial.axis_geometry import apply_matrix, bbox, is_point, line_endpoints

_PREVIEWS = PROJECT_ROOT / "tools" / "export_sheet_previews.py"
_SPEC = importlib.util.spec_from_file_location("export_sheet_previews", _PREVIEWS)
_SHEET_PREVIEWS = importlib.util.module_from_spec(_SPEC)
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(_SHEET_PREVIEWS)
_chinese_font = _SHEET_PREVIEWS._chinese_font
_overlaps = _SHEET_PREVIEWS._overlaps
_read_jsonl = _SHEET_PREVIEWS._read_jsonl
_stroke = _SHEET_PREVIEWS._stroke
_workspace_paths = _SHEET_PREVIEWS._workspace_paths

KIND_STYLE = {
    "member_mark": ("#1d4ed8", "#dbeafe", "梁号"),
    "rebar_note": ("#15803d", "#dcfce7", "配筋"),
    "elevation_note": ("#0f766e", "#ccfbf1", "标高"),
    "other": ("#94a3b8", "#f1f5f9", "其他/噪声"),
}

# 预览里这些图层会画出原图通常不打的线：PKPM/盈建科辅助框、Defpoints、条码。
_NON_PLOT_LAYER_MARKERS = ("ZTA-ASST", "DEFPOINTS", "BARCODE")
_BEAM_COMPANION_LEAVES = frozenset({"S-BEAM", "BEAM", "BEAM_SE", "BEAM_DE"})


def _load_sheet_context(documents_root: Path, drawing: str) -> dict[str, Any]:
    wanted = drawing.upper()
    for item in _read_jsonl(documents_root / "documents" / "sheet_contexts.jsonl"):
        if str(item.get("drawing_number") or "").upper() == wanted:
            return item
    raise KeyError(f"sheet context not found: {drawing}")


def _load_observation(package_dir: Path, drawing: str) -> dict[str, Any]:
    wanted = drawing.upper()
    for item in _read_jsonl(package_dir / "observations.jsonl"):
        if str(item.get("drawing_number") or "").upper() == wanted:
            return item
    raise KeyError(f"annotation observation not found: {drawing}")


def _is_non_plot_layer(layer: str) -> bool:
    raw = layer.upper()
    return any(token in raw for token in _NON_PLOT_LAYER_MARKERS)


def _is_beam_companion(layer_leaf: str) -> bool:
    leaf = str(layer_leaf or "").upper().split("$")[-1]
    return leaf in _BEAM_COMPANION_LEAVES


def _collect_geometry(
    *,
    view_bbox: tuple[float, float, float, float],
    cad_ir: Path,
) -> dict[str, Any]:
    objects_by_ref = {
        str(item["source_id"]): item
        for item in _read_jsonl(cad_ir / "objects.jsonl")
        if item.get("source_id")
    }
    occurrences = _read_jsonl(cad_ir / "occurrences.jsonl")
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

    groups: dict[tuple[str, float, Any], list[tuple[tuple[float, float], tuple[float, float]]]] = defaultdict(list)
    extra_groups: dict[tuple[str, float, Any], list[tuple[tuple[float, float], tuple[float, float]]]] = defaultdict(list)
    polylines: list[tuple[list[tuple[float, float]], str, float, Any]] = []
    extra_polylines: list[tuple[list[tuple[float, float]], str, float, Any]] = []
    circles: list[tuple[tuple[float, float], float, str, float]] = []
    extra_circles: list[tuple[tuple[float, float], float, str, float]] = []
    sheet_area = max(view_bbox[2] - view_bbox[0], 1.0) * max(view_bbox[3] - view_bbox[1], 1.0)
    skipped = {"non_plot": 0, "huge": 0}

    for occurrence in occurrences:
        occ_bbox = bbox(occurrence.get("bbox"))
        if occ_bbox is None or not _overlaps(occ_bbox, view_bbox):
            continue
        occ_area = max(occ_bbox[2] - occ_bbox[0], 0.0) * max(occ_bbox[3] - occ_bbox[1], 0.0)
        if occ_area > 4.0 * sheet_area:
            skipped["huge"] += 1
            continue
        source = objects_by_ref.get(str(occurrence.get("object") or ""), {})
        dxf = str(source.get("dxf") or "")
        layer = str(source.get("layer_name") or "")
        linetype = str(source.get("linetype") or "")
        color, width, style = _stroke(layer, linetype)
        extra = _is_non_plot_layer(layer) or occ_area > 0.55 * sheet_area
        if extra:
            skipped["non_plot"] += 1
            faint, width = "#dc2626", max(0.7, width)
        else:
            faint = _fade(color, 0.42)
            width = max(0.18, width * 0.45)
        if dxf == "LINE":
            endpoints, _basis, _raw = line_endpoints(
                source, occurrence, geometries, transforms
            )
            if endpoints is None:
                continue
            bucket = extra_groups if extra else groups
            bucket[(faint, width, style)].append(endpoints)
        elif dxf == "CIRCLE":
            geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
            data = geometry.get("data") if isinstance(geometry, Mapping) else None
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            if isinstance(data, Mapping) and is_point(data.get("center")) and data.get("radius") is not None:
                world = apply_matrix(data["center"], matrix)
                bucket = extra_circles if extra else circles
                bucket.append(((world[0], world[1]), float(data["radius"]), faint, width))
        elif dxf == "LWPOLYLINE":
            geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
            data = geometry.get("data") if isinstance(geometry, Mapping) else None
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            points = data.get("points") if isinstance(data, Mapping) else None
            if not isinstance(points, Sequence) or len(points) < 2:
                continue
            world_points = [
                (apply_matrix(point, matrix)[0], apply_matrix(point, matrix)[1])
                for point in points
                if is_point(point)
            ]
            if data.get("closed") and world_points:
                world_points.append(world_points[0])
            if len(world_points) >= 2:
                bucket = extra_polylines if extra else polylines
                bucket.append((world_points, faint, width, style))
    return {
        "groups": groups,
        "polylines": polylines,
        "circles": circles,
        "extra_groups": extra_groups,
        "extra_polylines": extra_polylines,
        "extra_circles": extra_circles,
        "skipped": skipped,
    }


def _fade(color: str, amount: float) -> str:
    raw = color.lstrip("#")
    r, g, b = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    r = int(r + (255 - r) * amount)
    g = int(g + (255 - g) * amount)
    b = int(b + (255 - b) * amount)
    return f"#{r:02x}{g:02x}{b:02x}"


def _box(item: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    return bbox(item.get("bbox"))


def _union(boxes: Sequence[tuple[float, float, float, float]]) -> tuple[float, float, float, float] | None:
    if not boxes:
        return None
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _pad(
    box: tuple[float, float, float, float],
    *,
    ratio: float = 0.08,
    minimum: float = 800.0,
) -> tuple[float, float, float, float]:
    width = max(box[2] - box[0], 1.0)
    height = max(box[3] - box[1], 1.0)
    dx = max(width * ratio, minimum)
    dy = max(height * ratio, minimum)
    return (box[0] - dx, box[1] - dy, box[2] + dx, box[3] + dy)


def _label_text(value: str, *, max_chars: int = 28) -> str:
    text = str(value or "").replace("\n", " ").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"


def _draw_cad(axis, groups, polylines, circles) -> None:
    for (color, width, style), segments in groups.items():
        axis.add_collection(
            LineCollection(
                segments,
                colors=color,
                linewidths=width,
                linestyles=style,
                zorder=1,
            )
        )
    for points, color, width, style in polylines:
        axis.plot(
            [point[0] for point in points],
            [point[1] for point in points],
            color=color,
            linewidth=width,
            linestyle=style,
            solid_capstyle="round",
            zorder=1,
        )
    for center, radius, color, width in circles:
        axis.add_patch(
            Circle(center, radius, fill=False, edgecolor=color, linewidth=width, zorder=2)
        )


def _draw_gated(
    axis,
    items: Sequence[Mapping[str, Any]],
    *,
    edge: str,
    face: str,
    zorder: int,
) -> None:
    for item in items:
        box = _box(item)
        if box is None:
            continue
        axis.add_patch(
            Rectangle(
                (box[0], box[1]),
                box[2] - box[0],
                box[3] - box[1],
                linewidth=0.5,
                edgecolor=edge,
                facecolor=face,
                alpha=0.35,
                zorder=zorder,
            )
        )


def _draw_annotations(axis, annotations: Sequence[Mapping[str, Any]], *, dense: bool) -> None:
    for item in annotations:
        box = _box(item)
        if box is None:
            continue
        kind = str(item.get("kind") or "other")
        edge, face, _label = KIND_STYLE.get(kind, KIND_STYLE["other"])
        role = str(item.get("role") or "singleton")
        paired = item.get("companion") is not None
        linewidth = 1.7 if role == "row_stack" else 1.05 if paired else 0.7
        if role == "row_stack":
            edge = "#7c3aed"
            face = "#ede9fe"
        axis.add_patch(
            FancyBboxPatch(
                (box[0], box[1]),
                box[2] - box[0],
                box[3] - box[1],
                boxstyle="round,pad=40,rounding_size=80",
                linewidth=linewidth,
                edgecolor=edge,
                facecolor=face,
                alpha=0.55 if kind != "other" else 0.22,
                zorder=6,
            )
        )
        companion = item.get("companion") or {}
        points = companion.get("points") or []
        object_end = item.get("object_end") or (points[0] if points else None)
        beam_path = _is_beam_companion(str(companion.get("layer_leaf") or ""))
        if len(points) >= 2 and not beam_path:
            axis.plot(
                [point[0] for point in points],
                [point[1] for point in points],
                color="#ea580c",
                linewidth=1.4,
                solid_capstyle="round",
                zorder=7,
            )
        if object_end is not None:
            axis.add_patch(
                Circle(
                    (float(object_end[0]), float(object_end[1])),
                    90,
                    facecolor="#9f1239" if beam_path else "#ea580c",
                    edgecolor="white",
                    linewidth=0.4,
                    zorder=8,
                )
            )
        if kind == "other" and not dense:
            continue
        if kind == "other" and str(item.get("value") or "").startswith("G0."):
            continue
        fontsize = 7.2 if dense else 5.1
        if role == "row_stack":
            fontsize += 0.8
        axis.text(
            box[0],
            box[3] + (40 if dense else 80),
            _label_text(str(item.get("value") or ""), max_chars=36 if dense else 22),
            fontproperties=_chinese_font(fontsize),
            color=edge,
            ha="left",
            va="bottom",
            zorder=9,
            clip_on=True,
        )


def _legend_handles() -> list[Line2D]:
    handles = [
        Line2D([0], [0], color=edge, lw=3, label=label)
        for edge, _face, label in (
            KIND_STYLE["member_mark"],
            KIND_STYLE["rebar_note"],
            KIND_STYLE["elevation_note"],
            ("#7c3aed", "#ede9fe", "行栈"),
            ("#ea580c", "#ffedd5", "真引线"),
            ("#9f1239", "#ffe4e6", "误绑梁线（只标端点）"),
            KIND_STYLE["other"],
            ("#f59e0b", "#fef3c7", "表内文字（已隔离）"),
            ("#fb7185", "#ffe4e6", "说明段（已隔离）"),
            ("#22d3ee", "#ecfeff", "图框家具/轴号"),
        )
    ]
    return handles


def _cad_faint(strokes: Mapping[str, Any]):
    groups: dict[tuple[str, float, Any], list] = defaultdict(list)
    for (_color, _width, style), segments in (strokes.get("groups") or {}).items():
        groups[("#d4d4d8", 0.4, style)].extend(segments)
    polylines = [
        (points, "#d4d4d8", 0.4, style)
        for points, _color, _width, style in (strokes.get("polylines") or ())
    ]
    circles = [
        (center, radius, "#d4d4d8", 0.4)
        for center, radius, _color, _width in (strokes.get("circles") or ())
    ]
    return groups, polylines, circles


def _text_glyphs(annotations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    glyphs: list[dict[str, Any]] = []
    for item in annotations:
        group_kind = str(item.get("kind") or "other")
        group_role = str(item.get("role") or "singleton")
        lines = item.get("lines") or []
        source = lines if lines else [item]
        for line in source:
            value = str(line.get("value") or item.get("value") or "").strip()
            if not value or value.startswith("G0."):
                continue
            center = line.get("center") or item.get("center") or []
            box = bbox(line.get("bbox") or item.get("bbox"))
            if box is not None:
                x, y = box[0], (box[1] + box[3]) / 2.0
            elif len(center) >= 2:
                x, y = float(center[0]), float(center[1])
            else:
                continue
            kind = str(line.get("kind") or group_kind or "other")
            height = float(line.get("height") or item.get("height") or 300.0)
            glyphs.append(
                {
                    "value": value,
                    "x": x,
                    "y": y,
                    "kind": kind,
                    "role": group_role,
                    "height": height,
                    "rotation": line.get("rotation") if line.get("rotation") is not None else item.get("rotation"),
                }
            )
    return glyphs


def _fontsize_data(axis, world_height: float) -> float:
    """Map CAD text height (world units) to matplotlib points at current axis scale."""

    height = max(float(world_height), 1.0)
    display = axis.transData.transform([(0.0, 0.0), (0.0, height)])
    pixels = abs(float(display[1][1]) - float(display[0][1]))
    dpi = float(axis.figure.dpi or 72.0)
    return max(pixels * 72.0 / dpi, 0.8)


def _draw_text_glyphs(axis, glyphs: Sequence[Mapping[str, Any]]) -> None:
    for item in glyphs:
        kind = str(item.get("kind") or "other")
        color, _face, _label = KIND_STYLE.get(kind, KIND_STYLE["other"])
        if str(item.get("role") or "") == "row_stack" and kind == "rebar_note":
            color = "#6d28d9"
        rotation = item.get("rotation")
        angle = 0.0
        if rotation is not None:
            raw = float(rotation)
            angle = raw * 180.0 / 3.141592653589793 if abs(raw) <= 6.3 else raw
        axis.text(
            item["x"],
            item["y"],
            item["value"],
            fontproperties=_chinese_font(_fontsize_data(axis, float(item["height"]))),
            color=color,
            ha="left",
            va="center",
            rotation=angle,
            rotation_mode="anchor",
            zorder=8,
            clip_on=True,
        )


def _text_legend_handles() -> list[Line2D]:
    return [
        Line2D([0], [0], color=edge, lw=3, label=label)
        for edge, _face, label in (
            KIND_STYLE["member_mark"],
            KIND_STYLE["rebar_note"],
            ("#6d28d9", "#ede9fe", "行栈配筋"),
            KIND_STYLE["elevation_note"],
            KIND_STYLE["other"],
        )
    ]


def _render_text_map(
    *,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    strokes: Mapping[str, Any],
    view_bbox: tuple[float, float, float, float],
    destination: Path,
    name: str,
    dpi: int,
    title_extra: str,
) -> Path:
    drawing = str(context.get("drawing_number") or "sheet")
    title = str(context.get("original_title") or context.get("declared_title") or "")
    width = view_bbox[2] - view_bbox[0]
    height = view_bbox[3] - view_bbox[1]
    aspect = width / max(height, 1.0)
    fig_w = 16.8 if aspect >= 1 else 16.8 * aspect
    fig_h = fig_w / aspect
    fig, axis = plt.subplots(figsize=(fig_w, fig_h), dpi=dpi)
    axis.set_xlim(view_bbox[0], view_bbox[2])
    axis.set_ylim(view_bbox[1], view_bbox[3])
    axis.set_aspect("equal")
    axis.axis("off")
    fig.subplots_adjust(left=0, right=1, bottom=0, top=1)
    fig.patch.set_facecolor("white")
    axis.set_facecolor("white")
    groups, polylines, circles = _cad_faint(strokes)
    _draw_cad(axis, groups, polylines, circles)
    fig.canvas.draw()
    glyphs = _text_glyphs(observation.get("annotations") or ())
    _draw_text_glyphs(axis, glyphs)
    axis.text(
        view_bbox[0] + width * 0.012,
        view_bbox[3] - height * 0.02,
        f"{drawing}  {title}  ·  文字标注图{title_extra}  ·  {len(glyphs)} 条",
        fontproperties=_chinese_font(10),
        color="#0f172a",
        zorder=10,
    )
    legend = axis.legend(
        handles=_text_legend_handles(),
        loc="lower left",
        framealpha=0.92,
        fontsize=8,
        prop=_chinese_font(8),
        borderpad=0.6,
    )
    legend.set_zorder(12)
    png_path = destination / name
    fig.savefig(png_path, bbox_inches="tight", pad_inches=0.06, facecolor="white")
    plt.close(fig)
    return png_path


def _render(
    *,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    strokes: Mapping[str, Any],
    view_bbox: tuple[float, float, float, float],
    destination: Path,
    name: str,
    dpi: int,
    dense: bool,
    title_extra: str,
) -> Path:
    drawing = str(context.get("drawing_number") or "sheet")
    title = str(context.get("original_title") or context.get("declared_title") or "")
    width = view_bbox[2] - view_bbox[0]
    height = view_bbox[3] - view_bbox[1]
    aspect = width / max(height, 1.0)
    fig_w = 13.4 if aspect >= 1 else 13.4 * aspect
    fig_h = fig_w / aspect
    fig, axis = plt.subplots(figsize=(fig_w, fig_h), dpi=dpi)
    axis.set_xlim(view_bbox[0], view_bbox[2])
    axis.set_ylim(view_bbox[1], view_bbox[3])
    axis.set_aspect("equal")
    axis.axis("off")
    fig.patch.set_facecolor("white")
    axis.set_facecolor("#f8fafc")
    _draw_cad(axis, strokes["groups"], strokes["polylines"], strokes["circles"])
    _draw_gated(
        axis,
        observation.get("table_texts") or (),
        edge="#d97706",
        face="#fef3c7",
        zorder=3,
    )
    _draw_gated(
        axis,
        observation.get("note_paragraphs") or (),
        edge="#e11d48",
        face="#ffe4e6",
        zorder=3,
    )
    _draw_gated(
        axis,
        observation.get("frame_furniture") or (),
        edge="#0891b2",
        face="#ecfeff",
        zorder=4,
    )
    _draw_annotations(axis, observation.get("annotations") or (), dense=dense)
    axis.text(
        view_bbox[0] + width * 0.012,
        view_bbox[3] - height * 0.025,
        f"{drawing}  {title}  ·  标注提取预览{title_extra}",
        fontproperties=_chinese_font(9),
        color="#0f172a",
        zorder=10,
    )
    legend = axis.legend(
        handles=_legend_handles(),
        loc="lower left",
        framealpha=0.92,
        fontsize=7,
        prop=_chinese_font(7),
        borderpad=0.6,
    )
    legend.set_zorder(12)
    png_path = destination / name
    fig.savefig(png_path, bbox_inches="tight", pad_inches=0.08, facecolor="white")
    plt.close(fig)
    return png_path


def _render_audit(
    *,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    strokes: Mapping[str, Any],
    view_bbox: tuple[float, float, float, float],
    destination: Path,
    dpi: int,
) -> Path:
    drawing = str(context.get("drawing_number") or "sheet")
    title = str(context.get("original_title") or context.get("declared_title") or "")
    width = view_bbox[2] - view_bbox[0]
    height = view_bbox[3] - view_bbox[1]
    aspect = width / max(height, 1.0)
    fig_w = 13.4 if aspect >= 1 else 13.4 * aspect
    fig_h = fig_w / aspect
    fig, axis = plt.subplots(figsize=(fig_w, fig_h), dpi=dpi)
    axis.set_xlim(view_bbox[0], view_bbox[2])
    axis.set_ylim(view_bbox[1], view_bbox[3])
    axis.set_aspect("equal")
    axis.axis("off")
    fig.patch.set_facecolor("white")
    axis.set_facecolor("#f8fafc")
    _draw_cad(axis, strokes["groups"], strokes["polylines"], strokes["circles"])
    _draw_cad(axis, strokes["extra_groups"], strokes["extra_polylines"], strokes["extra_circles"])
    for item in observation.get("annotations") or ():
        companion = item.get("companion") or {}
        points = companion.get("points") or []
        if len(points) < 2:
            continue
        beam_path = _is_beam_companion(str(companion.get("layer_leaf") or ""))
        axis.plot(
            [point[0] for point in points],
            [point[1] for point in points],
            color="#9f1239" if beam_path else "#16a34a",
            linewidth=2.0 if beam_path else 1.5,
            solid_capstyle="round",
            zorder=7,
        )
    axis.text(
        view_bbox[0] + width * 0.012,
        view_bbox[3] - height * 0.025,
        f"{drawing}  {title}  ·  线段核对（红=计算辅助框/非打印层，酒红=把梁线当引线）",
        fontproperties=_chinese_font(9),
        color="#0f172a",
        zorder=10,
    )
    legend = axis.legend(
        handles=[
            Line2D([0], [0], color="#64748b", lw=2, label="原图可见线（梁/柱/轴/图框）"),
            Line2D([0], [0], color="#dc2626", lw=2, label="ZTA-Asst / Defpoints / 条码"),
            Line2D([0], [0], color="#9f1239", lw=2, label="提取器误绑的梁中心线"),
            Line2D([0], [0], color="#16a34a", lw=2, label="标注图层上的真引线"),
        ],
        loc="lower left",
        framealpha=0.92,
        fontsize=7,
        prop=_chinese_font(7),
        borderpad=0.6,
    )
    legend.set_zorder(12)
    png_path = destination / f"{drawing}-line-audit.png"
    fig.savefig(png_path, bbox_inches="tight", pad_inches=0.08, facecolor="white")
    plt.close(fig)
    return png_path


def export_previews(
    *,
    project: str,
    drawing: str,
    output_root: Path | None = None,
    dpi: int = 150,
) -> dict[str, Any]:
    documents_root, cad_ir = _workspace_paths(project, output_root)
    package_dir = documents_root / "components" / "annotation_extractor"
    destination = package_dir / "previews"
    destination.mkdir(parents=True, exist_ok=True)
    context = _load_sheet_context(documents_root, drawing)
    observation = _load_observation(package_dir, drawing)
    view_bbox = bbox(context.get("bbox") or observation.get("view_bbox"))
    if view_bbox is None:
        raise ValueError(f"{drawing} has no view bbox")

    spec = importlib.util.spec_from_file_location(
        "render_cad_sheet", PROJECT_ROOT / "tools" / "render_cad_sheet.py"
    )
    assert spec is not None and spec.loader is not None
    render_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render_mod)

    sheet_bbox = view_bbox
    for item in _read_jsonl(documents_root / "documents" / "documents.jsonl"):
        if item.get("object_type") == "Sheet" and str(item.get("drawing_number") or "").upper() == drawing.upper():
            found = bbox(item.get("bbox"))
            if found is not None:
                sheet_bbox = found
            break

    original = render_mod.render_cad_sheet(
        cad_ir=cad_ir,
        view_bbox=sheet_bbox,
        destination=destination / f"{drawing}-annotation-texts.png",
        title=f"{drawing}  {context.get('original_title') or ''}  ·  原图还原",
        dpi=max(dpi, 200),
    )
    (destination / f"{drawing}-annotations.png").write_bytes(
        Path(original["png"]).read_bytes()
    )

    plan_path = None
    plan_box = bbox(observation.get("view_bbox") or context.get("bbox"))
    if plan_box is not None:
        plan = render_mod.render_cad_sheet(
            cad_ir=cad_ir,
            view_bbox=plan_box,
            destination=destination / f"{drawing}-annotation-texts-plan.png",
            title=f"{drawing}  {context.get('original_title') or ''}  ·  原图还原（平面）",
            dpi=max(dpi, 220),
        )
        plan_path = plan["png"]

    manifest = {
        "drawing_number": drawing,
        "title": context.get("original_title"),
        "full": original["png"],
        "plan": plan_path,
        "original": original,
        "annotation_count": len(observation.get("annotations") or []),
        "paired_count": observation.get("paired_count"),
    }
    (destination / f"{drawing}-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preview annotation extractor overlays")
    parser.add_argument("--project", required=True)
    parser.add_argument("--drawing", required=True)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--dpi", type=int, default=150)
    args = parser.parse_args(argv)
    manifest = export_previews(
        project=args.project,
        drawing=args.drawing,
        output_root=args.output_root,
        dpi=args.dpi,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
