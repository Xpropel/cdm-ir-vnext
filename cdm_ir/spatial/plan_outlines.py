"""闭合轮廓、圆/弧/样条，以及视图内非包装 INSERT。

开口线已由 line_buckets 入桶。闭合曲线和功能块引用若只出现在
sheet-packages 里，覆盖率会停在 sorted_only。这里补登记。
不按块名给构件身份。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import CadFacts
from cdm_ir.dialects import get_dialect_pack
from cdm_ir.primitives.coords import paper_diameter_mm, parse_sheet_scale
from cdm_ir.primitives.view_collect import (
    bbox4,
    center_in_bbox,
    occurrence_world_bbox,
    source_record_id,
)

OUTLINE_DXF = frozenset(
    {"LWPOLYLINE", "POLYLINE", "CIRCLE", "ARC", "SPLINE", "ELLIPSE"}
)
MIN_CIRCLE_RADIUS_MM = 20.0
SHEET_SPAN_FRACTION = 0.45


def collect_plan_outlines(
    contexts: Sequence[Mapping[str, Any]],
    *,
    revision: str,
    facts: CadFacts,
) -> list[dict[str, Any]]:
    """每页视图内的闭合轮廓 / 圆 / 弧 / 样条，各写一条带 source-record 的观察。"""

    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for context in contexts:
        view_bbox = bbox4(context.get("bbox"))
        if view_bbox is None:
            continue
        scale = parse_sheet_scale(context)
        drawing = str(context.get("drawing_number") or "")
        for source in facts.objects:
            dxf = str(source.get("dxf") or "")
            if dxf not in OUTLINE_DXF:
                continue
            handle = str(source.get("handle") or "").upper()
            if not handle or handle in seen:
                continue
            geometry = facts.geometries.get(str(source.get("geometry_ref") or ""), {})
            data = geometry.get("data") if isinstance(geometry, Mapping) else None
            if not isinstance(data, Mapping):
                continue
            if dxf in {"LWPOLYLINE", "POLYLINE"} and not data.get("closed"):
                continue
            if dxf == "CIRCLE":
                try:
                    radius = float(data.get("radius") or 0.0)
                except (TypeError, ValueError):
                    continue
                if radius < MIN_CIRCLE_RADIUS_MM:
                    continue
                paper = paper_diameter_mm(radius, scale)
                if 7.0 <= paper <= 11.0:
                    continue
            for occurrence in facts.occurrences_by_object.get(
                str(source.get("source_id") or ""), ()
            ):
                occurrence_bbox = occurrence_world_bbox(
                    source, occurrence, facts.geometries, facts.transforms
                )
                if occurrence_bbox is None or not center_in_bbox(occurrence_bbox, view_bbox):
                    continue
                ref = source_record_id(revision, handle)
                seen.add(handle)
                rows.append(
                    {
                        "kind": "plan_outline",
                        "dxf": dxf,
                        "handle": handle,
                        "drawing_number": drawing,
                        "source_record_id": ref,
                        "evidence_refs": [ref],
                        "recognition_basis": {
                            "method": "closed_or_curve_outline",
                            "layer_as_hard_gate": False,
                            "member_identity": False,
                        },
                    }
                )
                break
    return rows


def _block_names(facts: CadFacts) -> dict[str, str]:
    return {
        str(item.get("source_id") or ""): str(item.get("name") or "")
        for item in facts.objects
        if item.get("object_type") == "block" and item.get("source_id")
    }


def collect_plan_inserts(
    contexts: Sequence[Mapping[str, Any]],
    *,
    revision: str,
    facts: CadFacts,
) -> list[dict[str, Any]]:
    """视图内非包装、非 logo 的 INSERT。只登记出现，不给构件身份。"""

    names = _block_names(facts)
    pack = get_dialect_pack()
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for context in contexts:
        view_bbox = bbox4(context.get("bbox"))
        if view_bbox is None:
            continue
        view_w = abs(view_bbox[2] - view_bbox[0])
        view_h = abs(view_bbox[3] - view_bbox[1])
        drawing = str(context.get("drawing_number") or "")
        for source in facts.objects:
            if str(source.get("dxf") or "") != "INSERT":
                continue
            handle = str(source.get("handle") or "").upper()
            if not handle or handle in seen:
                continue
            name = names.get(str(source.get("definition_ref") or ""), "") or str(
                source.get("definition_name") or ""
            )
            if name in pack.logo_block_names or name in pack.title_frame_blocks:
                continue
            if name.endswith("_ArchTick") or name.endswith("_TSDBK"):
                continue
            for occurrence in facts.occurrences_by_object.get(
                str(source.get("source_id") or ""), ()
            ):
                box = occurrence_world_bbox(
                    source, occurrence, facts.geometries, facts.transforms
                )
                if box is None or not center_in_bbox(box, view_bbox):
                    continue
                width = abs(box[2] - box[0])
                height = abs(box[3] - box[1])
                if view_w > 1.0 and width > SHEET_SPAN_FRACTION * view_w:
                    continue
                if view_h > 1.0 and height > SHEET_SPAN_FRACTION * view_h:
                    continue
                ref = source_record_id(revision, handle)
                seen.add(handle)
                rows.append(
                    {
                        "kind": "plan_insert",
                        "dxf": "INSERT",
                        "handle": handle,
                        "drawing_number": drawing,
                        "source_record_id": ref,
                        "evidence_refs": [ref],
                        "recognition_basis": {
                            "method": "view_insert_not_packaging",
                            "layer_as_hard_gate": False,
                            "member_identity": False,
                            "name_as_identity": False,
                        },
                    }
                )
                break
    return rows
