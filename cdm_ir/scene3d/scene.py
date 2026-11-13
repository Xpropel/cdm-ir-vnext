"""Cards → 3D_Shower scene package (the existing scene schema and web viewer, unchanged).

One scene object per placed instance card with a drawable vertical range; the ID of the object,
its solid and its building object is the ``component_id`` (joins are by ID equality only).
Geometry is in metres of the unified frame (frame mm / 1000):

- ``point`` plans: ``point_profile_extrusion`` for an axis-aligned rectangle, else
  ``polygon_extrusion`` of the drawn outline;
- ``axis`` plans: ``wall_axis_extrusion`` (axis + ``thickness_m``); a stair flight (a sloped slab)
  is drawn as steps, ``opening_assembly`` with one part per tread (``_flight_steps``), keeping the
  axis and ``thickness_m`` and adding ``stair_flight`` (the two end levels and points);
- ``polygon`` plans: ``slab_extrusion`` (slabs) / ``polygon_extrusion`` (others); a sloped pad
  footing with its top outline is drawn as its plate and the slope in steps, ``opening_assembly``
  (``_sloped_footing``), keeping the plate as the axis and ``thickness_m`` and adding ``footing_slope``.

``solid_type`` per family (``SOLID_TYPES``) picks the viewer layer; ``display`` carries the card:
family, mark, parameters, symbolic and solved vertical ends, source drawings and handles,
verification, relations and issues. An end drawn at its stated bound (unresolved symbol) makes
the object ``degraded`` with ``missing_fields`` naming the end.

Shards: ``project``, ``discipline:structure``, ``storey:<id>`` and their combinations, storeys
from the vertical system (``VerticalSystem.storeys``). The whole-building scopes paint the whole
shard first (``first_paint``), so opening the project shows the complete structure.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from .cards import InstanceCard
from .context import INDICATIVE_BASIS, LANDING_INDICATIVE_BASIS
from .registry import Assembly

INDICATIVE_PREFIX = INDICATIVE_BASIS.split(":", 1)[0] + ":"

EXTRACTOR_ID = "scene3d.assembly"
DISCIPLINE = "structure"
SOLID_TYPES = {
    "column": "column", "wall": "wall_leaf", "wall_column": "column", "slab": "slab", "raft": "raft", "beam": "beam",
    "wall_beam": "beam", "footing": "footing", "sump": "sump", "foundation_beam": "foundation_beam", "stair": "stair",
    "post_pour_strip": "post_pour_strip",
}
FAMILY_LABELS = {
    "column": "柱", "wall": "墙", "wall_column": "墙柱", "wall_beam": "墙梁", "beam": "梁", "slab": "板", "raft": "筏板",
    "footing": "独立基础", "sump": "集水坑", "foundation_beam": "基础梁", "stair": "楼梯", "post_pour_strip": "后浇带",
}
LAYER_GROUPS = {"footing": "基础", "sump": "基础", "foundation_beam": "基础", "stair": "楼梯", "post_pour_strip": "后浇带"}
VERIFICATION_LABELS = {"rule": "规则读取", "model_verified": "模型识别·代码已核对", "model_cross_sheet": "跨图已核对", "lead": "线索"}
# Members of a floor system: they belong to the storey whose level they carry (a beam under the
# 7.750 slab sits in storey 7.750 with that slab, not in the storey its depth hangs into).
FLOOR_FAMILIES = ("slab", "raft", "beam", "wall_beam", "post_pour_strip")
HANDLES_SHOWN = 12
FOOTING_STEP_MM = 200
# How a card issue is shown (docs/scene3d-assembly.md §2.6). ``member``: a problem of this member,
# an assembly issue on it (``display.issues``); ``drawing``: one fact of a drawing or a level that
# all its members share, listed once in ``scene.assembly_issues`` and kept on each member as a
# diagnostic; ``record``: what a reader or a rule did, a diagnostic only (``display.diagnostics``).
# Codes not listed are member problems.
ISSUE_KINDS = {
    "note_level_contradicts_title": "drawing",
    "level_indicative": "drawing",
    "flight_width_not_written": "drawing",
    "flight_side_unresolved": "drawing",
    "landing_thickness_indicative": "drawing",
    "stair_flight_end_on_unlocated_beam": "drawing",
    "beam_top_unresolved": "record",
    "view_axis_labels_differ_from_frame": "record",
    "mark_not_written_on_flight": "record",
    "first_drawn_tread_on_landing_dropped": "record",
    "last_drawn_tread_on_landing_dropped": "record",
    "one_edge_drawn": "record",
    "end_gap_closed": "record",
    "span_count_not_written": "record",
    "landing_drawn_thickness_differs": "record",
    "section_drawn_enlarged": "record",
}

ISSUE_TEXT = {
    "beam_top_unresolved": "梁顶标高未解出",
    "drawn_width_differs_from_section": "平面上两条梁边线的间距与原位标注的截面宽不一致",
    "end_gap_closed": "梁端两条边线都停在支座面前，缺口在限值内，补到支座面",
    "fewer_spans_than_written": "画出的跨数少于集中标注写的跨数",
    "first_drawn_tread_on_landing_dropped": "剖面上第一级踏步线落在平台上，不计入梯段",
    "last_drawn_tread_on_landing_dropped": "剖面上最后一级踏步线落在平台上，不计入梯段",
    "flight_side_unresolved": "梯段在楼梯间里的左右位置图上没有（只有剖面，没有楼梯平面），按上下行各占一半示意",
    "flight_width_not_written": "梯段宽度图上没有注写（只有剖面，没有楼梯平面），按楼梯间宽的一半示意",
    "leader_end_not_on_paired_beam_lines": "集中标注的引线端不在成对的梁边线上，定不出是哪根梁",
    "mark_detail_steps_differ": "梯板编号详图的踏步与剖面上画的不一致，按剖面画",
    "mark_not_written_on_flight": "梯段上没有写梯板编号，取就近的编号",
    "one_edge_drawn": "梁端只有一条边线画到支座面，补到支座面",
    "span_count_not_written": "集中标注没有写跨数，按画出的跨取",
    "span_extent_ambiguous": "集中标注管到哪几跨读不确定，只取标注所在的一跨",
    "view_axis_labels_differ_from_frame": "视图的轴号与项目轴网对不上，按轴距唯一匹配配准（图上轴号不改）",
}


def issue_kind(card: InstanceCard, issue: Mapping[str, Any]) -> str:
    """``member`` | ``drawing`` | ``record`` (``ISSUE_KINDS``), with two settled by the card's
    state after the junction rules: an unresolved level whose end a rule has since solved is a
    record, and so is ``floating`` on a member that is not where its group's chain breaks
    (``root`` False, ``junctions._floating_roots``: the break shows on another member)."""

    code = str(issue.get("code") or "")
    if code == "level_unresolved" and issue.get("end") in ("bottom", "top") and getattr(card, str(issue["end"])).resolved:
        return "record"
    if code == "floating" and issue.get("root") is False:
        return "record"
    return ISSUE_KINDS.get(code, "member")


def issue_detail(issue: Mapping[str, Any]) -> str:
    """The issue's detail; a reader flag carries only its code, which reads from ``ISSUE_TEXT``."""

    code = str(issue.get("code") or "")
    detail = str(issue.get("detail") or "")
    return ISSUE_TEXT.get(code, code) if not detail or detail == code else detail


