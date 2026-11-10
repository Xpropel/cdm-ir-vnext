"""Extractor overlay primitives. Never composited inside ``draw_sheet_underlay``.

Canonical kinds (sheet world coordinates, same space as underlay / occurrence bbox)::

    segment | polyline | polygon | rect | disk | label

``segments`` remains a batched alias of ``segment`` for older callers.

底图是正文：叠层只许画区域框架，或通过 ``underlay_refs`` 点名底图已有对象换色。
禁止另写 KL5 / 轴号 / 尺寸数字。``label`` 不再绘制；要突出标注只换底图原字颜色。

Omit ``color`` to use the extractor palette (then ``style.ink`` / ``style.font_color``).
Usage colors belong on overlay PNG files only. Positions come only from
extractor-provided geometry — never nearest-text or nearest-object.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from matplotlib.collections import LineCollection
from matplotlib.colors import to_rgba
from matplotlib.patches import Circle, Polygon, Rectangle

from cdm_ir.preview.style import PresenterStyle, chinese_font
from cdm_ir.spatial.preview_geometry import (
    PreviewDisk,
    PreviewRect,
    PreviewSegment,
    PreviewShape,
)

OVERLAY_KINDS = frozenset({"segment", "polyline", "polygon", "rect", "disk", "label"})
LEGACY_SEGMENT_KIND = "segments"

DIMENSION_ROLE_COLORS = {
    "axis_bay": "#15803d",
    "offset": "#0369a1",
    "object_size": "#7c3aed",
    "unclassified": "#a16207",
    "elevation": "#0f766e",
}

SHEET_REGION_ROLE_COLORS = {
    "main": "#c2410c",
    "region_fill": "#c2410c",
    "leftover": "#b45309",
    "text": "#0369a1",
    "table": "#ca8a04",
    "note": "#0369a1",
    "title_block": "#7c3aed",
    "detail": "#0f766e",
    "legend": "#9d174d",
}

ANNOTATION_ROLE_COLORS = {
    "indicator": "#7c3aed",
    "object_end": "#6d28d9",
}

AXIS_ROLE_COLORS = {
    "numeric": "#1d4ed8",
    "letter": "#be185d",
    "bubble": "#1d4ed8",
    "bubble_evidenced": "#1d4ed8",
    "bubble_observed": "#64748b",
}

TABLE_ROLE_COLORS = {
    "table": "#ca8a04",
    "notes": "#b45309",
}

CANDIDATE_ROLE_COLORS = {
    "beam": "#c2410c",
    "slab": "#0f766e",
    "column": "#6d28d9",
    "door": "#b45309",
    "window": "#0369a1",
    "wall_leaf": "#3f6212",
    "index_bubble": "#9d174d",
}

EXTRACTOR_COLORS = {
    "dimension_extractor": "#15803d",
    "sheet_regions": "#c2410c",
    "annotation_extractor": "#7c3aed",
    "axis_extractor": "#1d4ed8",
    "table_extractor": "#ca8a04",
    "candidates": "#9a3412",
    "slab_extractor": "#0f766e",
    "beam_extractor": "#c2410c",
    "column_extractor": "#6d28d9",
    "structure_wall_band_extractor": "#3f6212",
    "door_extractor": "#b45309",
    "window_extractor": "#0369a1",
    "opening_symbol_extractor": "#0369a1",
    "wall_leaf_extractor": "#3f6212",
    "area_note_extractor": "#0f766e",
    "door_window_schedule_extractor": "#ca8a04",
    "index_bubble": "#9d174d",
}


@dataclass(frozen=True)
class ExtractorPalette:
    """Stable extractor → default color, plus optional role colors."""

    by_extractor: Mapping[str, str] = field(default_factory=dict)
    by_role: Mapping[tuple[str, str], str] = field(default_factory=dict)

    def color_for(self, extractor_id: str | None, role: str | None = None) -> str | None:
        if extractor_id and role:
            hit = self.by_role.get((extractor_id, str(role)))
            if hit:
                return hit
        if extractor_id:
            return self.by_extractor.get(extractor_id)
        return None


def _role_map(extractor_id: str, colors: Mapping[str, str]) -> dict[tuple[str, str], str]:
    return {(extractor_id, role): color for role, color in colors.items()}


def _candidate_role_maps() -> dict[tuple[str, str], str]:
    from cdm_ir.extractors.manifests import EXTRACTOR_OVERLAY_ROLES

    mapped = dict(_role_map("candidates", CANDIDATE_ROLE_COLORS))
    for extractor_id, roles in EXTRACTOR_OVERLAY_ROLES.items():
        for role in roles:
            color = CANDIDATE_ROLE_COLORS.get(role)
            if color:
                mapped[(extractor_id, role)] = color
    return mapped


DEFAULT_PALETTE = ExtractorPalette(
    by_extractor=dict(EXTRACTOR_COLORS),
    by_role={
        **_role_map("dimension_extractor", DIMENSION_ROLE_COLORS),
        **_role_map("sheet_regions", SHEET_REGION_ROLE_COLORS),
        **_role_map("annotation_extractor", ANNOTATION_ROLE_COLORS),
        **_role_map("axis_extractor", AXIS_ROLE_COLORS),
        **_role_map("table_extractor", TABLE_ROLE_COLORS),
        **_candidate_role_maps(),
    },
)


@dataclass
class OverlayItem:
    """One overlay primitive in sheet world coordinates."""

    kind: str
    color: str | None = None
    extractor_id: str | None = None
    role: str | None = None
    coords: Sequence[tuple[float, float]] | None = None
    points: Sequence[tuple[float, float]] | None = None
    bbox: tuple[float, float, float, float] | None = None
    label: str | None = None
    segments: Sequence[tuple[tuple[float, float], tuple[float, float]]] | None = None
    linewidth: float = 1.0
    zorder: int = 8
    origin: tuple[float, float] | None = None
    text: str = ""
    rotation: float = 0.0
    ha: str = "center"
    va: str = "center"
    font_size: float = 7.2
    center: tuple[float, float] | None = None
    radius: float = 0.0
    facecolor: str | None = None
    edgecolor: str | None = None
    edgewidth: float = 0.4
    fill_alpha: float | None = None
    extras: dict[str, Any] = field(default_factory=dict)
    underlay_refs: tuple[str, ...] = ()


def underlay_highlights(items: Sequence[OverlayItem]) -> dict[str, str]:
    """Map extractor-supplied underlay refs to overlay colors. No invented text."""

    mapping: dict[str, str] = {}
    for item in items:
        color = item.color or DEFAULT_PALETTE.color_for(item.extractor_id, item.role)
        if not color:
            color = DEFAULT_PALETTE.color_for(item.extractor_id)
        if not color:
            continue
        for ref in item.underlay_refs:
            for key in _underlay_ref_keys(ref):
                mapping[key] = color
    return mapping


def _underlay_ref_keys(value: Any) -> set[str]:
    text = str(value or "").strip()
    if not text:
        return set()
    keys = {text, text.upper()}
    from cdm_ir.evidence.linetype_resolve import raw_handle_key

    handle = raw_handle_key(text)
    if handle:
        keys.add(handle)
        keys.add(handle.upper())
    if ":" in text:
        tail = text.rsplit(":", 1)[-1]
        if tail:
            keys.add(tail)
            keys.add(tail.upper())
            keyed = raw_handle_key(tail)
            if keyed:
                keys.add(keyed)
                keys.add(keyed.upper())
    if text.lower().startswith("cad:"):
        keyed = raw_handle_key(text[4:])
        if keyed:
            keys.add(keyed)
            keys.add(keyed.upper())
    return {item for item in keys if item}


def items_from_preview_shapes(
    shapes: Sequence[PreviewShape],
    *,
    extractor_id: str,
) -> list[OverlayItem]:
    """Paint only extractor-supplied rects and segments. No text, no inferred marks."""

    items: list[OverlayItem] = []
    for shape in shapes:
        role = shape.role or None
        color = DEFAULT_PALETTE.color_for(extractor_id, role) or DEFAULT_PALETTE.color_for(
            extractor_id
        )
        if isinstance(shape, PreviewRect):
            items.append(
                OverlayItem(
                    kind="rect",
                    bbox=shape.bbox,
                    color=color,
                    linewidth=1.45,
                    zorder=7,
                    fill_alpha=0.16,
                    extractor_id=extractor_id,
                    role=role,
                )
            )
        elif isinstance(shape, PreviewSegment):
            items.append(
                OverlayItem(
                    kind="segment",
                    coords=(shape.start, shape.end),
                    color=color,
                    linewidth=1.6,
                    zorder=8,
                    extractor_id=extractor_id,
                    role=role,
                )
            )
        elif isinstance(shape, PreviewDisk):
            items.append(
                OverlayItem(
                    kind="disk",
                    center=shape.center,
                    radius=shape.radius,
                    color=color,
                    facecolor="none",
                    edgecolor=color,
                    edgewidth=1.15,
                    zorder=9,
                    extractor_id=extractor_id,
                    role=role,
                )
            )
    return items


def draw_overlay(
    axis,
    items: Sequence[OverlayItem],
    style: PresenterStyle | None = None,
    palette: ExtractorPalette | None = None,
) -> None:
    """Paint overlay items onto an already-drawn underlay."""

    presenter = style or PresenterStyle()
    colors = palette or DEFAULT_PALETTE
    line_groups: dict[tuple[str, float, int], list[tuple[tuple[float, float], tuple[float, float]]]] = (
        defaultdict(list)
    )
    deferred: list[OverlayItem] = []
    for item in items:
        kind = item.kind
        if kind in {LEGACY_SEGMENT_KIND, "segment", "polyline"}:
            ink = _ink_for(item, presenter, colors, text=False)
            line_groups[(ink, float(item.linewidth), int(item.zorder))].extend(_item_segments(item))
        else:
            deferred.append(item)
    snap = {"snap": True} if presenter.snap else {}
    for (ink, width, zorder), segments in line_groups.items():
        if not segments:
            continue
        axis.add_collection(
            LineCollection(
                list(segments),
                colors=ink,
                linewidths=width,
                zorder=zorder,
                antialiaseds=True,
                **snap,
            )
        )
    for item in deferred:
        if item.kind == "label":
            continue
        elif item.kind == "disk":
            _draw_disk(axis, item, presenter, colors)
        elif item.kind == "rect":
            _draw_rect(axis, item, presenter, colors)
        elif item.kind == "polygon":
            _draw_polygon(axis, item, presenter, colors)
        else:
            raise ValueError(f"unknown overlay kind: {item.kind}")


def _ink_for(
    item: OverlayItem,
    style: PresenterStyle,
    palette: ExtractorPalette,
    *,
    text: bool,
) -> str:
    if item.color:
        return item.color
    found = palette.color_for(item.extractor_id, item.role)
    if found:
        return found
    return style.resolved_font_color if text else style.ink


def _item_points(item: OverlayItem) -> list[tuple[float, float]]:
    raw = item.coords if item.coords is not None else item.points
    if not raw:
        return []
    points: list[tuple[float, float]] = []
    for value in raw:
        if not _is_xy(value):
            continue
        points.append((float(value[0]), float(value[1])))
    return points


def _item_segments(
    item: OverlayItem,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    if item.segments:
        rows: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for pair in item.segments:
            if not (isinstance(pair, Sequence) and len(pair) == 2):
                continue
            start, end = pair
            if not (_is_xy(start) and _is_xy(end)):
                continue
            rows.append(
                (
                    (float(start[0]), float(start[1])),
                    (float(end[0]), float(end[1])),
                )
            )
        return rows
    points = _item_points(item)
    if len(points) < 2:
        return []
    if item.kind == "segment" and len(points) == 2:
        return [(points[0], points[1])]
    return list(zip(points, points[1:]))


def _item_bbox(item: OverlayItem) -> tuple[float, float, float, float] | None:
    if item.bbox is not None and len(item.bbox) == 4:
        return (
            float(item.bbox[0]),
            float(item.bbox[1]),
            float(item.bbox[2]),
            float(item.bbox[3]),
        )
    points = _item_points(item)
    if len(points) >= 2:
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        return (min(xs), min(ys), max(xs), max(ys))
    return None


def _item_text(item: OverlayItem) -> str:
    return str(item.text or item.label or "")


def _item_origin(item: OverlayItem) -> tuple[float, float] | None:
    if item.origin is not None and _is_xy(item.origin):
        return (float(item.origin[0]), float(item.origin[1]))
    points = _item_points(item)
    if points:
        return points[0]
    box = _item_bbox(item)
    if box is None:
        return None
    return ((box[0] + box[2]) * 0.5, (box[1] + box[3]) * 0.5)


def _draw_label(
    axis,
    item: OverlayItem,
    style: PresenterStyle,
    palette: ExtractorPalette,
) -> None:
    origin = _item_origin(item)
    text = _item_text(item)
    if origin is None or not text:
        return
    axis.text(
        origin[0],
        origin[1],
        text,
        fontproperties=chinese_font(item.font_size),
        color=_ink_for(item, style, palette, text=True),
        ha=item.ha,
        va=item.va,
        rotation=item.rotation,
        zorder=item.zorder,
        clip_on=True,
    )


def _draw_disk(
    axis,
    item: OverlayItem,
    style: PresenterStyle,
    palette: ExtractorPalette,
) -> None:
    center = item.center
    if center is None or not _is_xy(center):
        points = _item_points(item)
        center = points[0] if points else None
    if center is None:
        return
    fill = item.facecolor or _ink_for(item, style, palette, text=False)
    edge = item.edgecolor if item.edgecolor is not None else fill
    axis.add_patch(
        Circle(
            (float(center[0]), float(center[1])),
            item.radius,
            facecolor=fill,
            edgecolor=edge,
            linewidth=item.edgewidth,
            zorder=item.zorder,
            antialiased=True,
            **({"snap": True} if style.snap else {}),
        )
    )


def _draw_rect(
    axis,
    item: OverlayItem,
    style: PresenterStyle,
    palette: ExtractorPalette,
) -> None:
    box = _item_bbox(item)
    if box is None:
        return
    x0, y0 = min(box[0], box[2]), min(box[1], box[3])
    width, height = abs(box[2] - box[0]), abs(box[3] - box[1])
    if width <= 0 or height <= 0:
        return
    ink = _ink_for(item, style, palette, text=False)
    alpha = 0.22 if item.fill_alpha is None else item.fill_alpha
    face = item.facecolor or to_rgba(ink, alpha)
    edge = item.edgecolor if item.edgecolor is not None else ink
    axis.add_patch(
        Rectangle(
            (x0, y0),
            width,
            height,
            facecolor=face,
            edgecolor=edge,
            linewidth=item.linewidth if item.linewidth else item.edgewidth or 1.2,
            zorder=item.zorder,
            antialiased=True,
            **({"snap": True} if style.snap else {}),
        )
    )


def _draw_polygon(
    axis,
    item: OverlayItem,
    style: PresenterStyle,
    palette: ExtractorPalette,
) -> None:
    points = _item_points(item)
    if len(points) < 3:
        return
    ink = _ink_for(item, style, palette, text=False)
    alpha = 0.22 if item.fill_alpha is None else item.fill_alpha
    face = item.facecolor or to_rgba(ink, alpha)
    edge = item.edgecolor if item.edgecolor is not None else ink
    axis.add_patch(
        Polygon(
            points,
            closed=True,
            facecolor=face,
            edgecolor=edge,
            linewidth=item.linewidth if item.linewidth else item.edgewidth or 1.2,
            zorder=item.zorder,
            antialiased=True,
            **({"snap": True} if style.snap else {}),
        )
    )


def _is_xy(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2
