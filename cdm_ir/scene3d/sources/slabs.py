"""Slabs from the slab extractor (``extract.slab_extractor``): one instance card per slab panel
(``slab_panel`` facts classified ``slab``; voids are openings, unclassified panels are issues),
one type card per thickness.

Plan: the panel outline (and holes) through one patch of the view's registration. Vertical: the
top is the panel's own top elevation (sheet note default, local text or note exception), else
the view's title level through the vertical system; the bottom is the top minus the thickness.
A title level the vertical system leaves open but can indicate (``view_indicative``) is drawn at
the indicated value: both ends stay unresolved with ``bound_m``, ``params.indicative`` says why."""

from __future__ import annotations

from typing import Any

from ..cards import END_RESOLVED, END_UNRESOLVED, VerticalEnd, component_id, symbol_level, type_id
from ..context import Unplaced

TOOL = "extract.slab_extractor"
FAMILY = "slab"


def cards(ctx: Any) -> list[dict[str, Any]]:
    build = ctx.slabs()
    out: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    unclassified: dict[str, int] = {}
    for fact in build.panels:
        value = fact.value
        drawing = str(value.get("drawing_id") or fact.drawing_id)
        classification = (value.get("classification") or {}).get("value")
        if classification == "void":
            continue
        if classification != "slab":
            unclassified[drawing] = unclassified.get(drawing, 0) + 1
            continue
        view_key = value.get("view_key")
        geometry = value.get("geometry") or {}
        outline = [(float(x), float(y)) for x, y in geometry.get("outline") or ()]
        cid = component_id(FAMILY, fact.key)
        issues: list[dict[str, Any]] = []
        plan = None
        centre = None
        vertical = ctx.vertical
        try:
            ring, located = ctx.locate_ring(drawing, view_key, outline)
            holes = []
            for hole in geometry.get("holes") or ():
                hole_ring, _ = ctx.locate_ring(drawing, located.view_key, [(float(x), float(y)) for x, y in hole])
                holes.append(hole_ring)
            plan = {"kind": "polygon", "frame_id": located.frame_id, "points_mm": ring, "holes_mm": holes}
            centre = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
            plan["anchor"] = ctx.anchor(*centre, located.frame_id)
            view_key = located.view_key
            vertical = ctx.vertical_for(located.frame_id)
        except Unplaced as exc:
            issues.append({"code": f"plan_{exc.code}", "detail": exc.detail})
        thickness = (value.get("thickness_mm") or {}).get("value")
        top_info = value.get("top_elevation_m") or {}
        top_value = top_info.get("value")
        view_top = vertical.view_end(drawing, view_key, "at", centre) if view_key else None
        if top_value is not None:
            top = vertical.elevation(float(top_value), f"slab_{top_info.get('basis') or 'note'}",
                                     [f"cad:{drawing}:{handle}" for handle in top_info.get("handles") or ()])
            if view_top is not None and view_top.resolved and abs(view_top.value_m - top.value_m) > 0.0005 and top_info.get("basis") == "sheet_note_default":
                issues.append({"code": "slab_top_note_vs_title", "detail": f"板面默认标高 {top.value_m} 与图名标高 {view_top.value_m} 不符"})
        elif view_top is not None:
            top = view_top
        else:
            top = VerticalEnd(symbol_level("未注明"), END_UNRESOLVED, basis="view_title_missing")
        indicative = None
        if not top.resolved and view_key and top_value is None:
            indicative = vertical.view_indicative(drawing, view_key, "at", centre)
            top = indicative or top
        if indicative is not None:
            issues.append({"code": "level_indicative", "detail": f"板面 {top.symbol} 标高表解不出；按柱图图名示意 {top.bound_m:.3f}，待确认", "end": "top"})
        elif not top.resolved:
            issues.append({"code": "level_unresolved", "detail": f"板面 {top.symbol} 标高表解不出", "end": "top"})
        if thickness and top.resolved:
            bottom = VerticalEnd(top.symbol, END_RESOLVED, round(top.value_m - float(thickness) / 1000.0, 4), offset_mm=-float(thickness),
                                 basis="top_minus_thickness", level_id=top.level_id)
        elif thickness and indicative is not None:
            bottom = VerticalEnd(top.symbol, END_UNRESOLVED, None, offset_mm=-float(thickness), basis=f"{top.basis}+top_minus_thickness",
                                 level_id=top.level_id, bound_m=round(top.bound_m - float(thickness) / 1000.0, 4), evidence=top.evidence)
        else:
            bottom = VerticalEnd(top.symbol, END_UNRESOLVED, None, offset_mm=-float(thickness or 0.0), basis="top_minus_thickness")
            if not thickness:
                issues.append({"code": "thickness_missing", "detail": "板厚未读出"})
        mark = value.get("mark") if isinstance(value.get("mark"), str) else None
        tid = type_id(FAMILY, mark, f"h={thickness:g}") if thickness else None
        if tid is not None and tid not in types:
            types[tid] = {"card": "type", "type_id": tid, "family": FAMILY, "mark": mark, "section": {"kind": "thickness", "t_mm": thickness},
                          "material": {}, "source": {"drawing_ids": [drawing], "facts": [fact.key], "tool": TOOL, "verification": "rule"}}
        handles = list(dict.fromkeys([*(geometry.get("boundary_handles") or ()), *((value.get("thickness_mm") or {}).get("handles") or ()), *(top_info.get("handles") or ())]))
        out.append({
            "card": "instance", "component_id": cid, "family": FAMILY, "mark": mark, "type_id": tid, "plan": plan,
            "vertical": {"bottom": bottom.to_dict(), "top": top.to_dict()}, "relations": {},
            "source": {"drawing_ids": [drawing], "view_keys": [view_key] if view_key else [], "handles": handles[:40],
                       "facts": [fact.key], "tool": TOOL, "verification": "rule"},
            "issues": issues,
            "params": {
                "thickness_mm": thickness, "thickness_basis": (value.get("thickness_mm") or {}).get("basis"),
                "top_basis": top_info.get("basis"), "panel_key": value.get("panel_key"), "grid_bay": value.get("grid_bay"),
                "grid_relative_mm": value.get("grid_relative_mm"), "area_m2": geometry.get("area_m2"),
                "formal_number": value.get("formal_number"),
                **({"indicative": vertical.indicative_note(indicative)} if indicative is not None else {}),
            },
        })
    for drawing, count in sorted(unclassified.items()):
        ctx.issue("slab_panel_unclassified", f"{ctx.formal_number(drawing)} 有 {count} 块板面未能判为板或洞，不进实体", drawing_id=drawing, count=count)
    return [*types.values(), *out]
