"""Beam component cards (scene3d work package B): every span of every marked beam on the beam plans.

``cards(ctx) -> list[dict]`` the type and instance cards of ``cards.py`` (``family = "beam"``, one
instance per span) for the registry, converted from the reading by ``sources._convert`` with the
``AssemblyContext`` (``port``, ``skeleton``, ``frame_id``, vertical systems, detached frames).
``read(ctx) -> BeamCards`` stays the reader-style diagnostic: instance dicts (one per span),
``type_cards(ctx)`` one per mark and view, plus per-view coverage.

``ctx`` of ``read`` (attribute or mapping access):

* ``sheet_port`` (required): the compiler's sheet-entity port (``CompilerSheetEntityPort``).
* ``skeleton`` (optional): the project skeleton (``skeleton_tools.project_set(port).skeleton`` when absent).
* ``frame_id`` (optional, ``"main"``): the unified frame; views registered elsewhere are not located.
* ``level_value`` (optional): ``level_id -> float | None`` for levels the skeleton leaves unresolved
  (the vertical system's alias resolution); without it such levels stay unresolved.
* ``pingfa_items`` (optional): ``extract.pingfa_beam_mark`` items (``cad_entity``, ``mark``,
  ``fact_ref``); a mark read here cites the fact on the same text and a different mark is an issue.
* ``drawing_ids`` (optional): only these sheets.

Geometry comes from ``readers.beam_plan`` (unit from the skeleton's registration of the view, else the
reader's own proof); plan points go to the frame through the skeleton's per-view patches, never by
title or label. The top of a span is the view's title level (as the skeleton states or borrows it)
plus the level difference written for the beam or the span; the bottom is the top less ``h``. What
cannot be resolved stays ``unresolved`` with its reason.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers import SheetNotFound, load_sheet, project_unit_factor, split_sheet
from cdm_ir.disciplines.structure.extractors.readers.beam_plan import (
    BEAM_PLAN_VERSION,
    BEAM_VIEW_TYPES,
    Beam,
    BeamPlan,
    BeamSpan,
    read_beam_plan,
)
from cdm_ir.disciplines.structure.extractors.readers.beam_table import read_beam_tables

from ._convert import convert, is_assembly_context, reader_context

SOURCE_VERSION = "scene3d.beams/1"
FAMILY = "beam"
MAIN_FRAME = "main"
VERIFICATION = "rule"


@dataclass(frozen=True)
class BeamCards:
    instances: tuple[dict[str, Any], ...]
    types: tuple[dict[str, Any], ...]
    views: tuple[dict[str, Any], ...]


def cards(ctx: Any) -> list[dict[str, Any]]:
    if is_assembly_context(ctx):
        if not any(registration.view_type in BEAM_VIEW_TYPES for registration in ctx.skeleton.registrations):
            return []
        built = ctx.memo("beams.read", lambda: read(reader_context(ctx)))
    else:
        built = read(ctx)
    return convert(built.instances, built.types, ctx)


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return list(read(ctx).types)


def read(ctx: Any) -> BeamCards:
    port = _get(ctx, "sheet_port")
    if port is None:
        raise ValueError("ctx.sheet_port is required")
    skeleton = _get(ctx, "skeleton")
    if skeleton is None:
        from cdm_ir.capabilities.skeleton_tools import project_set

        skeleton = project_set(port).skeleton
    frame_id = _get(ctx, "frame_id") or MAIN_FRAME
    level_value = _get(ctx, "level_value")
    wanted = {str(item) for item in (_get(ctx, "drawing_ids") or ())}
    pingfa = _pingfa_index(_get(ctx, "pingfa_items") or ())

    instances: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    views: list[dict[str, Any]] = []
    for registration in skeleton.registrations:
        if registration.view_type not in BEAM_VIEW_TYPES:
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
        plan = read_beam_plan(view, unit=unit, tables=read_beam_tables(sheet))
        top = _view_level(skeleton, registration, level_value)
        view_issues = _view_issues(skeleton, registration, frame_id)
        built = _view_cards(plan, registration, sheet.formal_number, skeleton, frame_id, top, view_issues, pingfa)
        instances.extend(built)
        for card in _view_types(plan, registration, sheet.formal_number):
            types[card["type_id"]] = card
        views.append(_view_row(registration, plan, None, built, top))
    return BeamCards(tuple(instances), tuple(types.values()), tuple(views))


# --------------------------------------------------------------------------- per view


def _view_cards(
    plan: BeamPlan, registration: Any, formal_number: str, skeleton: Any, frame_id: str,
    top: Mapping[str, Any], view_issues: Sequence[str], pingfa: Mapping[tuple[str, str], Mapping[str, Any]],
) -> list[dict[str, Any]]:
    drawing_id, view_key = registration.drawing_id, registration.view_key
    built: list[dict[str, Any]] = []
    edge_owner: dict[str, str] = {}
    for beam in plan.beams:
        for span in beam.spans:
            component = _component_id(drawing_id, view_key, beam.key, span.index)
            for handle in span.edge_handles:
                edge_owner.setdefault(handle, component)
    for beam in plan.beams:
        type_id = _type_id(drawing_id, view_key, beam.mark)
        fact = pingfa.get((drawing_id, beam.mark_text.handle))
        beam_issues = list(view_issues) + list(beam.reasons)
        if fact is not None and fact.get("mark") and str(fact["mark"]) != beam.mark:
            beam_issues.append(f"pingfa_mark_differs:{fact['mark']}")
        if not beam.spans:
            built.append({
                "component_id": _component_id(drawing_id, view_key, beam.key, None),
                "family": FAMILY,
                "mark": beam.mark,
                "type_id": type_id,
                "plan": {"status": "unresolved", "reason": beam.reasons[0] if beam.reasons else "no_span"},
                "vertical": {"status": "unresolved", "reason": "no_span"},
                "relations": {"supported_by": [], "frames_into": [], "part_of": [_run_id(drawing_id, view_key, beam.key)]},
                "source": _source(drawing_id, formal_number, view_key, beam, None, fact),
                "span": {"index": None, "count": beam.mark_text.pieces, "found": 0},
                "status": beam.status,
                "issues": sorted(set(beam_issues)),
            })
            continue
        for span in beam.spans:
            component = _component_id(drawing_id, view_key, beam.key, span.index)
            issues = list(beam_issues) + list(span.flags)
            plan_block = _plan_block(skeleton, registration, frame_id, span, issues)
            vertical = _vertical(top, span, issues)
            supported_by, frames_into = _relations(span, edge_owner, component)
            built.append({
                "component_id": component,
                "family": FAMILY,
                "mark": beam.mark,
                "type_id": type_id,
                "plan": plan_block,
                "vertical": vertical,
                "section_mm": list(span.section_mm) if span.section_mm else None,
                "section_basis": span.section_basis,
                "relations": {
                    "supported_by": supported_by,
                    "frames_into": frames_into,
                    "part_of": [_run_id(drawing_id, view_key, beam.key)],
                },
                "source": _source(drawing_id, formal_number, view_key, beam, span, fact),
                "span": {"index": span.index, "count": beam.mark_text.pieces, "found": len(beam.spans),
                         "segmentation": beam.segmentation},
                "status": beam.status,
                "issues": sorted(set(issues)),
            })
    return built


def _view_types(plan: BeamPlan, registration: Any, formal_number: str) -> list[dict[str, Any]]:
    by_mark: dict[str, list[Beam]] = defaultdict(list)
    for beam in plan.beams:
        by_mark[beam.mark].append(beam)
    found = []
    for mark, beams in sorted(by_mark.items()):
        sections = {beam.section_mm for beam in beams if beam.section_mm is not None}
        defining = [beam for beam in beams if beam.section_basis == "concentrated"] or beams
        issues = []
        if len(sections) > 1:
            issues.append("sections_disagree:" + ",".join(f"{b}x{h}" for b, h in sorted(sections)))
        elif not sections:
            issues.append("section_unresolved")
        section = next(iter(sections)) if len(sections) == 1 else None
        found.append({
            "type_id": _type_id(registration.drawing_id, registration.view_key, mark),
            "family": FAMILY,
            "mark": mark,
            "beam_family": beams[0].family,
            "section": {"b_mm": section[0], "h_mm": section[1]} if section else None,
            "material": None,
            "source": {
                "drawing_ids": [registration.drawing_id],
                "formal_number": formal_number,
                "view_key": registration.view_key,
                "handles": sorted({handle for beam in defining for handle in beam.section_handles}),
                "section_basis": sorted({beam.section_basis for beam in beams if beam.section_basis}),
                "tool": BEAM_PLAN_VERSION,
                "verification": VERIFICATION,
            },
            "instances": len(beams),
            "issues": issues,
        })
    return found


def _view_row(
    registration: Any, plan: BeamPlan | None, error: str | None,
    built: Sequence[Mapping[str, Any]] = (), top: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "drawing_id": registration.drawing_id,
        "formal_number": registration.formal_number,
        "view_key": registration.view_key,
        "registration": registration.status,
        "frame_id": registration.frame_id,
        "level": dict(top) if top else None,
    }
    if plan is None:
        row.update({"status": "unread", "reason": error})
        return row
    status = Counter(beam.status for beam in plan.beams)
    located = {card["source"]["mark_handle"] for card in built if card["plan"].get("status") == "located"}
    row.update({
        "status": plan.status,
        "marks": len(plan.marks),
        "beams": dict(status),
        "spans": sum(len(beam.spans) for beam in plan.beams),
        "marks_with_geometry": sum(1 for beam in plan.beams if beam.spans),
        "marks_located": len(located),
        "orphans": len(plan.orphans),
        "flags": list(plan.flags),
    })
    return row


# --------------------------------------------------------------------------- geometry and levels


def _plan_block(skeleton: Any, registration: Any, frame_id: str, span: BeamSpan, issues: list[str]) -> dict[str, Any]:
    drawing = {
        "start": [round(span.start[0], 4), round(span.start[1], 4)],
        "end": [round(span.end[0], 4), round(span.end[1], 4)],
    }
    block: dict[str, Any] = {
        "kind": "centerline",
        "drawing_units": drawing,
        "width_mm": span.section_mm[0] if span.section_mm else None,
        "drawn_width_mm": span.drawn_width_mm,
        "length_mm": round(span.length_mm, 1),
        "ends": {"start": span.start_support.kind, "end": span.end_support.kind},
    }
    if not registration.registered or registration.frame_id is None:
        block.update({"status": "unlocated", "reason": f"view_{registration.status}:{registration.reason or ''}"})
        issues.append("view_not_registered")
        return block
    shift = (0.0, 0.0)
    if registration.frame_id != frame_id:
        own = skeleton.frame(registration.frame_id)
        link = getattr(own, "located_in", None)
        if link is None or link.frame_id != frame_id:
            block.update({"status": "unlocated", "reason": f"view_in_frame:{registration.frame_id}"})
            issues.append("view_not_in_unified_frame")
            return block
        shift = (float(link.tx_mm), float(link.ty_mm))
        block["frame_link"] = {"from": registration.frame_id, "basis": link.basis}
    start = skeleton.to_frame(registration.drawing_id, registration.view_key, *span.start)
    end = skeleton.to_frame(registration.drawing_id, registration.view_key, *span.end)
    if start is None or end is None:
        block.update({"status": "unlocated", "reason": "end_outside_registered_patch"})
        issues.append("end_outside_registered_patch")
        return block
    if start.patch_index != end.patch_index:
        block.update({"status": "unlocated", "reason": "span_crosses_break_line"})
        issues.append("span_crosses_break_line")
        return block
    a = (start.x_mm + shift[0], start.y_mm + shift[1])
    b = (end.x_mm + shift[0], end.y_mm + shift[1])
    grid = skeleton.grid_ref(frame_id, (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    block.update({
        "status": "located",
        "frame_id": frame_id,
        "start_mm": [round(a[0], 1), round(a[1], 1)],
        "end_mm": [round(b[0], 1), round(b[1], 1)],
        "anchor": {"grid": grid.text, "x_label": grid.x_label, "x_offset_mm": _r(grid.x_offset_mm),
                   "y_label": grid.y_label, "y_offset_mm": _r(grid.y_offset_mm)},
        "patch_index": start.patch_index,
    })
    return block


def _view_level(skeleton: Any, registration: Any, level_value: Any) -> dict[str, Any]:
    level = registration.level
    if level.kind != "single" or not level.ends:
        return {"status": "unresolved", "reason": f"view_title_level_{level.kind}", "written": level.raw}
    end = level.ends[0]
    value = end.value_m
    basis = end.status
    if value is None and callable(level_value) and end.level_id:
        resolved = level_value(end.level_id)
        if resolved is not None:
            value, basis = float(resolved), "vertical_system"
    if value is None:
        return {"status": "unresolved", "reason": f"view_level_{end.status}", "written": end.written,
                "level_id": end.level_id, "name": end.name}
    return {"status": "resolved", "value_m": value, "basis": basis, "written": end.written, "level_id": end.level_id,
            "title_handles": list(level.title_handles)}


def _vertical(top: Mapping[str, Any], span: BeamSpan, issues: list[str]) -> dict[str, Any]:
    offset_mm = round(span.level_diff_m * 1000.0)
    level = top.get("value_m")
    symbol = f"level:{level:+.3f}" if level is not None else f"level:{top.get('name') or top.get('written') or '?'}"
    height = span.section_mm[1] if span.section_mm else None
    top_block: dict[str, Any] = {
        "symbolic": symbol, "level_id": top.get("level_id"), "offset_mm": offset_mm,
        "offset_basis": span.level_basis, "offset_handles": list(span.level_handles),
    }
    if span.level_abs_m is not None:
        return _vertical_written(span, height, top_block, level, issues)
    if top.get("status") != "resolved":
        issues.append("beam_top_unresolved")
        top_block.update({"value_m": None, "status": "unresolved", "reason": top.get("reason")})
        return {"status": "unresolved", "reason": top.get("reason"), "top": top_block,
                "bottom": {"symbolic": "top-h", "offset_mm": -height if height else None, "value_m": None, "status": "unresolved"}}
    value = round(level + span.level_diff_m, 4)
    top_block.update({"value_m": value, "status": "resolved", "level_basis": top.get("basis")})
    if height is None:
        issues.append("beam_depth_unresolved")
        return {"status": "partial", "top": top_block,
                "bottom": {"symbolic": "top-h", "offset_mm": None, "value_m": None, "status": "unresolved",
                           "reason": "section_unresolved"}}
    return {"status": "resolved", "top": top_block,
            "bottom": {"symbolic": "top-h", "offset_mm": -height, "value_m": round(value - height / 1000.0, 4), "status": "resolved"}}


def _vertical_written(
    span: BeamSpan, height: int | None, top_block: dict[str, Any], level: float | None, issues: list[str],
) -> dict[str, Any]:
    """The span carries its own absolute level (``此跨梁底标高4.500``): top or bottom as written."""

    written = float(span.level_abs_m)
    basis = {"offset_basis": f"span_note_{span.level_abs_face}", "offset_handles": list(span.level_abs_handles)}
    if span.level_abs_face == "top":
        top_value: float | None = written
    else:
        top_value = written + height / 1000.0 if height else None
    if top_value is None:
        issues.append("beam_depth_unresolved")
        top_block.update(basis, value_m=None, status="unresolved", reason="section_unresolved")
        return {"status": "partial", "top": top_block,
                "bottom": {"symbolic": f"abs:{written:+.3f}", "value_m": written, "status": "resolved"}}
    top_value = round(top_value, 4)
    top_block.update(basis, symbolic=f"abs:{top_value:+.3f}", value_m=top_value, status="resolved",
                     offset_mm=round((top_value - level) * 1000.0) if level is not None else None, level_basis="span_note")
    bottom = round(top_value - height / 1000.0, 4) if height else (written if span.level_abs_face == "bottom" else None)
    return {"status": "resolved" if bottom is not None else "partial", "top": top_block,
            "bottom": {"symbolic": "top-h", "offset_mm": -height if height else None, "value_m": bottom,
                       "status": "resolved" if bottom is not None else "unresolved"}}


def _view_issues(skeleton: Any, registration: Any, frame_id: str) -> list[str]:
    issues = []
    if registration.status == "label_conflict":
        issues.append("view_axis_labels_differ_from_frame")
    for level in skeleton.levels:
        for source in level.sources:
            if (source.drawing_id == registration.drawing_id and source.status == "contradicts_view_title"
                    and source.view_key in (None, registration.view_key)):
                issues.append(f"note_level_contradicts_title:{source.written or source.text}")
    return issues


def _relations(span: BeamSpan, edge_owner: Mapping[str, str], component: str) -> tuple[list[dict[str, Any]], list[str]]:
    supported_by = []
    frames_into = []
    for side, end in (("start", span.start_support), ("end", span.end_support)):
        entry: dict[str, Any] = {"end": side, "kind": end.kind, "handles": list(end.handles)}
        if end.kind == "beam":
            owners = sorted({edge_owner[handle] for handle in end.handles if handle in edge_owner} - {component})
            entry["component_ids"] = owners
            frames_into.extend(owners)
        supported_by.append(entry)
    return supported_by, sorted(set(frames_into))


def _source(
    drawing_id: str, formal_number: str, view_key: str, beam: Beam, span: BeamSpan | None,
    fact: Mapping[str, Any] | None,
) -> dict[str, Any]:
    mark = beam.mark_text
    handles: dict[str, Any] = {
        "mark": mark.handle,
        "annotation": [handle for handle, _ in mark.lines],
        "leader": mark.leader_handle,
        "section": list(beam.section_handles),
    }
    if span is not None:
        handles.update({
            "edges": list(span.edge_handles),
            "span_section": list(span.section_handles),
            "level": list(span.level_handles),
            "supports": {"start": list(span.start_support.handles), "end": list(span.end_support.handles)},
        })
    return {
        "drawing_ids": [drawing_id],
        "formal_number": formal_number,
        "view_key": view_key,
        "mark_handle": mark.handle,
        "annotation_text": mark.text,
        "anchor_basis": mark.anchor_basis,
        "handles": handles,
        "facts": [fact["fact_ref"]] if fact and fact.get("fact_ref") else [],
        "tool": BEAM_PLAN_VERSION,
        "card_version": SOURCE_VERSION,
        "verification": VERIFICATION,
    }


# --------------------------------------------------------------------------- ids and helpers


def _component_id(drawing_id: str, view_key: str, beam_key: str, span_index: int | None) -> str:
    raw = f"{drawing_id}|{view_key}|{beam_key}|{'' if span_index is None else span_index}"
    return "beam:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _run_id(drawing_id: str, view_key: str, beam_key: str) -> str:
    return "beam-run:" + hashlib.sha256(f"{drawing_id}|{view_key}|{beam_key}".encode()).hexdigest()[:16]


def _type_id(drawing_id: str, view_key: str, mark: str) -> str:
    return f"beam-type:{drawing_id}:{hashlib.sha256(view_key.encode('utf-8')).hexdigest()[:6]}:{mark}"


def _pingfa_index(items: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], Mapping[str, Any]]:
    found = {}
    for item in items:
        entity = str(item.get("cad_entity") or "")
        drawing = str(item.get("drawing_id") or "")
        handle = entity.rsplit(":", 1)[-1].rsplit("/", 1)[-1].upper()
        if drawing and handle:
            found[(drawing, handle)] = item
    return found


def _get(ctx: Any, name: str) -> Any:
    if isinstance(ctx, Mapping):
        return ctx.get(name)
    return getattr(ctx, name, None)


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


__all__ = ["BeamCards", "SOURCE_VERSION", "cards", "read", "type_cards"]
