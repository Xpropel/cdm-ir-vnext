"""Foundation cards for the 3D scene: isolated footings, sumps and foundation beams on the foundation
plans, and the top of the foundation under any plan point (“基础顶面”).

``cards(ctx) -> list[dict]`` instance cards (``family`` ``footing`` | ``sump`` | ``foundation_beam``,
one per footing, pit and beam span), ``type_cards(ctx)`` one per footing mark, beam mark and pit
size, ``read(ctx) -> FoundationCards`` both plus per-view coverage and the rafts read, and
``foundation_top(ctx) -> FoundationTop``, a resolver ``(x_mm, y_mm) -> dict`` in the unified frame.

In the assembly (``AssemblyContext``) the family modules return ``family_cards``: the plans read once
per run, converted by ``_convert.convert`` with the raft references mapped to the raft cards
(``raft.reference_ids``); ``foundation_top`` then answers with those raft ids too.

``ctx`` (attribute or mapping access), as for ``beams.cards``:

* ``sheet_port`` (required): the project's sheet entity port.
* ``skeleton`` (optional): the project skeleton (``skeleton_tools.project_set(port).skeleton`` when absent).
* ``frame_id`` (optional, ``"main"``): the unified frame; views registered elsewhere are not located.
* ``drawing_ids`` (optional): limit the foundation plans read (drawing ids or formal numbers).

Geometry comes from ``readers.foundation_plan`` (unit from the skeleton's registration of the view,
else the reader's own proof); plan points go to the frame through the skeleton's per-view patches.
Vertical, each value with its basis:

* footing: bottom stated beside its mark or, for the unmarked ones, by the plan's note; top =
  bottom + the written heights (22G101-3: h1 … hn from the bottom up);
* raft: thickness, bottom and top of the raft mark (``readers.marked_slab``); it is referred to as
  ``raft:<drawing_id>:<mark>`` (the raft card itself belongs to the slab/raft source);
* sump: rim at the top of the raft it lies in, floor = rim − the written depth (``…(h)``);
* foundation beam: bottom = the raft bottom plus the level difference written after its section
  (22G101-3 “基础梁底面标高高差”, an optional item: absent means flush with the raft bottom);
  top = bottom + h.

“基础顶面” under a point is the highest top among the footings (top face, else slope), foundation
beams (band over their run and end columns) and rafts containing it, within ``EDGE_TOL_MM``.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers import SheetNotFound, load_sheet, project_unit_factor, split_sheet
from cdm_ir.disciplines.structure.extractors.readers.foundation_plan import (
    FOUNDATION_PLAN_VERSION,
    Footing,
    FoundationBeam,
    FoundationPlan,
    Pit,
    read_foundation_plan,
)
from cdm_ir.disciplines.structure.extractors.readers.marked_slab import read_marked_slabs
from cdm_ir.disciplines.structure.extractors.readers.slab_notes import point_in_polygon

SOURCE_VERSION = "scene3d.foundations/1"
MAIN_FRAME = "main"
VERIFICATION = "rule"
FOUNDATION_VIEW_TYPES = frozenset({"foundation_plan"})
EDGE_TOL_MM = 50.0
FAMILY_RANK = {"footing": 0, "foundation_beam": 1, "raft": 2}
POSITION_RANK = {"top_face": 0, "slope": 1, "edge_tolerance": 2}
GRADE_RE = re.compile(r"^C(?P<grade>[1-9]\d)$")
FAMILY_WORDS = {
    "footing": ("独立基础", "柱下独立基础", "基础"),
    "foundation_beam": ("基础梁", "基础"),
    "sump": ("集水坑", "筏板", "基础"),
}


@dataclass(frozen=True)
class Placement:
    """Plan points of one registered view in the unified frame."""

    skeleton: Any
    registration: Any
    frame_id: str
    shift: tuple[float, float]

    def point(self, x: float, y: float) -> tuple[float, float, int] | None:
        found = self.skeleton.to_frame(self.registration.drawing_id, self.registration.view_key, x, y)
        if found is None:
            return None
        return (found.x_mm + self.shift[0], found.y_mm + self.shift[1], found.patch_index)

    def polygon(self, points: Sequence[tuple[float, float]]) -> list[list[float]] | None:
        mapped = [self.point(*item) for item in points]
        if not mapped or any(item is None for item in mapped) or len({item[2] for item in mapped}) != 1:
            return None
        return [[round(item[0], 1), round(item[1], 1)] for item in mapped]

    def anchor(self, x_mm: float, y_mm: float) -> dict[str, Any]:
        grid = self.skeleton.grid_ref(self.frame_id, x_mm, y_mm)
        return {"grid": grid.text, "x_label": grid.x_label, "x_offset_mm": _r(grid.x_offset_mm),
                "y_label": grid.y_label, "y_offset_mm": _r(grid.y_offset_mm)}


def placement(skeleton: Any, registration: Any, frame_id: str) -> tuple[Placement | None, str | None]:
    """The view's placement in ``frame_id``, or the reason it has none."""

    if not registration.registered or registration.frame_id is None:
        return None, f"view_{registration.status}:{registration.reason or ''}"
    shift = (0.0, 0.0)
    if registration.frame_id != frame_id:
        link = getattr(skeleton.frame(registration.frame_id), "located_in", None)
        if link is None or link.frame_id != frame_id:
            return None, f"view_in_frame:{registration.frame_id}"
        shift = (float(link.tx_mm), float(link.ty_mm))
    return Placement(skeleton, registration, frame_id, shift), None


