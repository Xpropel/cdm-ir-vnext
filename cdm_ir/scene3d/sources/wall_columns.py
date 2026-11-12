"""Wall columns (边缘构件 YBZ/GBZ…) from the wall tool's stored recognition, verified members only
(same reading as ``walls``).

Plan: the body outline drawn on the sheet (the closed polyline among the member's evidence
handles whose size agrees with the stored size within the section tolerance), else the stored
centre and size as a rectangle; both through the view's skeleton registration. Vertical: the
view's title range; the junction rules merge the column into its wall (``part_of``) and settle
the bottom with the wall's."""

from __future__ import annotations

from typing import Any

from ..cards import END_UNRESOLVED, VerticalEnd, component_id, symbol_level, type_id
from ..context import Unplaced
from .walls import TOOL, grid_point, handles_of, pack_to_drawing, plan_view, reading, wall_key

FAMILY = "wall_column"
SECTION_TOL_MM = 10.0


def cards(ctx: Any) -> list[dict[str, Any]]:
    found = reading(ctx)
    out: list[dict[str, Any]] = []
    types: dict[str, dict[str, Any]] = {}
    for drawing, sheet in sorted(found["sheets"].items()):
        members = [row for row in sheet["members"] if row.get("category") == "wall_column"]
        if not members:
            continue
        convert = pack_to_drawing(ctx, drawing)
        entities = None
        seen: set[str] = set()
        for row in members:
            key = wall_key(drawing, row)
            if key in seen:
                continue
            seen.add(key)
            cid = component_id(FAMILY, key)
            issues: list[dict[str, Any]] = []
            plan = None
            view_key = row.get("view") or None
            centre = row.get("centre_mm")
            size_x, size_y = row.get("size_x_mm"), row.get("size_y_mm")
            outline_basis = None
            if convert is None:
                issues.append({"code": "plan_scale_unresolved", "detail": "图纸比例未证实，墙柱不定位"})
            elif centre and size_x and size_y:
                to_drawing, pack = convert
                view_key = view_key or plan_view(sheet["account"], float(centre[0]), float(centre[1]))
                try:
                    if entities is None:
                        entities = _closed_outlines(ctx, drawing)
                    ring_drawing = _body_outline(entities, handles_of(row.get("evidence_refs"), drawing), float(size_x), float(size_y), pack.mm_per_unit)
                    cx, cy = to_drawing(float(centre[0]), float(centre[1]))
                    (point,), located = ctx.locate_ring(drawing, view_key, [(cx, cy)])
                    if ring_drawing is not None:
                        ring, _ = ctx.locate_ring(drawing, located.view_key, ring_drawing)
                        outline_basis = "drawn_body_outline"
                    else:
                        hx, hy = float(size_x) / 2, float(size_y) / 2
                        ring = [(point[0] - hx, point[1] - hy), (point[0] + hx, point[1] - hy), (point[0] + hx, point[1] + hy), (point[0] - hx, point[1] + hy)]
                        outline_basis = "stored_centre_and_size"
                    view_key = located.view_key
                    plan = {"kind": "point", "frame_id": located.frame_id, "point_mm": list(point), "outline_mm": [list(p) for p in ring],
                            "anchor": ctx.anchor(*point)}
                    expected = grid_point(ctx, {"grid": row.get("grid"), "offset_x_mm": row.get("offset_x_mm"), "offset_y_mm": row.get("offset_y_mm")})
                    if expected is not None and max(abs(point[0] - expected[0]), abs(point[1] - expected[1])) > 50.0:
                        issues.append({"code": "grid_ref_disagrees", "detail": f"墙柱中心与轴号偏移 {row.get('grid')} 不符"})
                except Unplaced as exc:
                    issues.append({"code": f"plan_{exc.code}", "detail": exc.detail})
            else:
                issues.append({"code": "plan_outline_missing", "detail": "墙柱没有中心或尺寸"})
            bottom = ctx.vertical.view_end(drawing, view_key, "lower") if view_key else None
            top = ctx.vertical.view_end(drawing, view_key, "upper") if view_key else None
            if bottom is None or top is None:
                issues.append({"code": "vertical_no_range", "detail": "视图标题没有写明墙柱段的上下标高"})
                bottom = bottom or VerticalEnd(symbol_level("未注明"), END_UNRESOLVED, basis="view_title_missing")
                top = top or VerticalEnd(symbol_level("未注明"), END_UNRESOLVED, basis="view_title_missing")
            mark = row.get("mark")
            shape = row.get("shape") or row.get("model_shape")
            tid = type_id(FAMILY, mark, f"{shape}|{size_x}x{size_y}") if mark else None
            if tid is not None and tid not in types:
                types[tid] = {"card": "type", "type_id": tid, "family": FAMILY, "mark": mark,
                              "section": {"kind": "polygon" if shape and shape != "矩形" else "rect", "shape": shape, "b_mm": size_x, "h_mm": size_y},
                              "material": {}, "source": {"drawing_ids": [drawing], "tool": TOOL, "verification": "model_verified",
                                                          "facts": [str(row.get("assist_ref") or "")]}}
            out.append({
                "card": "instance", "component_id": cid, "family": FAMILY, "mark": mark, "type_id": tid, "plan": plan,
                "vertical": {"bottom": bottom.to_dict(), "top": top.to_dict()}, "relations": {},
                "source": {"drawing_ids": [drawing], "view_keys": [view_key] if view_key else [], "handles": handles_of(row.get("evidence_refs"), drawing),
                           "facts": [str(row.get("assist_ref") or "")], "tool": TOOL, "verification": "model_verified"},
                "issues": issues,
                "params": {"shape": shape, "size_mm": [size_x, size_y], "outline_basis": outline_basis, "grid": row.get("grid"),
                           "offset_mm": [row.get("offset_x_mm"), row.get("offset_y_mm")], "checks": list(row.get("checks") or ()),
                           "formal_number": ctx.formal_number(drawing)},
            })
    return [*types.values(), *out]


def _closed_outlines(ctx: Any, drawing: str) -> dict[str, list[tuple[float, float]]]:
    """Handle → points of the sheet's closed polylines (owner handle as well)."""

    found: dict[str, list[tuple[float, float]]] = {}
    for entity in ctx.sheet(drawing).entities:
        if not entity.closed or len(entity.points) < 4 or any(abs(b) > 1e-9 for b in entity.bulges or ()):
            continue
        points = [(float(x), float(y)) for x, y in entity.points]
        for handle in {str(entity.handle).upper(), str(entity.owner_handle).upper()}:
            found.setdefault(handle, points)
    return found


def _body_outline(outlines: dict[str, list[tuple[float, float]]], handles: list[str], size_x: float, size_y: float, k: float) -> list[tuple[float, float]] | None:
    for handle in handles:
        points = outlines.get(handle)
        if not points:
            continue
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        if abs((max(xs) - min(xs)) * k - size_x) <= SECTION_TOL_MM and abs((max(ys) - min(ys)) * k - size_y) <= SECTION_TOL_MM:
            return points
    return None
