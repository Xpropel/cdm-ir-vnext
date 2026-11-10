"""P5 功能块普查表。

从 P3 dispositions 筛 INSERT：排除 decorative 与 _ArchTick。
每定义一行（name、实例数、内部构成、所在区、图例区是否有同名样品）。
身份由 ``observations.block_identity`` 坐实，本模块不按块名前缀映射类型。
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import CadFacts
from cdm_ir.core.io import read_jsonl
from cdm_ir.dialects import get_dialect_pack
from cdm_ir.primitives.view_collect import (
    bbox4,
    collect_view_text_items,
    source_record_id,
)
from cdm_ir.spatial.line_buckets import (
    REGION_STRUCTURE,
    assign_world_point,
    sheet_frame_and_paper,
)

SCHEMA_VERSION = "0.1.0"
PACKAGE_KIND = "cdm-ir-block-census"
MATURITY = "experimental"
SHEET_SPAN_FRACTION = 0.45
REGION_LEGEND = "图例区"
SKIP_COMPOSITION_DXF = frozenset({"BLOCK", "ENDBLK"})


def is_archtick_name(name: str) -> bool:
    return str(name or "").endswith("_ArchTick")


def composition_from_entities(
    entities: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    """内部实体构成：只计图形类，不写图层名。"""

    counts: dict[str, int] = {}
    for entity in entities:
        dxf = str(entity.get("dxf") or "").upper()
        if not dxf or dxf in SKIP_COMPOSITION_DXF:
            continue
        counts[dxf] = counts.get(dxf, 0) + 1
    return dict(sorted(counts.items()))


def composition_signature(composition: Mapping[str, int]) -> tuple[str, ...]:
    return tuple(f"{dxf}:{count}" for dxf, count in sorted(composition.items()))


def is_excluded_insert(
    name: str,
    disposition: str = "",
) -> bool:
    """decorative 与 ArchTick 不是功能块。块名本身不是身份。"""

    if disposition == "decorative":
        return True
    if name in get_dialect_pack().logo_block_names:
        return True
    return is_archtick_name(name)


def load_dispositions(path: str | Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for row in read_jsonl(path):
        handle = str(row.get("handle") or "").upper()
        if handle:
            rows[handle] = row
    return rows


def block_index(
    objects: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, list[dict[str, Any]]]]:
    names: dict[str, str] = {}
    by_owner: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in objects:
        kind = str(item.get("object_type") or "")
        source_id = str(item.get("source_id") or "")
        if kind == "block" and source_id:
            names[source_id] = str(item.get("name") or "")
            continue
        if kind == "entity" and item.get("owner_ref"):
            by_owner[str(item["owner_ref"])].append(dict(item))
    return names, dict(by_owner)


def functional_inserts(
    objects: Sequence[Mapping[str, Any]],
    block_names: Mapping[str, str],
    dispositions: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in objects:
        if str(item.get("dxf") or "") != "INSERT":
            continue
        handle = str(item.get("handle") or "").upper()
        name = block_names.get(str(item.get("definition_ref") or ""), "")
        disposition = str((dispositions.get(handle) or {}).get("disposition") or "")
        if is_excluded_insert(name, disposition):
            continue
        if not name:
            continue
        found.append(dict(item))
    return found


def is_sheet_packaging(
    bbox: Sequence[float],
    frame: Sequence[float] | None,
) -> bool:
    """图幅级包装/图签整框，不当功能块样品。只看尺度，不看块名。"""

    width = abs(float(bbox[2]) - float(bbox[0]))
    height = abs(float(bbox[3]) - float(bbox[1]))
    if frame is not None:
        frame_w = abs(float(frame[2]) - float(frame[0]))
        frame_h = abs(float(frame[3]) - float(frame[1]))
        if frame_w > 1.0 and width > SHEET_SPAN_FRACTION * frame_w:
            return True
        if frame_h > 1.0 and height > SHEET_SPAN_FRACTION * frame_h:
            return True
        return False
    return max(width, height) > 20000.0


def collect_instances(
    inserts: Sequence[Mapping[str, Any]],
    *,
    block_names: Mapping[str, str],
    facts: CadFacts,
    contexts: Sequence[Mapping[str, Any]],
    region_by_drawing: Mapping[str, Mapping[str, Any]],
    title_by_sheet: Mapping[str, Sequence[float]],
    revision: str,
) -> list[dict[str, Any]]:
    instances: list[dict[str, Any]] = []
    for insert in inserts:
        name = block_names.get(str(insert.get("definition_ref") or ""), "")
        handle = str(insert.get("handle") or "").upper()
        source_id = str(insert.get("source_id") or "")
        for occurrence in facts.occurrences_by_object.get(source_id, ()):
            box = bbox4(occurrence.get("bbox"))
            if box is None:
                continue
            center = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
            context = _sheet_for_point(center, contexts)
            drawing = str((context or {}).get("drawing_number") or "")
            region_record = region_by_drawing.get(drawing)
            frame, paper = sheet_frame_and_paper(region_record, context or {})
            if is_sheet_packaging(box, frame):
                continue
            title_world = None
            if context is not None:
                title_world = title_by_sheet.get(str(context.get("sheet_id") or ""))
            if title_world is None and region_record is not None:
                title_world = title_by_sheet.get(str(region_record.get("sheet_id") or ""))
            region_kind = assign_world_point(
                center,
                frame=frame,
                paper=paper,
                regions=list((region_record or {}).get("regions") or []),
                title_world=title_world,
            )
            instances.append(
                {
                    "handle": handle,
                    "name": name,
                    "definition_ref": insert.get("definition_ref"),
                    "center": center,
                    "bbox": list(box),
                    "drawing_number": drawing,
                    "region_kind": region_kind,
                    "source_record_id": source_record_id(revision, handle),
                    "occurrence_id": (
                        f"occurrence:{occurrence.get('occurrence_path') or ''}"
                    ),
                }
            )
    return instances


def collect_sheet_texts(
    contexts: Sequence[Mapping[str, Any]],
    facts: CadFacts,
    revision: str,
) -> dict[str, list[dict[str, Any]]]:
    by_drawing: dict[str, list[dict[str, Any]]] = {}
    for context in contexts:
        drawing = str(context.get("drawing_number") or "")
        if not drawing:
            continue
        by_drawing[drawing] = collect_view_text_items(
            context,
            facts.objects,
            facts.occurrences_by_object,
            revision,
        )
    return by_drawing


def mark_legend_instances(
    instances: Sequence[Mapping[str, Any]],
    seats_by_drawing: Mapping[str, Sequence[Sequence[float]]],
) -> list[dict[str, Any]]:
    marked: list[dict[str, Any]] = []
    for item in instances:
        row = dict(item)
        seats = seats_by_drawing.get(str(item.get("drawing_number") or ""), ())
        center = row.get("center")
        in_legend = False
        if isinstance(center, Sequence) and len(center) >= 2:
            in_legend = any(
                float(seat[0]) <= float(center[0]) <= float(seat[2])
                and float(seat[1]) <= float(center[1]) <= float(seat[3])
                for seat in seats
            )
        if in_legend:
            row["in_legend"] = True
            regions = [row.get("region_kind"), REGION_LEGEND]
            row["regions"] = [kind for kind in regions if kind]
        else:
            row["in_legend"] = False
            row["regions"] = [row.get("region_kind")] if row.get("region_kind") else []
        marked.append(row)
    return marked


def build_definition_rows(
    inserts: Sequence[Mapping[str, Any]],
    instances: Sequence[Mapping[str, Any]],
    *,
    block_names: Mapping[str, str],
    entities_by_owner: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    by_name: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for insert in inserts:
        name = block_names.get(str(insert.get("definition_ref") or ""), "")
        if name:
            by_name[name].append(insert)

    instances_by_name: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in instances:
        instances_by_name[str(item.get("name") or "")].append(item)

    rows: list[dict[str, Any]] = []
    for name, group in sorted(by_name.items()):
        definition_ref = str(group[0].get("definition_ref") or "")
        composition = composition_from_entities(
            entities_by_owner.get(definition_ref, ())
        )
        placed = instances_by_name.get(name, ())
        regions = sorted(
            {
                str(kind)
                for item in placed
                for kind in (item.get("regions") or [item.get("region_kind")])
                if kind
            }
        )
        plan_count = sum(
            1 for item in placed if item.get("region_kind") == REGION_STRUCTURE
        )
        rows.append(
            {
                "name": name,
                "definition_ref": definition_ref,
                "instance_count": len(group),
                "placement_count": len(placed),
                "plan_count": plan_count,
                "composition": composition,
                "composition_signature": list(composition_signature(composition)),
                "regions": regions,
                "legend_sample": any(item.get("in_legend") for item in placed),
            }
        )
    return rows


def census_public_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """普查表不写 handle，避免未确认定义被 coverage 扫成 consumed。"""

    return {
        "name": row.get("name"),
        "instance_count": int(row.get("instance_count") or 0),
        "composition": dict(row.get("composition") or {}),
        "composition_signature": list(row.get("composition_signature") or []),
        "regions": list(row.get("regions") or []),
        "legend_sample": bool(row.get("legend_sample")),
        "identity_status": row.get("identity_status"),
        "identity_text": row.get("identity_text"),
        "identity_rule": row.get("identity_rule"),
        "plan_count": int(row.get("plan_count") or 0),
    }


def _sheet_for_point(
    point: Sequence[float],
    contexts: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    for context in contexts:
        box = bbox4(context.get("bbox"))
        if box is None:
            continue
        if box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]:
            return context
    return None
