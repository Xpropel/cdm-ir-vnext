"""Shear walls from the wall tool's stored recognition (``structure.shear_wall_members``; stored
proposals only, never a new model call).

Entities are the code-verified walls of a sheet whose run is stored (``model_verified``). A clue
of another sheet that ``wall_cross_check.cross_checks`` matches to a verified wall is the same
wall drawn again: it corroborates that wall's card (``source.corroborated_by``,
``model_cross_sheet``) and adds no entity. The other clues stay leads and do not enter the scene
(one issue per sheet counts them).

Plan: the stored run (pack millimetres: frame lower-left origin × the sheet's proven factor)
back to drawing units through the sheet pack, then through the view's skeleton registration; the
run's grid references (``run_start`` / ``run_end``: labelled axis + offset) are checked against
the result. Vertical: the view's title range; the junction rules settle the bottom on the raft.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..cards import END_UNRESOLVED, VerticalEnd, component_id, symbol_level, type_id
from ..context import Unplaced

TASK_ID = "structure.shear_wall_members"
TOOL = "extract.structure_wall_band_extractor"
FAMILY = "wall"
ACCOUNT = "sheet_account"
GRID_CHECK_TOL_MM = 50.0


def reading(ctx: Any) -> dict[str, Any]:
    """Stored rows grouped by sheet: ``{drawing: {"account", "members": [...], "clues": [...]}}``
    plus ``crossed``: ``{drawing: {clue_key: source wall}}`` (shared by walls and wall columns)."""

    if "walls.reading" in ctx.shared:
        return ctx.shared["walls.reading"]
    rows = ctx.member_rows(TASK_ID)
    sheets: dict[str, dict[str, Any]] = {}
    for row in rows:
        drawing = str(row.get("drawing_id") or "").upper()
        if not drawing:
            continue
        sheet = sheets.setdefault(drawing, {"account": None, "members": [], "clues": []})
        category = row.get("category")
        if category == ACCOUNT:
            sheet["account"] = row
        elif category in ("wall", "wall_column", "wall_beam", "column"):
            sheet["members"].append(row)
    crossed: dict[str, dict[Any, dict[str, Any]]] = {}
    for drawing, sheet in sheets.items():
        if sheet["account"] is None:
            sheet["members"] = []  # members without the run's account are not a finished reading
            continue
        sheet["clues"] = [{**item, "drawing_id": item.get("drawing_id") or drawing} for item in sheet["account"].get("hints") or ()]
        if sheet["clues"]:
            from cdm_ir.capabilities.wall_cross_check import cross_checks

            crossed[drawing] = cross_checks(rows, drawing)
    found = {"sheets": sheets, "crossed": crossed}
    ctx.shared["walls.reading"] = found
    return found


def pack_to_drawing(ctx: Any, drawing: str) -> tuple[Any, Any] | None:
    """(pack mm → drawing units, the sheet pack) or None when the pack's scale is unproven."""

    pack = ctx.sheet_pack(drawing)
    k = getattr(pack, "mm_per_unit", None)
    if not k:
        return None
    ox, oy = pack.origin

    def convert(x_mm: float, y_mm: float) -> tuple[float, float]:
        return x_mm / k + ox, y_mm / k + oy

    return convert, pack


def plan_view(account: Mapping[str, Any] | None, x_mm: float, y_mm: float) -> str | None:
    """The plan view (pack-mm box of the run's account) containing the point."""

    for entry in ((account or {}).get("grid") or {}).get("plan_views") or ():
        key, x0, y0, x1, y1 = entry[0], *entry[1:5]
        if x0 <= x_mm <= x1 and y0 <= y_mm <= y1:
            return str(key)
    return None


