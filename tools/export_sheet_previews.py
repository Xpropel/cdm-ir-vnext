"""Export one PNG per paginated sheet, clipped to the title-block frame.

This is a human/reference preview, not a recognition channel. Geometry comes
from CAD-IR (already transformed occurrences), not from sending the DWG to a
plotter.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.collections import LineCollection
from matplotlib.patches import Circle, Rectangle

from cdm_ir.spatial.axis_geometry import apply_matrix, bbox, is_point, line_endpoints


FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/PingFang.ttc",
)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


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


def _parse_scale(value: Any) -> float:
    text = str(value or "")
    if ":" in text:
        try:
            return float(text.split(":", 1)[1])
        except ValueError:
            return 100.0
    return 100.0


def _chinese_font(size: float):
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            return font_manager.FontProperties(fname=path, size=size)
    return font_manager.FontProperties(size=size)


def _stroke(layer: str, linetype: str) -> tuple[str, float, str]:
    raw = f"{layer} {linetype}".upper()
    if any(token in raw for token in ("ANNO-AXIS", "A-GRID", "S-GRID", "轴网", "AXIS")):
        color, width = "#1f2937", 0.55
    elif any(token in raw for token in ("BEAM", "梁")):
        color, width = "#111827", 0.7
    elif any(token in raw for token in ("COL", "COLUMN", "WALL", "墙", "柱")):
        color, width = "#111827", 0.65
    elif any(token in raw for token in ("TEXT", "DIM", "ANNO", "标注", "图签")):
        color, width = "#334155", 0.35
    else:
        color, width = "#64748b", 0.35
    if any(token in raw for token in ("CENTER", "DASHDOT", "点划", "CENTERLINE")):
        style = (0, (8, 3, 1.5, 3))
    elif any(token in raw for token in ("DASH", "HIDDEN", "虚", "PHANTOM")):
        style = (0, (4, 2.5))
    else:
        style = "-"
    return color, width, style


def _workspace_paths(project: str, output_root: Path | None) -> tuple[Path, Path]:
    root = output_root or Path("outputs") / project
    workspace = _read_json(root / "workspace.json")
    cad_ir = Path(workspace["paths"]["libredwg_cad_ir"]).expanduser()
    if not cad_ir.is_dir():
        raise FileNotFoundError(f"CAD-IR not found: {cad_ir}")
    return root, cad_ir


def export_project_previews(
    *,
    project: str,
    output_root: Path | None = None,
    dpi: int = 140,
    drawings: Sequence[str] | None = None,
) -> dict[str, Any]:
    documents_root, cad_ir = _workspace_paths(project, output_root)
    destination = documents_root / "sheet-previews"
    destination.mkdir(parents=True, exist_ok=True)

    contexts = _read_jsonl(documents_root / "documents" / "sheet_contexts.jsonl")
    if drawings:
        wanted = {item.upper() for item in drawings}
        contexts = [
            item
            for item in contexts
            if str(item.get("drawing_number") or "").upper() in wanted
        ]
    objects = _read_jsonl(cad_ir / "objects.jsonl")
    objects_by_ref = {
        str(item["source_id"]): item for item in objects if item.get("source_id")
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

    sheets: list[dict[str, Any]] = []
    for context in contexts:
        record = _render_sheet(
            context,
            objects_by_ref=objects_by_ref,
            occurrences=occurrences,
            geometries=geometries,
            transforms=transforms,
            destination=destination,
            dpi=dpi,
        )
        sheets.append(record)

    manifest = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-sheet-previews",
        "project": project,
        "purpose": "human_reference_after_pagination",
        "dpi": dpi,
        "sheet_count": len(sheets),
        "sheets": sheets,
    }
    (destination / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


def _render_sheet(
    context: Mapping[str, Any],
    *,
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    destination: Path,
    dpi: int,
) -> dict[str, Any]:
    drawing = str(context.get("drawing_number") or "sheet")
    title = str(context.get("original_title") or context.get("declared_title") or "")
    view_bbox = bbox(context.get("bbox"))
    if view_bbox is None:
        return {
            "drawing_number": drawing,
            "title": title,
            "status": "skipped_no_bbox",
        }

    scale = _parse_scale(context.get("scale"))
    sheet_mm = context.get("frame_spec") or {}
    paper_w = float(sheet_mm.get("width") or 594.0)
    paper_h = float(sheet_mm.get("height") or 420.0)
    aspect = (view_bbox[2] - view_bbox[0]) / max(view_bbox[3] - view_bbox[1], 1.0)

    groups: dict[tuple[str, float, Any], list[tuple[tuple[float, float], tuple[float, float]]]] = defaultdict(list)
    circles: list[tuple[tuple[float, float], float, str, float]] = []
    polylines: list[tuple[list[tuple[float, float]], str, float, Any]] = []
    labels: list[tuple[float, float, str, float]] = []
    drawn = {"line": 0, "circle": 0, "lwpolyline": 0, "text": 0, "skipped_insert": 0}

    sheet_area = max(view_bbox[2] - view_bbox[0], 1.0) * max(view_bbox[3] - view_bbox[1], 1.0)
    for occurrence in occurrences:
        occ_bbox = bbox(occurrence.get("bbox"))
        if occ_bbox is None or not _overlaps(occ_bbox, view_bbox):
            continue
        occ_area = max(occ_bbox[2] - occ_bbox[0], 0.0) * max(occ_bbox[3] - occ_bbox[1], 0.0)
        if occ_area > 4.0 * sheet_area:
            drawn["skipped_insert"] += 1
            continue
        source = objects_by_ref.get(str(occurrence.get("object") or ""), {})
        dxf = str(source.get("dxf") or "")
        layer = str(source.get("layer_name") or "")
        linetype = str(source.get("linetype") or "")
        color, width, style = _stroke(layer, linetype)
        if dxf == "LINE":
            endpoints, _basis, _raw = line_endpoints(
                source, occurrence, geometries, transforms
            )
            if endpoints is None:
                continue
            groups[(color, width, style)].append(endpoints)
            drawn["line"] += 1
        elif dxf == "CIRCLE":
            geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
            data = geometry.get("data") if isinstance(geometry, Mapping) else None
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            if isinstance(data, Mapping) and is_point(data.get("center")) and data.get("radius") is not None:
                world = apply_matrix(data["center"], matrix)
                circles.append(((world[0], world[1]), float(data["radius"]), color, width))
                drawn["circle"] += 1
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
                polylines.append((world_points, color, width, style))
                drawn["lwpolyline"] += 1
        elif dxf in {"TEXT", "MTEXT", "ATTRIB"}:
            text = str(source.get("text") or source.get("text_value") or "").strip()
            if not text:
                continue
            geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
            data = geometry.get("data") if isinstance(geometry, Mapping) else None
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            if isinstance(data, Mapping) and is_point(data.get("ins_pt")):
                world = apply_matrix(data["ins_pt"], matrix)
                x, y = world[0], world[1]
                height = float(data.get("height") or 250.0)
            else:
                x = (occ_bbox[0] + occ_bbox[2]) / 2.0
                y = (occ_bbox[1] + occ_bbox[3]) / 2.0
                height = max(occ_bbox[3] - occ_bbox[1], 200.0)
            labels.append((x, y, text, height))
            drawn["text"] += 1

    fig_w = 11.7 if aspect >= 1 else 11.7 * aspect
    fig_h = fig_w / aspect
    fig, axis = plt.subplots(figsize=(fig_w, fig_h), dpi=dpi)
    axis.set_xlim(view_bbox[0], view_bbox[2])
    axis.set_ylim(view_bbox[1], view_bbox[3])
    axis.set_aspect("equal")
    axis.axis("off")
    fig.patch.set_facecolor("white")
    axis.set_facecolor("white")
    axis.add_patch(
        Rectangle(
            (view_bbox[0], view_bbox[1]),
            view_bbox[2] - view_bbox[0],
            view_bbox[3] - view_bbox[1],
            fill=False,
            edgecolor="#94a3b8",
            linewidth=0.8,
            zorder=0,
        )
    )
    for (color, width, style), segments in groups.items():
        collection = LineCollection(
            segments,
            colors=color,
            linewidths=width,
            linestyles=style,
            zorder=2,
        )
        axis.add_collection(collection)
    for points, color, width, style in polylines:
        axis.plot(
            [point[0] for point in points],
            [point[1] for point in points],
            color=color,
            linewidth=width,
            linestyle=style,
            solid_capstyle="round",
            zorder=2,
        )
    for center, radius, color, width in circles:
        axis.add_patch(
            Circle(center, radius, fill=False, edgecolor=color, linewidth=width, zorder=3)
        )
    title_font = _chinese_font(8)
    for x, y, text, height in labels:
        paper_mm = height / max(scale, 1.0)
        fontsize = max(2.4, min(7.5, paper_mm * 1.6))
        axis.text(
            x,
            y,
            text,
            fontproperties=_chinese_font(fontsize),
            color="#0f172a",
            ha="left",
            va="bottom",
            zorder=4,
            clip_on=True,
        )
    axis.text(
        view_bbox[0] + 400,
        view_bbox[3] - 900,
        f"{drawing}  {title}",
        fontproperties=title_font,
        color="#0f172a",
        zorder=5,
    )

    png_name = f"{drawing}.png"
    png_path = destination / png_name
    fig.savefig(png_path, bbox_inches="tight", pad_inches=0.12, facecolor="white")
    width_px, height_px = fig.canvas.get_width_height()
    plt.close(fig)

    sidecar = {
        "drawing_number": drawing,
        "title": title,
        "view_type": context.get("view_type"),
        "scale": context.get("scale"),
        "bbox": list(view_bbox),
        "paper_mm": [paper_w, paper_h],
        "png": png_name,
        "width_px": width_px,
        "height_px": height_px,
        "drawn": drawn,
        "status": "written",
    }
    (destination / f"{drawing}.json").write_text(
        json.dumps(sidecar, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return sidecar


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export paginated sheet preview PNGs")
    parser.add_argument("--project", required=True)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--dpi", type=int, default=140)
    parser.add_argument("--drawings", help="Comma-separated drawing numbers")
    args = parser.parse_args(argv)
    drawings = (
        [item.strip() for item in args.drawings.split(",") if item.strip()]
        if args.drawings
        else None
    )
    manifest = export_project_previews(
        project=args.project,
        output_root=args.output_root,
        dpi=args.dpi,
        drawings=drawings,
    )
    print(json.dumps({"sheet_count": manifest["sheet_count"], "output": "sheet-previews"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
