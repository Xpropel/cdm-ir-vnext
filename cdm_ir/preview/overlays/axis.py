"""轴线叠层：只画产物已配对的轴段和轴号泡。禁止就近文字，不画未标号的 index_circles。"""

from __future__ import annotations

from typing import Any, Mapping

from matplotlib.lines import Line2D

from cdm_ir.preview.overlay import DEFAULT_PALETTE, OverlayItem, draw_overlay
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.primitives.coords import parse_sheet_scale
from cdm_ir.spatial.axis_geometry import is_point

EXTRACTOR_ID = "axis_extractor"
AXIS_BUBBLE_PAPER_MM = 9.0
EVIDENCED_STATES = frozenset({"evidenced_feature", "evidenced_direct"})
ROLE_LABELS = {
    "numeric": "数字轴",
    "letter": "字母轴",
    "bubble_evidenced": "轴号泡 (evidenced)",
    "bubble_observed": "轴号泡 (observed)",
}


def axis_overlay_items(
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
) -> tuple[list[OverlayItem], dict[str, int]]:
    """Paired axis segment + start-end paper disk. Unlabeled records emit no bubble."""

    del sheet
    scale = parse_sheet_scale(sheet_context or {})
    radius = AXIS_BUBBLE_PAPER_MM * scale * 0.5
    items: list[OverlayItem] = []
    numeric = 0
    letter = 0
    evidenced = 0
    observed = 0
    for axis, label, state in _paired_axes(observation, "numeric"):
        drawn = _axis_items(axis, label, state, "numeric", radius)
        if not drawn:
            continue
        items.extend(drawn)
        numeric += 1
        if label:
            if _is_evidenced(state):
                evidenced += 1
            else:
                observed += 1
    for axis, label, state in _paired_axes(observation, "letter"):
        drawn = _axis_items(axis, label, state, "letter", radius)
        if not drawn:
            continue
        items.extend(drawn)
        letter += 1
        if label:
            if _is_evidenced(state):
                evidenced += 1
            else:
                observed += 1
    return items, {
        "axes": numeric + letter,
        "numeric_axes": numeric,
        "letter_axes": letter,
        "bubbles": evidenced + observed,
        "evidenced_bubbles": evidenced,
        "observed_bubbles": observed,
    }


def draw_axis_overlay(
    axis,
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
    style: PresenterStyle | None = None,
) -> dict[str, int]:
    items, counts = axis_overlay_items(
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
        if role.startswith("bubble"):
            filled = role == "bubble_evidenced"
            handles.append(
                Line2D(
                    [0],
                    [0],
                    color=color,
                    marker="o",
                    markerfacecolor=color if filled else "none",
                    lw=0,
                    markersize=6,
                    label=title,
                )
            )
            continue
        handles.append(Line2D([0], [0], color=color, lw=2.4, label=title))
    return handles


def _paired_axes(
    observation: Mapping[str, Any], family: str
) -> list[tuple[Mapping[str, Any], str, str]]:
    axes = observation.get(f"{family}_axes") or ()
    labels = observation.get(f"{family}_labels") or ()
    states = observation.get(f"{family}_label_states") or ()
    paired: list[tuple[Mapping[str, Any], str, str]] = []
    for index, axis in enumerate(axes):
        if not isinstance(axis, Mapping):
            continue
        label = ""
        if index < len(labels) and labels[index] is not None:
            label = str(labels[index]).strip()
        state = ""
        if index < len(states) and states[index] is not None:
            state = str(states[index]).strip()
        paired.append((axis, label, state))
    return paired


def _axis_items(
    axis: Mapping[str, Any],
    label: str,
    state: str,
    role: str,
    radius: float,
) -> list[OverlayItem]:
    start = _xy(axis.get("start"))
    end = _xy(axis.get("end"))
    if start is None or end is None:
        return []
    color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, role) or DEFAULT_PALETTE.color_for(
        EXTRACTOR_ID
    )
    items = [
        OverlayItem(
            kind="segment",
            coords=(start, end),
            color=color,
            linewidth=1.6,
            zorder=8,
            extractor_id=EXTRACTOR_ID,
            role=role,
            label=label or None,
        )
    ]
    if not label or radius <= 0:
        return items
    evidenced = _is_evidenced(state)
    bubble_role = "bubble_evidenced" if evidenced else "bubble_observed"
    bubble_color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, bubble_role) or color
    items.append(
        OverlayItem(
            kind="disk",
            center=start,
            radius=radius,
            color=bubble_color,
            facecolor=bubble_color if evidenced else "none",
            edgecolor=bubble_color,
            edgewidth=1.2,
            zorder=9,
            extractor_id=EXTRACTOR_ID,
            role=bubble_role,
            label=label,
        )
    )
    return items


def _is_evidenced(state: str) -> bool:
    return state in EVIDENCED_STATES


def _xy(value: Any) -> tuple[float, float] | None:
    if not is_point(value):
        return None
    return (float(value[0]), float(value[1]))
