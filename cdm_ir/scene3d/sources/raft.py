"""Rafts from the slab extractor's foundation reading (``slab_instance`` facts of kind ``raft``,
e.g. BPB01): one instance card per raft, located from its first registered occurrence; other
occurrences (the raft drawn again on another sheet) must land on the same place within the plan
tolerance and are kept as corroboration, else an issue. Vertical: the stated bottom elevation and
the top (stated, or bottom plus the corroborated thickness as the extractor derives it)."""

from __future__ import annotations

from typing import Any

from ..cards import END_UNRESOLVED, VerticalEnd, component_id, symbol_level, type_id
from ..context import Unplaced

TOOL = "extract.slab_extractor"
FAMILY = "raft"
PLAN_TOL_MM = 50.0


def cards(ctx: Any) -> list[dict[str, Any]]:
    build = ctx.slabs()
    out: list[dict[str, Any]] = []
    for fact in build.instances:
        value = fact.value
        if value.get("slab_kind") != "raft":
            continue
        cid = component_id(FAMILY, fact.key)
        mark = value.get("mark")
        issues: list[dict[str, Any]] = []
        plan = None
        corroborated: list[dict[str, Any]] = []
        drawings: list[str] = []
        view_keys: list[str] = []
        for occurrence in value.get("occurrences") or ():
            drawing = str(occurrence.get("drawing_id"))
            outline = [(float(x), float(y)) for x, y in occurrence.get("outline") or ()]
            if len(outline) < 3:
                continue
            try:
                ring, located = ctx.locate_ring(drawing, occurrence.get("view_key"), outline)
            except Unplaced as exc:
                issues.append({"code": f"plan_{exc.code}", "detail": f"{occurrence.get('formal_number')}: {exc.detail}"})
                continue
            if plan is None:
                centre = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
                plan = {"kind": "polygon", "frame_id": located.frame_id, "points_mm": ring, "anchor": ctx.anchor(*centre)}
                drawings.append(drawing)
                view_keys.append(located.view_key)
                continue
            gap = _ring_gap(plan["points_mm"], ring)
            entry = {"drawing_id": drawing, "formal_number": occurrence.get("formal_number"), "gap_mm": round(gap, 1),
                     "handles": list(occurrence.get("outline_handles") or ())}
            corroborated.append(entry)
            if gap > PLAN_TOL_MM:
                issues.append({"code": "occurrence_disagrees", "detail": f"{occurrence.get('formal_number')} 上的同一筏板与首个位置差 {gap:.0f} mm"})
        thickness = (value.get("thickness_mm") or {}).get("value")
        bottom_info = value.get("bottom_elevation_m") or {}
        top_info = value.get("top_elevation_m") or {}
        if bottom_info.get("value") is not None:
            bottom = ctx.vertical.elevation(float(bottom_info["value"]), f"raft_{bottom_info.get('basis')}",
                                            [f"cad:{bottom_info.get('drawing_id')}:{h}" for h in bottom_info.get("handles") or ()])
        else:
            bottom = VerticalEnd(symbol_level("筏板底"), END_UNRESOLVED, basis="raft_bottom_missing")
            issues.append({"code": "level_unresolved", "detail": "筏板底标高未读出", "end": "bottom"})
        if top_info.get("value") is not None:
            top = ctx.vertical.elevation(float(top_info["value"]), f"raft_{top_info.get('basis')}")
        else:
            top = VerticalEnd(symbol_level("筏板顶"), END_UNRESOLVED, basis="raft_top_missing")
            issues.append({"code": "level_unresolved", "detail": "筏板顶标高未读出", "end": "top"})
        if thickness and bottom.resolved and top.resolved and abs((top.value_m - bottom.value_m) * 1000 - float(thickness)) > 10:
            issues.append({"code": "thickness_vs_levels", "detail": f"板厚 {thickness} 与顶底标高差不符"})
        concrete = (value.get("concrete") or {}).get("value")
        impermeability = value.get("impermeability") or {}
        if impermeability.get("status") == "conflict":
            issues.append({"code": "impermeability_conflict", "detail": "抗渗等级图纸写法不一致：" + "、".join(str(item.get("value")) for item in impermeability.get("conflicts") or ())})
        tid = type_id(FAMILY, mark, f"h={thickness:g}" if thickness else "unknown")
        out.append({"card": "type", "type_id": tid, "family": FAMILY, "mark": mark,
                    "section": {"kind": "thickness", "t_mm": thickness},
                    "material": {"concrete": concrete, "impermeability": impermeability.get("value")},
                    "source": {"drawing_ids": drawings or [str(value.get("drawing_id"))], "facts": [fact.key], "tool": TOOL, "verification": "rule"}})
        handles = [handle for group in (value.get("handles_by_drawing") or {}).values() for handle in group]
        out.append({
            "card": "instance", "component_id": cid, "family": FAMILY, "mark": mark, "type_id": tid, "plan": plan,
            "vertical": {"bottom": bottom.to_dict(), "top": top.to_dict()}, "relations": {},
            "source": {"drawing_ids": drawings or [str(value.get("drawing_id"))], "view_keys": view_keys, "handles": handles,
                       "facts": [fact.key], "tool": TOOL, "verification": "rule", "corroborated_by": corroborated},
            "issues": issues,
            "params": {"thickness_mm": thickness, "size_mm": value.get("size_mm"), "grid": value.get("grid"),
                       "concrete": concrete, "formal_number": value.get("formal_number")},
        })
    return out


def reference_ids(ctx: Any) -> dict[str, str]:
    """Raft references of the reader-style foundation sources → the raft cards' component ids.
    The reference is ``foundations.raft_component_id(<drawing>, <mark>)`` for the raft's own drawing
    and every drawing it occurs on; a reference two rafts would share is left out."""

    from .foundations import raft_component_id

    def build() -> dict[str, str]:
        found: dict[str, set[str]] = {}
        for fact in ctx.slabs().instances:
            value = fact.value
            if value.get("slab_kind") != "raft" or not value.get("mark"):
                continue
            drawings = {str(value.get("drawing_id") or "")} | {str(item.get("drawing_id") or "") for item in value.get("occurrences") or ()}
            for drawing in drawings - {""}:
                found.setdefault(raft_component_id(drawing, str(value["mark"])), set()).add(component_id(FAMILY, fact.key))
        return {reference: next(iter(ids)) for reference, ids in found.items() if len(ids) == 1}

    return ctx.memo("raft.reference_ids", build) if hasattr(ctx, "memo") else build()


def _ring_gap(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    """Largest distance from a vertex of one ring to the nearest vertex of the other."""

    def one_way(p: list[tuple[float, float]], q: list[tuple[float, float]]) -> float:
        return max(min(((x - u) ** 2 + (y - v) ** 2) ** 0.5 for u, v in q) for x, y in p)

    return max(one_way(a, b), one_way(b, a))