@dataclass(frozen=True)
class RaftFact:
    """One raft (筏板) as the foundation cards use it: outlines in the frame, levels in m."""

    component_id: str
    mark: str
    drawing_id: str
    outlines_mm: tuple[tuple[tuple[float, float], ...], ...]
    thickness_mm: float | None
    top_m: float | None
    bottom_m: float | None
    basis: Mapping[str, Any]
    concrete: str | None

    def contains(self, x_mm: float, y_mm: float, tol: float = 0.0) -> bool:
        return any(_in_polygon((x_mm, y_mm), outline, tol) for outline in self.outlines_mm)


@dataclass(frozen=True)
class FoundationCards:
    instances: tuple[dict[str, Any], ...]
    types: tuple[dict[str, Any], ...]
    views: tuple[dict[str, Any], ...]
    rafts: tuple[RaftFact, ...]


def cards(ctx: Any) -> list[dict[str, Any]]:
    return list(read(ctx).instances)


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return list(read(ctx).types)


def family_cards(ctx: Any, family: str) -> list[dict[str, Any]]:
    """The cards of one family. With the ``AssemblyContext``: type and instance cards of ``cards.py``
    (``_convert.convert``; the plans are read once per assembly run, raft references become the raft
    cards' ids); with a reader ctx: the reader-style instance dicts."""

    from ._convert import convert, is_assembly_context

    if not is_assembly_context(ctx):
        return [card for card in read(ctx).instances if card["family"] == family]
    built = assembly_read(ctx)
    return convert([card for card in built.instances if card["family"] == family],
                   [card for card in built.types if card["family"] == family], ctx, external=raft_references(ctx))


def assembly_read(ctx: Any) -> FoundationCards:
    from ._convert import reader_context

    if ctx.port is None or not any(registration.view_type in FOUNDATION_VIEW_TYPES for registration in ctx.skeleton.registrations):
        return FoundationCards((), (), (), ())
    return ctx.memo("foundations.read", lambda: read(reader_context(ctx)))


def raft_references(ctx: Any) -> dict[str, str]:
    """``raft_component_id`` references → the raft cards' component ids (``sources.raft``)."""

    from .raft import reference_ids

    return reference_ids(ctx)


def read(ctx: Any) -> FoundationCards:
    port = _get(ctx, "sheet_port")
    if port is None:
        raise ValueError("ctx.sheet_port is required")
    skeleton = _skeleton(ctx, port)
    frame_id = _get(ctx, "frame_id") or MAIN_FRAME
    wanted = {str(item) for item in (_get(ctx, "drawing_ids") or ())}

    loaded = []
    views: list[dict[str, Any]] = []
    for registration in skeleton.registrations:
        if registration.view_type not in FOUNDATION_VIEW_TYPES:
            continue
        if wanted and registration.drawing_id not in wanted and registration.formal_number not in wanted:
            continue
        try:
            sheet = load_sheet(port, registration.drawing_id)
        except SheetNotFound as error:
            views.append(_view_row(registration, None, f"sheet_unreadable:{error}"))
            continue
        view = next((item for item in split_sheet(sheet).views if item.key == registration.view_key), None)
        if view is None:
            views.append(_view_row(registration, None, "view_not_found"))
            continue
        unit = registration.unit if registration.unit is not None and registration.unit.proven else project_unit_factor(port, view)
        loaded.append((registration, sheet, view, unit))

    rafts = _rafts(skeleton, frame_id, loaded)
    materials = read_materials(port)
    instances: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    for registration, sheet, view, unit in loaded:
        plan = read_foundation_plan(view, unit=unit)
        place, reason = placement(skeleton, registration, frame_id)
        built = _view_cards(plan, registration, sheet.formal_number, place, reason, rafts)
        instances.extend(built)
        for card in _view_types(plan, registration, sheet.formal_number, built, materials):
            types[card["type_id"]] = card
        views.append(_view_row(registration, plan, None, built))
    return FoundationCards(tuple(instances), tuple(types.values()), tuple(views), rafts)


# --------------------------------------------------------------------------- rafts


def _rafts(skeleton: Any, frame_id: str, loaded: Sequence[tuple[Any, Any, Any, Any]]) -> tuple[RaftFact, ...]:
    sheets = {sheet.drawing_id: sheet for _, sheet, _, _ in loaded}
    units = {(registration.drawing_id, registration.view_key): unit for registration, _, _, unit in loaded if unit is not None}
    places = {}
    for registration, _, _, _ in loaded:
        place, _ = placement(skeleton, registration, frame_id)
        places[(registration.drawing_id, registration.view_key)] = place
    found: dict[str, RaftFact] = {}
    for drawing_id, sheet in sheets.items():
        related = [item for key, item in sheets.items() if key != drawing_id]
        for slab in read_marked_slabs(sheet, related=related, units=units):
            if slab.slab_kind != "raft":
                continue
            component = raft_component_id(slab.drawing_id, slab.mark)
            if component in found:
                continue
            outlines = []
            for occurrence in slab.occurrences:
                place = places.get((occurrence.drawing_id, occurrence.view_key))
                polygon = place.polygon(occurrence.outline) if place is not None and occurrence.outline else None
                if polygon:
                    outlines.append(tuple((item[0], item[1]) for item in polygon))
            found[component] = RaftFact(
                component_id=component,
                mark=slab.mark,
                drawing_id=slab.drawing_id,
                outlines_mm=tuple(outlines),
                thickness_mm=_number(slab.thickness.value),
                top_m=_number(slab.top_elevation.value),
                bottom_m=_number(slab.bottom_elevation.value),
                basis={
                    "thickness": {"basis": slab.thickness.basis, "handles": list(slab.thickness.handles), "drawing_id": slab.thickness.drawing_id},
                    "bottom": {"basis": slab.bottom_elevation.basis, "handles": list(slab.bottom_elevation.handles),
                               "drawing_id": slab.bottom_elevation.drawing_id},
                    "top": {"basis": slab.top_elevation.basis, "handles": list(slab.top_elevation.handles),
                            "drawing_id": slab.top_elevation.drawing_id},
                    "mark_handle": slab.mark_handle,
                },
                concrete=str(slab.concrete.value) if slab.concrete.value is not None else None,
            )
    return tuple(found.values())


