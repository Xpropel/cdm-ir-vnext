"""文字标注叠层：只画提取器已经钉在对象端的路径/点。禁止就近绑定。"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from matplotlib.lines import Line2D

from cdm_ir.preview.overlay import DEFAULT_PALETTE, OverlayItem, draw_overlay
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.primitives.coords import parse_sheet_scale
from cdm_ir.spatial.axis_geometry import is_point

EXTRACTOR_ID = "annotation_extractor"
OBJECT_END_PAPER_MM = 1.6


def annotation_overlay_items(
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
) -> tuple[list[OverlayItem], dict[str, int]]:
    """Emit primitives only for records that already have object-end geometry."""

    del sheet
    scale = parse_sheet_scale(sheet_context or {})
    radius = OBJECT_END_PAPER_MM * scale * 0.5
    path_color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, "indicator") or DEFAULT_PALETTE.color_for(
        EXTRACTOR_ID
    )
    end_color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, "object_end") or path_color
    items: list[OverlayItem] = []
    drawn = 0
    skipped_unbound = 0
    for record in observation.get("annotations") or ():
        object_end = _xy(record.get("object_end"))
        text_end = _xy(record.get("text_end"))
        if object_end is None or text_end is None:
            skipped_unbound += 1
            continue
        path_points = (object_end, text_end)
        items.append(
            OverlayItem(
                kind="polyline",
                coords=path_points,
                points=path_points,
                color=path_color,
                linewidth=1.35,
                zorder=8,
                extractor_id=EXTRACTOR_ID,
                role="indicator",
            )
        )
        items.append(
            OverlayItem(
                kind="disk",
                center=object_end,
                radius=radius,
                color=end_color,
                facecolor=end_color,
                edgecolor="#ffffff",
                edgewidth=0.4,
                zorder=9,
                extractor_id=EXTRACTOR_ID,
                role="object_end",
                underlay_refs=tuple(
                    ref
                    for ref in (
                        record.get("source_record_id"),
                        record.get("handle"),
                    )
                    if ref
                ),
            )
        )
        drawn += 1
    return items, {"annotations": drawn, "skipped_unbound": skipped_unbound}


def draw_annotation_overlay(
    axis,
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
    style: PresenterStyle | None = None,
) -> dict[str, int]:
    items, counts = annotation_overlay_items(
        observation, sheet_context=sheet_context, sheet=sheet
    )
    draw_overlay(axis, items, style or PresenterStyle())
    return counts


def legend_handles() -> list[Line2D]:
    path_color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, "indicator") or "#7c3aed"
    end_color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, "object_end") or path_color
    return [
        Line2D([0], [0], color=path_color, lw=2.4, label="指示路径"),
        Line2D(
            [0],
            [0],
            color=end_color,
            marker="o",
            lw=0,
            markersize=6,
            label="对象端",
        ),
    ]


def _companion_points(companion: Any) -> list[tuple[float, float]] | None:
    if not isinstance(companion, Mapping):
        return None
    raw = companion.get("points")
    points: list[tuple[float, float]] = []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            xy = _xy(item)
            if xy is None:
                continue
            points.append(xy)
    if len(points) >= 2:
        return points
    start = _xy(companion.get("start"))
    end = _xy(companion.get("end"))
    if start is None or end is None:
        return None
    return [start, end]


def _xy(value: Any) -> tuple[float, float] | None:
    if not is_point(value):
        return None
    return (float(value[0]), float(value[1]))