def grid_point(ctx: Any, ref: Mapping[str, Any] | None) -> tuple[float, float] | None:
    """A ``{"grid": "3/C", "offset_x_mm", "offset_y_mm"}`` reference in frame mm."""

    if not isinstance(ref, Mapping) or not isinstance(ref.get("grid"), str) or "/" not in ref["grid"]:
        return None
    x_label, y_label = ref["grid"].split("/", 1)
    x, y = ctx.axis_mm(x_label, "x"), ctx.axis_mm(y_label, "y")
    if x is None or y is None:
        return None
    return x + float(ref.get("offset_x_mm") or 0.0), y + float(ref.get("offset_y_mm") or 0.0)


def handles_of(refs: Any, drawing: str) -> list[str]:
    out = []
    for ref in refs or ():
        parts = str(ref).split(":")
        if len(parts) == 3 and parts[0] == "cad" and parts[1].upper() == drawing.upper():
            out.append(parts[2].upper())
    return out


def wall_key(drawing: str, row: Mapping[str, Any]) -> str:
    return f"assist:{TASK_ID}:{drawing}:{row.get('category')}:{'|'.join(sorted(handles_of(row.get('evidence_refs'), drawing)))}"


def cards(ctx: Any) -> list[dict[str, Any]]:
    found = reading(ctx)
    out: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    by_refs: list[tuple[str, str | None, set[str], dict[str, Any]]] = []
    for drawing, sheet in sorted(found["sheets"].items()):
        walls = [row for row in sheet["members"] if row.get("category") == "wall"]
        if not walls:
            continue
        convert = pack_to_drawing(ctx, drawing)
        stale = convert is not None and sheet["account"].get("pack_hash") not in (None, convert[1].pack_hash)
        seen: set[str] = set()
        for row in walls:
            key = wall_key(drawing, row)
            if key in seen:
                continue
            seen.add(key)
            card = _wall_card(ctx, drawing, sheet["account"], row, key, convert, stale)
            out.append(card)
            refs = {f"cad:{drawing}:{h}" for h in handles_of(row.get("evidence_refs"), drawing)}
            by_refs.append((drawing, row.get("mark"), refs, card))
            tid = card["type_id"]
            if tid and tid not in types:
                types[tid] = {"card": "type", "type_id": tid, "family": FAMILY, "mark": row.get("mark"),
                              "section": {"kind": "thickness", "t_mm": row.get("thickness_mm"), "table_t_mm": row.get("table_thickness_mm")},
                              "material": {}, "source": {"drawing_ids": [drawing], "tool": TOOL, "verification": "model_verified",
                                                          "facts": [str(row.get("assist_ref") or "")]}}
    for drawing, crossed in sorted(found["crossed"].items()):
        sheet = found["sheets"][drawing]
        leads = 0
        for clue in sheet["clues"]:
            if clue.get("category") != "wall":
                leads += 1
                continue
            from cdm_ir.capabilities.wall_cross_check import clue_key

            source = crossed.get(clue_key(clue))
            if source is None:
                leads += 1
                continue
            refs = set(source.get("evidence_refs") or ())
            target = next((card for src_drawing, mark, own, card in by_refs
                           if src_drawing == str(source.get("drawing_id") or "").upper() and own and own <= refs), None)
            if target is None:
                ctx.issue("cross_check_source_missing", f"{ctx.formal_number(drawing)} 的线索与 {source.get('drawing')} {source.get('mark')} 跨图核对通过，但找不到那道墙的卡", drawing_id=drawing)
                continue
            target["source"].setdefault("corroborated_by", []).append({
                "drawing_id": drawing, "formal_number": ctx.formal_number(drawing), "verification": "model_cross_sheet",
                "handles": handles_of(clue.get("evidence_refs"), drawing), "run_start": clue.get("run_start"), "run_end": clue.get("run_end"),
            })
        if leads:
            ctx.issue("wall_leads_not_entities", f"{ctx.formal_number(drawing)} 有 {leads} 条未核对的墙线索，只作线索，不进 3D 实体", drawing_id=drawing, count=leads)
    for drawing, sheet in sorted(found["sheets"].items()):
        if drawing not in found["crossed"] and sheet["clues"]:
            ctx.issue("wall_leads_not_entities", f"{ctx.formal_number(drawing)} 有 {len(sheet['clues'])} 条未核对的墙线索，只作线索，不进 3D 实体", drawing_id=drawing, count=len(sheet["clues"]))
    return [*types.values(), *out]


