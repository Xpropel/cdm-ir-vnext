"""机电候选叠层：只画提取器交给展示器的框架，并点名底图已有对象换色。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Mapping

from cdm_ir.disciplines.common.preview import (
    as_xy,
    box_center,
    identity_of,
    records_of,
    underlay_refs_of,
    view_origin,
    world_bbox,
)
from cdm_ir.disciplines.electrical.extractors.preview import (
    CIRCUIT_SYMBOL_KINDS,
    circuit_symbol_preview_geometry,
)
from cdm_ir.disciplines.hvac.extractors.preview import (
    DUCT_RUN_KINDS,
    duct_run_preview_geometry,
)
from cdm_ir.disciplines.plumbing.extractors.preview import (
    PIPE_RUN_KINDS,
    pipe_run_preview_geometry,
)
from cdm_ir.preview.overlay import OverlayItem, items_from_preview_shapes
from cdm_ir.spatial.axis_geometry import bbox as as_bbox
from cdm_ir.spatial.preview_geometry import PreviewShape

PreviewFn = Callable[..., list[PreviewShape]]

_EXTRACTOR_INK = {
    "electrical_circuit_symbol": "#0369a1",
    "hvac_duct_run": "#0f766e",
    "plumbing_pipe_run": "#1d4ed8",
}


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
        ink = _EXTRACTOR_INK.get(extractor_id)
        shapes = preview_fn(observation, sheet=sheet)
        items = items_from_preview_shapes(shapes, extractor_id=extractor_id)
        if ink:
            items = [replace(item, color=item.color or ink) for item in items]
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
    identity = identity_of(record)
    if kind in CIRCUIT_SYMBOL_KINDS:
        box = world_bbox(record, origin) or as_bbox(
            identity.get("source_bbox") or identity.get("bbox")
        )
        if box is not None:
            return box_center(box)
        return as_xy(identity.get("center") or record.get("center"))
    if kind in DUCT_RUN_KINDS or kind in PIPE_RUN_KINDS:
        start = as_xy(identity.get("start") or record.get("start"))
        end = as_xy(identity.get("end") or record.get("end"))
        if start is None or end is None:
            return None
        return ((start[0] + end[0]) * 0.5, (start[1] + end[1]) * 0.5)
    return None


circuit_symbol_overlay_items = _bind(
    "electrical_circuit_symbol",
    circuit_symbol_preview_geometry,
    CIRCUIT_SYMBOL_KINDS,
)
duct_run_overlay_items = _bind(
    "hvac_duct_run",
    duct_run_preview_geometry,
    DUCT_RUN_KINDS,
)
pipe_run_overlay_items = _bind(
    "plumbing_pipe_run",
    pipe_run_preview_geometry,
    PIPE_RUN_KINDS,
)
