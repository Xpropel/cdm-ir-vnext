"""按 normalize 类型号投影到已入座门窗。不就近；窗不贴墙底+900。

竖向字段只抄门窗高度提取器已写值。高度器未跑或该樘未解 → 保持 unresolved。
禁止 Path A 现场计算、禁止 900 回退。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.opening_style.envelope import PREVIEW_STYLE_STATUSES
from cdm_ir.disciplines.architecture.rules.mark_syntax import class_hint, normalize_type_mark

SILL_FORBIDDEN_MM = 900.0
MATCH_BASIS = "type_mark"
LOCAL_COORDS = "local_style_only"
HEIGHT_FIELDS = (
    "sill_mm",
    "sill_status",
    "sill_origin",
    "height_mm",
    "height_status",
    "z_bottom",
    "z_top",
    "z_status",
    "wall_z0",
    "wall_z1",
    "path",
)


def instantiate_by_type_mark(
    styles: Sequence[Mapping[str, Any]],
    members: Sequence[Mapping[str, Any]],
    *,
    hosts: Mapping[str, Mapping[str, Any]] | None = None,
    heights_by_group: Mapping[str, Mapping[str, Any]] | None = None,
    sheet_z: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    by_mark = {str(item.get("mark") or ""): item for item in styles if item.get("mark")}
    hosts = hosts or {}
    heights_by_group = heights_by_group or {}
    sheet_z = sheet_z or {}
    found: list[dict[str, Any]] = []
    for member in members:
        mark = normalize_type_mark(member.get("mark"))
        if mark is None:
            continue
        group_id = str(member.get("candidate_group_id") or "")
        if not group_id:
            continue
        kind = str(member.get("candidate_kind") or member.get("kind") or "")
        style = by_mark.get(mark)
        host = hosts.get(group_id)
        conflict = bool(style and str(style.get("style_status") or "") == "schedule_conflict")
        host_resolved = bool(host and host.get("host_resolved"))
        drawing = str(member.get("drawing_number") or "")
        zinfo = sheet_z.get(drawing) if drawing else None
        storey = str((zinfo or {}).get("storey_label") or "") or None
        height = heights_by_group.get(group_id)
        vertical = _vertical_from_height(height)
        if vertical.get("storey"):
            storey = vertical["storey"]
        style_status = (style or {}).get("style_status") or "unresolved"
        preview_ready = (
            bool(style)
            and not conflict
            and style_status in PREVIEW_STYLE_STATUSES
            and style.get("thickness_status") == "assumed_test"
        )
        evidence = list(member.get("evidence_refs") or ())
        for ref in (height or {}).get("evidence") or (height or {}).get("evidence_refs") or ():
            text = str(ref or "").strip()
            if text and text not in evidence:
                evidence.append(text)
        found.append(
            {
                "schema_id": "cdm.opening_style/0.1.0",
                "schema_version": "0.1.0",
                "kind": "opening_style_instance",
                "mark": mark,
                "class_hint": class_hint(mark),
                "candidate_kind": kind,
                "candidate_group_id": group_id,
                "drawing_number": member.get("drawing_number") or (height or {}).get("drawing"),
                "drawing": (height or {}).get("drawing") or member.get("drawing_number"),
                "storey_label": storey,
                "storey": storey,
                "match_basis": MATCH_BASIS,
                "not_nearest_opening": True,
                "style_status": style_status,
                "true_3d": False,
                "preview_ready": preview_ready,
                "solid_ready": False,
                "assumed": preview_ready,
                "host_resolved": host_resolved,
                "host_wall_ref": (host or {}).get("host_wall_ref"),
                "coords": LOCAL_COORDS,
                "z_bottom": vertical["z_bottom"],
                "z_top": vertical["z_top"],
                "z_status": vertical["z_status"],
                "sill_mm": vertical["sill_mm"],
                "sill_status": vertical["sill_status"],
                "sill_origin": vertical["sill_origin"],
                "sill_forbidden_mm": SILL_FORBIDDEN_MM,
                "height_mm": vertical["height_mm"],
                "height_status": vertical["height_status"],
                "wall_z0": vertical["wall_z0"],
                "wall_z1": vertical["wall_z1"],
                "path": vertical["path"],
                "thickness_mm": style.get("thickness_mm") if preview_ready else None,
                "thickness_status": "assumed_test" if preview_ready else "unresolved",
                "not_a_wall_boolean": True,
                "boolean_voids": [],
                "source_record_id": member.get("source_record_id"),
                "occurrence_id": member.get("occurrence_id"),
                "evidence_refs": evidence,
                "evidence": list(evidence),
            }
        )
    found.sort(
        key=lambda item: (
            str(item.get("drawing_number") or ""),
            str(item.get("mark") or ""),
            str(item.get("candidate_group_id") or ""),
        )
    )
    return found


def _vertical_from_height(height: Mapping[str, Any] | None) -> dict[str, Any]:
    empty = {
        "sill_mm": None,
        "sill_status": "unresolved",
        "sill_origin": None,
        "height_mm": None,
        "height_status": "unresolved",
        "z_bottom": None,
        "z_top": None,
        "z_status": "unresolved",
        "wall_z0": None,
        "wall_z1": None,
        "path": None,
        "storey": None,
    }
    if not height:
        return empty
    found = dict(empty)
    for key in HEIGHT_FIELDS:
        if key in height:
            found[key] = height.get(key)
    found["storey"] = height.get("storey") or height.get("storey_label")
    if found["sill_status"] != "evidenced" or found["sill_mm"] is None:
        found["sill_mm"] = None
        found["sill_status"] = "unresolved"
        found["sill_origin"] = None
        found["z_bottom"] = None
        found["z_top"] = None
        found["z_status"] = "unresolved"
        found["wall_z0"] = None
        found["wall_z1"] = None
    return found
