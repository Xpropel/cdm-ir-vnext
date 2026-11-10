"""构件候选叠层：只画产物已经钉死的几何。禁止就近文字、禁止猜连线。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping, Sequence

from matplotlib.lines import Line2D

from cdm_ir.disciplines.common.preview import underlay_refs_of
from cdm_ir.evidence.compat import canonical_circle_radius
from cdm_ir.preview.overlay import DEFAULT_PALETTE, OverlayItem, draw_overlay
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.spatial.axis_geometry import bbox as as_bbox, is_point

EXTRACTOR_ID = "candidates"
INDEX_BUBBLE_PAPER_MM = 9.0
ROLE_LABELS = {
    "beam": "梁",
    "slab": "板",
    "column": "柱",
    "door": "门",
    "window": "窗",
    "wall_leaf": "墙中线",
    "index_bubble": "索引圈",
}


def candidate_overlay_items(
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
) -> tuple[list[OverlayItem], dict[str, int]]:
    """Draw established candidate geometry only. Unbound records emit nothing extra."""

    del sheet
    del sheet_context
    origin = _view_origin(observation)
    items: list[OverlayItem] = []
    counts = {role: 0 for role in ROLE_LABELS}
    counts.update({"skipped_unbound": 0, "candidates": 0})
    for record in observation.get("candidates") or ():
        if not isinstance(record, Mapping):
            continue
        kind = str(record.get("candidate_kind") or "")
        drawn = _items_for(record, kind, origin)
        if not drawn:
            counts["skipped_unbound"] += 1
            continue
        items.extend(drawn)
        counts["candidates"] += 1
        if kind in counts:
            counts[kind] += 1
    return items, counts


def candidate_overlay_adapter(extractor_id: str, roles: frozenset[str] | None = None):
    """Per-extractor overlay: same geometry as the composite, real ``extractor_id``."""

    def adapt(
        observation: Mapping[str, Any],
        *,
        sheet_context: Mapping[str, Any] | None = None,
        sheet: Mapping[str, Any] | None = None,
    ) -> tuple[list[OverlayItem], dict[str, int]]:
        items, counts = candidate_overlay_items(
            observation, sheet_context=sheet_context, sheet=sheet
        )
        if extractor_id == EXTRACTOR_ID:
            return items, counts
        rewritten: list[OverlayItem] = []
        for item in items:
            if roles is not None and item.role not in roles:
                continue
            rewritten.append(replace(item, extractor_id=extractor_id))
        return rewritten, counts

    return adapt


def draw_candidate_overlay(
    axis,
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
    style: PresenterStyle | None = None,
) -> dict[str, int]:
    items, counts = candidate_overlay_items(
        observation, sheet_context=sheet_context, sheet=sheet
    )
    draw_overlay(axis, items, style or PresenterStyle())
    return counts


def legend_handles() -> list[Line2D]:
    handles = []
    for role, title in ROLE_LABELS.items():
        color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, role)
        if not color:
            continue
        if role == "index_bubble":
            handles.append(
                Line2D(
                    [0],
                    [0],
                    color=color,
                    marker="o",
                    markerfacecolor="none",
                    lw=0,
                    markersize=6,
                    label=title,
                )
            )
            continue
        handles.append(Line2D([0], [0], color=color, lw=2.4, label=title))
    return handles


def _items_for(
    record: Mapping[str, Any],
    kind: str,
    origin: tuple[float, float] | None,
) -> list[OverlayItem]:
    if kind == "beam":
        return _beam_items(record, origin)
    if kind == "slab":
        return _slab_items(record, origin)
    if kind == "column":
        return _column_items(record, origin)
    if kind in {"door", "window"}:
        return _opening_items(record, kind)
    if kind == "wall_leaf":
        return _wall_leaf_items(record)
    if kind == "index_bubble":
        return _index_bubble_items(record)
    return []


def _beam_items(
    record: Mapping[str, Any], origin: tuple[float, float] | None
) -> list[OverlayItem]:
    box = _world_bbox(record, origin)
    if box is None:
        return []
    color = _color("beam")
    return [_rect_item(box, "beam", color, record)]


def _slab_items(
    record: Mapping[str, Any], origin: tuple[float, float] | None
) -> list[OverlayItem]:
    points = _slab_quad(record, origin)
    if points is None:
        return []
    color = _color("slab")
    return [
        OverlayItem(
            kind="polygon",
            coords=points,
            points=points,
            color=color,
            linewidth=1.35,
            zorder=7,
            fill_alpha=0.16,
            extractor_id=EXTRACTOR_ID,
            role="slab",
        )
    ]


def _column_items(
    record: Mapping[str, Any], origin: tuple[float, float] | None
) -> list[OverlayItem]:
    box = _world_bbox(record, origin)
    if box is None:
        return []
    return [_rect_item(box, "column", _color("column"), record)]


def _opening_items(record: Mapping[str, Any], kind: str) -> list[OverlayItem]:
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    opening = identity.get("opening_geometry") if isinstance(identity, Mapping) else None
    if not isinstance(opening, Mapping):
        opening = record.get("opening_geometry") if isinstance(record.get("opening_geometry"), Mapping) else {}
    box = _opening_bbox(opening if isinstance(opening, Mapping) else {})
    color = _color(kind)
    items: list[OverlayItem] = []
    if box is None:
        return items
    items.append(_rect_item(box, kind, color, record))
    return items


def _wall_leaf_items(record: Mapping[str, Any]) -> list[OverlayItem]:
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    resolution = identity.get("wall_resolution") if isinstance(identity, Mapping) else None
    status = ""
    if isinstance(resolution, Mapping):
        status = str(resolution.get("status") or "")
    if status != "selected":
        return []
    line = _centerline(identity.get("centerline") if isinstance(identity, Mapping) else None)
    if line is None:
        return []
    color = _color("wall_leaf")
    return [
        OverlayItem(
            kind="segment",
            coords=line,
            color=color,
            linewidth=1.7,
            zorder=8,
            extractor_id=EXTRACTOR_ID,
            role="wall_leaf",
        )
    ]


def _index_bubble_items(
    record: Mapping[str, Any],
) -> list[OverlayItem]:
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    center = _xy(
        (identity.get("center") if isinstance(identity, Mapping) else None)
        or record.get("center")
    )
    radius = canonical_circle_radius(record)
    if center is None or radius is None or radius <= 0:
        return []
    color = _color("index_bubble")
    return [
        OverlayItem(
            kind="disk",
            center=center,
            radius=radius,
            color=color,
            facecolor="none",
            edgecolor=color,
            edgewidth=1.15,
            zorder=9,
            extractor_id=EXTRACTOR_ID,
            role="index_bubble",
        )
    ]


def _world_bbox(
    record: Mapping[str, Any], origin: tuple[float, float] | None
) -> tuple[float, float, float, float] | None:
    source = as_bbox(record.get("source_bbox"))
    if source is not None:
        return source
    local = as_bbox(record.get("bbox"))
    if local is None:
        return None
    if not _needs_transform(record):
        return local
    if origin is None:
        return None
    return (
        local[0] + origin[0],
        local[1] + origin[1],
        local[2] + origin[0],
        local[3] + origin[1],
    )


def _slab_quad(
    record: Mapping[str, Any], origin: tuple[float, float] | None
) -> list[tuple[float, float]] | None:
    boundary = record.get("boundary_candidate")
    raw_points = None
    if isinstance(boundary, Mapping):
        raw_points = boundary.get("polygon") or boundary.get("points") or boundary.get("quad")
    points = _points(raw_points)
    if len(points) >= 4:
        if _needs_transform(record):
            if origin is None:
                return None
            points = [(x + origin[0], y + origin[1]) for x, y in points]
        return points[:4] if len(points) == 4 else points
    box = _world_bbox(record, origin)
    if box is None:
        boundary_box = as_bbox(boundary.get("bbox") if isinstance(boundary, Mapping) else None)
        if boundary_box is None:
            return None
        if _needs_transform(record):
            if origin is None:
                return None
            boundary_box = (
                boundary_box[0] + origin[0],
                boundary_box[1] + origin[1],
                boundary_box[2] + origin[0],
                boundary_box[3] + origin[1],
            )
        box = boundary_box
    x0, y0, x1, y1 = box
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _needs_transform(record: Mapping[str, Any]) -> bool:
    source = str(record.get("source_coordinate_frame_ref") or "")
    target = str(record.get("coordinate_frame_ref") or "")
    if not source or not target:
        return False
    return source != target


def _view_origin(observation: Mapping[str, Any]) -> tuple[float, float] | None:
    raw = observation.get("view_origin")
    if is_point(raw):
        return (float(raw[0]), float(raw[1]))
    transform = observation.get("view_transform")
    if isinstance(transform, Mapping):
        payload = transform.get("transform") if isinstance(transform.get("transform"), Mapping) else transform
        origin = payload.get("view_origin") if isinstance(payload, Mapping) else None
        if is_point(origin):
            return (float(origin[0]), float(origin[1]))
    return None


def _opening_bbox(opening: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    points: list[tuple[float, float]] = []
    for key in (
        "start",
        "end",
        "hinge",
        "leaf_end",
        "swing_end",
        "arc_start",
        "arc_end",
        "center",
    ):
        xy = _xy(opening.get(key))
        if xy is not None:
            points.append(xy)
    for key in ("leaf_segment", "swing_segment"):
        segment = opening.get(key)
        if isinstance(segment, Mapping):
            for end in (segment.get("start"), segment.get("end")):
                xy = _xy(end)
                if xy is not None:
                    points.append(xy)
    for pair in opening.get("member_pairs") or ():
        if not isinstance(pair, Mapping):
            continue
        for end in (pair.get("start"), pair.get("end")):
            xy = _xy(end)
            if xy is not None:
                points.append(xy)
    if len(points) < 2:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _centerline(raw: Any) -> tuple[tuple[float, float], tuple[float, float]] | None:
    points = _points(raw)
    if len(points) < 2:
        return None
    return (points[0], points[-1])


def _points(raw: Any) -> list[tuple[float, float]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    points: list[tuple[float, float]] = []
    for item in raw:
        xy = _xy(item)
        if xy is not None:
            points.append(xy)
    return points


def _rect_item(
    box: tuple[float, float, float, float],
    role: str,
    color: str | None,
    record: Mapping[str, Any],
) -> OverlayItem:
    return OverlayItem(
        kind="rect",
        bbox=box,
        color=color,
        linewidth=1.35,
        zorder=7,
        fill_alpha=0.16,
        extractor_id=EXTRACTOR_ID,
        role=role,
        underlay_refs=tuple(underlay_refs_of(record)),
    )


def _color(role: str) -> str | None:
    return DEFAULT_PALETTE.color_for(EXTRACTOR_ID, role) or DEFAULT_PALETTE.color_for(
        EXTRACTOR_ID
    )


def _xy(value: Any) -> tuple[float, float] | None:
    if not is_point(value):
        return None
    return (float(value[0]), float(value[1]))
