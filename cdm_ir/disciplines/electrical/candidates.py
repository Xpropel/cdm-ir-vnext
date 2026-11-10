"""电气专业候选。身份规则在 rules/，CAD-IR 适配器只收集几何+注写。"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.common.cad_ir_view import (
    iter_views,
    leaders_from_texts,
    parse_scale,
    try_load_bundle,
    view_circles,
    view_insert_symbols,
    view_paths,
    view_texts,
)
from cdm_ir.disciplines.common.records import wrap_identity_records
from cdm_ir.disciplines.electrical.rules.circuit_symbol import (
    graphic_signature,
    identify_circuit_symbols,
    is_circuit_or_equipment_mark,
    kind_for_symbol,
    legend_kinds,
    normalize_kind,
    symbol_center,
    symbol_size,
)
from cdm_ir.disciplines.electrical.rules.device_blocks import (
    MAX_CITED_DEFINITION_CHILDREN,
    classify_attrib_identity,
    is_annotative_glyph_name,
    is_anonymous_shell_name,
    is_cited_definition_child_dxf,
)
from cdm_ir.disciplines.electrical.rules.device_kinds import semantic_kind
from cdm_ir.primitives.view_collect import source_record_id

PLAN_VIEWS = {
    "lighting_plan",
    "power_plan",
    "weak_current_plan",
    "lightning_plan",
    "grounding_plan",
    "drawing_view",
}
_PLAN_TITLE_EXCLUDE = ("专篇", "系统图", "说明", "目录", "材料表", "详图")

_LEGEND_LABELS = (
    ("吸顶灯", "lamp"),
    ("应急灯", "lamp"),
    ("壁灯", "lamp"),
    ("灯具", "lamp"),
    ("开关", "switch"),
    ("插座", "socket"),
    ("灯", "lamp"),
)


def collect_candidates(**payload: Any) -> list[dict[str, Any]]:
    symbols = list(payload.get("symbols") or ())
    marks = list(payload.get("marks") or ())
    legends = list(payload.get("legends") or ())
    if symbols or marks or legends:
        if not symbols or not marks or not legends:
            return []
        found = identify_circuit_symbols(
            symbols,
            marks,
            legends=legends,
            scale=payload.get("scale"),
        )
        return [item.as_dict() for item in found]

    bundle = try_load_bundle(payload)
    if bundle is None:
        return []
    revision_key = str(payload.get("revision_key") or "unknown")
    volume_legends = _volume_legend_samples(bundle, payload, revision_key)
    attribs_by_insert = _attribs_by_insert(bundle, revision_key)
    glyph_inserts = _glyph_insert_refs(bundle)
    out: list[dict[str, Any]] = []
    for context, observation in iter_views(payload):
        if not _is_electrical_plan_view(context):
            continue
        view_symbols, view_marks, view_legends, view_paths = _extract_view(
            bundle, context, revision_key
        )
        legends = view_legends or volume_legends
        plan_symbols = [
            item
            for item in view_symbols
            if str(item.get("cad_object_ref") or "") not in glyph_inserts
        ]
        attrib_hits = _attrib_device_hits(plan_symbols, attribs_by_insert)
        circuit_hits: list[dict[str, Any]] = []
        if plan_symbols and view_marks and legends:
            _attach_symbol_path_ends(view_marks, view_paths, plan_symbols, legends)
            circuit_hits = [
                item.as_dict()
                for item in identify_circuit_symbols(
                    plan_symbols,
                    view_marks,
                    legends=legends,
                    scale=parse_scale(context.get("scale")),
                )
            ]
        hits = _dedupe_hits(attrib_hits, circuit_hits)
        if not hits or observation is None:
            continue
        wrapped = wrap_identity_records(
            hits,
            discipline="electrical",
            observation=observation,
            context=context,
            revision_key=revision_key,
        )
        out.extend(
            _enrich_candidate_evidence(
                wrapped, hits, bundle, revision_key, attribs_by_insert
            )
        )
    return out


def _extract_view(
    bundle: Any,
    context: Mapping[str, Any],
    revision_key: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[Any]]:
    texts = view_texts(bundle, context, revision_key=revision_key)
    sheet_no = str(context.get("drawing_number") or "").strip()
    marks = [
        item
        for item in texts
        if is_circuit_or_equipment_mark(item.get("value"))
        and str(item.get("value") or "").strip() != sheet_no
    ]
    paths = view_paths(bundle, context, revision_key=revision_key, include_arcs=False)
    symbols = [
        *view_circles(bundle, context, revision_key=revision_key),
        *view_insert_symbols(bundle, context, revision_key=revision_key),
    ]
    legends = _legend_samples(texts, symbols)
    _attach_leader_object_ends(marks, leaders_from_texts(marks, paths))
    return symbols, marks, legends, paths


def _is_electrical_plan_view(context: Mapping[str, Any]) -> bool:
    """只在照明/配电/弱电/防雷平面上收设备。系统图、专篇不是平面。"""

    view_type = str(context.get("view_type") or "drawing_view")
    if view_type in {
        "lighting_plan",
        "power_plan",
        "weak_current_plan",
        "lightning_plan",
        "grounding_plan",
    }:
        return True
    if view_type not in PLAN_VIEWS:
        return False
    title = str(context.get("normalized_title") or context.get("original_title") or "")
    if "平面图" not in title:
        return False
    if any(token in title for token in _PLAN_TITLE_EXCLUDE):
        return False
    return any(
        token in title
        for token in ("照明", "动力", "弱电", "防雷", "消防", "配电", "电气", "接地")
    )


def _volume_legend_samples(
    bundle: Any,
    payload: Mapping[str, Any],
    revision_key: str,
) -> list[dict[str, Any]]:
    """图例可在说明页。页角样品命名，平面只重复确认，不就近抄号。"""

    samples: list[dict[str, Any]] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for context, _observation in iter_views(payload):
        if not _is_legend_harvest_view(context):
            continue
        texts = view_texts(bundle, context, revision_key=revision_key)
        symbols = [
            *view_circles(bundle, context, revision_key=revision_key),
            *view_insert_symbols(bundle, context, revision_key=revision_key),
        ]
        for item in _legend_samples(texts, symbols):
            graphic = item.get("graphic") or item.get("signature") or ()
            key = (str(item.get("kind") or ""), tuple(graphic))
            if key in seen:
                continue
            seen.add(key)
            samples.append(item)
    return samples


def _legend_samples(
    texts: Sequence[Mapping[str, Any]],
    symbols: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """页角样品命名：图例座里名词旁唯一符号，不是就近对象回退。"""

    seats = _legend_seats(texts)
    if not seats:
        return []
    samples: list[dict[str, Any]] = []
    for text in texts:
        box = text.get("bbox")
        if not isinstance(box, Sequence) or len(box) < 4:
            continue
        center = (
            (float(box[0]) + float(box[2])) / 2.0,
            (float(box[1]) + float(box[3])) / 2.0,
        )
        in_seat = bool(seats) and any(_point_in_bbox(center, seat) for seat in seats)
        if not in_seat:
            continue
        kind = _legend_kind(str(text.get("value") or ""), in_seat=True)
        if kind is None:
            continue
        hits = _unique_symbols_beside(symbols, box)
        if len(hits) != 1:
            continue
        symbol = hits[0]
        samples.append(
            {
                "kind": kind,
                "name": str(text.get("value") or ""),
                "graphic": symbol.get("graphic") or symbol.get("signature"),
                "signature": symbol.get("signature") or symbol.get("graphic"),
                "center": symbol.get("center"),
            }
        )
    return samples


def _legend_seats(texts: Sequence[Mapping[str, Any]]) -> list[tuple[float, float, float, float]]:
    seats: list[tuple[float, float, float, float]] = []
    for text in texts:
        compact = str(text.get("value") or "").replace(" ", "")
        if "图例" not in compact or len(compact) > 24:
            continue
        box = text.get("bbox")
        if not isinstance(box, Sequence) or len(box) < 4:
            continue
        min_x, min_y, max_x, max_y = (
            float(box[0]),
            float(box[1]),
            float(box[2]),
            float(box[3]),
        )
        width = max(max_x - min_x, 1.0)
        height = max(max_y - min_y, 1.0)
        seats.append(
            (
                min_x - max(width * 2.0, 400.0),
                min_y - max(height * 22.0, 2500.0),
                max_x + max(width * 10.0, 4500.0),
                max_y + max(height * 2.0, 400.0),
            )
        )
    return seats


def _is_legend_harvest_view(context: Mapping[str, Any]) -> bool:
    """图例在说明/表页，或图名就写着图例。平面只重复确认，不把灯名当样品。"""

    view_type = str(context.get("view_type") or "")
    if view_type in {"schedule_or_list", "general_notes"}:
        return True
    title = str(context.get("normalized_title") or context.get("original_title") or "")
    return "图例" in title.replace(" ", "")


def _attach_leader_object_ends(
    marks: Sequence[Mapping[str, Any]],
    leaders: Sequence[Mapping[str, Any]],
) -> None:
    """指示路径只把对象端写回编号。没有唯一路径就不绑。"""

    by_text: dict[str, list[Mapping[str, Any]]] = {}
    for leader in leaders:
        key = str(leader.get("text_source_record_id") or "")
        if key:
            by_text.setdefault(key, []).append(leader)
    for mark in marks:
        hits = by_text.get(str(mark.get("source_record_id") or ""), ())
        if len(hits) != 1:
            continue
        object_end = hits[0].get("object_end")
        if isinstance(object_end, Sequence) and len(object_end) >= 2:
            mark["object_end"] = (float(object_end[0]), float(object_end[1]))
            path_ref = str(hits[0].get("source_record_id") or "")
            if path_ref:
                mark["path_source_record_ids"] = [path_ref]


def _attach_symbol_path_ends(
    marks: Sequence[Mapping[str, Any]],
    paths: Sequence[Any],
    symbols: Sequence[Mapping[str, Any]],
    legends: Sequence[Mapping[str, Any]],
) -> None:
    """一端贴编号、另一端落到唯一图例符号。多条路径指向同一只也算。"""

    kind_by_signature = legend_kinds(legends)
    if not kind_by_signature:
        return
    eligible = [
        symbol
        for symbol in symbols
        if kind_for_symbol(graphic_signature(symbol), kind_by_signature) is not None
        and symbol_center(symbol) is not None
    ]
    if not eligible:
        return
    for mark in marks:
        if mark.get("object_end"):
            continue
        box = mark.get("bbox")
        if not isinstance(box, Sequence) or len(box) < 4:
            continue
        hosts: list[tuple[float, float]] = []
        path_ids: list[str] = []
        for path in paths:
            if str(getattr(path, "dxf", "") or "").upper() == "SPLINE":
                continue
            start, end = path.start, path.end
            d_start = _bbox_point_distance(box, start)
            d_end = _bbox_point_distance(box, end)
            if min(d_start, d_end) > 400.0:
                continue
            other = end if d_start <= d_end else start
            if _bbox_point_distance(box, other) <= 400.0:
                continue
            hits = [symbol for symbol in eligible if _point_hits_symbol(other, symbol)]
            if len(hits) != 1:
                continue
            center = symbol_center(hits[0])
            if center is not None:
                hosts.append(center)
                ref = str(getattr(path, "source_record_id", "") or "")
                if ref:
                    path_ids.append(ref)
        unique = {(round(item[0] / 10.0), round(item[1] / 10.0)) for item in hosts}
        if len(unique) == 1:
            mark["object_end"] = hosts[0]
            path_refs = list(dict.fromkeys(path_ids))
            if path_refs:
                mark["path_source_record_ids"] = path_refs


def _point_hits_symbol(point: Sequence[float], symbol: Mapping[str, Any]) -> bool:
    origin = symbol_center(symbol)
    size = symbol_size(symbol)
    if origin is None or size <= 0.0:
        return False
    offset = ((float(point[0]) - origin[0]) ** 2 + (float(point[1]) - origin[1]) ** 2) ** 0.5
    return offset <= max(0.6 * size, 80.0)


def _bbox_point_distance(box: Sequence[float], point: Sequence[float]) -> float:
    dx = max(float(box[0]) - float(point[0]), 0.0, float(point[0]) - float(box[2]))
    dy = max(float(box[1]) - float(point[1]), 0.0, float(point[1]) - float(box[3]))
    return (dx * dx + dy * dy) ** 0.5


def _legend_kind(value: str, *, in_seat: bool = False) -> str | None:
    compact = value.replace(" ", "")
    if any(token in compact for token in ("。", "；", ";", "注：", "注:")):
        return None
    for token, kind in _LEGEND_LABELS:
        if compact == token:
            return kind
        if in_seat and compact.endswith(token) and len(compact) <= 16:
            return kind
    return normalize_kind(value) if in_seat else None


def _unique_symbols_beside(
    symbols: Sequence[Mapping[str, Any]],
    box: Sequence[float],
) -> list[dict[str, Any]]:
    """同一点上的圆+块合成一只样品，不按距离再挑第二只。"""

    clustered: dict[tuple[int, int], dict[str, Any]] = {}
    for symbol in symbols:
        if not _symbol_beside_label(symbol, box):
            continue
        center = symbol.get("center") or symbol.get("center_local")
        if not isinstance(center, Sequence) or len(center) < 2:
            continue
        key = (int(round(float(center[0]) / 5.0)), int(round(float(center[1]) / 5.0)))
        current = clustered.get(key)
        tokens = set(symbol.get("graphic") or symbol.get("signature") or ())
        if current is None:
            clustered[key] = {
                "center": (float(center[0]), float(center[1])),
                "graphic": tuple(sorted(tokens)),
                "signature": tuple(sorted(tokens)),
            }
            continue
        merged = set(current.get("graphic") or ()) | tokens
        current["graphic"] = tuple(sorted(merged))
        current["signature"] = tuple(sorted(merged))
    return list(clustered.values())


def _symbol_beside_label(symbol: Mapping[str, Any], box: Sequence[float]) -> bool:
    center = symbol.get("center") or symbol.get("center_local")
    if not isinstance(center, Sequence) or len(center) < 2:
        return False
    x, y = float(center[0]), float(center[1])
    min_x, min_y, max_x, max_y = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    width = max(max_x - min_x, 0.0)
    height = max(max_y - min_y, 0.0)
    degenerate = width < 10.0 and height < 10.0
    if degenerate:
        return ((x - min_x) ** 2 + (y - min_y) ** 2) ** 0.5 <= 180.0
    pad_x = max(width * 2.5, 180.0)
    pad_y = max(height * 1.8, 180.0)
    in_x = (min_x - pad_x) <= x <= (max_x + pad_x)
    in_y = (min_y - pad_y) <= y <= (max_y + pad_y)
    inside = min_x <= x <= max_x and min_y <= y <= max_y
    return in_x and in_y and not inside


def _point_in_bbox(point: Sequence[float], box: Sequence[float]) -> bool:
    return float(box[0]) <= float(point[0]) <= float(box[2]) and float(box[1]) <= float(
        point[1]
    ) <= float(box[3])


_SKIP_CHILD_DXF = frozenset({"BLOCK", "ENDBLK", "SEQEND", "POINT"})


def _attribs_by_insert(bundle: Any, revision_key: str) -> dict[str, list[dict[str, Any]]]:
    """INSERT source_id → 其 ATTRIB。属主引用，不是就近文字。"""

    result: dict[str, list[dict[str, Any]]] = {}
    for item in bundle.objects:
        if str(item.get("dxf") or "") != "ATTRIB":
            continue
        owner = str(item.get("attribute_owner_ref") or item.get("owner_ref") or "")
        if not owner:
            continue
        text = str(item.get("text") or "").strip()
        result.setdefault(owner, []).append(
            {
                "text": text,
                "source_record_id": source_record_id(
                    revision_key, str(item.get("handle") or "")
                ),
                "occurrence_id": None,
                "handle": str(item.get("handle") or ""),
            }
        )
    return result


def _attrib_device_hits(
    symbols: Sequence[Mapping[str, Any]],
    attribs_by_insert: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """路一同步到 L3：INSERT 上的 ATTRIB 直认，不就近抄号。"""

    hits: list[dict[str, Any]] = []
    for symbol in symbols:
        insert_ref = str(symbol.get("cad_object_ref") or "")
        if not insert_ref:
            continue
        best: dict[str, str] | None = None
        best_attrib: Mapping[str, Any] | None = None
        for attrib in attribs_by_insert.get(insert_ref, ()):
            identity = classify_attrib_identity(str(attrib.get("text") or ""))
            if identity is None:
                continue
            if best is None or (
                identity.get("kind") == "panel_tag" and best.get("kind") != "panel_tag"
            ):
                best = identity
                best_attrib = attrib
        if best is None or best_attrib is None:
            continue
        hits.append(
            {
                "kind": semantic_kind(best),
                "mark": best["value"],
                "mark_placement": "attrib",
                "basis": best.get("basis") or "electrical_device_blocks",
                "center": symbol_center(symbol),
                "source_record_id": symbol.get("source_record_id"),
                "occurrence_id": symbol.get("occurrence_id"),
                "mark_source_record_id": best_attrib.get("source_record_id"),
                "cad_object_ref": insert_ref,
                "attrib_source_record_ids": [
                    str(item.get("source_record_id") or "")
                    for item in attribs_by_insert.get(insert_ref, ())
                    if item.get("source_record_id")
                ],
            }
        )
    return hits


def _dedupe_hits(
    attrib_hits: Sequence[Mapping[str, Any]],
    circuit_hits: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """同一只符号：ATTRIB 直认优先于回路图例配对。"""

    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for hit in (*attrib_hits, *circuit_hits):
        key = str(hit.get("occurrence_id") or hit.get("source_record_id") or "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        out.append(dict(hit))
    return out


def _enrich_candidate_evidence(
    wrapped: Sequence[Mapping[str, Any]],
    hits: Sequence[Mapping[str, Any]],
    bundle: Any,
    revision_key: str,
    attribs_by_insert: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """wrap 只收两条引用；把编号、属主 ATTRIB、对象端路径、2D 定义子实体补进 evidence。"""

    attribs = attribs_by_insert or {}
    out: list[dict[str, Any]] = []
    for record, hit in zip(wrapped, hits):
        item = dict(record)
        refs = [str(ref) for ref in (item.get("evidence_refs") or []) if ref]
        for key in (
            "source_record_id",
            "occurrence_id",
            "mark_source_record_id",
            "mark_occurrence_id",
        ):
            value = hit.get(key)
            if value and str(value) not in refs:
                refs.append(str(value))
        insert_ref = str(hit.get("cad_object_ref") or "")
        for attrib in attribs.get(insert_ref, ()):
            value = attrib.get("source_record_id")
            if value and str(value) not in refs:
                refs.append(str(value))
        for key in ("attrib_source_record_ids", "path_source_record_ids"):
            for value in hit.get(key) or ():
                if value and str(value) not in refs:
                    refs.append(str(value))
        for child in _definition_child_refs(bundle, insert_ref, revision_key):
            if child not in refs:
                refs.append(child)
        for child in _nested_owner_text_refs(
            bundle, insert_ref, revision_key, attribs
        ):
            if child not in refs:
                refs.append(child)
        item["evidence_refs"] = refs
        out.append(item)
    return out


def _glyph_insert_refs(bundle: Any) -> set[str]:
    """*A 字模 INSERT：共享通道已判死，禁止抬成设备。"""

    glyph_defs: set[str] = set()
    for item in bundle.objects:
        if is_annotative_glyph_name(str(item.get("name") or "")):
            source = str(item.get("source_id") or "")
            if source:
                glyph_defs.add(source)
    if not glyph_defs:
        return set()
    refs: set[str] = set()
    for item in bundle.objects:
        if str(item.get("dxf") or "") != "INSERT":
            continue
        definition = str(
            item.get("block_definition_ref") or item.get("definition_ref") or ""
        )
        if definition in glyph_defs:
            source = str(item.get("source_id") or "")
            if source:
                refs.add(source)
    return refs


def _definition_child_refs(
    bundle: Any, insert_ref: str, revision_key: str
) -> list[str]:
    if not insert_ref:
        return []
    insert = bundle.objects_by_ref.get(insert_ref)
    if insert is None:
        return []
    definition = str(
        insert.get("block_definition_ref") or insert.get("definition_ref") or ""
    )
    if not definition:
        return []
    record = bundle.objects_by_ref.get(definition) or {}
    if is_anonymous_shell_name(str(record.get("name") or "")):
        return []
    refs: list[str] = []
    graphic = 0
    for item in bundle.objects:
        if str(item.get("owner_ref") or "") != definition:
            continue
        if str(item.get("object_type") or "") != "entity":
            continue
        dxf = str(item.get("dxf") or "").upper()
        handle = str(item.get("handle") or "")
        if not handle or not is_cited_definition_child_dxf(dxf):
            continue
        if dxf not in {"ATTDEF", "ATTRIB"}:
            graphic += 1
        refs.append(source_record_id(revision_key, handle))
    if graphic > MAX_CITED_DEFINITION_CHILDREN:
        return []
    return refs


def _nested_owner_text_refs(
    bundle: Any,
    insert_ref: str,
    revision_key: str,
    attribs_by_insert: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[str]:
    """已认定 INSERT 定义里的嵌套 INSERT：属主 ATTRIB 与其定义 ATTDEF。"""

    if not insert_ref:
        return []
    insert = bundle.objects_by_ref.get(insert_ref)
    if insert is None:
        return []
    definition = str(
        insert.get("block_definition_ref") or insert.get("definition_ref") or ""
    )
    if not definition:
        return []
    parent = bundle.objects_by_ref.get(definition) or {}
    if is_anonymous_shell_name(str(parent.get("name") or "")):
        return []
    refs: list[str] = []
    nested_inserts = [
        item
        for item in bundle.objects
        if str(item.get("dxf") or "") == "INSERT"
        and str(item.get("owner_ref") or "") == definition
    ]
    seen_defs: set[str] = set()
    for nested in nested_inserts:
        nested_def = str(
            nested.get("block_definition_ref") or nested.get("definition_ref") or ""
        )
        record = bundle.objects_by_ref.get(nested_def) or {}
        if is_anonymous_shell_name(str(record.get("name") or "")):
            continue
        owner = str(nested.get("source_id") or "")
        for attrib in attribs_by_insert.get(owner, ()):
            value = attrib.get("source_record_id")
            if value:
                refs.append(str(value))
        if not nested_def or nested_def in seen_defs:
            continue
        seen_defs.add(nested_def)
        for item in bundle.objects:
            if str(item.get("owner_ref") or "") != nested_def:
                continue
            if str(item.get("dxf") or "").upper() != "ATTDEF":
                continue
            handle = str(item.get("handle") or "")
            if handle:
                refs.append(source_record_id(revision_key, handle))
        # 再下一层（动态块里再套一只设备符号）
        for deeper in bundle.objects:
            if str(deeper.get("dxf") or "") != "INSERT":
                continue
            if str(deeper.get("owner_ref") or "") != nested_def:
                continue
            deeper_def = str(
                deeper.get("block_definition_ref") or deeper.get("definition_ref") or ""
            )
            deeper_rec = bundle.objects_by_ref.get(deeper_def) or {}
            if is_anonymous_shell_name(str(deeper_rec.get("name") or "")):
                continue
            deeper_owner = str(deeper.get("source_id") or "")
            for attrib in attribs_by_insert.get(deeper_owner, ()):
                value = attrib.get("source_record_id")
                if value:
                    refs.append(str(value))
            if not deeper_def or deeper_def in seen_defs:
                continue
            seen_defs.add(deeper_def)
            for item in bundle.objects:
                if str(item.get("owner_ref") or "") != deeper_def:
                    continue
                if str(item.get("dxf") or "").upper() != "ATTDEF":
                    continue
                handle = str(item.get("handle") or "")
                if handle:
                    refs.append(source_record_id(revision_key, handle))
    return refs