def raft_component_id(drawing_id: str, mark: str) -> str:
    """Raft reference by convention ``raft:<drawing_id>:<mark>`` (aligned with the raft cards at merge)."""

    return f"raft:{drawing_id}:{mark}"


def _host_raft(rafts: Sequence[RaftFact], x_mm: float, y_mm: float) -> RaftFact | None:
    hits = [raft for raft in rafts if raft.contains(x_mm, y_mm, EDGE_TOL_MM)]
    return hits[0] if len(hits) == 1 else None if not hits else max(hits, key=lambda raft: raft.top_m or -1e9)


# --------------------------------------------------------------------------- per view


def _view_cards(
    plan: FoundationPlan, registration: Any, formal_number: str, place: Placement | None, reason: str | None,
    rafts: Sequence[RaftFact],
) -> list[dict[str, Any]]:
    built: list[dict[str, Any]] = []
    for footing in plan.footings:
        built.append(_footing_card(plan, footing, registration, formal_number, place, reason))
    for pit in plan.pits:
        if not pit.outline:
            continue
        built.append(_sump_card(plan, pit, registration, formal_number, place, reason, rafts))
    for beam in plan.beams:
        built.extend(_beam_cards(plan, beam, registration, formal_number, place, reason, rafts))
    return built


def _footing_card(
    plan: FoundationPlan, footing: Footing, registration: Any, formal_number: str, place: Placement | None, reason: str | None,
) -> dict[str, Any]:
    drawing_id, view_key = registration.drawing_id, registration.view_key
    footing_type = plan.type_of(footing.mark)
    heights = list(footing_type.heights_mm) if footing_type is not None else []
    issues = list(footing.issues)
    block: dict[str, Any] = {"kind": "polygon", "drawing_units": {"outline": _units(footing.outline), "top": _units(footing.top)},
                             "size_mm": _pair(footing.size_mm), "top_size_mm": _pair(footing.top_size_mm)}
    if footing.outline is None:
        block.update({"status": "unresolved", "reason": footing.status})
    elif place is None:
        block.update({"status": "unlocated", "reason": reason})
        issues.append("view_not_located")
    else:
        outline = place.polygon(footing.outline)
        top = place.polygon(footing.top) if footing.top else None
        if outline is None:
            block.update({"status": "unlocated", "reason": "outline_outside_registered_patch"})
            issues.append("outline_outside_registered_patch")
        else:
            center = _centroid(outline)
            block.update({"status": "located", "frame_id": place.frame_id, "outline_mm": outline, "top_outline_mm": top,
                          "center_mm": [round(center[0], 1), round(center[1], 1)], "anchor": place.anchor(*center)})
    vertical = _footing_vertical(footing, footing_type, heights, issues)
    return {
        "component_id": _component_id("footing", drawing_id, view_key, footing.key),
        "family": "footing",
        "mark": footing.mark,
        "type_id": _type_id("footing-type", drawing_id, view_key, footing.mark),
        "plan": block,
        "vertical": vertical,
        "section_mm": {"a": block["size_mm"][0] if block["size_mm"] else None, "b": block["size_mm"][1] if block["size_mm"] else None,
                       "h_mm": heights, "form": footing_type.form if footing_type else None},
        "relations": {"supported_by": [], "frames_into": [], "hosted_by": [], "part_of": []},
        "source": {
            "drawing_ids": [drawing_id], "formal_number": formal_number, "view_key": view_key,
            "mark_handle": footing.mark_handle, "annotation_text": footing.mark_text, "anchor_basis": footing.anchor_basis,
            "handles": {"mark": footing.mark_handle, "leader": list(footing.leader_handles), "stack": list(footing.stack_handles),
                        "outline": list(footing.outline_handles), "top": list(footing.top_handles), "steps": [list(item) for item in footing.steps],
                        "slope": list(footing.slope_handles), "columns": list(footing.column_handles),
                        "type": footing_type.handle if footing_type else None,
                        "bottom": list(footing.bottom.handles) if footing.bottom else []},
            "facts": [], "tool": FOUNDATION_PLAN_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION,
        },
        "issues": sorted(set(issues)),
    }


