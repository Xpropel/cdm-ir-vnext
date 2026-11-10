"""尺寸证据引用：规范 source-record，以及端短突挂接。

coverage 认 ``source-record:libredwg:<revision>:<handle>``。裸 handle 保留兼容，
但每条尺寸观察必须同时带规范引用。短突身份见 ``dimension_ticks``：45° 斜短划，
不是图层/颜色门槛，块名 ``_ArchTick`` 只是缺几何时的方言保底。
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import bbox, is_point, point_in_bbox, source_record_id
from cdm_ir.spatial.dimension_ticks import (
    enrich_tick,
    graphics_block_ref,
    insert_definition_ref,
    is_arch_tick_name,
    tick_definition_map,
)

TICK_ENDPOINT_SNAP_MM = 120.0
TICK_UNIQUE_MARGIN_MM = 80.0

# *D 匿名块里的尺寸图形。BLOCK/ENDBLK 是 CAD 定界符，不进证据。
DIMENSION_DISPLAY_DXF = frozenset(
    {
        "LINE",
        "LWPOLYLINE",
        "ARC",
        "CIRCLE",
        "MTEXT",
        "TEXT",
        "INSERT",
        "SOLID",
        "POINT",
        "HATCH",
    }
)


def compact_refs(*values: Any) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if item))


def record_id_for(
    revision_key: str,
    handle: str,
    existing: Any = None,
) -> str:
    if existing:
        return str(existing)
    if revision_key and handle:
        return source_record_id(revision_key, handle)
    return ""


def refs_for_handle(
    *,
    revision_key: str,
    handle: str,
    existing: Any = None,
    occurrence_id: Any = None,
    extra: Sequence[Any] = (),
) -> list[str]:
    return compact_refs(
        record_id_for(revision_key, handle, existing),
        occurrence_id,
        *extra,
    )


def ensure_dimension_evidence(item: Mapping[str, Any], revision_key: str) -> dict[str, Any]:
    """补规范 source-record；保留原 handle / tch-dimension2 / occurrence。"""

    record = dict(item)
    handle = str(record.get("handle") or "")
    canonical = record_id_for(revision_key, handle, record.get("source_record_id"))
    if handle and revision_key:
        canonical = source_record_id(revision_key, handle)
        if not record.get("source_record_id"):
            record["source_record_id"] = canonical
        elif not str(record.get("source_record_id") or "").startswith("source-record:libredwg:"):
            record["source_record_id"] = canonical
    refs = compact_refs(
        canonical,
        *(record.get("evidence_refs") or ()),
        record.get("occurrence_id"),
    )
    record["evidence_refs"] = refs
    return record


def arch_tick_block_ids(
    objects: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]] | None = None,
) -> set[str]:
    return set(tick_definition_map(objects, geometries))


def index_arch_ticks_by_owner(
    objects: Sequence[Mapping[str, Any]],
    revision_key: str,
    *,
    geometries: Mapping[str, Mapping[str, Any]] | None = None,
    insert_payloads: Mapping[str, Mapping[str, Any]] | None = None,
    sheet_denom: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """*D 匿名尺寸块 → 其内短突 INSERT。无 occurrence 也可写 source-record。"""

    definitions = tick_definition_map(objects, geometries)
    by_owner: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in objects:
        if item.get("dxf") != "INSERT":
            continue
        definition = insert_definition_ref(item)
        if definition not in definitions:
            continue
        handle = str(item.get("handle") or "")
        if not handle:
            continue
        by_owner[str(item.get("owner_ref") or "")].append(
            enrich_tick(
                {
                    "handle": handle,
                    "role": "arch_tick",
                    "source_record_id": source_record_id(revision_key, handle),
                    "cad_object_ref": item.get("source_id"),
                    "definition_ref": definition,
                    "owner_ref": item.get("owner_ref"),
                },
                definition=definition,
                definitions=definitions,
                insert_payloads=insert_payloads,
                sheet_denom=sheet_denom,
            )
        )
    return dict(by_owner)


def collect_view_arch_ticks(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]] | None = None,
    insert_payloads: Mapping[str, Mapping[str, Any]] | None = None,
    sheet_denom: float | None = None,
) -> list[dict[str, Any]]:
    """视图内已展开的短突：位置 = occurrence 包围盒中心。*D 内短突无 occurrence，不走这条。"""

    view_bbox = bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    definitions = tick_definition_map(objects, geometries)
    result: list[dict[str, Any]] = []
    for item in objects:
        if item.get("dxf") != "INSERT":
            continue
        definition = insert_definition_ref(item)
        if definition not in definitions:
            continue
        handle = str(item.get("handle") or "")
        if not handle:
            continue
        for occurrence in occurrences_by_object.get(str(item.get("source_id") or ""), ()):
            occurrence_bbox = bbox(occurrence.get("bbox"))
            if occurrence_bbox is None:
                continue
            center = (
                (occurrence_bbox[0] + occurrence_bbox[2]) / 2.0,
                (occurrence_bbox[1] + occurrence_bbox[3]) / 2.0,
            )
            if not point_in_bbox(center[0], center[1], view_bbox):
                continue
            path = str(occurrence.get("occurrence_path") or "")
            result.append(
                enrich_tick(
                    {
                        "handle": handle,
                        "role": "arch_tick",
                        "center": center,
                        "bbox": list(occurrence_bbox),
                        "source_record_id": source_record_id(revision_key, handle),
                        "occurrence_id": f"occurrence:{path}",
                        "cad_object_ref": item.get("source_id"),
                        "definition_ref": definition,
                    },
                    definition=definition,
                    definitions=definitions,
                    insert_payloads=insert_payloads,
                    sheet_denom=sheet_denom,
                )
            )
    return result


def attach_owner_arch_ticks(
    dimensions: Sequence[Mapping[str, Any]],
    *,
    objects: Sequence[Mapping[str, Any]],
    revision_key: str,
    arch_ticks_by_owner: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    geometries: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """原生 DIMENSION 的 *D 显示块内短突写入证据。缺短突不否决尺寸。"""

    by_owner = arch_ticks_by_owner or index_arch_ticks_by_owner(
        objects, revision_key, geometries=geometries
    )
    by_handle = {
        str(item.get("handle") or ""): item
        for item in objects
        if item.get("handle")
    }
    result: list[dict[str, Any]] = []
    for item in dimensions:
        record = dict(item)
        if record.get("method") != "native_dimension":
            result.append(record)
            continue
        source = by_handle.get(str(record.get("handle") or ""), {})
        owner = graphics_block_ref(source)
        ticks = list(by_owner.get(owner, ()))
        if not ticks:
            result.append(record)
            continue
        _merge_tick_evidence(record, ticks)
        basis = dict(record.get("recognition_basis") or {})
        basis["arch_tick_basis"] = "display_block"
        record["recognition_basis"] = basis
        result.append(record)
    return result


def attach_endpoint_arch_ticks(
    dimensions: Sequence[Mapping[str, Any]],
    ticks: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """已成立的尺寸端点上的 ArchTick 补证据。一对多放弃，不就近硬绑数字。"""

    records = [dict(item) for item in dimensions]
    cited = {
        str(ref)
        for item in records
        for ref in item.get("evidence_refs") or ()
        if ref
    }
    candidates: list[tuple[float, int, int]] = []
    for tick_index, tick in enumerate(ticks):
        source_id = str(tick.get("source_record_id") or "")
        if source_id and source_id in cited:
            continue
        center = tick.get("center")
        if not is_point(center):
            continue
        hits: list[tuple[float, int]] = []
        for dim_index, item in enumerate(records):
            start, end = item.get("start"), item.get("end")
            if not (is_point(start) and is_point(end)):
                continue
            distances = (
                math.hypot(float(center[0]) - float(start[0]), float(center[1]) - float(start[1])),
                math.hypot(float(center[0]) - float(end[0]), float(center[1]) - float(end[1])),
            )
            nearest = min(distances)
            if nearest <= TICK_ENDPOINT_SNAP_MM:
                hits.append((nearest, dim_index))
        if not hits:
            continue
        hits.sort()
        if len(hits) >= 2 and hits[1][0] <= hits[0][0] + TICK_UNIQUE_MARGIN_MM:
            if hits[0][1] != hits[1][1]:
                continue
        candidates.append((hits[0][0], tick_index, hits[0][1]))
    used_ticks: set[int] = set()
    for _dist, tick_index, dim_index in sorted(candidates):
        if tick_index in used_ticks:
            continue
        used_ticks.add(tick_index)
        _merge_tick_evidence(records[dim_index], [ticks[tick_index]])
    return records


def index_entities_by_owner(
    objects: Sequence[Mapping[str, Any]],
) -> dict[str, list[Mapping[str, Any]]]:
    by_owner: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in objects:
        owner = item.get("owner_ref")
        if owner:
            by_owner[str(owner)].append(item)
    return dict(by_owner)


def dimension_display_children(
    dim: Mapping[str, Any],
    by_owner: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[Mapping[str, Any]]:
    """DIMENSION → *D 块内图形实体。"""

    return [
        child
        for child in by_owner.get(graphics_block_ref(dim), ())
        if str(child.get("dxf") or "") in DIMENSION_DISPLAY_DXF and child.get("handle")
    ]


def collect_dimension_displays(
    objects: Sequence[Mapping[str, Any]],
    revision_key: str,
) -> list[dict[str, Any]]:
    """每个原生 DIMENSION 一条显示块观察。不解读测量值，说明页也写。

    拓扑：DIMENSION.dimension_graphics_block_ref 指向 *D。图形（线、字、短突、点）
    是这条尺寸的证据，不是平面构件。
    """

    by_owner = index_entities_by_owner(objects)
    rows: list[dict[str, Any]] = []
    for item in objects:
        dxf = str(item.get("dxf") or "")
        if not dxf.startswith("DIMENSION"):
            continue
        handle = str(item.get("handle") or "")
        if not handle:
            continue
        owner = graphics_block_ref(item)
        children = dimension_display_children(item, by_owner)
        refs = compact_refs(
            source_record_id(revision_key, handle),
            *(source_record_id(revision_key, str(child.get("handle"))) for child in children),
        )
        rows.append(
            {
                "kind": "dimension_display",
                "method": "dimension_anonymous_block",
                "handle": handle,
                "dxf": dxf,
                "definition_ref": item.get("definition_ref"),
                "graphics_block_ref": owner or None,
                "child_count": len(children),
                "source_record_id": source_record_id(revision_key, handle),
                "evidence_refs": refs,
                "recognition_basis": {
                    "method": "dimension_graphics_block",
                    "interprets_measurement": False,
                    "layer_as_hard_gate": False,
                },
            }
        )
    return rows


def unused_arch_ticks(
    ticks: Sequence[Mapping[str, Any]],
    dimensions: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    cited = {
        str(ref)
        for item in dimensions
        for ref in item.get("evidence_refs") or ()
        if ref
    }
    leftover: list[dict[str, Any]] = []
    for tick in ticks:
        source_id = str(tick.get("source_record_id") or "")
        if source_id and source_id in cited:
            continue
        record = dict(tick)
        record["role"] = "arch_tick"
        leftover.append(record)
    return leftover


def _merge_tick_evidence(record: dict[str, Any], ticks: Sequence[Mapping[str, Any]]) -> None:
    refs = list(record.get("evidence_refs") or [])
    meta = [dict(item) for item in record.get("arch_ticks") or []]
    seen = {str(item.get("source_record_id") or item.get("handle") or "") for item in meta}
    for tick in ticks:
        source_id = str(tick.get("source_record_id") or "")
        occurrence_id = tick.get("occurrence_id")
        if source_id:
            refs.append(source_id)
        if occurrence_id:
            refs.append(occurrence_id)
        key = source_id or str(tick.get("handle") or "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        entry = dict(tick)
        entry["role"] = "arch_tick"
        meta.append(entry)
    record["evidence_refs"] = compact_refs(*refs)
    if meta:
        record["arch_ticks"] = meta
    record["tick_pair_complete"] = len(meta) == 2
    if record["tick_pair_complete"]:
        basis = dict(record.get("recognition_basis") or {})
        basis["arch_tick_pair"] = True
        record["recognition_basis"] = basis
