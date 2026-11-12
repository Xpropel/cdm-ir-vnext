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
from io import BytesIO
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScopeError,
    drawing_ids_property,
    elsewhere_hints,
    elsewhere_warning,
    prepend_hints,
    resolve_drawing_scope,
    scope_error as drawing_scope_error,
)
from cdm_ir.capabilities.envelope import (
    empty_counts,
    empty_refs,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.paging import limit_warnings
from cdm_ir.capabilities.plan_tools import (
    IncompletePlanIndexError,
    _context_scope,
    _embedded_media_count,
    _latest_facts,
    _resolve_index,
    _transcribed,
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
from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL
from cdm_ir.plan.images import _IMAGE_RELATIONSHIP, _PAGE_PART_TYPES
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.review.evidence_boxes import (
    DrawingInfo,
    drawing_catalog,
    formal_number_label,
    normalize_handle,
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
    "required": ["inbox_entry_id", DRAWING_IDS_FIELD],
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
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"只在这几张图里找，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id，标题栏图号（如 03/12）也认；"
            "按这段方案说的内容挑图（通用要求看总说明类图，构件看对应平面、配筋或详图），看更多图就分批调用"
        ),
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"最多 {LOCATE_LIMIT_MAX} 条，超出按 {LOCATE_LIMIT_MAX} 返回",
        },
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

# Literal tokens must be specific: member / grade codes (C35, P6, HRB400, KZ-1,
# BPB01), numbers with a unit (600mm, 28d, -3.100m) and elevation-style
# decimals (-3.100). Bare numbers ("300", "2017") match too much to count.
_CODE_TOKEN = re.compile(r"(?<![a-z0-9])[a-z]{1,6}-?\d+[a-z0-9]*(?![a-z0-9])")
_UNIT_TOKEN = re.compile(
    r"(?<![\d.a-z])\d+(?:\.\d+)? ?(?:mm|cm|mpa|kpa|kn/m2|kn|m|%|℃|d|天|h|小时)(?![a-z0-9])"
)
_ELEVATION_NUMBER = re.compile(r"(?<![\d.a-z])[-+±]?\d{1,3}\.\d{3}(?![\d.])")
_UNIT_POWER = re.compile(r"^(?:m|mm|cm|km|kn|t)\d$")
# Member marks are ids (BPB01, KZ-1); a mark like "基础" is a word, not a member hit.
_MEMBER_MARK = re.compile(r"[a-z0-9]")
# AutoCAD text control codes: %%132 is a rebar grade symbol (so "4%%13920"
# is 4Φ20, not "20%"), %%c diameter, %%d degree, %%p plus/minus.
_CAD_CODE = re.compile(r"%%(\d{3}|[cdpuo%])", re.IGNORECASE)
_CAD_SYMBOLS = {"c": "Φ", "d": "°", "p": "±", "u": "", "o": "", "%": "%"}
# Locate tiers: handle + term, handle + literal, term without handle; literal
# hits without a handle are only shown when nothing else matched.
_TIER_LITERAL_NO_HANDLE = 3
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
    image_reads: Any | None = None,
) -> dict[str, Callable[..., Any]]:
    """``image_reads``: the stored image transcripts plan.read shows (``PlanImageReads``)."""

    return {
        DOCUMENTS_ID: make_catalog_documents_executor(
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            bound_index=index,
            image_reads=image_reads,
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
    image_reads: Any | None = None,
) -> dict[str, Any]:
    """Uploaded plans (deduplicated by entry id) with intake state, plus the drawing set size.
    With ``image_reads`` each plan also says how many of its pictures plan.read shows a
    transcript of (``transcribed_image_count``); without, the count is unknown and left out."""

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
        row: dict[str, Any] = {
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
            "header_footer_image_count": stats["header_footer_image_count"],
            "images_transcribed": False,
            "fact_ref": _fact_ref(fact),
        }
        if image_reads is not None:
            row["transcribed_image_count"] = (
                _transcribed_image_count(document, image_reads) if stats["image_count"] else 0
            )
        plans.append(row)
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
    image_count = _embedded_media_count(document)
    stats: dict[str, Any] = {
        "title": "",
        "section_count": 0,
        "paragraph_count": 0,
        "table_count": 0,
        "image_count": image_count,
        "header_footer_image_count": _page_only_media(document) if image_count else 0,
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


def _transcribed_image_count(document: Any, image_reads: Any) -> int:
    """The plan's pictures plan.read shows a stored transcript of. Not cached with the
    stats: transcripts arrive while the plan stays the same."""

    try:
        parsed = parse_inbox_document_cached(document)
    except Exception:
        return 0
    return len(_transcribed(parsed, image_reads))


def _page_only_media(document: Any) -> int:
    """Media files only page headers and footers show: outside the body, never transcribed."""

    if document.suffix != ".docx":
        return 0
    page: set[str] = set()
    elsewhere: set[str] = set()
    try:
        from docx import Document

        for part in Document(BytesIO(document.data)).part.package.iter_parts():
            shown = page if str(getattr(part, "content_type", "")).endswith(_PAGE_PART_TYPES) else elsewhere
            for rel in part.rels.values():
                if not rel.is_external and str(rel.reltype).endswith(_IMAGE_RELATIONSHIP):
                    shown.add(str(rel.target_part.partname))
    except Exception:
        return 0
    return len(page - elsewhere)


def _pictures_said(plans: Sequence[Mapping[str, Any]]) -> str:
    """The plans' pictures in the summary: those with a transcript under its label, the
    rest not read; once any has one, those only in page headers and footers apart."""

    pictures = sum(int(row.get("image_count") or 0) for row in plans)
    transcribed = sum(int(row.get("transcribed_image_count") or 0) for row in plans)
    page = sum(int(row.get("header_footer_image_count") or 0) for row in plans)
    if not pictures:
        return ""
    if not transcribed:
        return f"方案图片未转写（共 {pictures} 张），图片内容未核对。"
    rest = max(pictures - transcribed - page, 0)
    head = f"方案图片 {pictures} 张（页眉页脚 {page} 张不转写），" if page else f"方案图片 {pictures} 张，"
    if not rest:
        if not page:
            return f"方案图片 {pictures} 张都有转写（{TRANSCRIPT_LABEL}）。"
        return f"{head}其余 {transcribed} 张都有转写（{TRANSCRIPT_LABEL}）。"
    return f"{head}{transcribed} 张有转写（{TRANSCRIPT_LABEL}），{rest} 张未转写、内容未核对。"


def make_catalog_documents_executor(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
    image_reads: Any | None = None,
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
            image_reads=image_reads,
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
            f"{' 等' if len(plans) > 3 else ''}；图纸集 {sheet_count} 张。{_pictures_said(plans)}"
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
        try:
            drawings = resolve_drawing_scope(parameters.get(DRAWING_IDS_FIELD), catalog)
        except DrawingScopeError as error:
            return drawing_scope_error(LOCATE_ID, error)
        wanted = set(drawings.upper())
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
        requested_limit = int(parameters.get("limit") or LOCATE_LIMIT_DEFAULT)
        limit = min(requested_limit, LOCATE_LIMIT_MAX)
        ranked = rank_candidates(records, tokens, catalog=catalog, drawing_ids=wanted)
        candidates = [card for _score, card in ranked[:limit]]
        truncated = len(ranked) > len(candidates)
        outside: dict[str, int] = {}
        for _score, card in rank_candidates(records, tokens, catalog=catalog):
            drawing = str(card.get("drawing_id") or "")
            if drawing.upper() not in wanted:
                outside[drawing] = outside.get(drawing, 0) + 1
        elsewhere = elsewhere_warning(outside, catalog, what="图纸候选")
        more_hints = elsewhere_hints(outside, catalog, tool=LOCATE_ID, args=parameters, what="图纸候选")
        warnings = [elsewhere] if elsewhere else []
        warnings.extend(limit_warnings(
            requested_limit, LOCATE_LIMIT_MAX, paged=False,
            more="还有候选未返回，请换更具体的 query 或少给几张图。" if truncated else "",
        ))
        data = {"inbox_entry_id": entry_id, "plan": plan, "candidates": candidates}
        refs = empty_refs()
        refs["facts"] = [str(item["fact_ref"]) for item in candidates if item.get("fact_ref")]
        if not candidates:
            return prepend_hints(wrap_empty(
                LOCATE_ID,
                "没有找到与该段方案原文共享编号、数值或术语的图纸候选。",
                data,
                warnings=warnings,
                recovery_hint=(
                    "换更具体的 query（构件编号、强度等级、尺寸），或用 "
                    "review.drawing_evidence_for_plan 分页浏览图纸候选。"
                ),
            ), more_hints)
        drawings = {str(item["drawing_id"]) for item in candidates}
        summary = (
            f"方案段落对应到 {len(candidates)} 条图纸候选（{len(drawings)} 张图，共命中 "
            f"{len(ranked)} 条）；只给候选，不下结论。"
        )
        wrap = wrap_truncated if truncated else wrap_ok
        return wrap(
            LOCATE_ID, summary, data,
            counts=empty_counts(
                total=len(ranked), returned=len(candidates), truncated=truncated,
            ),
            refs=refs,
            warnings=warnings,
            next_hints=[
                *more_hints,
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
    """Specific literals (codes, unit numbers, elevations) and domain terms found in ``text``."""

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
        item for item in dict.fromkeys(_ELEVATION_NUMBER.findall(spaced))
        if not any(item.lstrip("-+±") in unit for unit in units)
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
    ranked: list[tuple[int, int, str, str, str, dict[str, Any]]] = []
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
        joined = cad_plain_text(" ".join((raw_text, _value_text(candidate.get("value")), mark)))
        haystack = compact_text(joined).casefold()
        spaced = _spaced(joined)
        mark_hit = len(mark) >= 2 and bool(_MEMBER_MARK.search(mark)) and mark in tokens.basis
        codes = [item for item in tokens.codes if _has_code(spaced, item)]
        units = [item for item in tokens.units if _has_number(haystack, item)]
        numbers = [item for item in tokens.numbers if _has_number(haystack, item)]
        terms = [item for item in tokens.terms if item in haystack]
        generic = [item for item in tokens.generic_terms if item in haystack]
        term = mark_hit or bool(terms)
        literal = bool(codes or units or numbers)
        if not (term or literal):
            continue
        score = (
            3 * int(mark_hit) + 3 * len(codes) + 2 * len(units) + len(numbers)
            + 2 * len(terms) + len(generic)
        )
        info = catalog.get(drawing)
        handle = normalize_handle(source.get("handle"))
        if handle:
            tier = 0 if term else 1
        else:
            tier = 2 if term else _TIER_LITERAL_NO_HANDLE
        card = {
            "drawing_id": drawing,
            "drawing_title": str(source.get("drawing_title") or (info.title if info else "")) or None,
            "fact_ref": str(record.get("record_id") or "") or None,
            "property": candidate.get("property"),
            "value": _compact_json(candidate.get("value")),
            "raw_text": raw_text[:RAW_TEXT_MAX],
            "handles": [handle] if handle else [],
            "match": "term" if term else "literal",
        }
        number = (info.number if info else "") or _locator_number(source)
        if number:
            card["drawing_number"] = number
        text_key = compact_text(cad_plain_text(raw_text)).casefold()
        ranked.append((tier, score, drawing, str(card["fact_ref"] or ""), text_key, card))
    if any(item[0] < _TIER_LITERAL_NO_HANDLE for item in ranked):
        ranked = [item for item in ranked if item[0] < _TIER_LITERAL_NO_HANDLE]
    ranked.sort(key=lambda item: (item[0], -item[1], item[2], item[3]))
    # Extraction / fact / review candidates often repeat one text line; keep its
    # best card and fold the other copies' handles into it.
    kept: dict[tuple[str, str], dict[str, Any]] = {}
    unique: list[tuple[int, dict[str, Any]]] = []
    for _tier, score, drawing, _ref, text_key, card in ranked:
        key = (
            drawing,
            text_key or f"{','.join(card['handles'])}|{card.get('property') or ''}",
        )
        best = kept.get(key)
        if best is not None:
            best["handles"].extend(item for item in card["handles"] if item not in best["handles"])
            continue
        kept[key] = card
        unique.append((score, card))
    return unique


def cad_plain_text(text: str) -> str:
    """AutoCAD %% control codes as the symbols they draw (%%132 → Φ, %%c → Φ, %%d → °)."""

    def symbol(match: re.Match[str]) -> str:
        code = match.group(1)
        return "Φ" if code.isdigit() else _CAD_SYMBOLS[code.casefold()]

    return _CAD_CODE.sub(symbol, str(text or ""))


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
