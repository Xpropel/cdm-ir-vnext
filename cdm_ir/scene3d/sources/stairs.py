"""Stair cards (``family = "stair"``): one card per flight per stair (``part = "flight"``) and one per
landing (``part = "landing"``), all ``part_of`` the stair ``stair-assembly:<drawing_id>:<number>``.

``cards(ctx) -> list[dict]``, ``type_cards(ctx) -> list[dict]`` (one per flight mark and section view),
``read(ctx) -> StairCards``. ``ctx`` as for ``foundations.read`` (``sheet_port`` required;
``skeleton``, ``frame_id``, ``drawing_ids`` optional — the latter limits the section sheets read).

* Sections: views whose title names stairs (``楼梯1、3结构布置图``), read by
  ``readers.stair_section`` (scale proven by level marks and by the section's labelled axes; flights
  checked against the written ``r×n=H`` and ``t×m=L``). The axes give the position along the flights.
  A flight's mark is checked against the flight details on the same sheet; the drawn steps stay,
  a differing detail is an issue on the card and counted on the type card.
* Plan region: every registered plan's stairwell (``楼梯N`` in a crossed box), mapped to the frame;
  the most frequent box per stair. Landings span it across; a flight's side within it and its
  width are not in the structural drawings (sections and details only, no stair plan):
  ``side`` and ``width_mm`` stay unresolved (``flight_side_unresolved``,
  ``flight_width_not_written``). The flights are drawn indicatively (``plan_indicative``, basis
  ``indicative:double_run_halves``): flights rising one way along the stairwell take its lower half
  across, flights rising the other way the upper half (the two runs of a double-run stair lie side
  by side; which side is which is not drawn), no stair well (its width is not written either:
  ``well_status = "not_written"``).
* Along: the section's run, extended by a flat end the section dimensions (``flat_low_mm`` /
  ``flat_high_mm``, e.g. TB2's 540 from the stair beam to its first riser).
* Vertical: levels from the section's level scale (``elevation:<value>``); a landing's bottom is its
  top less its slab thickness: written in the landing's detail (by its mark in the section), else
  drawn. A landing with neither (no mark by it, no bottom line drawn) keeps its bottom unresolved;
  when every landing of the same section whose thickness a landing detail writes has one and the
  same thickness, the landing is drawn indicatively to its top less that thickness (``bound_m``,
  basis ``LANDING_INDICATIVE_BASIS``, ``params.indicative``, issue ``landing_thickness_indicative``).
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers import SheetNotFound, load_sheet, split_sheet
from cdm_ir.disciplines.structure.extractors.readers.stair_section import (
    STAIR_SECTION_VERSION,
    Flight,
    FlightDetail,
    Landing,
    LandingDetail,
    StairSection,
    mark_landings,
    read_flight_details,
    read_landing_details,
    read_stair_regions,
    read_stair_section,
    stairs_in_title,
    view_title,
)
from cdm_ir.scene3d.context import LANDING_INDICATIVE_BASIS
from cdm_ir.scene3d.sources import foundations
from cdm_ir.scene3d.sources.foundations import MAIN_FRAME

SOURCE_VERSION = "scene3d.stairs/3"
PLAN_INDICATIVE = {
    "label": "梯段宽与左右位置图上没写（结构图只有楼梯剖面与详图，没有楼梯平面），按双跑楼梯示意：上行方向相反的两跑各占梯间一半，"
             "哪一跑在哪一侧、梯井宽待确认",
    "basis": "indicative:double_run_halves",
    "well_mm": None,
    "well_status": "not_written",
}
FAMILY = "stair"
VERIFICATION = "rule"
SECTION_STATUSES = frozenset({"proven"})
FLIGHT_REPRESENTATION = {
    "shape": "sloped_slab", "plan": "axis_low_end_to_high_end", "levels": "bottom_at_low_end_top_at_high_end",
    "scene": "steps", "note": "梯段是斜板：平面取低端→高端的中线与画出的楼梯间宽，竖向取两端标高；场景按踏步分段成台阶状实体近似"
                              "（每级一块：该级踏步×画宽，高一级踢面），梯板厚图上未写",
}


@dataclass(frozen=True)
class StairCards:
    instances: tuple[dict[str, Any], ...]
    types: tuple[dict[str, Any], ...]
    sections: tuple[dict[str, Any], ...]
    regions: Mapping[str, Mapping[str, Any]]


def cards(ctx: Any) -> list[dict[str, Any]]:
    """With the ``AssemblyContext``: type and instance cards of ``cards.py`` (``_convert.convert``; a
    flight becomes an ``axis`` plan from its low end to its high end, as wide as the stairwell it is
    drawn across, with its two end levels; a landing a ``polygon``); otherwise the reader-style dicts."""

    from ._convert import convert, is_assembly_context, reader_context

    if not is_assembly_context(ctx):
        return list(read(ctx).instances)
    if ctx.port is None:
        return []
    built = ctx.memo("stairs.read", lambda: read(reader_context(ctx)))
    return convert(built.instances, built.types, ctx)


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return list(read(ctx).types)


def read(ctx: Any) -> StairCards:
    port = foundations._get(ctx, "sheet_port")
    if port is None:
        raise ValueError("ctx.sheet_port is required")
    skeleton = foundations._skeleton(ctx, port)
    frame_id = foundations._get(ctx, "frame_id") or MAIN_FRAME
    wanted = {str(item) for item in (foundations._get(ctx, "drawing_ids") or ())}
    frame = skeleton.frame(frame_id)
    axes = {"x": {axis.label: axis.coord_mm for axis in frame.axes_x if axis.label},
            "y": {axis.label: axis.coord_mm for axis in frame.axes_y if axis.label}}
    regions = stair_regions(port, skeleton, frame_id)
    instances: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    sections: list[dict[str, Any]] = []
    for drawing_id in foundations._drawing_ids(port):
        try:
            sheet = load_sheet(port, drawing_id)
        except SheetNotFound:
            continue
        if wanted and sheet.drawing_id not in wanted and sheet.formal_number not in wanted:
            continue
        views = split_sheet(sheet).views
        sections_here = [view for view in views if stairs_in_title(view_title(view))]
        details = read_flight_details(views) if sections_here else {}
        landing_details = read_landing_details(views) if sections_here else {}
        for view in sections_here:
            along, section = "x", read_stair_section(view, frame_axes=axes["x"], details=details)
            if len(section.axes) < 2:
                along, section = "y", read_stair_section(view, frame_axes=axes["y"], details=details)
            section = mark_landings(section, view, landing_details)
            row = {"drawing_id": sheet.drawing_id, "formal_number": sheet.formal_number, "view_key": view.key,
                   "status": section.status, "mm_per_unit": section.mm_per_unit, "scale_basis": list(section.scale_basis),
                   "stairs": list(section.stairs), "along": along, "flights": len(section.flights), "landings": len(section.landings),
                   "flights_verified": sum("risers_written" in flight.verified for flight in section.flights), "issues": list(section.issues)}
            sections.append(row)
            if section.status not in SECTION_STATUSES:
                continue
            for number in section.stairs:
                built = _stair_cards(section, sheet.formal_number, number, along, regions.get(number), frame_id)
                instances.extend(built)
            for card in _types(section, sheet.formal_number):
                types[card["type_id"]] = card
    return StairCards(tuple(instances), tuple(types.values()), tuple(sections), regions)


def stair_regions(port: Any, skeleton: Any, frame_id: str) -> dict[str, dict[str, Any]]:
    """Per stair number: the most frequent stairwell box over the registered plans, in the frame."""

    seen: dict[str, list[tuple[tuple[float, float, float, float], str, str, tuple[str, ...]]]] = {}
    for registration in skeleton.registrations:
        if not registration.registered:
            continue
        place, _ = foundations.placement(skeleton, registration, frame_id)
        if place is None:
            continue
        try:
            sheet = load_sheet(port, registration.drawing_id)
        except SheetNotFound:
            continue
        view = next((item for item in split_sheet(sheet).views if item.key == registration.view_key), None)
        if view is None:
            continue
        for region in read_stair_regions(view):
            a, b = place.point(region.box[0], region.box[1]), place.point(region.box[2], region.box[3])
            if a is None or b is None or a[2] != b[2]:
                continue
            box = (round(min(a[0], b[0]), -1), round(min(a[1], b[1]), -1), round(max(a[0], b[0]), -1), round(max(a[1], b[1]), -1))
            seen.setdefault(region.number, []).append((box, sheet.formal_number, region.label_handle, region.diagonal_handles))
    found = {}
    for number, boxes in seen.items():
        counts = Counter(item[0] for item in boxes)
        box, count = counts.most_common(1)[0]
        found[number] = {"box_mm": list(box), "plans": len(boxes), "agreeing": count,
                         "sources": [{"formal_number": item[1], "label": item[2], "diagonals": list(item[3]), "box_mm": list(item[0])}
                                     for item in boxes]}
    return found


def _stair_cards(
    section: StairSection, formal_number: str, number: str, along: str, region: Mapping[str, Any] | None, frame_id: str,
) -> list[dict[str, Any]]:
    assembly = f"stair-assembly:{section.drawing_id}:{number}"
    built = []
    for flight in section.flights:
        built.append(_flight_card(section, formal_number, number, along, region, frame_id, flight, assembly))
    usual = _usual_landing(section)
    for landing in _merged_landings(section.landings):
        built.append(_landing_card(section, formal_number, number, along, region, frame_id, landing, assembly, usual))
    return built


def _usual_landing(section: StairSection) -> LandingDetail | None:
    """The one thickness every landing of the section whose thickness a landing detail writes has
    (as a detail carrying all their marks and handles), or None when there is none or more than one."""

    written = [landing.detail for landing in section.landings if landing.thickness_basis == "written_detail" and landing.detail is not None]
    if not written or len({detail.thickness_mm for detail in written}) != 1:
        return None
    marks = tuple(dict.fromkeys(mark for detail in written for mark in detail.marks))
    handles = tuple(dict.fromkeys(handle for detail in written for handle in detail.handles))
    return LandingDetail(marks, written[0].view_key, written[0].thickness_mm, None, handles)


def _rect(along: str, low: float, high: float, across: Sequence[float]) -> list[list[float]]:
    if along == "x":
        return [[low, across[0]], [high, across[0]], [high, across[1]], [low, across[1]]]
    return [[across[0], low], [across[0], high], [across[1], high], [across[1], low]]


def _across(along: str, region: Mapping[str, Any]) -> list[float]:
    box = region["box_mm"]
    return [box[1], box[3]] if along == "x" else [box[0], box[2]]


def _point(along: str, value: float, across: float) -> list[float]:
    return [round(value, 1), round(across, 1)] if along == "x" else [round(across, 1), round(value, 1)]


def _flight_card(
    section: StairSection, formal_number: str, number: str, along: str, region: Mapping[str, Any] | None, frame_id: str,
    flight: Flight, assembly: str,
) -> dict[str, Any]:
    issues = list(flight.issues) + ["flight_width_not_written"]
    block: dict[str, Any] = {"kind": "flight", "along": along, "ascending": flight.ascending.replace("x", along),
                             "run_mm": flight.run_mm, "width_mm": None, "width_status": "not_written", "side": "unresolved",
                             "drawing_units": {"x_range": list(flight.x_range), "y_range": list(flight.y_range)}}
    indicative = None
    if flight.frame_range_mm is None:
        block.update({"status": "unlocated", "reason": "section_axes_not_in_frame"})
    elif region is None:
        block.update({"status": "partial", "reason": "stair_region_not_found", "frame_id": frame_id,
                      "along_range_mm": list(flight.frame_range_mm)})
        issues.append("stair_region_not_found")
    else:
        well = _across(along, region)
        middle = (well[0] + well[1]) / 2.0
        rising = 1.0 if flight.frame_range_mm[1] >= flight.frame_range_mm[0] else -1.0
        across = [well[0], middle] if rising > 0 else [middle, well[1]]
        centre = (across[0] + across[1]) / 2.0
        start = flight.frame_range_mm[0] - rising * (flight.flat_low_mm or 0.0)
        end = flight.frame_range_mm[1] + rising * (flight.flat_high_mm or 0.0)
        low, high = sorted((start, end))
        block.update({"status": "located", "frame_id": frame_id, "along_range_mm": [round(start, 1), round(end, 1)],
                      "across_range_mm": [round(across[0], 1), round(across[1], 1)], "start_mm": _point(along, start, centre),
                      "end_mm": _point(along, end, centre), "outline_mm": _rect(along, low, high, across),
                      "outline_basis": "flight_run_with_flat_ends_indicative_half_of_stair_region"})
        issues.append("flight_side_unresolved")
        indicative = {**PLAN_INDICATIVE, "side": "lower" if rising > 0 else "upper", "width_mm": round(across[1] - across[0], 1),
                      "stairwell_across_mm": list(well), "evidence": [{"drawing_id": section.drawing_id,
                                                                       "handles": list(flight.handles[:4])}]}
        outside = low < region["box_mm"][0 if along == "x" else 1] - foundations.EDGE_TOL_MM or \
            high > region["box_mm"][2 if along == "x" else 3] + foundations.EDGE_TOL_MM
        if outside:
            issues.append("flight_outside_stair_region")
    return {
        "component_id": "stair:" + _sha(f"{section.drawing_id}|{section.view_key}|{number}|flight|{flight.index}"),
        "family": FAMILY,
        "part": "flight",
        "stair": f"楼梯{number}",
        "mark": flight.mark,
        "type_id": _type_id(section, flight.mark or "unmarked"),
        "plan": block,
        "vertical": {
            "status": "resolved" if flight.bottom_m is not None and flight.top_m is not None else "unresolved",
            "bottom": _level_end(flight.bottom_m), "top": _level_end(flight.top_m),
        },
        "section_mm": {"treads": flight.treads, "tread": flight.tread_mm, "risers": flight.risers, "riser": flight.riser_mm,
                       "run": flight.run_mm, "rise": flight.rise_mm, "width": None,
                       **({"flat_low": flight.flat_low_mm} if flight.flat_low_mm else {}),
                       **({"flat_high": flight.flat_high_mm} if flight.flat_high_mm else {})},
        "representation": FLIGHT_REPRESENTATION,
        **({"plan_indicative": indicative} if indicative else {}),
        **({"end_beams": {"low": flight.low_beam, "high": flight.high_beam}} if flight.low_beam or flight.high_beam else {}),
        "relations": {"supported_by": [], "frames_into": [], "hosted_by": [], "part_of": [assembly]},
        "source": {
            "drawing_ids": [section.drawing_id], "formal_number": formal_number, "view_key": section.view_key,
            "mark_handle": flight.mark_handle, "mark_basis": flight.mark_basis, "detail": _detail(flight.detail),
            "annotation_text": _written(flight.written_risers), "anchor_basis": "section_axes",
            "handles": {"steps": list(flight.handles), "risers_text": _handle(flight.written_risers),
                        "treads_text": _handle(flight.written_treads), "mark": flight.mark_handle,
                        "flat_dimensions": list(flight.flat_handles),
                        "region": [item["label"] for item in (region or {}).get("sources", [])][:1]},
            "verified": list(flight.verified), "facts": [], "tool": STAIR_SECTION_VERSION, "card_version": SOURCE_VERSION,
            "verification": VERIFICATION,
        },
        "issues": sorted(set(issues)),
    }


def _merged_landings(landings: Sequence[Landing]) -> list[Landing]:
    """Lines of one landing drawn twice (front and back flights) become one landing per level and side."""

    merged: list[Landing] = []
    for landing in sorted(landings, key=lambda item: (item.level_m or 0.0, item.x_range[0])):
        for index, kept in enumerate(merged):
            same_level = kept.level_m is not None and landing.level_m is not None and abs(kept.level_m - landing.level_m) <= 0.02
            if same_level and min(kept.x_range[1], landing.x_range[1]) - max(kept.x_range[0], landing.x_range[0]) > 0.0:
                frames = [item for item in (kept.frame_range_mm, landing.frame_range_mm) if item]
                first = kept if kept.thickness_mm is not None or landing.thickness_mm is None else landing
                drawn = kept.drawn_thickness_mm if kept.drawn_thickness_mm is not None else landing.drawn_thickness_mm
                merged[index] = replace(
                    first, index=kept.index, x_range=(min(kept.x_range[0], landing.x_range[0]), max(kept.x_range[1], landing.x_range[1])),
                    y=kept.y, level_m=kept.level_m, drawn_thickness_mm=drawn,
                    frame_range_mm=(min(min(item) for item in frames), max(max(item) for item in frames)) if frames else None,
                    flights=tuple(sorted(set(kept.flights + landing.flights))), handles=tuple(dict.fromkeys(kept.handles + landing.handles)),
                    mark=kept.mark or landing.mark, mark_handle=kept.mark_handle or landing.mark_handle,
                    issues=tuple(dict.fromkeys(issue for issue in first.issues
                                               if issue != "landing_thickness_not_drawn" or first.thickness_mm is None)),
                )
                break
        else:
            merged.append(landing)
    return [replace(item, index=index + 1) for index, item in enumerate(merged)]


def _landing_card(
    section: StairSection, formal_number: str, number: str, along: str, region: Mapping[str, Any] | None, frame_id: str,
    landing: Landing, assembly: str, usual: LandingDetail | None = None,
) -> dict[str, Any]:
    issues = list(landing.issues)
    block: dict[str, Any] = {"kind": "landing", "along": along, "drawing_units": {"x_range": list(landing.x_range), "y": landing.y}}
    if landing.frame_range_mm is None:
        block.update({"status": "unlocated", "reason": "section_axes_not_in_frame"})
    elif region is None:
        block.update({"status": "partial", "reason": "stair_region_not_found", "along_range_mm": list(landing.frame_range_mm)})
        issues.append("stair_region_not_found")
    else:
        across = _across(along, region)
        low, high = sorted(landing.frame_range_mm)
        box = region["box_mm"]
        low = max(low, box[0] if along == "x" else box[1])
        high = min(high, box[2] if along == "x" else box[3])
        block.update({"status": "located", "frame_id": frame_id, "along_range_mm": [low, high], "across_range_mm": across,
                      "outline_mm": _rect(along, low, high, across), "outline_basis": "landing_x_clipped_to_stair_region"})
    thickness = landing.thickness_mm
    top = landing.level_m
    bottom_m = round(top - thickness / 1000.0, 4) if top is not None and thickness else None
    basis = {"written_detail": "written_landing_detail", "drawn": "drawn_slab_thickness"}.get(str(landing.thickness_basis), "drawn_slab_thickness")
    vertical = {"status": "resolved" if top is not None and thickness is not None else "partial" if top is not None else "unresolved",
                "top": _level_end(top),
                "bottom": {"symbolic": "top-t", "offset_mm": -thickness if thickness else None, "value_m": bottom_m,
                           "status": "resolved" if bottom_m is not None else "unresolved",
                           "basis": basis if thickness else "landing_thickness_not_drawn"},
                "thickness_mm": thickness}
    indicative = None
    if thickness is None and landing.mark:
        issues.append(f"landing_mark_without_detail:平台 {landing.mark} 没有平台板详图，剖面也没画板底线，板厚未定")
    elif thickness is None and top is not None and usual is not None:
        issues = [issue for issue in issues if issue != "landing_thickness_not_drawn"]
        marks = "、".join(usual.marks)
        label = (f"这块平台剖面没画板底线、旁边也没写平台编号，板厚图上没有；按同一剖面平台板详图（{marks}）都写的 "
                 f"{usual.thickness_mm:.0f} mm 示意，待确认")
        bound = round(top - usual.thickness_mm / 1000.0, 4)
        vertical["bottom"].update({"bound_m": bound, "basis": LANDING_INDICATIVE_BASIS, "handles": list(usual.handles)})
        indicative = {"label": label, "basis": LANDING_INDICATIVE_BASIS.split(":", 1)[1], "value_m": bound,
                      "thickness_mm": usual.thickness_mm, "evidence": [{"drawing_id": section.drawing_id, "handles": list(usual.handles)}]}
        issues.append(f"landing_thickness_indicative:{label}")
    elif thickness is None:
        issues = [issue for issue in issues if issue != "landing_thickness_not_drawn"]
        issues.append("landing_thickness_not_drawn:剖面没画板底线，旁边也没写平台编号，板厚未定")
    if "landing_drawn_thickness_differs" in issues:
        issues.remove("landing_drawn_thickness_differs")
        issues.append(f"landing_drawn_thickness_differs:剖面画厚 {landing.drawn_thickness_mm:.0f} mm，"
                      f"平台板详图 {landing.mark} 写 {thickness:.0f} mm；按详图")
    return {
        "component_id": "stair:" + _sha(f"{section.drawing_id}|{section.view_key}|{number}|landing|{landing.level_m}|{landing.x_range[0]:.2f}"),
        "family": FAMILY,
        "part": "landing",
        "stair": f"楼梯{number}",
        "mark": landing.mark,
        "type_id": f"stair-landing-type:{section.drawing_id}:{_sha(section.view_key)[:6]}:{landing.mark or thickness or 'unknown'}",
        "plan": block,
        "vertical": vertical,
        "section_mm": {"thickness": thickness, "thickness_basis": landing.thickness_basis,
                       **({"drawn_thickness": landing.drawn_thickness_mm} if landing.drawn_thickness_mm is not None else {})},
        **({"indicative": indicative} if indicative else {}),
        "relations": {"supported_by": [], "frames_into": [], "hosted_by": [], "part_of": [assembly]},
        "source": {
            "drawing_ids": [section.drawing_id], "formal_number": formal_number, "view_key": section.view_key,
            "mark_handle": landing.mark_handle, "annotation_text": None, "anchor_basis": "section_axes",
            "detail": _landing_detail(landing.detail),
            "handles": {"lines": list(landing.handles), "flights": list(landing.flights),
                        "mark": [landing.mark_handle] if landing.mark_handle else [],
                        "detail": list(landing.detail.handles) if landing.detail else []},
            "facts": [], "tool": STAIR_SECTION_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION,
        },
        "issues": sorted(set(issues)),
    }


def _landing_detail(detail: LandingDetail | None) -> dict[str, Any] | None:
    if detail is None:
        return None
    return {"view_key": detail.view_key, "marks": list(detail.marks), "thickness_mm": detail.thickness_mm,
            "length_mm": detail.length_mm, "handles": list(detail.handles)}


def _types(section: StairSection, formal_number: str) -> list[dict[str, Any]]:
    by_mark: dict[str, list[Flight]] = {}
    for flight in section.flights:
        by_mark.setdefault(flight.mark or "unmarked", []).append(flight)
    found = []
    for mark, flights in sorted(by_mark.items()):
        shapes = sorted({(flight.treads, flight.tread_mm, flight.risers, flight.riser_mm) for flight in flights})
        differing = sum("mark_detail_steps_differ" in flight.issues for flight in flights)
        issues = (["shape_varies_by_flight"] if len(shapes) > 1 else []) + (["instances_differ_from_detail"] if differing else [])
        found.append({
            "type_id": _type_id(section, mark),
            "family": FAMILY,
            "part": "flight",
            "mark": mark,
            "section": {"shapes": [{"treads": item[0], "tread_mm": item[1], "risers": item[2], "riser_mm": item[3]} for item in shapes],
                        "width_mm": None},
            "detail": _detail(next((flight.detail for flight in flights if flight.detail is not None), None)),
            "material": {"status": "unresolved", "reason": "grade_not_stated_for_stairs"},
            "issues": issues,
            "instances_per_stair": len(flights),
            "instances_differing_from_detail": differing,
            "source": {"drawing_ids": [section.drawing_id], "formal_number": formal_number, "view_key": section.view_key,
                       "handles": sorted({flight.mark_handle for flight in flights if flight.mark_handle}),
                       "tool": STAIR_SECTION_VERSION, "card_version": SOURCE_VERSION, "verification": VERIFICATION},
        })
    return found


def _type_id(section: StairSection, mark: str) -> str:
    return f"stair-flight-type:{section.drawing_id}:{_sha(section.view_key)[:6]}:{mark}"


def _elevation(value: float | None) -> str | None:
    return None if value is None else f"elevation:{value:+.3f}"


def _level_end(value: float | None) -> dict[str, Any]:
    return {"symbolic": _elevation(value), "value_m": value, "status": "resolved" if value is not None else "unresolved",
            "basis": "section_level_scale"}


def _handle(written: str | None) -> str | None:
    return written.rsplit("@", 1)[-1] if written else None


def _written(written: str | None) -> str | None:
    return written.rsplit("@", 1)[0] if written else None


def _detail(detail: FlightDetail | None) -> dict[str, Any] | None:
    if detail is None:
        return None
    return {"view_key": detail.view_key, "marks": list(detail.marks), "treads": detail.treads, "tread_mm": detail.tread_mm,
            "risers": detail.risers, "riser_mm": detail.riser_mm, "handles": list(detail.handles)}


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


__all__ = ["FAMILY", "SOURCE_VERSION", "StairCards", "cards", "read", "stair_regions", "type_cards"]