def _footing_vertical(footing: Footing, footing_type: Any, heights: Sequence[int], issues: list[str]) -> dict[str, Any]:
    bottom = footing.bottom
    if bottom is None:
        issues.append("footing_bottom_unresolved")
        return {"status": "unresolved", "reason": "bottom_not_stated",
                "bottom": {"symbolic": None, "value_m": None, "status": "unresolved"},
                "top": {"symbolic": "bottom+sum(h)", "offset_mm": sum(heights) or None, "value_m": None, "status": "unresolved"}}
    bottom_block = {"symbolic": f"elevation:{bottom.value_m:+.3f}", "value_m": bottom.value_m, "status": "resolved",
                    "basis": bottom.basis, "raw": bottom.raw, "handles": list(bottom.handles)}
    if not heights:
        issues.append("footing_heights_not_written")
        return {"status": "partial", "bottom": bottom_block,
                "top": {"symbolic": "bottom+sum(h)", "offset_mm": None, "value_m": None, "status": "unresolved",
                        "reason": "heights_not_written"}}
    total = sum(heights)
    top_value = round(bottom.value_m + total / 1000.0, 4)
    parts = []
    level = bottom.value_m
    form = footing_type.form if footing_type is not None else None
    rings = _footing_rings(footing, form)
    for index, height in enumerate(heights):
        upper = round(level + height / 1000.0, 4)
        part = {"index": index + 1, "h_mm": height, "bottom_m": round(level, 4), "top_m": upper}
        if form == "stepped":
            part.update({"kind": "step", "ring": rings[index] if index < len(rings) else None})
        elif index == 0:
            part.update({"kind": "base", "ring": "outline"})
        else:
            part.update({"kind": "slope" if form == "sloped" else "cone", "from_ring": "outline", "to_ring": "top"})
        parts.append(part)
        level = upper
    if form == "stepped" and len(rings) != len(heights):
        issues.append(f"steps_drawn_{len(rings)}_heights_written_{len(heights)}")
    return {
        "status": "resolved",
        "bottom": bottom_block,
        "top": {"symbolic": "bottom+" + "+".join(f"h{index + 1}" for index in range(len(heights))), "offset_mm": total,
                "value_m": top_value, "status": "resolved", "basis": "bottom_plus_written_heights_22G101-3",
                "handles": [footing_type.handle] if footing_type is not None else []},
        "parts": parts,
    }


def _footing_rings(footing: Footing, form: str | None) -> list[str]:
    if form != "stepped":
        return []
    return ["outline", *(f"step:{index + 1}" for index in range(len(footing.steps)))]


def _sump_card(
    plan: FoundationPlan, pit: Pit, registration: Any, formal_number: str, place: Placement | None, reason: str | None,
    rafts: Sequence[RaftFact],
) -> dict[str, Any]:
    drawing_id, view_key = registration.drawing_id, registration.view_key
    issues = list(pit.issues)
    block: dict[str, Any] = {"kind": "polygon", "drawing_units": {"outline": _units(pit.outline), "anchor": list(pit.anchor)},
                             "size_mm": _pair(pit.size_mm), "outline_basis": pit.outline_basis}
    host = None
    if place is None:
        block.update({"status": "unlocated", "reason": reason})
        issues.append("view_not_located")
    else:
        outline = place.polygon(pit.outline or ())
        if outline is None:
            block.update({"status": "unlocated", "reason": "outline_outside_registered_patch"})
            issues.append("outline_outside_registered_patch")
        else:
            center = _centroid(outline)
            block.update({"status": "located", "frame_id": place.frame_id, "outline_mm": outline,
                          "center_mm": [round(center[0], 1), round(center[1], 1)], "anchor": place.anchor(*center)})
            host = _host_raft(rafts, *center)
    vertical = _sump_vertical(pit, host, issues)
    return {
        "component_id": _component_id("sump", drawing_id, view_key, pit.key),
        "family": "sump",
        "mark": None,
        "name": pit.name,
        "type_id": _type_id("sump-type", drawing_id, view_key, _pit_type_key(pit)),
        "plan": block,
        "vertical": vertical,
        "section_mm": {"a": pit.dims_mm[0] if len(pit.dims_mm) > 0 else None, "b": pit.dims_mm[1] if len(pit.dims_mm) > 1 else None,
                       "depth": pit.depth_mm},
        "relations": {"supported_by": [], "frames_into": [], "hosted_by": [], "part_of": [host.component_id] if host else []},
        "source": {
            "drawing_ids": [drawing_id], "formal_number": formal_number, "view_key": view_key,
            "mark_handle": pit.label_handle, "annotation_text": pit.raw, "anchor_basis": pit.anchor_basis,
            "handles": {"label": pit.label_handle, "leader": list(pit.leader_handles), "symbol": list(pit.symbol_handles)},
            "facts": [], "tool": FOUNDATION_PLAN_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION,
        },
        "issues": sorted(set(issues)),
    }


def _sump_vertical(pit: Pit, host: RaftFact | None, issues: list[str]) -> dict[str, Any]:
    if host is None or host.top_m is None:
        issues.append("host_raft_unresolved" if host is None else "host_raft_top_unresolved")
        return {"status": "unresolved", "reason": "host_raft_unresolved" if host is None else "host_raft_top_unresolved",
                "top": {"symbolic": "level:raft_top", "value_m": None, "status": "unresolved"},
                "bottom": {"symbolic": "top-depth", "offset_mm": -pit.depth_mm if pit.depth_mm else None, "value_m": None,
                           "status": "unresolved"}}
    top = {"symbolic": f"{host.component_id}.top", "value_m": host.top_m, "status": "resolved", "basis": "host_raft_top",
           "handles": list(host.basis["top"]["handles"]), "drawing_id": host.basis["top"]["drawing_id"]}
    if not pit.depth_mm:
        issues.append("pit_depth_not_written")
        return {"status": "partial", "top": top,
                "bottom": {"symbolic": "top-depth", "offset_mm": None, "value_m": None, "status": "unresolved",
                           "reason": "depth_not_written"}}
    return {"status": "resolved", "top": top,
            "bottom": {"symbolic": "top-depth", "offset_mm": -pit.depth_mm, "value_m": round(host.top_m - pit.depth_mm / 1000.0, 4),
                       "status": "resolved", "basis": "written_depth", "handles": [pit.label_handle]}}


