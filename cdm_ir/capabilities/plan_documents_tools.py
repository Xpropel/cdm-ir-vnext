"""ui.catalog.documents / plan.locate: uploaded material, and plan text → drawing candidates.

plan.locate only proposes candidates by literal / term overlap between one plan
paragraph and the Ground drawing candidates; it never classifies or scores
them for the model.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.envelope import empty_counts, empty_refs, wrap_empty, wrap_error, wrap_ok
from cdm_ir.capabilities.plan_tools import (
    IncompletePlanIndexError,
    _context_scope,
    _embedded_media_count,
    _latest_facts,
    _resolve_index,
    _value,
)
from cdm_ir.capabilities.review_findings_tools import (
    compact_text,
    find_quote,
    plan_text_rows,
    schema_error,
)
from cdm_ir.capabilities.review_tools import (
    DRAWING_CANDIDATE_FACT_KINDS,
    _compact_json,
    _latest_many,
    _publication_is_active,
)
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.review.evidence_boxes import (
    DrawingInfo,
    drawing_catalog,
    formal_number_label,
    normalize_handle,
    resolve_drawing_id,
)


DOCUMENTS_ID = "ui.catalog.documents"
LOCATE_ID = "plan.locate"
JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
DRAWING_SET_HINT = "图纸清单用 ui.catalog.sheets"
LOCATE_LIMIT_DEFAULT = 10
LOCATE_LIMIT_MAX = 20
LOCATE_QUERY_MAX = 200
LOCATE_TEXT_MAX = 600
RAW_TEXT_MAX = 240
STATS_CACHE_LIMIT = 64

CATALOG_DOCUMENTS_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {},
}
PLAN_LOCATE_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": {
            "type": "string", "minLength": 1, "maxLength": 200,
            "description": "方案的 inbox_entry_id",
        },
        "paragraph_id": {
            "type": "string", "minLength": 1, "maxLength": 80,
            "description": "plan.read 返回的 paragraph_id；与 query 至少给一个",
        },
        "query": {
            "type": "string", "minLength": 1, "maxLength": LOCATE_QUERY_MAX,
            "description": f"方案原文片段或关键词（编号、数值、术语），≤{LOCATE_QUERY_MAX} 字",
        },
        "drawing_ids": {
            "type": "array",
            "maxItems": 20,
            "items": {"type": "string", "minLength": 1, "maxLength": 40},
            "description": "只在这些图纸里找（drawing_id 或正式图号）",
        },
        "limit": {"type": "integer", "minimum": 1, "maximum": LOCATE_LIMIT_MAX},
    },
}
_OBJECT_LIST = {"type": "array", "items": {"type": "object"}}
DOCUMENTS_DATA_PROPERTIES = {
    "plans": _OBJECT_LIST,
    "drawing_set": {"type": "object"},
    "counts": {"type": "object"},
}
LOCATE_DATA_PROPERTIES = {
    "inbox_entry_id": {"type": "string"},
    "plan": {"type": "object"},
    "candidates": _OBJECT_LIST,
}

_LOCATE_VALIDATOR = Draft202012Validator(PLAN_LOCATE_INPUT)
_STATS_CACHE: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
_STATS_LOCK = threading.Lock()

# Literal tokens: member / grade codes (C35, P6, HRB400, KZ-1, BPB01),
# numbers with a unit (600mm, 28d), and bare numbers with 3+ characters.
_CODE_TOKEN = re.compile(r"(?<![a-z0-9])[a-z]{1,6}-?\d+[a-z0-9]*(?![a-z0-9])")
_UNIT_TOKEN = re.compile(
    r"(?<![\d.a-z])\d+(?:\.\d+)? ?(?:mm|cm|mpa|kpa|kn/m2|kn|m|%|℃|d|天|h|小时)(?![a-z0-9])"
)
_BARE_NUMBER = re.compile(r"(?<![\d.a-z])-?(?:\d+\.\d+|\d{3,})(?![\d.])")
_UNIT_POWER = re.compile(r"^(?:m|mm|cm|km|kn|t)\d$")
_SPECIFIC_TERMS = (
    "筏板", "底板", "顶板", "楼板", "现浇板", "侧墙", "外墙", "内墙", "剪力墙", "挡土墙",
    "框架柱", "框架梁", "基础梁", "承台", "独立基础", "条形基础", "桩基", "后浇带",
    "沉降后浇带", "温度后浇带", "加强带", "施工缝", "变形缝", "止水钢板", "止水带",
    "止水条", "防水混凝土", "抗渗等级", "抗渗", "强度等级", "垫层", "保护层", "锚固",
    "搭接", "机械连接", "焊接", "箍筋", "预埋件", "预埋", "预留洞", "洞口", "集水坑",
    "集水井", "电梯井", "水池", "楼梯", "坡道", "膨胀剂", "外加剂", "大体积", "养护",
    "测温", "坍落度", "抗震等级", "活荷载", "吊车梁", "钢结构", "地下室", "人防", "屋面",
    "标高",
)
_GENERIC_TERMS = ("混凝土", "钢筋", "基础", "模板", "支撑")


def plan_documents_executors(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    index: Any | None = None,
) -> dict[str, Callable[..., Any]]:
    return {
        DOCUMENTS_ID: make_catalog_documents_executor(
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            bound_index=index,
        ),
        LOCATE_ID: make_plan_locate_executor(
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            bound_index=index,
        ),
    }


def documents_catalog(
    plan_inbox: Any,
    *,
    index: Any | None = None,
    scope: Any | None = None,
    compiler_outputs_dir: Any | None = None,
) -> dict[str, Any]:
    """Uploaded plans (deduplicated by entry id) with intake state, plus the drawing set size."""

    unique: dict[str, Any] = {}
    for document in plan_inbox.list_documents():
        if document.entry_id:
            unique[document.entry_id] = document
    try:
        statuses = dict(plan_inbox.intake_statuses() or {})
    except Exception:
        statuses = {}
    plan_docs: dict[str, Mapping[str, Any]] = {}
    warnings: list[str] = []
    if index is not None:
        try:
            for record in _latest_facts(index, "plan_doc", scope):
                entry = str(_value(record).get("inbox_entry_id") or "")
                if entry:
                    plan_docs[entry] = record
        except IncompletePlanIndexError:
            warnings.append("Ground 索引不支持完整扫描，入库状态可能不全。")
    plans: list[dict[str, Any]] = []
    for document in unique.values():
        fact = plan_docs.get(document.entry_id)
        value = _value(fact) if fact is not None else {}
        status_row = statuses.get(document.entry_id) or {}
        if fact is not None:
            intake_status, intake_error = "ingested", None
        elif status_row.get("status") == "failed":
            intake_status = "failed"
            intake_error = str(status_row.get("error") or "") or "方案入库失败"
        else:
            intake_status, intake_error = "pending", None
        stats = document_stats(document)
        plans.append({
            "inbox_entry_id": document.entry_id,
            "original_name": document.original_name,
            "stored_name": document.stored_name,
            "title": str(value.get("title") or stats["title"] or document.title),
            "sha256": document.sha256,
            "bytes": document.bytes,
            "received_at": document.received_at or None,
            "media_type": document.media_type,
            "intake_status": intake_status,
            "intake_error": intake_error,
            "section_count": _count(value.get("section_count"), stats["section_count"]),
            "paragraph_count": _count(value.get("paragraph_count"), stats["paragraph_count"]),
            "table_count": stats["table_count"],
            "image_count": stats["image_count"],
            "images_transcribed": False,
            "fact_ref": _fact_ref(fact),
        })
    payload: dict[str, Any] = {
        "plans": plans,
        "drawing_set": {
            "sheet_count": len(drawing_catalog(compiler_outputs_dir)),
            "hint": DRAWING_SET_HINT,
        },
        "counts": {
            "plans": len(plans),
            "ingested": sum(1 for item in plans if item["intake_status"] == "ingested"),
        },
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def document_stats(document: Any) -> dict[str, Any]:
    """Section / paragraph / table / image counts, cached by content hash."""

    key = (str(document.sha256 or ""), str(document.suffix or ""))
    with _STATS_LOCK:
        cached = _STATS_CACHE.get(key) if key[0] else None
        if cached is not None:
            _STATS_CACHE.move_to_end(key)
            return dict(cached)
    stats: dict[str, Any] = {
        "title": "",
        "section_count": 0,
        "paragraph_count": 0,
        "table_count": 0,
        "image_count": _embedded_media_count(document),
    }
    try:
        parsed = parse_inbox_document_cached(document)
    except Exception:
        parsed = None
    if parsed is not None:
        stats.update(
            title=str(parsed.title or ""),
            section_count=len(parsed.sections),
            paragraph_count=len(parsed.paragraphs),
            table_count=len(parsed.tables),
        )
    if key[0]:
        with _STATS_LOCK:
            _STATS_CACHE[key] = dict(stats)
            _STATS_CACHE.move_to_end(key)
            while len(_STATS_CACHE) > STATS_CACHE_LIMIT:
                _STATS_CACHE.popitem(last=False)
    return stats


def make_catalog_documents_executor(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
):
    def execute_catalog_documents(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        if parameters:
            return wrap_error(
                DOCUMENTS_ID, "invalid_args", "ui.catalog.documents 不接受参数。",
                details={"unknown": sorted(parameters)},
            )
        if plan_inbox is None:
            return wrap_error(
                DOCUMENTS_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。",
            )
        index = _resolve_index(context, bound_index)
        data = documents_catalog(
            plan_inbox,
            index=index,
            scope=_context_scope(context),
            compiler_outputs_dir=compiler_outputs_dir,
        )
        warnings = list(data.pop("warnings", None) or ())
        if index is None:
            warnings.append("Ground 索引不存在，方案入库状态只能显示 pending/failed。")
        plans = data["plans"]
        sheet_count = data["drawing_set"]["sheet_count"]
        if not plans:
            return wrap_empty(
                DOCUMENTS_ID,
                f"当前工程没有已上传的施工方案；图纸集 {sheet_count} 张。",
                data,
                warnings=warnings,
                recovery_hint="请用户在“文件”页签上传施工方案（.docx）。",
                next_hints=[{"tool": "ui.catalog.sheets", "why": "查看图纸清单"}],
            )
        names = "、".join(str(item["original_name"]) for item in plans[:3])
        summary = (
            f"已上传方案 {len(plans)} 份（入库 {data['counts']['ingested']} 份）：{names}"
            f"{' 等' if len(plans) > 3 else ''}；图纸集 {sheet_count} 张。方案图片未转写。"
        )
        return wrap_ok(
            DOCUMENTS_ID, summary, data,
            counts=empty_counts(total=len(plans), returned=len(plans)),
            warnings=warnings,
            next_hints=[
                {"tool": "plan.read", "why": "按 inbox_entry_id 读方案原文"},
                {"tool": "ui.catalog.sheets", "why": "查看图纸清单"},
            ],
        )

    execute_catalog_documents.capability_id = DOCUMENTS_ID
    execute_catalog_documents.enabled = True
    execute_catalog_documents.read_only = True
    execute_catalog_documents.deterministic = True
    return execute_catalog_documents


def make_plan_locate_executor(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
):
    def execute_plan_locate(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(LOCATE_ID, _LOCATE_VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        paragraph_id = str(parameters.get("paragraph_id") or "").strip()
        query = str(parameters.get("query") or "").strip()
        if not paragraph_id and not query:
            return wrap_error(LOCATE_ID, "invalid_args", "paragraph_id 与 query 至少给一个。")
        if plan_inbox is None:
            return wrap_error(
                LOCATE_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。",
            )
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                LOCATE_ID, "precondition_missing", "Ground 索引不存在，请先建立图纸解析索引。",
            )
        entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                LOCATE_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id。",
            )
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:
            return wrap_error(
                LOCATE_ID, "precondition_missing", "方案原文无法解析。",
                details={"reason": type(error).__name__},
            )
        rows = plan_text_rows(parsed)
        plan, error = _plan_side(rows, parsed, paragraph_id, query)
        if error is not None:
            return error
        full_text = str(plan.pop("full_text", "") or "")
        basis = query or full_text
        catalog = drawing_catalog(compiler_outputs_dir)
        wanted = {
            resolve_drawing_id(catalog, item) or str(item).strip().upper()
            for item in parameters.get("drawing_ids") or ()
            if str(item).strip()
        }
        tokens = match_tokens(basis)
        records: list[dict[str, Any]] = []
        if not tokens.empty:
            try:
                records = [
                    row for row in _latest_many(
                        index, DRAWING_CANDIDATE_FACT_KINDS, _context_scope(context),
                    )
                    if _publication_is_active(row)
                ]
            except IncompletePlanIndexError as error:
                return wrap_error(
                    LOCATE_ID, "precondition_missing",
                    "Ground 索引不支持完整扫描，拒绝返回可能截断的图纸候选。",
                    details={"reason": str(error)},
                )
        limit = int(parameters.get("limit") or LOCATE_LIMIT_DEFAULT)
        ranked = rank_candidates(records, tokens, catalog=catalog, drawing_ids=wanted)
        candidates = [card for _score, card in ranked[:limit]]
        data = {"inbox_entry_id": entry_id, "plan": plan, "candidates": candidates}
        refs = empty_refs()
        refs["facts"] = [str(item["fact_ref"]) for item in candidates if item.get("fact_ref")]
        if not candidates:
            return wrap_empty(
                LOCATE_ID,
                "没有找到与该段方案原文共享编号、数值或术语的图纸候选。",
                data,
                recovery_hint=(
                    "换更具体的 query（构件编号、强度等级、尺寸），或用 "
                    "review.drawing_evidence_for_plan 分页浏览图纸候选。"
                ),
            )
        drawings = {str(item["drawing_id"]) for item in candidates}
        summary = (
            f"方案段落对应到 {len(candidates)} 条图纸候选（{len(drawings)} 张图，共命中 "
            f"{len(ranked)} 条）；只给候选，不下结论。"
        )
        return wrap_ok(
            LOCATE_ID, summary, data,
            counts=empty_counts(
                total=len(ranked), returned=len(candidates), truncated=len(ranked) > len(candidates),
            ),
            refs=refs,
            next_hints=[
                {"tool": "review.findings.record", "why": "把确认的问题连同 handles/fact_refs 记下"},
            ],
        )

    execute_plan_locate.capability_id = LOCATE_ID
    execute_plan_locate.enabled = True
    execute_plan_locate.read_only = True
    execute_plan_locate.deterministic = True
    return execute_plan_locate


@dataclass(frozen=True, slots=True)
class LocateTokens:
    basis: str
    codes: tuple[str, ...] = ()
    units: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()
    generic_terms: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.codes or self.units or self.numbers or self.terms)


def match_tokens(text: str) -> LocateTokens:
    """Literal codes / unit numbers / bare numbers and domain terms found in ``text``."""

    basis = compact_text(text).casefold()
    # Tokens come from the whitespace-preserving form so "KZ-1 HRB400" never
    # yields "1h"; a single space inside "600 mm" is folded away.
    spaced = _spaced(text)
    codes = tuple(
        item for item in dict.fromkeys(_CODE_TOKEN.findall(spaced))
        if not _UNIT_POWER.match(item)
    )
    units = tuple(dict.fromkeys(item.replace(" ", "") for item in _UNIT_TOKEN.findall(spaced)))
    numbers = tuple(
        item for item in dict.fromkeys(_BARE_NUMBER.findall(spaced))
        if not any(item.lstrip("-") in unit for unit in units)
    )
    return LocateTokens(
        basis=basis,
        codes=codes,
        units=units,
        numbers=numbers,
        terms=_maximal_terms(term for term in _SPECIFIC_TERMS if term in basis),
        generic_terms=tuple(term for term in _GENERIC_TERMS if term in basis),
    )


def rank_candidates(
    records: Sequence[Mapping[str, Any]],
    tokens: LocateTokens,
    *,
    catalog: Mapping[str, DrawingInfo],
    drawing_ids: set[str] | None = None,
) -> list[tuple[int, dict[str, Any]]]:
    wanted = {item.upper() for item in drawing_ids or ()}
    ranked: list[tuple[int, str, str, dict[str, Any]]] = []
    for record in records:
        candidate = _candidate_payload(record)
        if not candidate or candidate.get("record_kind") == "claim":
            continue
        source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
        drawing = _candidate_drawing(record, source)
        if not drawing or (wanted and drawing.upper() not in wanted):
            continue
        raw_text = str(candidate.get("raw_text") or "")
        subject = candidate.get("subject") if isinstance(candidate.get("subject"), Mapping) else {}
        mark = compact_text(str(subject.get("object_mark") or "")).casefold()
        joined = " ".join((raw_text, _value_text(candidate.get("value")), mark))
        haystack = compact_text(joined).casefold()
        spaced = _spaced(joined)
        mark_hit = len(mark) >= 2 and mark in tokens.basis
        codes = [item for item in tokens.codes if _has_code(spaced, item)]
        units = [item for item in tokens.units if _has_number(haystack, item)]
        numbers = [item for item in tokens.numbers if _has_number(haystack, item)]
        terms = [item for item in tokens.terms if item in haystack]
        generic = [item for item in tokens.generic_terms if item in haystack]
        score = (
            3 * int(mark_hit) + 3 * len(codes) + 2 * len(units) + len(numbers)
            + 2 * len(terms) + len(generic)
        )
        if score == 0 or not (mark_hit or codes or units or numbers or terms):
            continue
        literal = bool(codes or units or numbers)
        match = "term" if mark_hit or not literal else "literal"
        info = catalog.get(drawing)
        handle = normalize_handle(source.get("handle"))
        card = {
            "drawing_id": drawing,
            "drawing_title": str(source.get("drawing_title") or (info.title if info else "")) or None,
            "fact_ref": str(record.get("record_id") or "") or None,
            "property": candidate.get("property"),
            "value": _compact_json(candidate.get("value")),
            "raw_text": raw_text[:RAW_TEXT_MAX],
            "handles": [handle] if handle else [],
            "match": match,
        }
        number = (info.number if info else "") or _locator_number(source)
        if number:
            card["drawing_number"] = number
        ranked.append((score, drawing, str(card["fact_ref"] or ""), card))
    ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
    # Extraction / fact / review candidates often repeat one text line; keep its best card.
    seen: set[tuple[str, str, str]] = set()
    unique: list[tuple[int, dict[str, Any]]] = []
    for score, drawing, _ref, card in ranked:
        key = (
            drawing,
            ",".join(card["handles"]) or card["raw_text"],
            str(card.get("property") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append((score, card))
    return unique


def _plan_side(
    rows: Sequence[tuple[Any, str, str]],
    parsed: Any,
    paragraph_id: str,
    query: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    text = str(parsed.normalized_text or "")
    match = None
    if paragraph_id:
        match = next((row for row in rows if row[0].paragraph_id == paragraph_id), None)
        if match is None:
            return {}, wrap_error(
                LOCATE_ID, "not_found", f"paragraph_id 不在该方案中：{paragraph_id}。",
                recovery_hint="paragraph_id 只能抄自 plan.read 的返回。",
            )
    elif query:
        match = find_quote(rows, query)
    if match is None:
        return {
            "paragraph_id": None,
            "section": None,
            "text": query[:LOCATE_TEXT_MAX],
            "full_text": query,
        }, None
    paragraph, _compact, section = match
    start, end = int(paragraph.char_start), int(paragraph.char_end)
    body = text[start:end] if 0 <= start < end <= len(text) else paragraph.text
    return {
        "paragraph_id": paragraph.paragraph_id,
        "section": section or None,
        "text": body[:LOCATE_TEXT_MAX],
        "full_text": body,
    }, None


def _candidate_payload(record: Mapping[str, Any]) -> dict[str, Any]:
    value = _value(record)
    nested = value.get("candidate")
    return dict(nested) if isinstance(nested, Mapping) else value


def _candidate_drawing(record: Mapping[str, Any], source: Mapping[str, Any]) -> str:
    scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
    raw = str(scope.get("drawing_ref") or "").strip()
    if raw.startswith("drawing:"):
        raw = raw[len("drawing:"):]
    return raw or str(source.get("drawing_number") or "").strip()


def _locator_number(source: Mapping[str, Any]) -> str:
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    raw = str(locator.get("title_block_drawing_number") or "").strip()
    return formal_number_label(raw) if raw else ""


def _value_text(value: Any) -> str:
    if isinstance(value, Mapping):
        return " ".join(str(item) for item in (value.get("raw"), value.get("normalized")) if item is not None)
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value[:10])
    return "" if value is None else str(value)


def _spaced(text: str) -> str:
    return " ".join(compact_text(part) for part in str(text or "").split()).casefold()


def _has_code(haystack: str, token: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![0-9])", haystack) is not None


def _has_number(haystack: str, token: str) -> bool:
    return re.search(rf"(?<![\d.]){re.escape(token)}(?![\d])", haystack) is not None


def _maximal_terms(terms: Any) -> tuple[str, ...]:
    found = list(dict.fromkeys(terms))
    return tuple(
        term for term in found
        if not any(term != other and term in other for other in found)
    )


def _fact_ref(record: Mapping[str, Any] | None) -> str | None:
    if record is None:
        return None
    return str(record.get("record_id") or "") or None


def _count(primary: Any, fallback: int) -> int:
    try:
        return int(primary) if primary is not None else int(fallback)
    except (TypeError, ValueError):
        return int(fallback)


__all__ = [
    "CATALOG_DOCUMENTS_INPUT",
    "DOCUMENTS_DATA_PROPERTIES",
    "DOCUMENTS_ID",
    "LOCATE_DATA_PROPERTIES",
    "LOCATE_ID",
    "LocateTokens",
    "PLAN_LOCATE_INPUT",
    "document_stats",
    "documents_catalog",
    "make_catalog_documents_executor",
    "make_plan_locate_executor",
    "match_tokens",
    "plan_documents_executors",
    "rank_candidates",
]
