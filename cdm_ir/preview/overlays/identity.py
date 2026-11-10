"""专业身份叠层：只画提取器交给展示器的框架，并点名底图已有对象换色。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Mapping

from cdm_ir.disciplines.architecture.extractors.preview import (
    area_note_preview_geometry,
    door_preview_geometry,
    opening_symbol_preview_geometry,
    schedule_row_preview_geometry,
    wall_leaf_preview_geometry,
    window_preview_geometry,
)
from cdm_ir.disciplines.common.preview import (
    as_xy,
    box_center,
    identity_of,
    leader_segment,
    opening_bbox,
    records_of,
    selected_centerline,
    underlay_refs_of,
    view_origin,
    world_bbox,
)
from cdm_ir.disciplines.structure.extractors.preview import (
    beam_preview_geometry,
    column_preview_geometry,
    schedule_row_preview_geometry as structure_schedule_row_preview_geometry,
    slab_preview_geometry,
    wall_band_preview_geometry,
)
from cdm_ir.extractors.common.preview import index_bubble_preview_geometry
from cdm_ir.preview.overlay import OverlayItem, items_from_preview_shapes
from cdm_ir.spatial.preview_geometry import PreviewShape

PreviewFn = Callable[..., list[PreviewShape]]


def _bind(
    extractor_id: str,
    preview_fn: PreviewFn,
    kinds: tuple[str, ...],
) -> Callable[..., tuple[list[OverlayItem], dict[str, int]]]:
    def adapt(
        observation: Mapping[str, Any],
        *,
        sheet_context: Mapping[str, Any] | None = None,
        sheet: Mapping[str, Any] | None = None,
    ) -> tuple[list[OverlayItem], dict[str, int]]:
        del sheet_context
        shapes = preview_fn(observation, sheet=sheet)
        items = items_from_preview_shapes(shapes, extractor_id=extractor_id)
        origin = view_origin(observation)
        drawn = {kind: 0 for kind in kinds}
        skipped = 0
        refs: list[str] = []
        for record in records_of(observation, kinds):
            kind = str(record.get("candidate_kind") or "")
            if _geometry_anchor(record, kind, origin) is None:
                skipped += 1
                continue
            drawn[kind] = drawn.get(kind, 0) + 1
            refs.extend(underlay_refs_of(record))
        if items and refs:
            items = [replace(items[0], underlay_refs=tuple(refs)), *items[1:]]
        counts = {kind: drawn.get(kind, 0) for kind in kinds}
        counts["skipped_unbound"] = skipped
        return items, counts

    adapt.__name__ = preview_fn.__name__.replace("_preview_geometry", "_overlay_items")
    adapt.__qualname__ = adapt.__name__
    return adapt


def _geometry_anchor(
    record: Mapping[str, Any],
    kind: str,
    origin: tuple[float, float] | None,
) -> tuple[float, float] | None:
    if kind in {"beam", "slab", "column", "wall_band"}:
        return box_center(world_bbox(record, origin))
    if kind == "schedule_row":
        return box_center(world_bbox(record, origin)) or as_xy(
            identity_of(record).get("center") or record.get("center")
        )
    if kind in {"door", "window", "quarter_swing", "window_sash"}:
        return box_center(opening_bbox(record))
    if kind == "wall_leaf":
        line = selected_centerline(record)
        if line is None:
            return None
        return ((line[0][0] + line[1][0]) * 0.5, (line[0][1] + line[1][1]) * 0.5)
    if kind == "area_note":
        line = leader_segment(record)
        if line is None:
            return None
        return ((line[0][0] + line[1][0]) * 0.5, (line[0][1] + line[1][1]) * 0.5)
    if kind == "index_bubble":
        from cdm_ir.evidence.compat import canonical_circle_radius

        identity = identity_of(record)
        center = as_xy(identity.get("center") or record.get("center"))
        radius = canonical_circle_radius(record)
        if center is None or radius is None or radius <= 0:
            return None
        return center
    return None


beam_overlay_items = _bind("beam_extractor", beam_preview_geometry, ("beam",))
slab_overlay_items = _bind("slab_extractor", slab_preview_geometry, ("slab",))
column_overlay_items = _bind("column_extractor", column_preview_geometry, ("column",))
wall_band_overlay_items = _bind(
    "structure_wall_band_extractor", wall_band_preview_geometry, ("wall_band",)
)
structure_schedule_row_overlay_items = _bind(
    "structure_schedule_row_extractor",
    structure_schedule_row_preview_geometry,
    ("schedule_row",),
)
door_overlay_items = _bind("door_extractor", door_preview_geometry, ("door",))
window_overlay_items = _bind("window_extractor", window_preview_geometry, ("window",))
opening_symbol_overlay_items = _bind(
    "opening_symbol_extractor",
    opening_symbol_preview_geometry,
    ("quarter_swing", "window_sash"),
)
wall_leaf_overlay_items = _bind(
    "wall_leaf_extractor", wall_leaf_preview_geometry, ("wall_leaf",)
)
area_note_overlay_items = _bind(
    "area_note_extractor", area_note_preview_geometry, ("area_note",)
)
door_window_schedule_overlay_items = _bind(
    "door_window_schedule_extractor",
    schedule_row_preview_geometry,
    ("schedule_row",)
)
index_bubble_overlay_items = _bind(
    "index_bubble", index_bubble_preview_geometry, ("index_bubble",)
)