def _beam_cards(
    plan: FoundationPlan, beam: FoundationBeam, registration: Any, formal_number: str, place: Placement | None, reason: str | None,
    rafts: Sequence[RaftFact],
) -> list[dict[str, Any]]:
    drawing_id, view_key = registration.drawing_id, registration.view_key
    type_id = _type_id("foundation-beam-type", drawing_id, view_key, beam.mark)
    run_id = "foundation-beam-run:" + hashlib.sha256(f"{drawing_id}|{view_key}|{beam.key}".encode()).hexdigest()[:16]
    source = {
        "drawing_ids": [drawing_id], "formal_number": formal_number, "view_key": view_key,
        "mark_handle": beam.label_handle, "annotation_text": beam.raw, "anchor_basis": "label_beside_edges",
        "handles": {"label": beam.label_handle, "annotation": list(beam.annotation_handles), "edges": list(beam.edge_handles)},
        "facts": [], "tool": FOUNDATION_PLAN_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION,
    }
    if not beam.spans:
        return [{
            "component_id": _component_id("foundation_beam", drawing_id, view_key, beam.key), "family": "foundation_beam",
            "mark": beam.mark, "type_id": type_id,
            "plan": {"status": "unresolved", "reason": beam.issues[0] if beam.issues else "no_span"},
            "vertical": {"status": "unresolved", "reason": "no_span"},
            "section_mm": [beam.b_mm, beam.h_mm],
            "relations": {"supported_by": [], "frames_into": [], "hosted_by": [], "part_of": [run_id]},
            "source": source, "issues": list(beam.issues) or ["no_span"],
        }]
    built = []
    for span in beam.spans:
        issues = list(beam.issues)
        block: dict[str, Any] = {"kind": "centerline", "drawing_units": {"start": list(span.start), "end": list(span.end)},
                                 "width_mm": beam.b_mm, "length_mm": span.length_mm,
                                 "ends": {"start": span.start_support.kind, "end": span.end_support.kind}}
        host = None
        if place is None:
            block.update({"status": "unlocated", "reason": reason})
            issues.append("view_not_located")
        else:
            start, end = place.point(*span.start), place.point(*span.end)
            if start is None or end is None or start[2] != end[2]:
                block.update({"status": "unlocated", "reason": "end_outside_registered_patch"})
                issues.append("end_outside_registered_patch")
            else:
                middle = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
                block.update({"status": "located", "frame_id": place.frame_id, "start_mm": [round(start[0], 1), round(start[1], 1)],
                              "end_mm": [round(end[0], 1), round(end[1], 1)], "anchor": place.anchor(*middle), "patch_index": start[2]})
                host = _host_raft(rafts, *middle)
        built.append({
            "component_id": _component_id("foundation_beam", drawing_id, view_key, beam.key, span.index),
            "family": "foundation_beam",
            "mark": beam.mark,
            "type_id": type_id,
            "span_index": span.index,
            "plan": block,
            "vertical": _beam_vertical(beam, host, issues),
            "section_mm": [beam.b_mm, beam.h_mm],
            "relations": {
                "supported_by": [{"end": side, "kind": support.kind, "handles": list(support.handles)}
                                 for side, support in (("start", span.start_support), ("end", span.end_support))],
                "frames_into": [], "hosted_by": [host.component_id] if host else [], "part_of": [run_id],
            },
            "source": source,
            "issues": sorted(set(issues)),
        })
    for left, right in zip(beam.spans, beam.spans[1:]):
        if left.end_support.kind == "column" and left.end_support.handles == right.start_support.handles:
            built.append(_joint_card(beam, left, right, drawing_id, view_key, type_id, run_id, source, place, reason, rafts))
    return built


def _joint_card(
    beam: FoundationBeam, left: Any, right: Any, drawing_id: str, view_key: str, type_id: str, run_id: str,
    source: Mapping[str, Any], place: Placement | None, reason: str | None, rafts: Sequence[RaftFact],
) -> dict[str, Any]:
    """The beam through the column between two spans of one run (the reader splits the run at the
    column faces; the column stands on the beam, so the joint under it is the beam's)."""

    issues = list(beam.issues)
    block: dict[str, Any] = {"kind": "centerline", "drawing_units": {"start": list(left.end), "end": list(right.start)},
                             "width_mm": beam.b_mm, "ends": {"start": "beam", "end": "beam"}}
    host = None
    start = end = None
    if place is not None:
        start, end = place.point(*left.end), place.point(*right.start)
    if place is None or start is None or end is None or start[2] != end[2] or math.dist(start[:2], end[:2]) < 1.0:
        block.update({"status": "unlocated", "reason": reason if place is None else "end_outside_registered_patch"})
    else:
        middle = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        block.update({"status": "located", "frame_id": place.frame_id, "start_mm": [round(start[0], 1), round(start[1], 1)],
                      "end_mm": [round(end[0], 1), round(end[1], 1)], "anchor": place.anchor(*middle), "patch_index": start[2]})
        host = _host_raft(rafts, *middle)
    spans = [_component_id("foundation_beam", drawing_id, view_key, beam.key, item.index) for item in (left, right)]
    return {
        "component_id": _component_id("foundation_beam", drawing_id, view_key, f"{beam.key}:joint", left.index),
        "family": "foundation_beam", "mark": beam.mark, "type_id": type_id,
        "part": "joint", "joint_of": spans, "joint_column_handles": list(left.end_support.handles),
        "plan": block, "vertical": _beam_vertical(beam, host, issues), "section_mm": [beam.b_mm, beam.h_mm],
        "relations": {"supported_by": [], "frames_into": spans, "hosted_by": [host.component_id] if host else [], "part_of": [run_id]},
        "source": source, "issues": sorted(set(issues)),
    }


