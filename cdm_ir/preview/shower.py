"""2D_shower working-set render. Builds a SheetUnderlay, then draw_sheet_underlay.

Does not replay the full sheet. Does not write outputs/<project>/previews/{id}.png.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.preview.frame import DEFAULT_SHEET_DPI, add_title, open_sheet_figure, save_png
from cdm_ir.preview.hit_index import axis_view_xyxy, write_hit_index_for_png
from cdm_ir.preview.sheet_underlay import (
    collect_underlay_from_working_set,
    draw_sheet_underlay,
    working_set_view_bbox,
)
from cdm_ir.preview.style import PresenterStyle


def draw_working_set(
    axis,
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    style: PresenterStyle | None = None,
    *,
    space: str = "world",
):
    """Collect working-set strokes and paint them with the existing underlay artist."""

    presenter = style or PresenterStyle()
    underlay = collect_underlay_from_working_set(working_set, space=space, style=presenter)
    draw_sheet_underlay(axis, underlay, presenter)
    return underlay


def render_working_set(
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    destination: str | Path,
    *,
    space: str = "world",
    window: Sequence[float] | None = None,
    dpi: int = DEFAULT_SHEET_DPI,
    style: PresenterStyle | None = None,
    flatten_gray: bool = True,
    hit_index: Mapping[str, Any] | None = None,
) -> Path:
    """Fit the working-set stroke bbox and write one PNG. No full-sheet replay.

    When destination is ``{stem}@{dpi}.png`` and the source is aligned
    (not ``compiler_preview``), also write ``{stem}@{dpi}.hit.json`` beside it.
    """

    presenter = style or PresenterStyle()
    underlay = collect_underlay_from_working_set(working_set, space=space, style=presenter)
    view = working_set_view_bbox(
        underlay, window=window if window is not None else _payload_window(working_set, space)
    )
    fig, axis = open_sheet_figure(view, dpi=dpi, style=presenter)
    draw_sheet_underlay(axis, underlay, presenter)
    heading = _working_set_heading(working_set)
    if heading:
        add_title(axis, view, heading, style=presenter)
    actual_view = axis_view_xyxy(axis)
    png = save_png(fig, Path(destination), style=presenter, flatten_gray=flatten_gray)
    write_hit_index_for_png(
        png,
        working_set,
        view_xyxy=actual_view,
        dpi=dpi,
        space=space,
        hit_index=hit_index,
    )
    return png


def preview_geometry_file(
    geometry_path: str | Path,
    *,
    destination: str | Path | None = None,
    space: str = "world",
    window: Sequence[float] | None = None,
    dpi: int = DEFAULT_SHEET_DPI,
    style: PresenterStyle | None = None,
) -> dict[str, Any]:
    """Load convert_rect JSON and write a subset PNG beside it (or to destination)."""

    source = Path(geometry_path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError(f"geometry JSON must be an object: {source}")
    dest = resolve_geometry_png_path(source, payload, destination)
    reject_full_sheet_preview_overwrite(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    png = render_working_set(
        payload,
        dest,
        space=space,
        window=window,
        dpi=dpi,
        style=style,
    )
    return {
        "kind": "2d-shower-geometry",
        "description": "2D_shower：只画工作集实体，非整页",
        "geometry": str(source),
        "png": str(png),
        "space": space,
    }


def resolve_geometry_png_path(
    geometry_path: Path,
    payload: Mapping[str, Any],
    destination: str | Path | None,
) -> Path:
    """Default: same stem as the JSON. Directory dest → {drawing}-{region}.png."""

    drawing = str(payload.get("drawing_number") or "").strip()
    region = str(payload.get("region") or "").strip().replace("/", "-")
    named = "-".join(part for part in (drawing, region) if part)
    fallback = geometry_path.with_suffix(".png")
    if destination is None:
        return fallback
    dest = Path(destination)
    if dest.suffix.lower() == ".png":
        return dest
    filename = f"{named}.png" if named else fallback.name
    return dest / filename


def reject_full_sheet_preview_overwrite(path: Path) -> None:
    """Full-sheet YOLO PNGs live at outputs/<project>/previews/{id}.png."""

    if path.parent.name != "previews":
        return
    stem = path.stem
    if "-" in stem:
        return
    raise ValueError(
        f"拒绝覆盖整页 2D_shower PNG: {path}。"
        "子集图写在 geometry JSON 旁或 components/sheet_regions/"
    )


def _payload_window(
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    space: str,
) -> Sequence[float] | None:
    """Prefer the convert_rect query rectangle so host frames cannot inflate the view."""

    if not isinstance(working_set, Mapping):
        return None
    if space == "world":
        box = working_set.get("world_xyxy")
        if isinstance(box, Sequence) and len(box) >= 4:
            return [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
    return None


def _working_set_heading(working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> str:
    if not isinstance(working_set, Mapping):
        return ""
    drawing = str(working_set.get("drawing_number") or "").strip()
    title = str(working_set.get("title") or "").strip()
    region = str(working_set.get("region") or "").strip()
    parts = [part for part in (drawing, title, region) if part]
    return "  ".join(parts)
