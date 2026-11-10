"""覆盖率报表与实体裁决（P0）。

先减法再解析：图签 / 院标 / ``*A`` / ``*D`` / POINT / 3D / BLOCK 出工作集。
原始分母仍记 ``entity_count``；语义率分母是正文工作集
（consumed + sorted_only + unknown）。
``indexes/`` 永远不扫。decorative / scaffold 由 P3 ``dispositions`` 规则裁决。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Callable, Mapping

from cdm_ir.core.io import iter_jsonl, write_json, write_jsonl
from cdm_ir.dialects import get_dialect_pack

from .citations import extract_handles

SCHEMA_VERSION = "0.1.0"
PACKAGE_KIND = "cdm-ir-coverage-report"

DISPOSITIONS = frozenset(
    {"consumed", "sorted_only", "decorative", "scaffold", "unknown"}
)

SEMANTIC_DIRS = (
    "documents",
    "components",
    "spatial-observations",
    "assertions",
    "assertion-resolution",
    "building-model",
    "knowledge",
    "bindings",
)
SORTED_EXTRA_DIRS = ("sheet-packages",)
NEVER_SCAN_DIRS = frozenset({"indexes"})
# P2 线桶是整理档，不是具名观察；只抬 sorted，不抬 consumed。
SORTED_ONLY_PATH_PARTS = frozenset({"line_buckets"})
SCAN_SUFFIXES = frozenset({".json", ".jsonl"})

TEXT_DXF = frozenset({"TEXT", "MTEXT", "ATTRIB", "ATTDEF"})
LINE_DXF = frozenset({"LINE", "LWPOLYLINE", "ARC", "CIRCLE", "SPLINE", "ELLIPSE", "POLYLINE"})
BLOCK_DXF = frozenset({"INSERT"})
HATCH_DXF = frozenset({"HATCH"})
DIMENSION_DXF = frozenset(
    {
        "DIMENSION_LINEAR",
        "DIMENSION_ALIGNED",
        "DIMENSION_ANG2LN",
        "TCH_DIMENSION2",
    }
)
DXF_FAMILY_ORDER = ("text", "dimension", "line", "block", "hatch", "other")
# 块内构成：给 P3 纯笔画字块用。BLOCK/ENDBLK 不计入内容。
STROKE_COMPOSITION_DXF = frozenset(
    {"LINE", "LWPOLYLINE", "POLYLINE", "ARC", "SPLINE", "ELLIPSE", "HATCH"}
)
TEXT_COMPOSITION_DXF = frozenset({"TEXT", "MTEXT"})
ATTRIB_COMPOSITION_DXF = frozenset({"ATTRIB", "ATTDEF"})
IGNORE_COMPOSITION_DXF = frozenset({"BLOCK", "ENDBLK", "SEQEND", "POINT"})

DispositionRule = Callable[..., str | tuple[str, str] | None]
DISPOSITION_RULES: list[DispositionRule] = []


def unpack_disposition_verdict(
    verdict: str | tuple[str, str] | None,
) -> tuple[str | None, str]:
    """规则可返回 ``decorative`` / ``scaffold`` 或 ``(verdict, reason)``。"""

    if verdict in {"decorative", "scaffold"}:
        return str(verdict), ""
    if isinstance(verdict, tuple) and len(verdict) == 2:
        kind, reason = verdict
        if kind in {"decorative", "scaffold"}:
            return kind, str(reason or "")
    return None, ""


def apply_disposition_rules(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> str | tuple[str, str] | None:
    """P3 扩展点：返回 decorative / scaffold，或 None 走 P0 默认。

    院标 / 图签框规则自己决定是否让路；其余规则在 ``cited_semantic`` 时不判死。
    """

    for rule in DISPOSITION_RULES:
        kind, reason = unpack_disposition_verdict(
            rule(
                entity,
                cited_semantic=cited_semantic,
                cited_sorted=cited_sorted,
                owner_block=owner_block,
            )
        )
        if kind in {"decorative", "scaffold"}:
            return (kind, reason) if reason else kind
    return None


def dxf_family(dxf: str) -> str:
    if dxf in TEXT_DXF:
        return "text"
    if dxf in DIMENSION_DXF or dxf.startswith("DIMENSION_"):
        return "dimension"
    if dxf in LINE_DXF:
        return "line"
    if dxf in BLOCK_DXF:
        return "block"
    if dxf in HATCH_DXF:
        return "hatch"
    return "other"


def compile_coverage_report(
    output_root: str | Path,
    cad_ir_root: str | Path,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """计算 coverage 与每实体裁决，不写盘。"""

    output_root = Path(output_root).expanduser().resolve()
    cad_ir_root = Path(cad_ir_root).expanduser().resolve()
    entities, block_names = _load_entities(cad_ir_root)
    entity_handles = {
        str(item.get("handle") or "").upper()
        for item in entities
        if item.get("handle")
    }

    cited_by_dir = _scan_citation_dirs(
        output_root,
        SEMANTIC_DIRS + SORTED_EXTRA_DIRS,
        skip_parts=SORTED_ONLY_PATH_PARTS,
    )
    semantic_names = set(SEMANTIC_DIRS)
    cited_semantic = set()
    cited_sorted = set()
    cited_layers: dict[str, set[str]] = defaultdict(set)
    for dir_name, handles in cited_by_dir.items():
        hit = handles & entity_handles
        for handle in hit:
            cited_layers[handle].add(dir_name)
        if dir_name in semantic_names:
            cited_semantic.update(hit)
        cited_sorted.update(hit)
    for handle in _scan_sorted_only_parts(output_root) & entity_handles:
        cited_layers[handle].add("line_buckets")
        cited_sorted.add(handle)

    page_handles = _page_entity_handles(output_root)
    outside_handles = _load_outside_region_handles(output_root)
    furniture_handles = _load_title_furniture_handles(output_root)
    dispositions = _build_dispositions(
        entities,
        block_names,
        cited_semantic=cited_semantic,
        cited_sorted=cited_sorted,
        cited_layers=cited_layers,
        outside_handles=outside_handles,
        furniture_handles=furniture_handles,
    )
    coverage = _build_coverage_payload(
        entities=entities,
        block_names=block_names,
        dispositions=dispositions,
        page_handles=page_handles,
        output_root=output_root,
        cad_ir_root=cad_ir_root,
    )
    return coverage, dispositions


def run_coverage_report(
    *,
    output_root: str | Path,
    cad_ir_root: str | Path,
    report_dir: str | Path | None = None,
) -> dict[str, Any]:
    """写出 ``coverage.json`` 与 ``dispositions.jsonl``。"""

    output_root = Path(output_root).expanduser().resolve()
    destination = (
        Path(report_dir).expanduser().resolve()
        if report_dir
        else output_root / "coverage"
    )
    coverage, dispositions = compile_coverage_report(output_root, cad_ir_root)
    destination.mkdir(parents=True, exist_ok=True)
    write_json(destination / "coverage.json", coverage)
    write_jsonl(destination / "dispositions.jsonl", dispositions)
    funnel = coverage["funnel"]
    print(
        "[coverage_report] entities=%s body=%s excluded=%s sorted=%.1f%% semantic=%.1f%% unknown=%s"
        % (
            coverage["denominator"]["entity_count"],
            coverage["denominator"]["working_set"],
            coverage["denominator"]["excluded"],
            100.0 * funnel["sorted"]["rate"],
            100.0 * funnel["semantic"]["rate"],
            coverage["dispositions"]["unknown"],
        ),
        flush=True,
    )
    return coverage


def _load_entities(
    cad_ir_root: Path,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    entities: list[dict[str, Any]] = []
    block_names: dict[str, str] = {}
    occurrence_counts: Counter[str] = Counter()
    occurrences_path = cad_ir_root / "occurrences.jsonl"
    if occurrences_path.is_file():
        for record in iter_jsonl(occurrences_path):
            obj = str(record.get("object") or "")
            if obj:
                occurrence_counts[obj] += 1
    for record in iter_jsonl(cad_ir_root / "objects.jsonl"):
        kind = str(record.get("object_type") or "")
        if kind == "block":
            source_id = str(record.get("source_id") or "")
            if source_id:
                block_names[source_id] = str(record.get("name") or "")
            continue
        if kind == "entity":
            entities.append(record)
    child_counts: Counter[str] = Counter()
    insert_counts: Counter[str] = Counter()
    stroke_counts: Counter[str] = Counter()
    text_counts: Counter[str] = Counter()
    attrib_counts: Counter[str] = Counter()
    content_counts: Counter[str] = Counter()
    for entity in entities:
        owner = str(entity.get("owner_ref") or "")
        dxf = str(entity.get("dxf") or "")
        if owner:
            child_counts[owner] += 1
            if dxf not in IGNORE_COMPOSITION_DXF:
                content_counts[owner] += 1
            if dxf in STROKE_COMPOSITION_DXF:
                stroke_counts[owner] += 1
            if dxf in TEXT_COMPOSITION_DXF:
                text_counts[owner] += 1
            if dxf in ATTRIB_COMPOSITION_DXF:
                attrib_counts[owner] += 1
        if dxf == "INSERT":
            ref = str(
                entity.get("definition_ref") or entity.get("block_definition_ref") or ""
            )
            if ref:
                insert_counts[ref] += 1
    for entity in entities:
        owner = str(entity.get("owner_ref") or "")
        entity["occurrence_count"] = occurrence_counts.get(
            str(entity.get("source_id") or ""), 0
        )
        entity["owner_insert_count"] = insert_counts.get(owner, 0)
        entity["owner_child_count"] = child_counts.get(owner, 0)
        entity["owner_content_count"] = content_counts.get(owner, 0)
        entity["owner_stroke_count"] = stroke_counts.get(owner, 0)
        entity["owner_text_count"] = text_counts.get(owner, 0)
        entity["owner_attrib_count"] = attrib_counts.get(owner, 0)
        ref = str(entity.get("definition_ref") or entity.get("block_definition_ref") or "")
        if not ref:
            continue
        if not entity.get("definition_name"):
            entity["definition_name"] = block_names.get(ref, "")
        entity["definition_child_count"] = child_counts.get(ref, 0)
    return entities, block_names


def _scan_citation_dirs(
    output_root: Path,
    dir_names: tuple[str, ...],
    *,
    skip_parts: frozenset[str] = frozenset(),
) -> dict[str, set[str]]:
    cited: dict[str, set[str]] = {name: set() for name in dir_names}
    for name in dir_names:
        root = output_root / name
        if not root.is_dir():
            continue
        bucket = cited[name]
        for path in _iter_scan_files(output_root, root, skip_parts=skip_parts):
            for payload in _iter_payloads(path):
                bucket.update(extract_handles(payload))
    return cited


def _scan_sorted_only_parts(output_root: Path) -> set[str]:
    found: set[str] = set()
    for part in SORTED_ONLY_PATH_PARTS:
        for root in output_root.rglob(part):
            if not root.is_dir():
                continue
            if any(p in NEVER_SCAN_DIRS for p in root.relative_to(output_root).parts):
                continue
            for path in _iter_scan_files(output_root, root):
                for payload in _iter_payloads(path):
                    found.update(extract_handles(payload))
    return found


def _iter_scan_files(
    output_root: Path,
    root: Path,
    *,
    skip_parts: frozenset[str] = frozenset(),
) -> Iterable[Path]:
    blocked = NEVER_SCAN_DIRS | skip_parts
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        relative = path.relative_to(output_root)
        if any(part in blocked for part in relative.parts):
            continue
        yield path


def _iter_payloads(path: Path) -> Iterable[Any]:
    if path.suffix == ".jsonl":
        yield from iter_jsonl(path)
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    yield payload


def _page_entity_handles(output_root: Path) -> dict[str, set[str]]:
    pages: dict[str, set[str]] = {}
    package_dir = output_root / "sheet-packages"
    if not package_dir.is_dir():
        return pages
    for path in sorted(package_dir.glob("sheet-package-*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        drawing = str(payload.get("drawing_number") or path.stem)
        handles = pages.setdefault(drawing, set())
        for item in payload.get("entities") or []:
            if not isinstance(item, dict):
                continue
            handle = str(item.get("handle") or "").upper()
            if handle:
                handles.add(handle)
    return pages


def _owner_block(entity: Mapping[str, Any], block_names: Mapping[str, str]) -> str:
    owner_ref = entity.get("owner_ref")
    if not owner_ref:
        return ""
    key = str(owner_ref)
    return block_names.get(key, key)


def _is_archtick(entity: Mapping[str, Any], block_names: Mapping[str, str]) -> bool:
    if str(entity.get("dxf") or "") != "INSERT":
        return False
    definition_ref = entity.get("definition_ref")
    if not definition_ref:
        return False
    name = block_names.get(str(definition_ref), "")
    return name.endswith("_ArchTick")


def _entity_for_rules(
    entity: Mapping[str, Any], block_names: Mapping[str, str]
) -> Mapping[str, Any]:
    """给 INSERT 补 ``definition_name``，规则签名仍只吃 entity。"""

    definition_ref = entity.get("definition_ref")
    if not definition_ref:
        return entity
    name = block_names.get(str(definition_ref), "")
    if not name or entity.get("definition_name") == name:
        return entity
    view = dict(entity)
    view["definition_name"] = name
    return view


def _load_region_handles(path: Path) -> set[str]:
    """侧车用 region_handle，避免被引用扫描再抬一次。"""

    handles: set[str] = set()
    for row in iter_jsonl(path):
        handle = str(row.get("region_handle") or "").upper()
        if handle:
            handles.add(handle)
    return handles


def _load_outside_region_handles(output_root: Path) -> set[str]:
    """line_buckets 写出的区外提示。字段是 region_handle，不会被引用扫描吃掉。"""

    return _load_region_handles(
        output_root / "components" / "line_buckets" / "outside_region.jsonl"
    )


def _load_title_furniture_handles(output_root: Path) -> set[str]:
    """跨页图签家具：公司名 / 签名 / 院栏固定字，不是正文。"""

    return _load_region_handles(
        output_root / "components" / "annotation_extractor" / "furniture_region.jsonl"
    )


def _decide_disposition(
    entity: Mapping[str, Any],
    *,
    owner_block: str,
    cited_semantic: bool,
    cited_sorted: bool,
    outside: bool = False,
    furniture: bool = False,
) -> tuple[str, str]:
    kind, reason = unpack_disposition_verdict(
        apply_disposition_rules(
            entity,
            cited_semantic=cited_semantic,
            cited_sorted=cited_sorted,
            owner_block=owner_block,
        )
    )
    if kind in {"decorative", "scaffold"}:
        return kind, reason
    if furniture:
        return "decorative", "title_furniture"
    if cited_semantic:
        return "consumed", ""
    if outside:
        return "scaffold", "region:区外"
    if cited_sorted:
        return "sorted_only", ""
    return "unknown", ""


def _build_dispositions(
    entities: Sequence[Mapping[str, Any]],
    block_names: Mapping[str, str],
    *,
    cited_semantic: set[str],
    cited_sorted: set[str],
    cited_layers: Mapping[str, set[str]],
    outside_handles: set[str] | None = None,
    furniture_handles: set[str] | None = None,
) -> list[dict[str, Any]]:
    outside = outside_handles or set()
    furniture = furniture_handles or set()
    rows: list[dict[str, Any]] = []
    for entity in entities:
        handle = str(entity.get("handle") or "").upper()
        owner = _owner_block(entity, block_names)
        in_semantic = handle in cited_semantic
        in_sorted = handle in cited_sorted
        disposition, reason = _decide_disposition(
            _entity_for_rules(entity, block_names),
            owner_block=owner,
            cited_semantic=in_semantic,
            cited_sorted=in_sorted,
            outside=handle in outside,
            furniture=handle in furniture,
        )
        row: dict[str, Any] = {
            "handle": handle,
            "dxf": str(entity.get("dxf") or ""),
            "owner_block": owner,
            "disposition": disposition,
            "cited_by": sorted(cited_layers.get(handle, ())),
        }
        if reason:
            row["reason"] = reason
        rows.append(row)
    return rows


def _rate(count: int, total: int) -> float:
    return (count / total) if total else 0.0


def _bucket_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    counts = Counter(row["disposition"] for row in rows)
    consumed = counts.get("consumed", 0)
    sorted_only = counts.get("sorted_only", 0)
    unknown = counts.get("unknown", 0)
    decorative = counts.get("decorative", 0)
    scaffold = counts.get("scaffold", 0)
    body = consumed + sorted_only + unknown
    return {
        "total": total,
        "consumed": consumed,
        "sorted_only": sorted_only,
        "decorative": decorative,
        "scaffold": scaffold,
        "unknown": unknown,
        "sorted": consumed + sorted_only + decorative + scaffold,
        "working_set": body,
        "semantic_rate": _rate(consumed, body or total),
        "sorted_rate": _rate(consumed + sorted_only + decorative + scaffold, total),
    }


def _build_coverage_payload(
    *,
    entities: list[dict[str, Any]],
    block_names: Mapping[str, str],
    dispositions: list[dict[str, Any]],
    page_handles: Mapping[str, set[str]],
    output_root: Path,
    cad_ir_root: Path,
) -> dict[str, Any]:
    total = len(entities)
    counts = Counter(row["disposition"] for row in dispositions)
    consumed = counts.get("consumed", 0)
    sorted_only = counts.get("sorted_only", 0)
    decorative = counts.get("decorative", 0)
    scaffold = counts.get("scaffold", 0)
    unknown = counts.get("unknown", 0)
    sorted_cited = consumed + sorted_only + decorative + scaffold
    by_handle = {row["handle"]: row for row in dispositions}

    by_dxf: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entity, row in zip(entities, dispositions):
        dxf = str(entity.get("dxf") or row["dxf"] or "UNKNOWN")
        by_dxf[dxf].append(row)
        by_family[dxf_family(dxf)].append(row)

    owner_rank = Counter(row["owner_block"] for row in dispositions)
    archtick = sum(1 for entity in entities if _is_archtick(entity, block_names))
    no_owner = sum(1 for entity in entities if not entity.get("owner_ref"))

    by_page: dict[str, Any] = {}
    assigned: set[str] = set()
    for drawing, handles in sorted(page_handles.items()):
        rows = [by_handle[handle] for handle in sorted(handles) if handle in by_handle]
        assigned.update(handle for handle in handles if handle in by_handle)
        by_page[drawing] = _bucket_stats(rows)
        by_page[drawing]["drawing_number"] = drawing

    unassigned_rows = [row for row in dispositions if row["handle"] not in assigned]

    from .working_set import body_counts

    work = body_counts(
        {
            "consumed": consumed,
            "sorted_only": sorted_only,
            "unknown": unknown,
            "decorative": decorative,
            "scaffold": scaffold,
        }
    )
    semantic_rate = _rate(consumed, work["body"] or total)
    sorted_rate = _rate(sorted_cited, total)
    notes = _coverage_notes(
        entity_count=total,
        consumed=consumed,
        semantic_rate=semantic_rate,
        sorted_rate=sorted_rate,
        archtick=archtick,
        by_family={name: _bucket_stats(by_family.get(name, [])) for name in DXF_FAMILY_ORDER},
        body_count=work["body"],
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "inputs": {
            "output_root": str(output_root),
            "cad_ir_root": str(cad_ir_root),
        },
        "scan": {
            "semantic_dirs": list(SEMANTIC_DIRS),
            "sorted_dirs": list(SEMANTIC_DIRS + SORTED_EXTRA_DIRS),
            "excluded": sorted(NEVER_SCAN_DIRS),
        },
        "denominator": {
            "entity_count": total,
            "working_set": work["body"],
            "excluded": work["excluded"],
            "source": "objects.jsonl entity；工作集已去掉图签与脚手架",
        },
        "funnel": {
            "registration": {"count": total, "rate": 1.0},
            "excluded": {
                "count": work["excluded"],
                "rate": _rate(work["excluded"], total),
            },
            "body": {"count": work["body"], "rate": _rate(work["body"], total)},
            "sorted": {"count": sorted_cited, "rate": sorted_rate},
            "semantic": {"count": consumed, "rate": semantic_rate},
        },
        "dispositions": {
            "consumed": consumed,
            "sorted_only": sorted_only,
            "decorative": decorative,
            "scaffold": scaffold,
            "unknown": unknown,
        },
        "by_dxf": {
            dxf: _bucket_stats(rows) for dxf, rows in sorted(by_dxf.items())
        },
        "by_dxf_family": {
            name: _bucket_stats(by_family.get(name, [])) for name in DXF_FAMILY_ORDER
        },
        "by_drawing_number": by_page,
        "unassigned": _bucket_stats(unassigned_rows),
        "owner_block_rank": [
            {"name": name, "count": count}
            for name, count in owner_rank.most_common()
        ],
        "entities_without_owner": no_owner,
        "archtick_insert_count": archtick,
        "notes": notes,
    }


def _coverage_notes(
    *,
    entity_count: int,
    semantic_rate: float,
    sorted_rate: float,
    archtick: int,
    by_family: Mapping[str, Mapping[str, Any]],
    body_count: int | None = None,
    consumed: int | None = None,
) -> list[str]:
    notes = [
        "先减法：图签/院标/签名与 *A/*D/POINT/3D/BLOCK 出工作集，不进构件解析。",
        "页上已放置的 *U 仍可能是墙门线，留在正文；未放置 *U 出工作集。",
        "语义率分母是正文工作集（consumed + sorted_only + unknown），不是原始 entity_count。",
        "indexes/ 不计入分子（全量枚举层）。",
        "P0 裁决：语义档引用 → consumed；只被 sheet-packages 引用 → sorted_only；其余 → unknown。",
        "P3 判死：院标/图签框即使被误引用也保持 decorative；POINT / 3DFACE / *A / 未放置 *U → scaffold。",
        "components/line_buckets 只计入 sorted（P2 整理档），不抬 consumed。",
    ]
    if body_count is not None:
        notes.append(f"正文工作集 {body_count} / 原始 {entity_count}。")
    pack = get_dialect_pack()
    expected_entities = pack.doc_entity_count
    expected_archtick = pack.doc_archtick_inserts
    # None calibrations: skip the measured-drawing note (pure-GB default).
    if expected_entities is not None and entity_count == expected_entities:
        sem_pp = 100.0 * semantic_rate
        sort_pp = 100.0 * sorted_rate
        text = by_family.get("text") or {}
        dim = by_family.get("dimension") or {}
        line = by_family.get("line") or {}
        block = by_family.get("block") or {}
        hatch = by_family.get("hatch") or {}
        notes.append("标定图纸分拣率 %.2f%%（原始分母 %s）。" % (sort_pp, entity_count))
        notes.append(
            "标定图纸语义转化率 %.2f%%（%s/%s 正文工作集），目标 ≥90%%。"
            "按 dxf 分项：文字 %s/%s、尺寸 %s/%s、线条 %s/%s、块 %s/%s、填充 %s/%s。"
            % (
                sem_pp,
                consumed if consumed is not None else "?",
                body_count if body_count is not None else entity_count,
                text.get("consumed", 0),
                text.get("working_set", text.get("total", 0)),
                dim.get("consumed", 0),
                dim.get("working_set", dim.get("total", 0)),
                line.get("consumed", 0),
                line.get("working_set", line.get("total", 0)),
                block.get("consumed", 0),
                block.get("working_set", block.get("total", 0)),
                hatch.get("consumed", 0),
                hatch.get("working_set", hatch.get("total", 0)),
            )
        )
        if expected_archtick is not None and archtick != expected_archtick:
            notes.append(
                "INSERT _ArchTick 实测 %s，标定 %s，以实测为准。"
                % (archtick, expected_archtick)
            )
    return notes


from . import dispositions as _dispositions  # noqa: E402,F401