def _beam_vertical(beam: FoundationBeam, host: RaftFact | None, issues: list[str]) -> dict[str, Any]:
    diff_mm = round((beam.level_diff_m or 0.0) * 1000.0)
    basis = "written_level_difference" if beam.level_diff_m is not None else "level_difference_not_written_flush_with_raft_bottom_22G101-3"
    if host is None or host.bottom_m is None:
        issues.append("host_raft_unresolved" if host is None else "host_raft_bottom_unresolved")
        return {"status": "unresolved", "reason": "host_raft_unresolved" if host is None else "host_raft_bottom_unresolved",
                "bottom": {"symbolic": "level:raft_bottom", "offset_mm": diff_mm, "value_m": None, "status": "unresolved"},
                "top": {"symbolic": "bottom+h", "offset_mm": beam.h_mm, "value_m": None, "status": "unresolved"}}
    bottom = round(host.bottom_m + diff_mm / 1000.0, 4)
    return {
        "status": "resolved",
        "bottom": {"symbolic": f"{host.component_id}.bottom", "offset_mm": diff_mm, "value_m": bottom, "status": "resolved",
                   "basis": basis, "handles": list(host.basis["bottom"]["handles"]), "drawing_id": host.basis["bottom"]["drawing_id"]},
        "top": {"symbolic": "bottom+h", "offset_mm": beam.h_mm, "value_m": round(bottom + beam.h_mm / 1000.0, 4), "status": "resolved",
                "basis": "bottom_plus_written_h", "handles": [beam.label_handle]},
    }


# --------------------------------------------------------------------------- type cards


