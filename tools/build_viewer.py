#!/usr/bin/env python3
"""构建"回放剧场"查看器数据：从 outputs/测试图/ 只读产物反推有序识别事件时间线。

输出 outputs/查看器/events.json，供 outputs/查看器/index.html 回放使用。
不依赖 cdm_ir 包，不调用 LLM，不写入 outputs/测试图/。
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = REPO_ROOT / "outputs" / "测试图"
OUT_DIR = REPO_ROOT / "outputs" / "查看器"

MM = 0.001  # mm -> m


def read_jsonl(path: Path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def read_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def trim_refs(refs, cap=4):
    refs = list(refs or [])
    return {"refs": refs[:cap], "total": len(refs)}


def intersection_label(intersection_ref: str) -> str:
    # grid-intersection:97f4e618fb6523ee:1-a -> "1-A"
    tail = intersection_ref.rsplit(":", 1)[-1]
    parts = tail.split("-")
    return "-".join(p.upper() for p in parts)


def main() -> int:
    if not SOURCE_DIR.is_dir():
        print(f"错误：找不到产物目录 {SOURCE_DIR}", file=sys.stderr)
        return 1

    # ---------- 读取产物（全部只读） ----------
    docs = list(read_jsonl(SOURCE_DIR / "documents" / "documents.jsonl"))
    sheets = [o for o in docs if o["object_type"] == "Sheet"]
    declared = [o for o in docs if o["object_type"] == "DeclaredSheet"]
    directory = next(o for o in docs if o["object_type"] == "DrawingDirectory")
    title_blocks = {o["title_block_id"]: o for o in docs if o["object_type"] == "TitleBlock"}

    spatial = list(read_jsonl(SOURCE_DIR / "spatial-observations" / "spatial_objects.jsonl"))
    project = next(o for o in spatial if o["object_type"] == "Project")
    building = next(o for o in spatial if o["object_type"] == "Building")
    frame = next(
        o for o in spatial
        if o["object_type"] == "CoordinateFrame" and "north_orientation" in o
    )

    grid_records = list(read_jsonl(SOURCE_DIR / "spatial-observations" / "grids.jsonl"))
    grid_system = next(o for o in grid_records if o["object_type"] == "GridSystem")
    grid_axes = [o for o in grid_records if o["object_type"] == "GridAxis"]
    grid_ints = [o for o in grid_records if o["object_type"] == "GridIntersection"]

    candidates = list(read_jsonl(SOURCE_DIR / "spatial-observations" / "candidate_groups.jsonl"))
    level_res = read_json(SOURCE_DIR / "spatial-observations" / "level_elevation_resolution.json")

    l6_objects = list(read_jsonl(SOURCE_DIR / "building-model" / "building_objects.jsonl"))
    by_id = {o["object_id"]: o for o in l6_objects}

    param_geoms = list(read_jsonl(SOURCE_DIR / "geometry" / "parametric_geometries.jsonl"))
    profiles = {o["profile_id"]: o for o in read_jsonl(SOURCE_DIR / "geometry" / "profiles.jsonl")}
    placements = {o["placement_id"]: o for o in read_jsonl(SOURCE_DIR / "geometry" / "placements.jsonl")}

    datums = read_json(SOURCE_DIR / "knowledge" / "project_datums.json")
    tables = read_json(SOURCE_DIR / "knowledge" / "structured_tables.json")
    notes = read_json(SOURCE_DIR / "knowledge" / "notes_rules.json")

    # ---------- 场景坐标：平移到轴网中心（米制） ----------
    ax_x = sorted(a["position"] for a in grid_axes if a["fixed_coordinate"] == "x")
    ax_y = sorted(a["position"] for a in grid_axes if a["fixed_coordinate"] == "y")
    cx_mm = (ax_x[0] + ax_x[-1]) / 2.0
    cy_mm = (ax_y[0] + ax_y[-1]) / 2.0
    offset_m = [cx_mm * MM, cy_mm * MM]  # 建筑局部坐标(米) -> 场景坐标 需减去该偏移
    margin_m = 2.0
    extent = {
        "x_min": ax_x[0] * MM - offset_m[0] - margin_m,
        "x_max": ax_x[-1] * MM - offset_m[0] + margin_m,
        "y_min": ax_y[0] * MM - offset_m[1] - margin_m,
        "y_max": ax_y[-1] * MM - offset_m[1] + margin_m,
    }

    def scene_xy(x_mm, y_mm):
        return [round(x_mm * MM - offset_m[0], 4), round(y_mm * MM - offset_m[1], 4)]

    def scene_xy_m(x_m, y_m):
        return [round(x_m - offset_m[0], 4), round(y_m - offset_m[1], 4)]

    sheet_num_by_id = {s["sheet_id"]: s["drawing_number"] for s in sheets}

    events = []

    def emit(stage, etype, label, payload=None, evidence=None, status="evidenced"):
        events.append({
            "seq": len(events),
            "stage": stage,
            "type": etype,
            "label": label,
            "payload": payload or {},
            "evidence": evidence or {},
            "status": status,
        })

    # ---------- ① 工程开卷 ----------
    dat = datums.get("datums", {})
    zero = dat.get("zero_datum_absolute_elevation_m", {})
    emit(
        "open", "project_open",
        f"工程开卷：{project['name']} · 子项 {building['name']}"
        f"（{dat.get('structure_type', {}).get('value', '?')}，"
        f"{dat.get('foundation_type', {}).get('value', '?')}）",
        payload={
            "project": project["name"],
            "building": building["name"],
            "building_code": building.get("code"),
            "structure_type": dat.get("structure_type", {}).get("value"),
            "foundation_type": dat.get("foundation_type", {}).get("value"),
            "design_working_life_years": dat.get("design_working_life_years", {}).get("value"),
            "seismic_intensity": dat.get("seismic_precautionary_intensity", {}).get("value"),
        },
        evidence={"drawing_number": "N01", **trim_refs(building.get("evidence_refs"))},
    )
    emit(
        "open", "datum",
        f"确立竖向基准：±0.000 = 绝对高程 {zero.get('value')}m"
        f"（{dat.get('elevation_system', {}).get('value', '')}）",
        payload={
            "zero_datum_absolute_elevation_m": zero.get("value"),
            "elevation_system": dat.get("elevation_system", {}).get("value"),
            "resolved_datum_count": sum(
                1 for v in dat.values() if isinstance(v, dict) and v.get("status") == "resolved"
            ),
        },
        evidence={"drawing_number": "N01", **trim_refs(zero.get("evidence_refs"))},
    )
    north = frame["north_orientation"]
    emit(
        "open", "north",
        f"指北针识读：北偏角 {north['north_angle_deg']:.2f}°（暂定，单样本未交叉核验）",
        payload={
            "north_angle_deg": round(north["north_angle_deg"], 4),
            "north_angle_rad": north["north_angle_rad"],
            "basis": north.get("basis", {}).get("method"),
        },
        evidence={"drawing_number": "F01", **trim_refs(north.get("evidence_refs"))},
        status="provisional",
    )

    # ---------- ② 逐页框定 12 页图纸 ----------
    seq_by_num = {d["drawing_number"]: d.get("sequence", 999) for d in declared}
    role_by_num = {d["drawing_number"]: d.get("discipline") for d in declared}
    sheets_sorted = sorted(sheets, key=lambda s: seq_by_num.get(s["drawing_number"], 999))
    for s in sheets_sorted:
        tb = title_blocks.get(s.get("title_block_ref"), {})
        emit(
            "sheets", "sheet",
            f"框定图纸 {s['drawing_number']}《{s['title']}》",
            payload={
                "drawing_number": s["drawing_number"],
                "title": s["title"],
                "discipline": role_by_num.get(s["drawing_number"]),
                "scale": tb.get("scale"),
                "declared_format": next(
                    (d.get("declared_format") for d in declared
                     if d["drawing_number"] == s["drawing_number"]), None),
            },
            evidence={
                "drawing_number": s["drawing_number"],
                **trim_refs([s["sheet_id"], s.get("title_block_ref")]),
            },
        )

    # ---------- ③ 目录核对闸门 ----------
    declared_nums = sorted(d["drawing_number"] for d in declared)
    actual_nums = sorted(s["drawing_number"] for s in sheets)
    gate_pass = declared_nums == actual_nums
    emit(
        "gate", "directory_gate",
        f"目录核对闸门：目录声明 {len(declared_nums)} 页 vs 实际框定 {len(actual_nums)} 页"
        f" → {'PASS 一致' if gate_pass else 'FAIL 不一致'}",
        payload={
            "declared": declared_nums,
            "actual": actual_nums,
            "pass": gate_pass,
        },
        evidence={"drawing_number": "N06",
                  **trim_refs([directory["drawing_directory_id"]])},
        status="evidenced" if gate_pass else "incomplete",
    )

    # ---------- ④ 轴网成形 ----------
    emit(
        "grid", "grid_system",
        f"轴网系统成形：{grid_system['name']}"
        f"（正交，见图 {'/'.join(grid_system.get('source_views', []))}）",
        payload={
            "axis_count": len(grid_system.get("axis_refs", [])),
            "intersection_count": len(grid_system.get("intersection_refs", [])),
            "orthogonal": grid_system.get("orthogonal"),
            "source_views": grid_system.get("source_views"),
        },
        evidence={"drawing_number": "F01", **trim_refs([grid_system["grid_system_id"]])},
    )
    axes_sorted = sorted(
        grid_axes, key=lambda a: (a["fixed_coordinate"], a["position"]))
    for a in axes_sorted:
        if a["fixed_coordinate"] == "x":
            start = scene_xy(a["position"], ax_y[0] - 1200)
            end = scene_xy(a["position"], ax_y[-1] + 1200)
        else:
            start = scene_xy(ax_x[0] - 1200, a["position"])
            end = scene_xy(ax_x[-1] + 1200, a["position"])
        emit(
            "grid", "grid_axis",
            f"识别轴线 {a['label']}（{'X' if a['fixed_coordinate'] == 'x' else 'Y'}="
            f"{a['position'] * MM:.3f}m，见 {len(a.get('geometry_refs', []))} 张图）",
            payload={
                "axis_label": a["label"],
                "fixed_coordinate": a["fixed_coordinate"],
                "position_m": round(a["position"] * MM, 4),
                "start": start,
                "end": end,
                "sheet_count": len(a.get("geometry_refs", [])),
            },
            evidence={
                "drawing_number": "/".join(
                    g.get("drawing_number", "?") for g in a.get("geometry_refs", [])),
                **trim_refs(a.get("evidence_refs")),
            },
        )
    axis_pos = {a["grid_axis_id"]: a for a in grid_axes}
    for it in grid_ints:
        ax_refs = it.get("axis_refs", [])
        xa = next((axis_pos[r] for r in ax_refs if axis_pos[r]["fixed_coordinate"] == "x"), None)
        ya = next((axis_pos[r] for r in ax_refs if axis_pos[r]["fixed_coordinate"] == "y"), None)
        pos = scene_xy(xa["position"], ya["position"])
        lbl = intersection_label(it["grid_intersection_id"])
        emit(
            "grid", "grid_intersection",
            f"标定轴交点 {lbl}（{xa['position'] * MM:.3f}, {ya['position'] * MM:.3f}）m",
            payload={"label": lbl, "position": pos},
            evidence=trim_refs([it["grid_intersection_id"]]),
        )

    # ---------- ⑤ 标高系 ----------
    level_order = ["基础顶", "桩顶", "屋面"]
    lv_items = sorted(
        level_res.get("levels", {}).items(),
        key=lambda kv: level_order.index(kv[1]["level_name"])
        if kv[1]["level_name"] in level_order else 99,
    )
    for lid, lv in lv_items:
        emit(
            "levels", "level",
            f"落定标高：{lv['level_name']} = {lv['elevation_m']:+.3f}m（{lv['origin']}）",
            payload={
                "name": lv["level_name"],
                "elevation_m": lv["elevation_m"],
                "origin": lv["origin"],
                "reason": lv.get("reason"),
            },
            evidence=trim_refs(lv.get("evidence_refs")),
        )

    # ---------- ⑥ 构件识别（54 候选 + 2 条观察叙事） ----------
    kind_cn = {"column": "柱", "pile": "桩", "pile_cap_foundation": "承台",
               "beam": "梁", "slab": "板"}
    sheet_order = {"F01": 0, "F02": 1, "W01": 2, "B01": 3, "S01": 4}
    def cand_sheet(c):
        return sheet_num_by_id.get(c.get("sheet_ref"), "?")
    cands_sorted = sorted(
        candidates,
        key=lambda c: (sheet_order.get(cand_sheet(c), 9), c["candidate_group_id"]))

    # 梁/板观察叙事（数据取自候选组 recognition_basis 诊断）
    beam_cands = [c for c in candidates if c["candidate_kind"] == "beam"]
    slab_cands = [c for c in candidates if c["candidate_kind"] == "slab"]
    beam_diag = (beam_cands[0].get("recognition_basis") or {}).get("diagnostics", {}) if beam_cands else {}
    slab_type = next((o for o in l6_objects if o["object_type"] == "SlabType"), None)

    def emit_beam_narrative():
        pairing = beam_diag.get("pairing", {})
        leader = beam_diag.get("leader_binding", {})
        emit(
            "candidates", "observation",
            f"梁观察（B01 双线配对）：{pairing.get('input_lines')} 条梁线 → "
            f"{pairing.get('paired_runs')} 条成对中心线；"
            f"{leader.get('leader_count')} 组引线平法标注绑定 {leader.get('bound')} 组"
            f"（无未配对/歧义轴位）",
            payload={
                "drawing_number": "B01",
                "input_lines": pairing.get("input_lines"),
                "paired_runs": pairing.get("paired_runs"),
                "leader_count": leader.get("leader_count"),
                "leader_bound": leader.get("bound"),
                "method": (beam_cands[0].get("recognition_basis") or {}).get("method"),
            },
            evidence={"drawing_number": "B01",
                      **trim_refs(beam_cands[0].get("evidence_refs"))},
        )

    def emit_slab_narrative():
        marks = sorted({(c.get("member_mark_candidates") or [{}])[0].get("value")
                        for c in slab_cands if c.get("member_mark_candidates")})
        emit(
            "candidates", "observation",
            f"板观察（S01 板胞细分）：以梁中心线细分 {len(slab_cands)} 个板胞，"
            f"胞内标注 {'/'.join(m for m in marks if m)}"
            f"（h={slab_type['thickness_mm']:g}mm，{slab_type['thickness_basis']}）",
            payload={
                "drawing_number": "S01",
                "cell_count": len(slab_cands),
                "marks": [m for m in marks if m],
                "thickness_mm": slab_type.get("thickness_mm"),
                "method": (slab_cands[0].get("recognition_basis") or {}).get("method"),
            },
            evidence={"drawing_number": "S01",
                      **trim_refs(slab_cands[0].get("evidence_refs"))},
        )

    narrated = set()
    for c in cands_sorted:
        num_pre = cand_sheet(c)
        if num_pre == "B01" and "beam" not in narrated:
            narrated.add("beam"); emit_beam_narrative()
        if num_pre == "S01" and "slab" not in narrated:
            narrated.add("slab"); emit_slab_narrative()
        num = cand_sheet(c)
        marks = c.get("member_mark_candidates") or []
        mark = marks[0]["value"] if marks else None
        bbox = c["bbox"]  # 建筑局部 mm
        p0 = scene_xy(bbox[0], bbox[1])
        p1 = scene_xy(bbox[2], bbox[3])
        prof = c.get("profile_candidate") or {}
        kind = c["candidate_kind"]
        emit(
            "candidates", "candidate",
            f"识别候选：{kind_cn.get(kind, kind)}"
            f"{'（' + mark + '）' if mark else ''} @{num}"
            f" 截面{prof.get('kind', '?')} "
            f"{'%g×%g' % (prof.get('width'), prof.get('depth')) if prof.get('width') else ''}mm",
            payload={
                "kind": kind,
                "mark": mark,
                "drawing_number": num,
                "bbox_scene": [p0, p1],
                "center_scene": scene_xy(c["center"][0], c["center"][1]),
                "profile": {k: prof.get(k) for k in ("kind", "width", "depth", "diameter", "unit")},
                "candidate_group_id": c["candidate_group_id"],
            },
            evidence={"drawing_number": num, **trim_refs(c.get("evidence_refs"))},
        )

    # ---------- ⑦ 定型升格（L6：88 对象逐个） ----------
    def prof_text(p):
        if not p:
            return "?"
        if p.get("kind") == "square":
            return f"{p['width']:g}×{p['depth']:g}"
        if p.get("kind") == "rectangle":
            return f"{p['width']:g}×{p['depth']:g}"
        if p.get("diameter"):
            return f"D{p['diameter']:g}"
        return p.get("kind", "?")

    col_types = [o for o in l6_objects if o["object_type"] == "ColumnType"]
    pile_types = [o for o in l6_objects if o["object_type"] == "PileType"]
    cap_types = [o for o in l6_objects if o["object_type"] == "PileCapType"]
    beam_types = [o for o in l6_objects if o["object_type"] == "BeamType"]
    slab_types = [o for o in l6_objects if o["object_type"] == "SlabType"]
    col_runs = [o for o in l6_objects if o["object_type"] == "ColumnRun"]
    col_segs = {o["column_run_ref"]: o for o in l6_objects
                if o["object_type"] == "ColumnDesignSegment"}
    pile_insts = [o for o in l6_objects if o["object_type"] == "PileInstance"]
    cap_insts = [o for o in l6_objects if o["object_type"] == "PileCapInstance"]
    beam_insts = [o for o in l6_objects if o["object_type"] == "BeamInstance"]
    beam_segs = {o["beam_instance_ref"]: o for o in l6_objects
                 if o["object_type"] == "BeamDesignSegment"}
    slab_insts = [o for o in l6_objects if o["object_type"] == "SlabInstance"]

    for t in sorted(col_types, key=lambda o: o.get("member_marks", [""])[0]):
        mat = (t.get("material") or {})
        emit(
            "l6", "l6_type",
            f"定型：柱类型 {'/'.join(t.get('member_marks', []))}"
            f" 截面{prof_text(t.get('profile'))}mm"
            f" 材料{mat.get('material', '?')} {mat.get('strength_grade', '')}",
            payload={
                "object_type": "ColumnType",
                "object_id": t["object_id"],
                "marks": t.get("member_marks"),
                "profile": t.get("profile"),
                "material": mat.get("strength_grade"),
            },
            evidence={"drawing_number": "W01", **trim_refs([t["object_id"]])},
        )
    for t in pile_types:
        emit(
            "l6", "l6_type",
            f"定型：桩类型 {'/'.join(t.get('pile_marks', []))}"
            f"（{'; '.join(t.get('type_designations', []))}）截面{prof_text(t.get('profile'))}mm",
            payload={
                "object_type": "PileType",
                "object_id": t["object_id"],
                "marks": t.get("pile_marks"),
                "type_designations": t.get("type_designations"),
                "profile": t.get("profile"),
            },
            evidence={"drawing_number": "F01", **trim_refs([t["object_id"]])},
        )
    for t in cap_types:
        emit(
            "l6", "l6_type",
            f"定型：承台类型 {'/'.join(t.get('pile_cap_marks', []))}"
            f" 截面{prof_text(t.get('profile'))}mm"
            f"{'，板厚未落定' if t.get('vertical_thickness') is None else ''}",
            payload={
                "object_type": "PileCapType",
                "object_id": t["object_id"],
                "marks": t.get("pile_cap_marks"),
                "profile": t.get("profile"),
                "vertical_thickness": t.get("vertical_thickness"),
            },
            evidence={"drawing_number": "F02", **trim_refs([t["object_id"]])},
            status="evidenced" if t.get("vertical_thickness") is not None else "provisional",
        )
    for t in sorted(beam_types, key=lambda o: o.get("member_marks", [""])[0]):
        stirrup = ((t.get("reinforcement") or {}).get("stirrup") or {})
        stirrup_txt = ""
        if stirrup:
            stirrup_txt = (f"，箍筋{stirrup.get('grade', '')}φ{stirrup.get('dia')}"
                           f"@{stirrup.get('spacing_dense'):g}/{stirrup.get('spacing_normal'):g}"
                           f"({stirrup.get('legs')})")
        emit(
            "l6", "l6_type",
            f"定型：梁类型 {'/'.join(t.get('member_marks', []))}"
            f" 截面{prof_text(t.get('profile'))}mm{stirrup_txt}",
            payload={
                "object_type": "BeamType",
                "object_id": t["object_id"],
                "marks": t.get("member_marks"),
                "profile": t.get("profile"),
                "span_counts": t.get("span_counts"),
                "stirrup": stirrup or None,
            },
            evidence={"drawing_number": "B01", **trim_refs([t["object_id"]])},
        )
    for t in slab_types:
        emit(
            "l6", "l6_type",
            f"定型：板类型 {'/'.join(t.get('member_marks', []))}"
            f" 厚{t.get('thickness_mm'):g}mm（{t.get('thickness_basis')}）",
            payload={
                "object_type": "SlabType",
                "object_id": t["object_id"],
                "marks": t.get("member_marks"),
                "thickness_mm": t.get("thickness_mm"),
                "thickness_basis": t.get("thickness_basis"),
            },
            evidence={"drawing_number": "S01", **trim_refs([t["object_id"]])},
        )

    def run_key(r):
        loc = r.get("grid_location", {})
        return intersection_label(loc.get("intersection_ref", "?"))

    for r in sorted(col_runs, key=run_key):
        lbl = run_key(r)
        mark = (r.get("member_marks") or ["?"])[0]
        emit(
            "l6", "l6_instance",
            f"落位：柱 {mark} @轴交点 {lbl}",
            payload={
                "object_type": "ColumnRun",
                "object_id": r["object_id"],
                "mark": mark,
                "grid": lbl,
            },
            evidence={"drawing_number": "W01",
                      **trim_refs(r.get("assertion_refs") or [r["object_id"]])},
        )
        seg = col_segs.get(r["column_run_id"] if "column_run_id" in r else r["object_id"])
        if seg is None:
            seg = col_segs.get(r["object_id"])
        if seg is not None:
            scope = (seg.get("level_scope") or {}).get("source_expression", "?")
            emit(
                "l6", "l6_instance",
                f"定段：柱 {mark} 竖向适用范围 {scope}",
                payload={
                    "object_type": "ColumnDesignSegment",
                    "object_id": seg["object_id"],
                    "mark": mark,
                    "level_scope": scope,
                },
                evidence={"drawing_number": "W01", **trim_refs([seg["object_id"]])},
            )

    def inst_key(o, ref_key):
        loc = o.get("grid_location", {})
        return intersection_label(loc.get("intersection_ref", "?"))

    for p in sorted(pile_insts, key=lambda o: o["object_id"]):
        lbl = inst_key(p, "intersection_ref")
        emit(
            "l6", "l6_instance",
            f"落位：桩 {p.get('pile_mark', '?')} @轴 {lbl} 附近",
            payload={
                "object_type": "PileInstance",
                "object_id": p["object_id"],
                "mark": p.get("pile_mark"),
                "grid": lbl,
            },
            evidence={"drawing_number": "F01",
                      **trim_refs([p.get("candidate_group_ref"), p["object_id"]])},
        )
    for p in sorted(cap_insts, key=lambda o: o["object_id"]):
        lbl = inst_key(p, "intersection_ref")
        emit(
            "l6", "l6_instance",
            f"落位：承台 {p.get('pile_cap_mark', '?')} @轴 {lbl} 附近",
            payload={
                "object_type": "PileCapInstance",
                "object_id": p["object_id"],
                "mark": p.get("pile_cap_mark"),
                "grid": lbl,
            },
            evidence={"drawing_number": "F02",
                      **trim_refs([p.get("candidate_group_ref"), p["object_id"]])},
        )
    for b in sorted(beam_insts, key=lambda o: (o.get("member_mark", ""), o["object_id"])):
        ax = b.get("axis") or {}
        mark = b.get("member_mark", "?")
        emit(
            "l6", "l6_instance",
            f"落位：梁 {mark} 沿{(ax.get('orientation') or '?').upper()}向 "
            f"{ax.get('start', ['?'])[0 if ax.get('orientation') == 'x' else 1] * MM:.3f}~"
            f"{ax.get('end', ['?'])[0 if ax.get('orientation') == 'x' else 1] * MM:.3f}m"
            f"（长{(ax.get('length') or 0) * MM:.1f}m，双线宽{ax.get('double_line_width'):g}mm）",
            payload={
                "object_type": "BeamInstance",
                "object_id": b["object_id"],
                "mark": mark,
                "orientation": ax.get("orientation"),
                "start_m": [round(v * MM, 4) for v in (ax.get("start") or [])],
                "end_m": [round(v * MM, 4) for v in (ax.get("end") or [])],
                "length_m": round((ax.get("length") or 0) * MM, 4),
                "span_count": ax.get("span_count_from_annotation"),
            },
            evidence={"drawing_number": "B01",
                      **trim_refs(ax.get("evidence_refs") or [b["object_id"]])},
        )
        seg = beam_segs.get(b["object_id"])
        if seg is not None:
            scope = (seg.get("level_scope") or {}).get("source_expression", "?")
            emit(
                "l6", "l6_instance",
                f"定段：梁 {mark} 竖向适用范围 {scope}",
                payload={
                    "object_type": "BeamDesignSegment",
                    "object_id": seg["object_id"],
                    "mark": mark,
                    "level_scope": scope,
                },
                evidence={"drawing_number": "B01", **trim_refs([seg["object_id"]])},
            )
    for s in sorted(slab_insts, key=lambda o: o["object_id"]):
        bb = (s.get("boundary") or {}).get("bbox") or [0, 0, 0, 0]
        emit(
            "l6", "l6_instance",
            f"落位：板 {s.get('member_mark', '?')} 板胞 "
            f"[{bb[0] * MM:.2f},{bb[1] * MM:.2f}]~[{bb[2] * MM:.2f},{bb[3] * MM:.2f}]m",
            payload={
                "object_type": "SlabInstance",
                "object_id": s["object_id"],
                "mark": s.get("member_mark"),
                "bbox_m": [round(v * MM, 4) for v in bb],
            },
            evidence={"drawing_number": "S01",
                      **trim_refs([s.get("candidate_group_ref"), s["object_id"]])},
        )

    # ---------- ⑧ 三维成型（54 参数化几何） ----------
    # 桩表行（桩竖向参数的逐字证据来源）
    pile_row = None
    for t in tables.get("tables", []):
        rows = (t.get("sections", {}).get("pile_schedule", {}) or {}).get("rows", [])
        if rows:
            pile_row = rows[0]["values"]
            break

    def geom_meta(g):
        """返回 (mark, grid_label, drawing_number, material, extra)"""
        bo = by_id.get(g.get("building_object_ref", ""), {})
        cls = g["element_class"]
        if cls == "column":
            run = by_id.get(bo.get("column_run_ref", ""), {})
            ctype = by_id.get(g.get("column_type_ref") or bo.get("column_type_ref", ""), {})
            mark = (ctype.get("member_marks") or run.get("member_marks") or ["?"])[0]
            loc = run.get("grid_location", {})
            lbl = intersection_label(loc.get("intersection_ref", "?"))
            mat = (ctype.get("material") or {}).get("strength_grade")
            return mark, lbl, "W01", mat, {}
        if cls == "pile":
            loc = bo.get("grid_location", {})
            lbl = intersection_label(loc.get("intersection_ref", "?"))
            ptype = by_id.get(bo.get("pile_type_ref", ""), {})
            extra = {"type_designations": ptype.get("type_designations")}
            if pile_row:
                extra["schedule_values"] = {
                    "top_elevation_relative_m": pile_row.get("top_elevation_relative_m"),
                    "pile_length_m": pile_row.get("pile_length_m"),
                    "source_text": pile_row.get("pile_type_text"),
                }
            return bo.get("pile_mark", "?"), lbl, "F01", None, extra
        if cls == "beam":
            inst = by_id.get(bo.get("beam_instance_ref", ""), {})
            ax = inst.get("axis") or {}
            loc = inst.get("grid_location", {})
            lbl = intersection_label(loc.get("intersection_ref", "?"))
            extra = {
                "orientation": ax.get("orientation"),
                "axis_start_scene": scene_xy(ax["start"][0], ax["start"][1]) if ax.get("start") else None,
                "axis_end_scene": scene_xy(ax["end"][0], ax["end"][1]) if ax.get("end") else None,
                "length_m": round((ax.get("length") or 0) * MM, 4),
                "span_count": ax.get("span_count_from_annotation"),
            }
            return inst.get("member_mark", "?"), lbl, "B01", None, extra
        if cls == "slab":
            bb = (bo.get("boundary") or {}).get("bbox")
            extra = {}
            if bb:
                extra["bbox_scene"] = [scene_xy(bb[0], bb[1]), scene_xy(bb[2], bb[3])]
                extra["bbox_m"] = [round(v * MM, 4) for v in bb]
            return bo.get("member_mark", "?"), "—", "S01", None, extra
        # pile_cap
        loc = bo.get("grid_location", {})
        lbl = intersection_label(loc.get("intersection_ref", "?"))
        return bo.get("pile_cap_mark", "?"), lbl, "F02", None, {}

    # 建造顺序：桩(打入) → 承台(缺参幽灵) → 柱 → 梁 → 板
    class_order = {"pile": 0, "pile_cap": 1, "column": 2, "beam": 3, "slab": 4}
    geoms_sorted = sorted(
        param_geoms,
        key=lambda g: (class_order.get(g["element_class"], 9), g["object_id"]))
    complete_count = 0
    incomplete_count = 0
    class_counts = {}
    for g in geoms_sorted:
        prof = profiles.get(g["profile_ref"]) if g.get("profile_ref") else None
        plc = placements[g["placement_ref"]]
        mark, lbl, num, mat, extra = geom_meta(g)
        pm = (prof or {}).get("parameters_m", {})
        origin = plc["origin_m"]
        pos = scene_xy_m(origin[0], origin[1])
        missing = g.get("missing_parameters") or []
        complete = not missing and g.get("height_m") is not None
        cls = g["element_class"]
        payload = {
            "element_class": cls,
            "mark": mark,
            "grid": lbl,
            "drawing_number": num,
            "shape": (prof or {}).get("shape"),
            "width_m": pm.get("width"),
            "depth_m": pm.get("depth"),
            "origin_scene": pos,
            "origin_local_m": [round(v, 4) for v in origin],
            "rotation_rad": plc.get("rotation_radians", 0.0),
            "bottom_m": g.get("bottom_elevation_m"),
            "top_m": g.get("top_elevation_m"),
            "height_m": g.get("height_m"),
            "material": mat,
            "missing_parameters": missing,
            "vertical_basis": g.get("vertical_basis"),
            "operation": g.get("operation"),
            "object_id": g["object_id"],
            "building_object_ref": g.get("building_object_ref"),
            **extra,
        }
        cls_cn = {"column": "柱", "pile": "桩", "pile_cap": "承台",
                  "beam": "梁", "slab": "板"}[cls]
        if complete:
            complete_count += 1
            class_counts[cls] = class_counts.get(cls, 0) + 1
            if cls == "pile":
                sv = extra.get("schedule_values") or {}
                label = (f"成型：桩 {mark} @{lbl} "
                         f"{pm.get('width'):g}×{pm.get('depth'):g}m "
                         f"{g['bottom_elevation_m']:+.3f}~{g['top_elevation_m']:+.3f}m"
                         f"（H={g['height_m']:g}m；桩表逐字：顶"
                         f"{sv.get('top_elevation_relative_m')}m/长{sv.get('pile_length_m')}m，"
                         f"底=顶-长={g['top_elevation_m']:g}-{g['height_m']:g}"
                         f"={g['bottom_elevation_m']:g}）")
            elif cls == "beam":
                label = (f"成型：梁 {mark} 沿{(extra.get('orientation') or '?').upper()}向 "
                         f"长{extra.get('length_m'):g}m 截面"
                         f"{pm.get('width'):g}×{g['height_m']:g}m "
                         f"顶{g['top_elevation_m']:+.3f} 底{g['bottom_elevation_m']:+.3f}m")
            elif cls == "slab":
                bbm = extra.get("bbox_m") or [0, 0, 0, 0]
                label = (f"成型：板 {mark} 板胞[{bbm[0]:.2f},{bbm[1]:.2f}]~"
                         f"[{bbm[2]:.2f},{bbm[3]:.2f}]m 厚{g['height_m']:g}m "
                         f"板顶{g['top_elevation_m']:+.3f}m")
            else:
                label = (f"成型：{cls_cn} {mark} @{lbl} "
                         f"{pm.get('width'):g}×{pm.get('depth'):g}m "
                         f"{g['bottom_elevation_m']:+.3f}~{g['top_elevation_m']:+.3f}m"
                         f"（H={g['height_m']:g}m）")
            status = "evidenced"
        else:
            incomplete_count += 1
            label = (f"缺参呈现：{cls_cn} {mark} @{lbl} 平面{pm.get('width'):g}×"
                     f"{pm.get('depth'):g}m，缺竖向参数（{'、'.join(missing)}）")
            status = "incomplete"
        emit(
            "geometry", "geometry",
            label,
            payload=payload,
            evidence={"drawing_number": num,
                      **trim_refs(g.get("assertion_refs"))},
            status=status,
        )

    # ---------- ⑨ 完工总览 ----------
    totals = {
        "sheets": len(sheets),
        "declared_sheets": len(declared),
        "grid_axes": len(grid_axes),
        "grid_intersections": len(grid_ints),
        "levels": len(lv_items),
        "candidates": len(candidates),
        "l6_objects": len(l6_objects),
        "geometries": len(param_geoms),
        "geometries_complete": complete_count,
        "geometries_incomplete": incomplete_count,
        "columns_formed": class_counts.get("column", 0),
        "piles_formed": class_counts.get("pile", 0),
        "beams_formed": class_counts.get("beam", 0),
        "slabs_formed": class_counts.get("slab", 0),
        "datums_resolved": sum(
            1 for v in dat.values() if isinstance(v, dict) and v.get("status") == "resolved"),
        "notes_rules": notes.get("rule_count"),
    }
    emit(
        "done", "summary",
        f"完工总览：{totals['sheets']}页图纸 / {totals['grid_axes']}轴 "
        f"{totals['grid_intersections']}交点 / {totals['levels']}标高 / "
        f"{totals['candidates']}候选 → {totals['l6_objects']}个L6对象 → "
        f"{totals['geometries']}参数化几何（成型{complete_count}："
        f"{totals['piles_formed']}桩+{totals['columns_formed']}柱+"
        f"{totals['beams_formed']}梁+{totals['slabs_formed']}板；"
        f"{incomplete_count}承台缺参待补）",
        payload=totals,
    )

    # ---------- 写出 ----------
    stage_defs = [
        ("open", "开卷"), ("sheets", "框定"), ("gate", "目录"), ("grid", "轴网"),
        ("levels", "标高"), ("candidates", "识别"), ("l6", "定型"),
        ("geometry", "成型"), ("done", "完工"),
    ]
    stage_counts = {sid: 0 for sid, _ in stage_defs}
    for e in events:
        stage_counts[e["stage"]] += 1

    out = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source_dir": str(SOURCE_DIR),
            "project": project["name"],
            "building": building["name"],
            "scene": {
                "offset_m": offset_m,
                "extent": extent,
                "north_angle_deg": round(north["north_angle_deg"], 4),
                "zero_datum_absolute_elevation_m": zero.get("value"),
            },
            "stages": [
                {"id": sid, "name": name, "count": stage_counts[sid]}
                for sid, name in stage_defs
            ],
            "totals": totals,
        },
        "events": events,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "events.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    # ---------- 自检 ----------
    print(f"已写出 {out_path}（共 {len(events)} 个事件）")
    for sid, name in stage_defs:
        print(f"  {name}({sid}): {stage_counts[sid]}")
    cand_events = sum(1 for e in events if e["type"] == "candidate")
    checks = [
        ("图纸事件=12", stage_counts["sheets"] == 12),
        ("轴网事件=1系统+6轴+8交点=15", stage_counts["grid"] == 15),
        ("候选事件=54（+2观察叙事）", cand_events == 54 and stage_counts["candidates"] == 56),
        ("L6事件=88", stage_counts["l6"] == 88),
        ("几何事件=54", stage_counts["geometry"] == 54),
        ("成型47（14桩+8柱+13梁+12板）+缺参7承台",
         complete_count == 47 and incomplete_count == 7
         and class_counts.get("pile") == 14 and class_counts.get("column") == 8
         and class_counts.get("beam") == 13 and class_counts.get("slab") == 12),
    ]
    ok = True
    for desc, passed in checks:
        print(f"  [{'OK' if passed else 'FAIL'}] {desc}")
        ok = ok and passed
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