def assembly_issues(assembly: Assembly, formal_numbers: Mapping[str, str], drawn: set[str]) -> list[dict[str, Any]]:
    """``scene.assembly_issues``: the ``drawing`` issues of the drawn members, one entry per code and
    drawing (members, count, distinct details), then the run's own issues (``assembly.issues``)."""

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for card in assembly.instances.values():
        if card.component_id not in drawn:
            continue
        for issue in card.issues:
            if issue_kind(card, issue) != "drawing":
                continue
            drawing = card.source.drawing_ids[0]
            entry = groups.setdefault((str(issue.get("code")), drawing), {
                "kind": "drawing", "code": issue.get("code"), "drawing_id": drawing,
                "formal_number": formal_numbers.get(drawing, drawing), "details": [], "component_ids": []})
            detail = issue_detail(issue)
            if detail != entry["code"] and detail not in entry["details"] and len(entry["details"]) < 3:
                entry["details"].append(detail)
            if card.component_id not in entry["component_ids"]:
                entry["component_ids"].append(card.component_id)
    out = []
    for (_, _), entry in sorted(groups.items()):
        entry["count"] = len(entry["component_ids"])
        entry["detail"] = f"{entry['formal_number']} {entry['count']} 件：" + ("；".join(entry["details"]) or entry["code"])
        out.append(entry)
    for issue in assembly.issues:
        out.append({"kind": "assembly", **dict(issue)})
    return out