def _view_types(
    plan: FoundationPlan, registration: Any, formal_number: str, built: Sequence[Mapping[str, Any]],
    materials: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    drawing_id, view_key = registration.drawing_id, registration.view_key
    found = []
    for footing_type in plan.types:
        members = [card for card in built if card["family"] == "footing" and card["mark"] == footing_type.mark]
        sizes = sorted({tuple(card["plan"]["size_mm"]) for card in members if card["plan"].get("size_mm")})
        tops = sorted({tuple(card["plan"]["top_size_mm"]) for card in members if card["plan"].get("top_size_mm")})
        found.append({
            "type_id": _type_id("footing-type", drawing_id, view_key, footing_type.mark),
            "family": "footing",
            "mark": footing_type.mark,
            "section": {"form": footing_type.form, "cup": footing_type.cup, "h_mm": list(footing_type.heights_mm),
                        "h_total_mm": footing_type.total_mm, "plan_sizes_mm": [list(item) for item in sizes],
                        "top_sizes_mm": [list(item) for item in tops]},
            "material": dict(materials.get("footing") or {"status": "unresolved", "reason": "grade_not_found"}),
            "instances": len(members),
            "issues": [f"heights_conflict:{item}" for item in footing_type.conflicts],
            "source": {"drawing_ids": [drawing_id], "formal_number": formal_number, "view_key": view_key,
                       "handles": [footing_type.handle], "annotation_text": footing_type.text, "tool": FOUNDATION_PLAN_VERSION,
                       "card_version": SOURCE_VERSION, "verification": VERIFICATION},
        })
    for beam in plan.beams:
        found.append({
            "type_id": _type_id("foundation-beam-type", drawing_id, view_key, beam.mark),
            "family": "foundation_beam",
            "mark": beam.mark,
            "section": {"b_mm": beam.b_mm, "h_mm": beam.h_mm, "spans_written": beam.spans_written,
                        "level_diff_m": beam.level_diff_m},
            "material": dict(materials.get("foundation_beam") or {"status": "unresolved", "reason": "grade_not_found"}),
            "source": {"drawing_ids": [drawing_id], "formal_number": formal_number, "view_key": view_key,
                       "handles": [beam.label_handle, *beam.annotation_handles], "annotation_text": beam.raw,
                       "tool": FOUNDATION_PLAN_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION},
        })
    pit_types: dict[str, list[Pit]] = {}
    for pit in plan.pits:
        if pit.outline:
            pit_types.setdefault(_pit_type_key(pit), []).append(pit)
    for key, pits in pit_types.items():
        first = pits[0]
        found.append({
            "type_id": _type_id("sump-type", drawing_id, view_key, key),
            "family": "sump",
            "mark": None,
            "name": first.name,
            "section": {"a_mm": first.dims_mm[0] if first.dims_mm else None, "b_mm": first.dims_mm[1] if len(first.dims_mm) > 1 else None,
                        "depth_mm": first.depth_mm},
            "material": dict(materials.get("sump") or {"status": "unresolved", "reason": "grade_not_found"}),
            "instances": len(pits),
            "source": {"drawing_ids": [drawing_id], "formal_number": formal_number, "view_key": view_key,
                       "handles": [pit.label_handle for pit in pits], "annotation_text": first.raw,
                       "tool": FOUNDATION_PLAN_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION},
        })
    return found


def read_materials(port: Any) -> dict[str, dict[str, Any]]:
    """Concrete grade per foundation family from the general notes' material table: a cell that is a
    family word (``基础``) and the first grade cell (``C35``) to its right on the same row."""

    found: dict[str, dict[str, Any]] = {}
    for drawing_id in _drawing_ids(port):
        try:
            sheet = load_sheet(port, drawing_id)
        except SheetNotFound:
            continue
        for view in split_sheet(sheet).views:
            if view.view_type != "general_notes":
                continue
            texts = [entity for entity in view.texts() if entity.text is not None]
            grades = [entity for entity in texts if GRADE_RE.match(_plain(entity))]
            for family, words in FAMILY_WORDS.items():
                if family in found:
                    continue
                for word in words:
                    hit = _row_grade(texts, grades, word)
                    if hit is not None:
                        cell, grade = hit
                        found[family] = {"status": "resolved", "concrete": _plain(grade), "basis": "general_notes_material_table",
                                         "row_text": word, "drawing_id": sheet.drawing_id, "handles": [cell.handle, grade.handle]}
                        break
    return found


def _row_grade(texts: Sequence[Any], grades: Sequence[Any], word: str) -> tuple[Any, Any] | None:
    cells = [entity for entity in texts if _plain(entity) == word]
    if len(cells) != 1:
        return None
    cell = cells[0]
    height = max(float(cell.text.height or 0.0), 1e-6)
    cy = (cell.bbox[1] + cell.bbox[3]) / 2.0
    row = [grade for grade in grades
           if abs((grade.bbox[1] + grade.bbox[3]) / 2.0 - cy) <= 0.6 * height and 0.0 < grade.bbox[0] - cell.bbox[2] <= 15.0 * height]
    if not row:
        return None
    return cell, min(row, key=lambda grade: grade.bbox[0])


def _plain(entity: Any) -> str:
    return re.sub(r"\s+", "", str(entity.text.value or ""))


def _drawing_ids(port: Any) -> list[str]:
    try:
        return [str(item) for item in port.drawing_ids()]
    except Exception:  # noqa: BLE001 - a port without a listing has no general notes to read
        return []


# --------------------------------------------------------------------------- 基础顶面


@dataclass(frozen=True)
class _Support:
    component_id: str
    family: str
    mark: str | None
    top_m: float
    face: tuple[tuple[float, float], ...]
    footprint: tuple[tuple[float, float], ...]
    basis: str
    handles: tuple[str, ...]


class FoundationTop:
    """``top(x_mm, y_mm)``: the top of the foundation under a point of the unified frame."""

    def __init__(self, supports: Sequence[_Support], frame_id: str, unresolved: Sequence[Mapping[str, Any]] = (),
                 external: Mapping[str, str] | None = None) -> None:
        self.supports = tuple(replace(support, component_id=(external or {}).get(support.component_id, support.component_id))
                              for support in supports)
        self.frame_id = frame_id
        self.unresolved = tuple(unresolved)

    def __call__(self, x_mm: float, y_mm: float) -> dict[str, Any]:
        return self.at(x_mm, y_mm)

    def at(self, x_mm: float, y_mm: float) -> dict[str, Any]:
        point = (float(x_mm), float(y_mm))
        found: dict[str, dict[str, Any]] = {}
        for support in self.supports:
            inside = _in_polygon(point, support.footprint, 0.0)
            near = inside or _in_polygon(point, support.footprint, EDGE_TOL_MM)
            if not near:
                continue
            on_face = _in_polygon(point, support.face, EDGE_TOL_MM)
            position = "top_face" if on_face else "slope" if inside else "edge_tolerance"
            known = found.get(support.component_id)
            if known is not None and POSITION_RANK[known["position"]] <= POSITION_RANK[position]:
                continue
            found[support.component_id] = {
                "component_id": support.component_id, "family": support.family, "mark": support.mark, "top_m": support.top_m,
                "position": position, "basis": support.basis, "handles": list(support.handles),
            }
        candidates = list(found.values())
        if not candidates:
            nearest = min(((math.dist(point, _centroid([list(item) for item in support.footprint])), support) for support in self.supports),
                          key=lambda item: item[0], default=None)
            return {"status": "unresolved", "reason": "no_foundation_under_point", "symbolic": "level:基础顶面",
                    "nearest": {"component_id": nearest[1].component_id, "distance_mm": round(nearest[0], 1)} if nearest else None}
        candidates.sort(key=lambda item: (-item["top_m"], FAMILY_RANK.get(item["family"], 9)))
        best = candidates[0]
        issues = []
        if best["position"] != "top_face":
            issues.append(f"point_on_{best['position']}")
        return {
            "status": "resolved", "symbolic": "level:基础顶面", "value_m": best["top_m"], "component_id": best["component_id"],
            "family": best["family"], "mark": best["mark"], "basis": best["basis"], "position": best["position"],
            "candidates": candidates, "issues": issues,
        }


def foundation_top(ctx: Any) -> FoundationTop:
    """The resolver of “基础顶面” over the foundation plans of ``ctx`` (see module docstring)."""

    from ._convert import is_assembly_context

    frame_id = _get(ctx, "frame_id") or MAIN_FRAME
    if is_assembly_context(ctx):
        return foundation_top_from(assembly_read(ctx), frame_id, external=raft_references(ctx))
    return foundation_top_from(read(ctx), frame_id)


def foundation_top_from(built: FoundationCards, frame_id: str = MAIN_FRAME, external: Mapping[str, str] | None = None) -> FoundationTop:
    supports: list[_Support] = []
    unresolved = []
    for card in built.instances:
        plan, vertical = card["plan"], card["vertical"]
        top = (vertical.get("top") or {}).get("value_m")
        if card["family"] not in ("footing", "foundation_beam"):
            continue
        if plan.get("status") != "located" or top is None:
            unresolved.append({"component_id": card["component_id"], "reason": plan.get("reason") or vertical.get("reason")})
            continue
        if card["family"] == "footing":
            outline = tuple(tuple(item) for item in plan["outline_mm"])
            face = tuple(tuple(item) for item in plan["top_outline_mm"]) if plan.get("top_outline_mm") else outline
            supports.append(_Support(card["component_id"], "footing", card["mark"], float(top), face, outline,
                                     "footing_top:" + vertical["top"]["basis"], tuple(card["source"]["handles"]["outline"])))
        else:
            band = _band(plan, card)
            supports.append(_Support(card["component_id"], "foundation_beam", card["mark"], float(top), band, band,
                                     "foundation_beam_top:" + vertical["top"]["basis"], tuple(card["source"]["handles"]["edges"])))
    for raft in built.rafts:
        if raft.top_m is None:
            unresolved.append({"component_id": raft.component_id, "reason": "raft_top_unresolved"})
            continue
        for outline in raft.outlines_mm:
            supports.append(_Support(raft.component_id, "raft", raft.mark, float(raft.top_m), outline, outline,
                                     "raft_top:" + str(raft.basis["top"]["basis"]), tuple(raft.basis["top"]["handles"])))
    return FoundationTop(supports, frame_id, unresolved, external)


def _band(plan: Mapping[str, Any], card: Mapping[str, Any]) -> tuple[tuple[float, float], ...]:
    """The beam span's footprint, stretched over the columns at its ends (the joint sits on the beam)."""

    (x1, y1), (x2, y2) = plan["start_mm"], plan["end_mm"]
    length = math.hypot(x2 - x1, y2 - y1) or 1.0
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    half = float(card["section_mm"][0] or 0.0) / 2.0
    reach = max(half, EDGE_TOL_MM) * 2.0 + 400.0
    ends = plan.get("ends") or {}
    start_extra = reach if ends.get("start") == "column" else 0.0
    end_extra = reach if ends.get("end") == "column" else 0.0
    ax, ay = x1 - ux * start_extra, y1 - uy * start_extra
    bx, by = x2 + ux * end_extra, y2 + uy * end_extra
    nx, ny = -uy * half, ux * half
    return ((ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny))


# --------------------------------------------------------------------------- ids and helpers


def _view_row(registration: Any, plan: FoundationPlan | None, reason: str | None, built: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    row: dict[str, Any] = {
        "drawing_id": registration.drawing_id, "formal_number": registration.formal_number, "view_key": registration.view_key,
        "view_type": registration.view_type, "frame_id": registration.frame_id, "registered": registration.registered,
    }
    if plan is None:
        row.update({"status": "skipped", "reason": reason})
        return row
    counts: dict[str, dict[str, int]] = {}
    for card in built:
        entry = counts.setdefault(card["family"], {"cards": 0, "located": 0, "vertical_resolved": 0})
        entry["cards"] += 1
        entry["located"] += card["plan"].get("status") == "located"
        entry["vertical_resolved"] += card["vertical"].get("status") == "resolved"
    row.update({"status": plan.status, "mm_per_unit": plan.mm_per_unit, "families": counts, "flags": list(plan.flags),
                "footings_read": len(plan.footings), "pits_read": len(plan.pits), "beams_read": len(plan.beams),
                "pits_without_size": [pit.label_handle for pit in plan.pits if not pit.outline]})
    return row


def _component_id(family: str, drawing_id: str, view_key: str, key: str, index: int | None = None) -> str:
    raw = f"{drawing_id}|{view_key}|{key}|{'' if index is None else index}"
    return f"{family}:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _type_id(prefix: str, drawing_id: str, view_key: str, key: str) -> str:
    return f"{prefix}:{drawing_id}:{hashlib.sha256(view_key.encode('utf-8')).hexdigest()[:6]}:{key}"


def _pit_type_key(pit: Pit) -> str:
    return pit.name + ":" + "x".join(str(item) for item in pit.dims_mm)


def _skeleton(ctx: Any, port: Any) -> Any:
    skeleton = _get(ctx, "skeleton")
    if skeleton is None:
        from cdm_ir.capabilities.skeleton_tools import project_set

        skeleton = project_set(port).skeleton
    return skeleton


def _in_polygon(point: tuple[float, float], polygon: Sequence[Sequence[float]], tol: float) -> bool:
    ring = [(float(item[0]), float(item[1])) for item in polygon]
    if len(ring) < 3:
        return False
    if point_in_polygon(point, ring):
        return True
    if tol <= 0.0:
        return False
    return any(_segment_distance(point, ring[index], ring[(index + 1) % len(ring)]) <= tol for index in range(len(ring)))


def _segment_distance(point: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    if length <= 0.0:
        return math.dist(point, a)
    t = max(0.0, min(1.0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length))
    return math.dist(point, (a[0] + t * dx, a[1] + t * dy))


def _centroid(points: Sequence[Sequence[float]]) -> tuple[float, float]:
    xs = [float(item[0]) for item in points]
    ys = [float(item[1]) for item in points]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def _units(points: Sequence[tuple[float, float]] | None) -> list[list[float]] | None:
    return [[round(item[0], 4), round(item[1], 4)] for item in points] if points else None


def _pair(value: tuple[float, float] | None) -> list[float] | None:
    return [round(value[0], 1), round(value[1], 1)] if value else None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _get(ctx: Any, name: str) -> Any:
    if isinstance(ctx, Mapping):
        return ctx.get(name)
    return getattr(ctx, name, None)


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


__all__ = [
    "FoundationCards", "FoundationTop", "Placement", "RaftFact", "SOURCE_VERSION", "assembly_read", "cards", "family_cards",
    "foundation_top", "foundation_top_from", "placement", "raft_component_id", "raft_references", "read", "read_materials", "type_cards",
]
