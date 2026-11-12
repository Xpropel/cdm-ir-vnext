"""Post-pour strip cards (``family = "post_pour_strip"``, one per strip and plan view).

``cards(ctx) -> list[dict]``, ``type_cards(ctx) -> list[dict]`` (one per width and view),
``read(ctx) -> StripCards``. ``ctx`` as for ``foundations.read`` (``sheet_port`` required;
``skeleton``, ``frame_id``, ``drawing_ids`` optional).

Plan: ``readers.post_pour_strip`` (band between its two drawn ends, width from the drawing and its
dimension), mapped to the unified frame through the view's registration. Vertical: the strip
takes the host slab's top and thickness — on a slab plan the view's default slab top
(``read_slab_notes``; else the view's title level as the skeleton resolves it) and default
thickness; on a foundation plan the raft it lies in. ``part_of`` names the floor as
``floor:<level_id>`` (the skeleton's level of the host plan); a strip in a raft is ``part_of`` the
raft (``raft:<drawing_id>:<mark>``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers import SheetNotFound, load_sheet, project_unit_factor, split_sheet
from cdm_ir.disciplines.structure.extractors.readers.post_pour_strip import (
    POST_POUR_STRIP_VERSION,
    PostPourStrip,
    PostPourStripPlan,
    read_post_pour_strips,
)
from cdm_ir.disciplines.structure.extractors.readers.slab_notes import read_slab_notes
from cdm_ir.scene3d.sources import foundations
from cdm_ir.scene3d.sources.foundations import MAIN_FRAME, Placement, placement

SOURCE_VERSION = "scene3d.post_pour_strips/1"
FAMILY = "post_pour_strip"
VERIFICATION = "rule"
PLAN_VIEW_TYPES = frozenset({"slab_plan", "beam_plan", "foundation_plan", "slab_beam_plan"})
OPENING_SHARE = 0.5


@dataclass(frozen=True)
class StripCards:
    instances: tuple[dict[str, Any], ...]
    types: tuple[dict[str, Any], ...]
    views: tuple[dict[str, Any], ...]


def cards(ctx: Any) -> list[dict[str, Any]]:
    """With the ``AssemblyContext``: type and instance cards of ``cards.py`` (``_convert.convert``; the
    ``floor:<level_id>`` it names stays in ``params.reader_relations``, the junction rules make the
    strip ``part_of`` the slabs of that floor it lies in); otherwise the reader-style dicts."""

    from ._convert import convert, is_assembly_context, reader_context

    if not is_assembly_context(ctx):
        return list(read(ctx).instances)
    if ctx.port is None:
        return []
    built = ctx.memo("post_pour_strips.read", lambda: read(reader_context(ctx)))
    return over_openings(convert(built.instances, built.types, ctx, external=foundations.raft_references(ctx)), ctx)


def over_openings(cards: list[dict[str, Any]], ctx: Any) -> list[dict[str, Any]]:
    """A strip whose band lies for ``OPENING_SHARE`` or more in openings of its own drawing (panels
    the slab reader classifies ``void``: a hole outline, ``h=0``, …) has no slab to cut on that
    floor: it is not drawn (plan None, issue ``plan_strip_over_opening`` naming the opening)."""

    from ..context import Unplaced
    from ..junctions import _area, _overlap_area

    strips = [card for card in cards if card.get("card") == "instance" and card.get("family") == FAMILY
              and (card.get("plan") or {}).get("kind") == "polygon"]
    if not strips or not hasattr(ctx, "slabs"):
        return cards
    drawings = {card["source"]["drawing_ids"][0] for card in strips}
    voids: dict[str, list[tuple[list[tuple[float, float]], Mapping[str, Any]]]] = {}
    for fact in ctx.slabs().panels:
        value = fact.value
        drawing = str(value.get("drawing_id") or fact.drawing_id)
        if drawing not in drawings or (value.get("classification") or {}).get("value") != "void":
            continue
        outline = [(float(x), float(y)) for x, y in (value.get("geometry") or {}).get("outline") or ()]
        try:
            ring, _located = ctx.locate_ring(drawing, value.get("view_key"), outline)
        except Unplaced:
            continue
        voids.setdefault(drawing, []).append(([(float(x), float(y)) for x, y in ring], value))
    for card in strips:
        ring = [(float(x), float(y)) for x, y in card["plan"]["points_mm"]]
        area = abs(_area(ring))
        hits = [(share, value) for void, value in voids.get(card["source"]["drawing_ids"][0], ())
                if (share := _overlap_area(void, ring)) > 0]
        covered = sum(share for share, _ in hits)
        if area <= 0 or covered < OPENING_SHARE * area:
            continue
        main = max(hits, key=lambda hit: hit[0])[1]
        classification = main.get("classification") or {}
        cues = "、".join(classification.get("void_reasons") or classification.get("cues") or ()) or "void"
        card["plan"] = None
        card["issues"].append({"code": "plan_strip_over_opening",
                               "detail": f"带的 {min(covered / area, 1.0):.0%} 落在本图洞口区 {main.get('panel_key')}（{cues}）内，该层此处没有板"})
    return cards


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return list(read(ctx).types)


def read(ctx: Any) -> StripCards:
    port = foundations._get(ctx, "sheet_port")
    if port is None:
        raise ValueError("ctx.sheet_port is required")
    skeleton = foundations._skeleton(ctx, port)
    frame_id = foundations._get(ctx, "frame_id") or MAIN_FRAME
    wanted = {str(item) for item in (foundations._get(ctx, "drawing_ids") or ())}
    rafts: Sequence[foundations.RaftFact] | None = None
    instances: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    views: list[dict[str, Any]] = []
    for registration in skeleton.registrations:
        if registration.view_type not in PLAN_VIEW_TYPES:
            continue
        if wanted and registration.drawing_id not in wanted and registration.formal_number not in wanted:
            continue
        try:
            sheet = load_sheet(port, registration.drawing_id)
        except SheetNotFound:
            continue
        view = next((item for item in split_sheet(sheet).views if item.key == registration.view_key), None)
        if view is None:
            continue
        unit = registration.unit if registration.unit is not None and registration.unit.proven else project_unit_factor(port, view)
        plan = read_post_pour_strips(view, unit=unit)
        if plan.status == "no_strip_labels":
            continue
        place, reason = placement(skeleton, registration, frame_id)
        if registration.view_type == "foundation_plan" and rafts is None:
            rafts = foundations.read({"sheet_port": port, "skeleton": skeleton, "frame_id": frame_id}).rafts
        host = _slab_host(view, registration) if registration.view_type != "foundation_plan" else None
        built = [_card(plan, strip, registration, sheet.formal_number, place, reason, host, rafts or ()) for strip in plan.strips]
        instances.extend(built)
        for card in built:
            type_id = card["type_id"]
            entry = types.setdefault(type_id, {
                "type_id": type_id, "family": FAMILY, "mark": None,
                "section": {"width_mm": card["plan"]["width_mm"], "thickness_mm": card["vertical"].get("thickness_mm")},
                "material": {"status": "unresolved", "reason": "per_general_notes_detail_not_read"},
                "instances": 0,
                "source": {"drawing_ids": [registration.drawing_id], "formal_number": sheet.formal_number,
                           "view_key": registration.view_key, "handles": [], "tool": POST_POUR_STRIP_VERSION,
                           "card_version": SOURCE_VERSION, "verification": VERIFICATION},
            })
            entry["instances"] += 1
            entry["source"]["handles"].extend(card["source"]["handles"]["labels"])
        views.append({"drawing_id": registration.drawing_id, "formal_number": sheet.formal_number, "view_key": registration.view_key,
                      "status": plan.status, "strips": len(plan.strips),
                      "labels": [{"handle": label.handle, "status": label.status, "reason": label.reason} for label in plan.labels]})
    return StripCards(tuple(instances), tuple(types.values()), tuple(views))


def _slab_host(view: Any, registration: Any) -> dict[str, Any]:
    field = read_slab_notes(view)
    host: dict[str, Any] = {}
    level = registration.level
    end = level.ends[0] if level.kind == "single" and level.ends else None
    if field.default_top_elevation is not None and field.default_top_elevation.value is not None:
        host["top"] = {"symbolic": f"elevation:{field.default_top_elevation.value:+.3f}", "value_m": field.default_top_elevation.value,
                       "basis": "slab_note_default_top", "handles": list(field.default_top_elevation.handles)}
    elif end is not None and end.value_m is not None:
        host["top"] = {"symbolic": f"level:{end.written or end.level_id}", "value_m": end.value_m,
                       "basis": f"view_title_level:{end.status}", "handles": list(level.title_handles)}
    if field.default_thickness is not None and field.default_thickness.value is not None:
        host["thickness"] = {"value_mm": field.default_thickness.value, "basis": "slab_note_default_thickness",
                             "handles": list(field.default_thickness.handles)}
    host["level_id"] = end.level_id if end is not None else None
    return host


def _card(
    plan: PostPourStripPlan, strip: PostPourStrip, registration: Any, formal_number: str, place: Placement | None,
    reason: str | None, host: Mapping[str, Any] | None, rafts: Sequence[foundations.RaftFact],
) -> dict[str, Any]:
    drawing_id, view_key = registration.drawing_id, registration.view_key
    issues = list(strip.issues)
    block: dict[str, Any] = {
        "kind": "polygon", "width_mm": strip.width_mm, "width_basis": strip.width_basis, "length_mm": strip.length_mm,
        "extent_basis": strip.extent_basis,
        "drawing_units": {"start": list(strip.start), "end": list(strip.end), "corners": [list(item) for item in strip.corners]},
    }
    raft = None
    if place is None:
        block.update({"status": "unlocated", "reason": reason})
        issues.append("view_not_located")
    else:
        outline = place.polygon(strip.corners)
        start, end = place.point(*strip.start), place.point(*strip.end)
        if outline is None or start is None or end is None:
            block.update({"status": "unlocated", "reason": "strip_outside_registered_patch"})
            issues.append("strip_outside_registered_patch")
        else:
            middle = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
            block.update({"status": "located", "frame_id": place.frame_id, "outline_mm": outline,
                          "start_mm": [round(start[0], 1), round(start[1], 1)], "end_mm": [round(end[0], 1), round(end[1], 1)],
                          "anchor": place.anchor(*middle)})
            if host is None:
                raft = foundations._host_raft(rafts, *middle)
    vertical, part_of = _vertical(host, raft, issues)
    return {
        "component_id": "post_pour_strip:" + hashlib.sha256(f"{drawing_id}|{view_key}|{strip.key}".encode()).hexdigest()[:16],
        "family": FAMILY,
        "mark": None,
        "kind": strip.kind,
        "type_id": f"post-pour-strip-type:{drawing_id}:{hashlib.sha256(view_key.encode()).hexdigest()[:6]}:{strip.width_mm:g}",
        "plan": block,
        "vertical": vertical,
        "section_mm": {"width": strip.width_mm, "thickness": vertical.get("thickness_mm")},
        "relations": {"supported_by": [], "frames_into": [], "hosted_by": [], "part_of": part_of},
        "source": {
            "drawing_ids": [drawing_id], "formal_number": formal_number, "view_key": view_key,
            "mark_handle": strip.ends[0].label_handle, "annotation_text": strip.ends[0].label_text, "anchor_basis": "leader_end",
            "handles": {"labels": [end.label_handle for end in strip.ends],
                        "leaders": [list(end.leader_handles) for end in strip.ends],
                        "edges": [list(end.edge_handles) for end in strip.ends],
                        "width": sorted({handle for end in strip.ends for handle in end.width_handles})},
            "facts": [], "tool": POST_POUR_STRIP_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION,
        },
        "issues": sorted(set(issues)),
    }


def _vertical(host: Mapping[str, Any] | None, raft: foundations.RaftFact | None, issues: list[str]) -> tuple[dict[str, Any], list[str]]:
    if host is None:
        if raft is None or raft.top_m is None or raft.thickness_mm is None:
            issues.append("host_raft_unresolved")
            return {"status": "unresolved", "reason": "host_raft_unresolved"}, []
        top = {"symbolic": f"{raft.component_id}.top", "value_m": raft.top_m, "status": "resolved", "basis": "host_raft_top",
               "handles": list(raft.basis["top"]["handles"])}
        bottom = {"symbolic": f"{raft.component_id}.bottom", "value_m": raft.bottom_m, "status": "resolved", "basis": "host_raft_bottom",
                  "handles": list(raft.basis["bottom"]["handles"])}
        return {"status": "resolved", "top": top, "bottom": bottom, "thickness_mm": raft.thickness_mm}, [raft.component_id]
    part_of = [f"floor:{host['level_id']}"] if host.get("level_id") else []
    top = host.get("top")
    thickness = host.get("thickness")
    if top is None:
        issues.append("host_slab_top_unresolved")
        return {"status": "unresolved", "reason": "host_slab_top_unresolved",
                "thickness_mm": thickness["value_mm"] if thickness else None}, part_of
    top_block = {**top, "status": "resolved"}
    if thickness is None:
        issues.append("host_slab_thickness_unresolved")
        return {"status": "partial", "top": top_block,
                "bottom": {"symbolic": "top-t", "value_m": None, "status": "unresolved", "reason": "host_slab_thickness_unresolved"}}, part_of
    bottom = {"symbolic": "top-t", "offset_mm": -thickness["value_mm"], "value_m": round(top["value_m"] - thickness["value_mm"] / 1000.0, 4),
              "status": "resolved", "basis": thickness["basis"], "handles": thickness["handles"]}
    return {"status": "resolved", "top": top_block, "bottom": bottom, "thickness_mm": thickness["value_mm"]}, part_of


__all__ = ["FAMILY", "SOURCE_VERSION", "StripCards", "cards", "read", "type_cards"]