def _wall_card(ctx: Any, drawing: str, account: Mapping[str, Any], row: Mapping[str, Any], key: str, convert: Any, stale: bool) -> dict[str, Any]:
    cid = component_id(FAMILY, key)
    issues: list[dict[str, Any]] = []
    thickness = row.get("thickness_mm")
    orientation = row.get("orientation")
    run = row.get("run_mm") or ()
    centre = row.get("centre_line_mm")
    plan = None
    view_key = None
    if stale:
        issues.append({"code": "pack_changed", "detail": "墙识别所用的整图数据包与当前图纸不一致"})
    if convert is None:
        issues.append({"code": "plan_scale_unresolved", "detail": "图纸比例未证实，墙不定位"})
    elif orientation in ("H", "V") and len(run) == 2 and centre is not None and thickness:
        to_drawing = convert[0]
        if orientation == "H":
            a_mm, b_mm = (float(run[0]), float(centre)), (float(run[1]), float(centre))
        else:
            a_mm, b_mm = (float(centre), float(run[0])), (float(centre), float(run[1]))
        view_key = plan_view(account, (a_mm[0] + b_mm[0]) / 2, (a_mm[1] + b_mm[1]) / 2)
        try:
            (start, end), located = ctx.locate_ring(drawing, view_key, [to_drawing(*a_mm), to_drawing(*b_mm)])
            view_key = located.view_key
            mid = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
            plan = {"kind": "axis", "frame_id": located.frame_id, "start_mm": list(start), "end_mm": list(end), "width_mm": float(thickness),
                    "anchor": ctx.anchor(*mid)}
            for name, point, ref in (("start", start, row.get("run_start")), ("end", end, row.get("run_end"))):
                expected = grid_point(ctx, ref)
                if expected is None:
                    continue
                gap = max(abs(point[0] - expected[0]), abs(point[1] - expected[1]))
                if gap > GRID_CHECK_TOL_MM:
                    issues.append({"code": "grid_ref_disagrees", "detail": f"墙{name}端与轴号偏移 {ref.get('grid')} 相差 {gap:.0f} mm"})
        except Unplaced as exc:
            issues.append({"code": f"plan_{exc.code}", "detail": exc.detail})
    else:
        issues.append({"code": "plan_run_missing", "detail": "墙没有走向、长度或厚度"})
    bottom = ctx.vertical.view_end(drawing, view_key, "lower") if view_key else None
    top = ctx.vertical.view_end(drawing, view_key, "upper") if view_key else None
    if bottom is None or top is None:
        issues.append({"code": "vertical_no_range", "detail": "视图标题没有写明墙段的上下标高"})
        bottom = bottom or VerticalEnd(symbol_level("未注明"), END_UNRESOLVED, basis="view_title_missing")
        top = top or VerticalEnd(symbol_level("未注明"), END_UNRESOLVED, basis="view_title_missing")
    mark = row.get("mark")
    tid = type_id(FAMILY, mark, f"t={thickness}") if mark and thickness else None
    return {
        "card": "instance", "component_id": cid, "family": FAMILY, "mark": mark, "type_id": tid, "plan": plan,
        "vertical": {"bottom": bottom.to_dict(), "top": top.to_dict()}, "relations": {},
        "source": {"drawing_ids": [drawing], "view_keys": [view_key] if view_key else [], "handles": handles_of(row.get("evidence_refs"), drawing),
                   "facts": [str(row.get("assist_ref") or "")], "tool": TOOL, "verification": "model_verified"},
        "issues": issues,
        "params": {"thickness_mm": thickness, "table_thickness_mm": row.get("table_thickness_mm"), "orientation": orientation,
                   "run_start": row.get("run_start"), "run_end": row.get("run_end"), "checks": list(row.get("checks") or ()),
                   "formal_number": ctx.formal_number(drawing)},
    }