def scene_objects(
    assembly: Assembly, vertical: Any, project_ref: str, *, formal_numbers: Mapping[str, str] | None = None,
    frames: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[list[Any], list[dict[str, Any]]]:
    """``frames``: detached frame → ``{"offset_mm": (dx, dy), "note": …}``; their objects are drawn
    shifted by the display offset and carry the note (``display.placement``, group
    ``group:detached:<frame>``)."""

    from cdm_ir.preview.shower3d_scene import SceneObject

    objects: list[Any] = []
    left_out: list[dict[str, Any]] = []
    frames = frames or {}
    for card in assembly.instances.values():
        if card.plan is None:
            issue = next((item for item in card.issues if str(item.get("code", "")).startswith("plan_")), None)
            left_out.append({"component_id": card.component_id, "family": card.family, "reason": "plan_unplaced",
                             "detail": (issue or {}).get("code", "plan_missing")})
            continue
        z = card.z_range
        if z is None:
            names = [end.symbol.split(":", 1)[1] for end in (card.bottom, card.top) if end.drawable_m is None and not end.symbol.startswith("ref:")]
            detail = " / ".join(dict.fromkeys(names)) or f"{card.bottom.symbol.split(':', 1)[1]} 至 {card.top.symbol.split(':', 1)[1]} 区间为空"
            left_out.append({"component_id": card.component_id, "family": card.family, "reason": "vertical_unresolved",
                             "detail": detail})
            continue
        missing = tuple(name for name, end in (("bottom_elevation", card.bottom), ("top_elevation", card.top)) if not end.resolved)
        status = "degraded" if missing else "evidenced"
        storeys = vertical.storeys_of(z[0], z[1], thin=card.family in FLOOR_FAMILIES)
        detached = frames.get(card.plan.frame_id)
        shown = display(card, assembly, formal_numbers or {})
        groups = tuple(fact for fact in card.source.facts if fact) or (card.component_id,)
        if detached is not None:
            note = str(detached.get("note") or "")
            offset = tuple(detached.get("offset_mm") or (0.0, 0.0))
            shown["label"] = f"[未定位] {shown['label']}"
            shown["placement"] = {"status": "unlocated", "frame_id": card.plan.frame_id, "note": note,
                                  "display_offset_mm": [offset[0], offset[1]], "offset_basis": "display_only"}
            groups = (*groups, f"group:detached:{card.plan.frame_id}")
        objects.append(SceneObject(
            scene_object_id=card.component_id, project_ref=project_ref, discipline=DISCIPLINE, extractor_id=EXTRACTOR_ID,
            solid_id=card.component_id, solid_type=SOLID_TYPES.get(card.family, card.family),
            candidate_group_ids=groups,
            building_object_ids=(card.component_id,), storey_refs=tuple(f"storey:{storey}" for storey in storeys),
            geometry=geometry(card, tuple(detached.get("offset_mm") or (0.0, 0.0)) if detached else None),
            dimensions=(), z_bottom_m=round(z[0], 4), z_top_m=round(z[1], 4),
            geometry_status="evidenced", z_status=status, identity_status="evidenced" if card.mark else "unmarked",
            render_mode="solid", status=status, missing_fields=missing,
            display=shown,
        ))
    return objects, left_out


def geometry(card: InstanceCard, display_offset_mm: Sequence[float] | None = None) -> dict[str, Any]:
    """Frame mm / 1000; a detached frame's objects shifted by ``display_offset_mm`` (display only)."""

    plan = card.plan
    assert plan is not None
    dx, dy = (float(display_offset_mm[0]), float(display_offset_mm[1])) if display_offset_mm else (0.0, 0.0)

    def m(point: Sequence[float] | None) -> list[float]:
        assert point is not None
        return _m((float(point[0]) + dx, float(point[1]) + dy))

    base: dict[str, Any] = {"length_unit": "m", "frame_id": plan.frame_id, "plan_source": "frame_mm/1000"}
    if display_offset_mm:
        base.update({"plan_source": "frame_mm/1000+display_offset", "display_offset_m": [round(dx / 1000.0, 4), round(dy / 1000.0, 4)],
                     "placement": "unlocated"})
    if plan.kind == "axis":
        steps = _flight_steps(card, m)
        if steps is not None:
            return {**base, **steps}
        return {**base, "kind": "wall_axis_extrusion", "axis": {"start": m(plan.start_mm), "end": m(plan.end_mm)},
                "thickness_m": round((plan.width_mm or 0.0) / 1000.0, 4)}
    if plan.kind == "polygon":
        sloped = _sloped_footing(card, m)
        if sloped is not None:
            return {**base, **sloped}
        kind = "slab_extrusion" if card.family == "slab" else "polygon_extrusion"
        return {**base, "kind": kind, "points": [m(point) for point in plan.points_mm]}
    ring = plan.outline_mm
    rect = _axis_rectangle(ring)
    if rect is not None:
        (x0, y0, x1, y1) = rect
        return {**base, "kind": "point_profile_extrusion", "origin": m(((x0 + x1) / 2, (y0 + y1) / 2)),
                "profile": {"shape": "rectangle", "width_m": round((x1 - x0) / 1000.0, 4), "depth_m": round((y1 - y0) / 1000.0, 4)}}
    return {**base, "kind": "polygon_extrusion", "points": [m(point) for point in ring]}


def _flight_steps(card: InstanceCard, m: Any) -> dict[str, Any] | None:
    """A stair flight (a sloped slab: axis from its low end to its high end, the card's bottom and
    top are the two end levels) as one block per tread: tread ``k`` (from 0) spans ``[k, k + 1] /
    treads`` of the axis, the flight's width across, and reaches from ``k - 1`` risers (not below the
    low level) to ``k + 1`` risers above the low level — a stepped band along the slope, one riser
    deep under each tread (the waist is not drawn). A flat end (``section_mm.flat_low`` /
    ``flat_high``, mm along the axis) is one block at that end's level, one riser deep, and the
    treads share the rest; the geometry's ``axis`` is then the stepped run and
    ``stair_flight.low_end`` / ``high_end`` the slab's ends. These are the scene's
    ``opening_assembly`` parts, each with its own height range."""

    plan, z = card.plan, card.z_range
    section = card.params.get("section_mm") if isinstance(card.params.get("section_mm"), Mapping) else {}
    treads = section.get("treads")
    if card.family != "stair" or str(card.params.get("part") or "") != "flight" or z is None \
            or not isinstance(treads, int) or treads < 1 or not plan.width_mm:
        return None
    risers = section.get("risers") if isinstance(section.get("risers"), int) and section["risers"] >= treads else treads + 1
    (x0, y0), (x1, y1) = plan.start_mm, plan.end_mm
    length = math.hypot(x1 - x0, y1 - y0)
    flat_low, flat_high = (float(section.get(key) or 0.0) for key in ("flat_low", "flat_high"))
    if length <= 0.0 or flat_low < 0.0 or flat_high < 0.0 or flat_low + flat_high >= length:
        flat_low = flat_high = 0.0
    ux, uy = ((x1 - x0) / length, (y1 - y0) / length) if length > 0.0 else (0.0, 0.0)
    s0 = (x0 + ux * flat_low, y0 + uy * flat_low)
    s1 = (x1 - ux * flat_high, y1 - uy * flat_high)
    rise = (z[1] - z[0]) / risers
    width = round(float(plan.width_mm) / 1000.0, 4)
    parts = []
    if flat_low:
        parts.append({"role": "stair_flat", "length_unit": "m", "axis": {"start": m(plan.start_mm), "end": m(s0)}, "depth_m": width,
                      "z_bottom_m": round(z[0] - rise, 4), "z_top_m": round(z[0], 4)})
    for k in range(treads):
        a = (s0[0] + (s1[0] - s0[0]) * k / treads, s0[1] + (s1[1] - s0[1]) * k / treads)
        b = (s0[0] + (s1[0] - s0[0]) * (k + 1) / treads, s0[1] + (s1[1] - s0[1]) * (k + 1) / treads)
        parts.append({"role": "stair_step", "length_unit": "m", "axis": {"start": m(a), "end": m(b)}, "depth_m": width,
                      "z_bottom_m": round(z[0] + max(0, k - 1) * rise, 4), "z_top_m": round(z[0] + (k + 1) * rise, 4)})
    if flat_high:
        parts.append({"role": "stair_flat", "length_unit": "m", "axis": {"start": m(s1), "end": m(plan.end_mm)}, "depth_m": width,
                      "z_bottom_m": round(z[1] - rise, 4), "z_top_m": round(z[1], 4)})
    note = "斜板按踏步分段近似：每级一块，踏面在该级标高，块底低两级踢面（梯板腰厚图上未写，不画）"
    if flat_low or flat_high:
        note += "；端部平段按剖面尺寸画成与该端同标高、厚一级踢面的一块"
    return {"kind": "opening_assembly", "axis": {"start": m(s0), "end": m(s1)}, "thickness_m": width,
            "representations": parts,
            "stair_flight": {"approximation": "steps", "treads": treads, "risers": risers, "rise_m": round(rise, 4),
                             "low_end": m(plan.start_mm), "high_end": m(plan.end_mm), "low_m": round(z[0], 4), "high_m": round(z[1], 4),
                             **({"flat_low_m": round(flat_low / 1000.0, 4)} if flat_low else {}),
                             **({"flat_high_m": round(flat_high / 1000.0, 4)} if flat_high else {}),
                             "note": note}}


def _sloped_footing(card: InstanceCard, m: Any) -> dict[str, Any] | None:
    """A sloped pad footing (``section_mm.form == "sloped"``, ``h_mm == [h1, h2]``: a plate ``h1`` high
    over the whole outline, then a slope ``h2`` high up to ``params.top_outline_mm`` round the
    column) as the plate and the slope in ``n`` steps, one per ``FOOTING_STEP_MM`` of ``h2`` (at least
    two): step ``k`` (from 1) has the outline ``k / n`` of the way from the plate's to the top's, so
    the last step is the top outline and ends at the card's top. Axis-aligned outlines only, and the
    card's height must be ``h1 + h2`` (20 mm); otherwise the footing stays one prism."""

    plan, z = card.plan, card.z_range
    section = card.params.get("section_mm") if isinstance(card.params.get("section_mm"), Mapping) else {}
    heights = section.get("h_mm")
    if card.family != "footing" or z is None or str(section.get("form") or "") != "sloped" \
            or not isinstance(heights, (list, tuple)) or len(heights) != 2 \
            or not all(isinstance(h, (int, float)) and h > 0 for h in heights):
        return None
    ring = card.params.get("top_outline_mm")
    plate = _axis_rectangle([tuple(p) for p in plan.points_mm])
    top = _axis_rectangle([tuple(p) for p in ring]) if isinstance(ring, (list, tuple)) else None
    plate_m, slope_m = float(heights[0]) / 1000.0, float(heights[1]) / 1000.0
    if plate is None or top is None or abs(z[1] - z[0] - plate_m - slope_m) > 0.02 \
            or not (plate[0] <= top[0] < top[2] <= plate[2] and plate[1] <= top[1] < top[3] <= plate[3]):
        return None
    steps = max(2, round(heights[1] / FOOTING_STEP_MM))
    rise = (z[1] - z[0] - plate_m) / steps

    def block(rect: Sequence[float], bottom: float, top_m: float, role: str) -> dict[str, Any]:
        x0, y0, x1, y1 = rect
        return {"role": role, "length_unit": "m", "axis": {"start": m((x0, (y0 + y1) / 2)), "end": m((x1, (y0 + y1) / 2))},
                "depth_m": round((y1 - y0) / 1000.0, 4), "z_bottom_m": round(bottom, 4), "z_top_m": round(top_m, 4)}

    parts = [block(plate, z[0], z[0] + plate_m, "footing_plate")]
    for k in range(1, steps + 1):
        rect = [a + (b - a) * k / steps for a, b in zip(plate, top)]
        parts.append(block(rect, z[0] + plate_m + (k - 1) * rise, z[1] if k == steps else z[0] + plate_m + k * rise, "footing_slope_step"))
    corners = ((top[0], top[1]), (top[2], top[1]), (top[2], top[3]), (top[0], top[3]))
    return {"kind": "opening_assembly", "axis": parts[0]["axis"], "thickness_m": parts[0]["depth_m"], "representations": parts,
            "footing_slope": {"approximation": "steps", "plate_m": round(plate_m, 4), "slope_m": round(z[1] - z[0] - plate_m, 4),
                              "steps": steps, "top_outline": [m(p) for p in corners],
                              "note": "坡形独基：底板按外轮廓画 h1 高，坡面按台阶近似，各级轮廓由底板外轮廓线性收到顶面轮廓，末级即顶面轮廓"}}


def display(card: InstanceCard, assembly: Assembly, formal_numbers: Mapping[str, str]) -> dict[str, Any]:
    type_card = assembly.types.get(card.type_id or "")
    family = FAMILY_LABELS.get(card.family, card.family)
    label = " ".join(part for part in (card.mark, family) if part)
    anchor = (card.plan.anchor or {}) if card.plan is not None else {}
    return {
        "label": label or card.component_id,
        "mark": card.mark,
        "family": card.family,
        "family_label": family,
        "component_id": card.component_id,
        "type_id": card.type_id,
        "section": dict(type_card.section) if type_card is not None else None,
        "material": dict(type_card.material) if type_card is not None and type_card.material else None,
        "params": card.params,
        "anchor": anchor.get("text") or anchor.get("grid"),
        "vertical": {"bottom": _end_text(card.bottom), "top": _end_text(card.top)},
        "source": {
            "drawings": [f"{formal_numbers.get(d, d)} ({d})" for d in card.source.drawing_ids],
            "drawing_ids": list(card.source.drawing_ids),
            "view_keys": list(card.source.view_keys),
            "handles": list(card.source.handles[:HANDLES_SHOWN]),
            "handles_total": len(card.source.handles),
            "facts": list(card.source.facts),
            "tool": card.source.tool,
            "verification": card.source.verification,
            "verification_label": VERIFICATION_LABELS.get(card.source.verification, card.source.verification),
            "corroborated_by": [dict(item) for item in card.source.corroborated_by],
        },
        "relations": {kind: list(targets) for kind, targets in card.relations.items() if targets},
        "issues": [f"{item.get('code')}: {issue_detail(item)}" for item in card.issues if issue_kind(card, item) == "member"],
        "diagnostics": [f"{item.get('code')}: {issue_detail(item)}" for item in card.issues if issue_kind(card, item) != "member"],
        "review_findings": [],
        **({"layer_group": LAYER_GROUPS[card.family]} if card.family in LAYER_GROUPS else {}),
        **({"indicative": dict(card.params["indicative"])} if isinstance(card.params.get("indicative"), Mapping) else {}),
        **({"plan_indicative": dict(card.params["plan_indicative"])} if isinstance(card.params.get("plan_indicative"), Mapping) else {}),
    }


def _end_text(end: Any) -> dict[str, Any]:
    out = {"symbol": end.symbol, "status": end.status, "value_m": end.value_m}
    if end.offset_mm:
        out["offset_mm"] = end.offset_mm
    if end.bound_m is not None and str(end.basis).startswith(LANDING_INDICATIVE_BASIS):
        out["drawn_to_m"] = end.bound_m
        out["indicative"] = True
        out["note"] = f"板底未定；示意：按同一剖面平台板详图的板厚画到 {end.bound_m:+.3f}（这块平台剖面没画板底线、没写平台编号，待确认）"
    elif end.bound_m is not None and str(end.basis).startswith(INDICATIVE_PREFIX):
        out["drawn_to_m"] = end.bound_m
        out["indicative"] = True
        out["note"] = f"{end.symbol} 未解；示意：按柱图图名画到 {end.bound_m:+.3f}（板图写的是建筑找坡标高，待确认）"
    elif end.bound_m is not None:
        out["drawn_to_m"] = end.bound_m
        out["note"] = f"{end.symbol} 未解，按图上写明的 {end.bound_m:+.3f} 画到此处"
    if end.basis:
        out["basis"] = end.basis
    return out


def _scoped_issues(issues: Sequence[Mapping[str, Any]] | None, objects: Sequence[Any]) -> list[dict[str, Any]] | None:
    """The scene-level assembly issues of one shard: drawing issues cut down to the shard's members
    (left out when none is in it), the run's own issues kept whole."""

    if issues is None:
        return None
    ids = {item.scene_object_id for item in objects}
    out = []
    for issue in issues:
        members = issue.get("component_ids")
        if members is None:
            out.append(dict(issue))
            continue
        inside = [cid for cid in members if cid in ids]
        if inside:
            out.append({**dict(issue), "component_ids": inside, "count_in_scene": len(inside)})
    return out


def _put_scene_fields(scene_path: Path, data_js_path: Path, findings: Sequence[Mapping[str, Any]] | None,
                      issues: Sequence[Mapping[str, Any]] | None) -> None:
    payload = json.loads(scene_path.read_text(encoding="utf-8"))
    if findings is not None:
        payload["review_findings"] = [dict(item) for item in findings]
    if issues is not None:
        payload["assembly_issues"] = [dict(item) for item in issues]
    scene_path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    data_js_path.write_text("window.CDM_IR_3D_SCENE = " + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + ";\n",
                            encoding="utf-8")


def with_findings(objects: Sequence[Any], per_component: Mapping[str, Sequence[Mapping[str, Any]]]) -> list[Any]:
    """The scene objects with ``display.review_findings`` filled from ``findings.attach``."""

    from dataclasses import replace

    out = []
    for item in objects:
        found = per_component.get(item.scene_object_id)
        out.append(replace(item, display={**item.display, "review_findings": [dict(entry) for entry in found]}) if found else item)
    return out


def _m(point: Sequence[float] | None) -> list[float]:
    assert point is not None
    return [round(float(point[0]) / 1000.0, 4), round(float(point[1]) / 1000.0, 4)]


def _axis_rectangle(ring: Sequence[tuple[float, float]]) -> tuple[float, float, float, float] | None:
    points = list(ring)
    if len(points) == 5 and points[0] == points[-1]:
        points = points[:-1]
    if len(points) != 4:
        return None
    xs = sorted({round(p[0], 3) for p in points})
    ys = sorted({round(p[1], 3) for p in points})
    if len(xs) != 2 or len(ys) != 2:
        return None
    return xs[0], ys[0], xs[1], ys[1]


# ---------------------------------------------------------------------------- package


def write_package(
    objects: Sequence[Any],
    vertical: Any,
    project_ref: str,
    scope_token: str,
    destination: Path,
    *,
    stamp: str,
    cards_payload: Mapping[str, Any],
    generated_at: str | None = None,
    review_findings: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write the scene package for ``scope_token`` under ``destination/3D_Shower``; whole-building
    scopes get every shard. Returns ``{"scene_id", "index_path", "objects", "warnings"}``.

    ``review_findings`` (``findings.attach``) goes into every scene as ``scene.review_findings``
    (added to ``scene.json`` and ``scene.data.js`` after the scene is written; the scene id and
    content hash stay those of the objects)."""

    from cdm_ir.preview.shower3d_scene import SceneRequest, build_scene, write_scene_package
    from cdm_ir.preview.shower3d_scope import compose_scene_scope, parse_scene_scope
    from cdm_ir.preview.shower3d_web import build_shower3d_web

    left_out = left_out_records(cards_payload, project_ref)
    issues = cards_payload.get("assembly_issues")
    parsed = parse_scene_scope(scope_token)
    storeys = vertical.storeys()
    order = [f"storey:{storey.storey_id}" for storey in storeys]
    ranges = {f"storey:{s.storey_id}": (s.low_m, s.high_m if s.high_m is not None else s.low_m + 10.0) for s in storeys}
    used = sorted({ref for item in objects for ref in item.storey_refs}, key=lambda ref: order.index(ref) if ref in order else len(order))
    tokens = [parsed.token]
    if parsed.kind in ("project", "discipline"):
        tokens = ["project", compose_scene_scope("discipline", discipline=DISCIPLINE)]
        tokens += [compose_scene_scope("storey", storey_ref=ref) for ref in used]
        tokens += [compose_scene_scope("discipline_storey", discipline=DISCIPLINE, storey_ref=ref) for ref in used]
    shower_root = destination / "3D_Shower"
    shower_root.mkdir(parents=True, exist_ok=True)
    wanted = None
    warnings: list[str] = []
    for token in tokens:
        request = SceneRequest(project_refs=(project_ref,), scope=token)
        whole = parse_scene_scope(token).kind in ("project", "discipline")
        bundle = build_scene(request, objects, storey_orders={project_ref: order}, storey_z_ranges={project_ref: ranges},
                             inherited_omissions=left_out if whole else ())
        if not bundle.objects and token != parsed.token:
            continue
        package = write_scene_package(bundle, shower_root, input_stamps={project_ref: {"scene3d_input": stamp}}, generated_at=generated_at)
        if review_findings is not None or issues is not None:
            _put_scene_fields(package.scene_path, package.data_js_path, review_findings, _scoped_issues(issues, bundle.objects))
        if token == parsed.token:
            wanted = bundle
    if wanted is None:
        raise RuntimeError(f"scope {scope_token} produced no scene")
    if not wanted.objects:
        warnings.append(f"scope_empty:{scope_token}；可用楼层：{', '.join(used) or '无'}")
    web = build_shower3d_web(shower_root, default_scene_id=wanted.scene_id, generated_at=generated_at,
                             facet_storeys=used or None, facet_disciplines=[DISCIPLINE])
    _paint_whole(web.manifest_path, web.manifest_data_path)
    (shower_root / "scene3d_cards.json").write_text(json.dumps(cards_payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    (shower_root / "input_stamp.json").write_text(json.dumps({"input_stamp": stamp}, sort_keys=True) + "\n", encoding="utf-8")
    return {"scene_id": wanted.scene_id, "index_path": web.index_path, "objects": len(wanted.objects), "warnings": warnings}


LEFT_OUT_TEXT = {
    "plan_view_other_frame": "图在附属轴网，未放进主轴网",
    "plan_view_own_frame": "视图自成轴网，未配到主轴网",
    "plan_view_unregistered": "视图未配准",
    "plan_view_label_conflict": "视图轴号冲突，未配准",
    "plan_view_unknown": "找不到所在视图",
    "plan_spans_patches": "跨断开线",
    "plan_outside_patches": "不在已配准视图内",
    "plan_strip_over_opening": "后浇带落在本层洞口区内（同图标为洞口），带下没有板，不画",
}


def left_out_records(cards_payload: Mapping[str, Any], project_ref: str) -> list[Any]:
    """Cards the scene could not draw, one viewer omission per family, reason and cause, so the
    whole-building scenes say what is missing instead of looking complete."""

    from cdm_ir.preview.shower3d_scene import OmissionRecord

    cards = {card.get("component_id"): card for card in cards_payload.get("instances") or ()}
    groups: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for entry in cards_payload.get("left_out") or ():
        key = (str(entry.get("family") or ""), str(entry.get("reason") or ""), str(entry.get("detail") or ""))
        groups.setdefault(key, []).append(cards.get(entry.get("component_id")) or {})
    records = []
    for (family, reason, detail), members in sorted(groups.items()):
        formals = sorted({str((card.get("params") or {}).get("formal_number") or "") for card in members} - {""})
        marks = sorted({str(card.get("mark") or "") for card in members} - {""})
        shown = "、".join(marks[:6]) + ("…" if len(marks) > 6 else "")
        cause = LEFT_OUT_TEXT.get(detail, f"标高未定：{detail}" if reason == "vertical_unresolved" else detail)
        text = f"{FAMILY_LABELS.get(family, family)} {len(members)} 件 · {'、'.join(formals) or '—'} · {cause}" + (f" · {shown}" if shown else "")
        records.append(OmissionRecord(reason=f"{family}:{reason}", project_ref=project_ref, detail=text))
    for frame_id, info in sorted((cards_payload.get("detached_frames") or {}).items()):
        offset = info.get("offset_mm") or (0.0, 0.0)
        text = (f"{'、'.join(info.get('formal_numbers') or ()) or frame_id} 自成轴网的子模型 {info.get('objects', 0)} 件 · {info.get('note') or ''}"
                f" · 显示时整体平移 ({offset[0] / 1000.0:+.1f} m, {offset[1] / 1000.0:+.1f} m)，平移量仅供显示，不是定位")
        records.append(OmissionRecord(reason="frame:detached", project_ref=project_ref, detail=text))
    return records


def _paint_whole(manifest_path: Path, data_path: Path) -> None:
    """Whole-building scopes paint their whole shard first instead of the lowest storey."""

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    index = manifest.get("shard_index") or {}
    scopes = {str(item.get("scope") or "") for item in manifest.get("scenes") or ()}
    first = index.setdefault("first_paint", {})
    for scope in ("project", f"discipline:{DISCIPLINE}"):
        if scope in scopes:
            first[scope] = [scope]
    stable = {key: manifest[key] for key in ("schema_id", "schema_version", "viewer_version", "default_scene_id", "facets", "shard_index", "scenes", "assets", "entrypoint") if key in manifest}
    manifest["content_hash"] = hashlib.sha256(json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    data_path.write_text("window.CDM_IR_3D_MANIFEST = " + json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + ";\n", encoding="utf-8")
