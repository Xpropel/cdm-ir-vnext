"""Columns from the column extractor (``extract.column_extractor``): one instance card per drawn
column segment (``column_instance`` fact), one type card per mark and section.

Plan: the drawn centre and the section b×h (the extractor's measured or detail-scaled section,
oriented like the drawn outline), located through the view's skeleton registration. Vertical:
the view's title range through the vertical system. A foundation-named lower end the level table
cannot solve (``基础顶面``) stays unresolved; its ``bound_m`` is the frame's lowest floor level,
which every such segment reaches."""

from __future__ import annotations

from typing import Any

from ..cards import END_UNRESOLVED, VerticalEnd, component_id, symbol_level, type_id
from ..context import Unplaced

TOOL = "extract.column_extractor"
FAMILY = "column"


def cards(ctx: Any) -> list[dict[str, Any]]:
    build = ctx.columns()
    out: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    for fact in build.instances:
        value = fact.value
        drawing = str(value.get("drawing_id") or fact.drawing_id)
        view_key = value.get("view_key")
        mark = (value.get("mark") or {}).get("value")
        section = value.get("section_mm") or {}
        b, h, diameter = section.get("b"), section.get("h"), section.get("diameter")
        outline = value.get("outline") or {}
        bbox = outline.get("bbox")
        centre = value.get("center")
        cid = component_id(FAMILY, fact.key)
        issues: list[dict[str, Any]] = []
        plan = None
        vertical = ctx.vertical
        section_key = f"D{diameter:g}" if diameter else (f"{b:g}x{h:g}" if b and h else "unknown")
        tid = type_id(FAMILY, mark, section_key) if mark else None
        if bbox and centre:
            try:
                (cx, cy), located = ctx.locate(drawing, view_key, float(centre[0]), float(centre[1]))
                corners, _ = ctx.locate_ring(drawing, located.view_key, [(bbox[0], bbox[1]), (bbox[2], bbox[3])])
                drawn_w, drawn_h = abs(corners[1][0] - corners[0][0]), abs(corners[1][1] - corners[0][1])
                if b and h:
                    width, height = (float(b), float(h)) if (drawn_w >= drawn_h) == (b >= h) else (float(h), float(b))
                    if abs(width - drawn_w) > 10 or abs(height - drawn_h) > 10:
                        enlarged = section.get("status") == "detail_scale_outline" and abs(drawn_w / width - drawn_h / height) <= 0.02 * drawn_w / width
                        issues.append({"code": "section_drawn_enlarged", "detail": f"截面注写、原位放大画法：轮廓 {drawn_w:.0f}×{drawn_h:.0f} 是截面 {b:g}×{h:g} 放大画的，按截面画"}
                                      if enlarged else
                                      {"code": "section_vs_drawn_outline", "detail": f"截面 {b:g}×{h:g} 与图上轮廓 {drawn_w:.0f}×{drawn_h:.0f} 不符（按截面画）"})
                elif diameter:
                    width = height = float(diameter)
                else:
                    width, height = drawn_w, drawn_h
                    issues.append({"code": "section_missing", "detail": "没有截面尺寸，按图上轮廓画"})
                ring = [(cx - width / 2, cy - height / 2), (cx + width / 2, cy - height / 2), (cx + width / 2, cy + height / 2), (cx - width / 2, cy + height / 2)]
                plan = {"kind": "point", "frame_id": located.frame_id, "point_mm": [cx, cy], "outline_mm": ring,
                        "anchor": ctx.anchor(cx, cy, located.frame_id)}
                view_key = located.view_key
                vertical = ctx.vertical_for(located.frame_id)
            except Unplaced as exc:
                issues.append({"code": f"plan_{exc.code}", "detail": exc.detail})
        else:
            issues.append({"code": "plan_outline_missing", "detail": "柱实例没有轮廓"})
        lowest = vertical.lowest_floor_m()
        at_mm = tuple(plan["point_mm"]) if plan else None
        bottom = vertical.view_end(drawing, view_key, "lower", at_mm) if view_key else None
        top = vertical.view_end(drawing, view_key, "upper", at_mm) if view_key else None
        if bottom is None or top is None:
            issues.append({"code": "vertical_no_range", "detail": "视图标题没有写明柱段的上下标高"})
            bottom = bottom or VerticalEnd(symbol_level("未注明"), END_UNRESOLVED, basis="view_title_missing")
            top = top or VerticalEnd(symbol_level("未注明"), END_UNRESOLVED, basis="view_title_missing")
        if not bottom.resolved:
            issues.append({"code": "level_unresolved", "detail": f"下端 {bottom.symbol} 标高表解不出", "end": "bottom"})
            if vertical.is_foundation(bottom) and lowest is not None and top.resolved and top.value_m > lowest:
                bottom = VerticalEnd(bottom.symbol, END_UNRESOLVED, None, basis=bottom.basis, level_id=bottom.level_id,
                                     bound_m=lowest, evidence=bottom.evidence)
        if not top.resolved:
            issues.append({"code": "level_unresolved", "detail": f"上端 {top.symbol} 标高表解不出", "end": "top"})
        fact_range = value.get("elevation_range") or {}
        for name, end in (("lower", bottom), ("upper", top)):
            stated = (fact_range.get(name) or {}).get("value_m")
            if stated is not None and end.resolved and abs(float(stated) - end.value_m) > 0.0005:
                issues.append({"code": "vertical_conflict", "detail": f"柱实例{name}端 {stated} 与竖向体系 {end.value_m} 不符"})
        schedule = value.get("schedule") or {}
        schedule_sections = sorted({str(row.get("section")) for row in schedule.get("rows") or () if row.get("section")})
        handles = list(dict.fromkeys([*(outline.get("handles") or ()), *((value.get("mark") or {}).get("handles") or ())]))
        source = {"drawing_ids": [drawing], "view_keys": [view_key] if view_key else [], "handles": handles,
                  "facts": [fact.key], "tool": TOOL, "verification": "rule"}
        if tid is not None and tid not in types:
            section_dict = {"kind": "circle", "d_mm": diameter} if diameter else ({"kind": "rect", "b_mm": b, "h_mm": h} if b and h else {"kind": "unknown"})
            types[tid] = {"card": "type", "type_id": tid, "family": FAMILY, "mark": mark, "section": section_dict, "material": {},
                          "source": {"drawing_ids": [drawing], "facts": [fact.key], "tool": TOOL, "verification": "rule"}}
        grid = value.get("grid") or {}
        out.append({
            "card": "instance", "component_id": cid, "family": FAMILY, "mark": mark, "type_id": tid, "plan": plan,
            "vertical": {"bottom": bottom.to_dict(), "top": top.to_dict()}, "relations": {}, "source": source, "issues": issues,
            "params": {
                "section_mm": {"b": b, "h": h, "diameter": diameter, "status": section.get("status")},
                "schedule_sections": schedule_sections, "schedule_agreement": schedule.get("agreement"),
                "drawn_grid": grid.get("label"), "drawn_grid_offset_mm": grid.get("offset_mm"),
                "view_title": value.get("view_title"), "elevation_range": fact_range.get("raw"),
                "formal_number": value.get("formal_number"),
            },
        })
    return [*types.values(), *out]
