"""review.findings.record / review.findings.list: model review findings outside Ground.

Findings are model judgments kept in the project review store. Coordinates are
never accepted from the model: evidence names a drawing plus CAD handles or
Ground fact refs, and boxes are resolved here from presenter-view / Ground.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.envelope import (
    empty_counts,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.paging import limit_warnings as page_limit_warnings
from cdm_ir.capabilities.plan_tools import _context_scope, _resolve_index
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.plan.normalize import normalize_plan_text
from cdm_ir.review.evidence_boxes import (
    Box,
    DrawingInfo,
    box_list,
    clamp_box,
    drawing_catalog,
    presenter_root,
    resolve_drawing_id,
    resolve_fact_boxes,
    resolve_handle_boxes,
)
from cdm_ir.review.findings_store import (
    FINDING_CATEGORIES,
    FINDING_SEVERITIES,
    finding_drawing_ids,
    finding_id_for,
)


RECORD_ID = "review.findings.record"
LIST_ID = "review.findings.list"
JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
MAX_FINDINGS_PER_CALL = 20
MAX_WITHDRAW_PER_CALL = 20
MAX_EVIDENCE_PER_FINDING = 6
MAX_HANDLES_PER_EVIDENCE = 12
MAX_FACT_REFS_PER_EVIDENCE = 12
TITLE_MAX = 60
LABEL_MAX = 16
REASON_MAX = 400
SUGGESTION_MAX = 200
QUOTE_MAX = 200
NOTE_MAX = 120
SECTION_MAX = 120
FINDING_ID_MAX = 80
LIST_LIMIT_DEFAULT = 20
LIST_LIMIT_MAX = 50
LIST_MAX_BYTES = 56000
LIST_STATUSES = ("open", "withdrawn", "all")
STORE_MISSING_MESSAGE = "审查问题库不可用：工程运行目录未就绪。"
_QUOTE_FOLD = str.maketrans({
    **dict.fromkeys("“”„‟〝〞「」『』", '"'),
    **dict.fromkeys("‘’‚‛", "'"),
})


def _text(max_length: int, description: str, *, min_length: int = 0) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string", "maxLength": max_length, "description": description}
    if min_length:
        schema["minLength"] = min_length
    return schema


EVIDENCE_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["drawing_id"],
    "properties": {
        "drawing_id": _text(40, "图纸 drawing_id 或正式图号（如 06/33）", min_length=1),
        "handles": {
            "type": "array",
            "maxItems": MAX_HANDLES_PER_EVIDENCE,
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
            "description": f"该图上的 CAD handle，≤{MAX_HANDLES_PER_EVIDENCE} 个，只能抄工具返回值",
        },
        "fact_refs": {
            "type": "array",
            "maxItems": MAX_FACT_REFS_PER_EVIDENCE,
            "items": {"type": "string", "minLength": 1, "maxLength": 200},
            "description": "Ground 图纸候选 fact_ref（plan.locate / review.drawing_evidence_for_plan 返回）",
        },
        "note": _text(NOTE_MAX, f"图纸侧原文摘录，≤{NOTE_MAX} 字"),
    },
}
FINDING_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title", "severity", "category", "reason", "plan_anchor"],
    "properties": {
        "title": _text(TITLE_MAX, f"问题标题，≤{TITLE_MAX} 字", min_length=1),
        "label": _text(LABEL_MAX, f"图上小标签，≤{LABEL_MAX} 字；缺省取标题前 {LABEL_MAX} 字"),
        "severity": {"type": "string", "enum": list(FINDING_SEVERITIES)},
        "category": {"type": "string", "enum": list(FINDING_CATEGORIES)},
        "reason": _text(REASON_MAX, f"判断理由，≤{REASON_MAX} 字", min_length=1),
        "suggestion": _text(SUGGESTION_MAX, f"修改建议，≤{SUGGESTION_MAX} 字"),
        "plan_anchor": {
            "type": "object",
            "additionalProperties": False,
            "required": ["quote"],
            "properties": {
                "paragraph_id": _text(FINDING_ID_MAX, "plan.read 返回的 paragraph_id"),
                "section": _text(SECTION_MAX, "章节号或章节标题"),
                "quote": _text(QUOTE_MAX, f"方案原文逐字引用，≤{QUOTE_MAX} 字", min_length=1),
            },
        },
        "evidence": {
            "type": "array",
            "maxItems": MAX_EVIDENCE_PER_FINDING,
            "items": EVIDENCE_INPUT,
            "description": (
                f"图纸证据 1～{MAX_EVIDENCE_PER_FINDING} 项；仅 plan_internal 类别可省略"
            ),
        },
        "source_finding_id": {
            "type": ["string", "null"],
            "maxLength": 120,
            "description": "来源问题编号（如 review.full_plan_against_drawings 的 finding_id），可空",
        },
    },
}
REVIEW_FINDINGS_RECORD_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": _text(200, "被审查方案的 inbox_entry_id", min_length=1),
        "findings": {
            "type": "array",
            "maxItems": MAX_FINDINGS_PER_CALL,
            "items": FINDING_INPUT,
            "description": f"本次记录的问题，≤{MAX_FINDINGS_PER_CALL} 条",
        },
        "withdraw_finding_ids": {
            "type": "array",
            "maxItems": MAX_WITHDRAW_PER_CALL,
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1, "maxLength": FINDING_ID_MAX},
            "description": f"要撤回的 finding_id，≤{MAX_WITHDRAW_PER_CALL} 条",
        },
    },
}
REVIEW_FINDINGS_LIST_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "inbox_entry_id": _text(200, "只列该方案的问题", min_length=1),
        "drawing_id": _text(40, "只列证据在该图上的问题（drawing_id 或正式图号）", min_length=1),
        "severities": {
            "type": "array",
            "maxItems": len(FINDING_SEVERITIES),
            "uniqueItems": True,
            "items": {"type": "string", "enum": list(FINDING_SEVERITIES)},
        },
        "status": {"type": "string", "enum": list(LIST_STATUSES)},
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"最多 {LIST_LIMIT_MAX} 条，超出按 {LIST_LIMIT_MAX} 返回",
        },
    },
}
_OBJECT_LIST = {"type": "array", "items": {"type": "object"}}
_STRING_LIST = {"type": "array", "items": {"type": "string"}}
RECORD_DATA_PROPERTIES = {
    "inbox_entry_id": {"type": "string"},
    "recorded": _OBJECT_LIST,
    "rejected": _OBJECT_LIST,
    "withdrawn": _STRING_LIST,
    "withdraw_unknown": _STRING_LIST,
    "open_count": {"type": "integer", "minimum": 0},
}
LIST_DATA_PROPERTIES = {
    "findings": _OBJECT_LIST,
    "counts": {"type": "object"},
    "status": {"type": "string"},
}

_RECORD_VALIDATOR = Draft202012Validator(REVIEW_FINDINGS_RECORD_INPUT)
_LIST_VALIDATOR = Draft202012Validator(REVIEW_FINDINGS_LIST_INPUT)


def findings_executors(
    *,
    findings_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    index: Any | None = None,
) -> dict[str, Callable[..., Any]]:
    return {
        RECORD_ID: make_findings_record_executor(
            findings_store=findings_store,
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            bound_index=index,
        ),
        LIST_ID: make_findings_list_executor(
            findings_store=findings_store,
            compiler_outputs_dir=compiler_outputs_dir,
        ),
    }


def make_findings_record_executor(
    *,
    findings_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
):
    """Validate quotes against the plan text, resolve evidence boxes, append revisions."""

    def execute_findings_record(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(RECORD_ID, _RECORD_VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        findings = [dict(item) for item in parameters.get("findings") or ()]
        withdraw_ids = [
            str(item).strip() for item in parameters.get("withdraw_finding_ids") or ()
            if str(item).strip()
        ]
        if not findings and not withdraw_ids:
            return wrap_error(
                RECORD_ID, "invalid_args", "findings 与 withdraw_finding_ids 至少一项非空。",
            )
        if findings_store is None:
            return wrap_error(RECORD_ID, "precondition_missing", STORE_MISSING_MESSAGE)
        if plan_inbox is None:
            return wrap_error(
                RECORD_ID, "precondition_missing", "资料收件箱不可用，无法校验方案原文。",
            )
        entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                RECORD_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id，原样传入。",
            )
        parsed = None
        if findings:
            try:
                parsed = parse_inbox_document_cached(document)
            except Exception as error:
                return wrap_error(
                    RECORD_ID, "precondition_missing", "方案原文无法解析，不能校验引用。",
                    details={"reason": type(error).__name__},
                )
        needs_drawings = any(
            item.get("evidence") or item.get("category") != "plan_internal"
            for item in findings
        )
        if needs_drawings and presenter_root(compiler_outputs_dir) is None:
            return wrap_error(
                RECORD_ID, "precondition_missing",
                "图纸 presenter view 不可用，无法从 handle 解析证据框。",
                recovery_hint="先完成图纸编译（presenter-view），再记录带图纸证据的问题。",
            )
        catalog = drawing_catalog(compiler_outputs_dir)
        index = _resolve_index(context, bound_index)
        project_ref = str(
            getattr(findings_store, "project_ref", "") or _context_scope(context).project_ref
        )
        session_ref = str(getattr(context, "session_ref", "") or "").strip() or None
        plan_title = (parsed.title if parsed is not None else "") or document.title
        paragraphs = plan_text_rows(parsed) if parsed is not None else []
        prepared: list[dict[str, Any]] = []
        outcomes: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for position, raw in enumerate(findings):
            record, outcome, rejection = _prepare_finding(
                raw,
                position,
                paragraphs=paragraphs,
                catalog=catalog,
                outputs_dir=compiler_outputs_dir,
                index=index,
                project_ref=project_ref,
                inbox_entry_id=entry_id,
                plan_title=plan_title,
                session_ref=session_ref,
            )
            if rejection is not None:
                rejected.append(rejection)
                continue
            prepared.append(record)
            outcomes.append(outcome)
        written = findings_store.append(prepared) if prepared else []
        withdrawn, withdraw_unknown = (
            findings_store.withdraw(withdraw_ids, session_ref=session_ref)
            if withdraw_ids else ([], [])
        )
        recorded = []
        for record, outcome in zip(written, outcomes):
            recorded.append({
                "finding_id": record["finding_id"],
                "revision": record["revision"],
                "title": record["title"],
                "severity": record["severity"],
                "drawing_ids": finding_drawing_ids(record),
                "resolved_handles": outcome["resolved_handles"],
                "unresolved_handles": outcome["unresolved_handles"],
            })
        open_count = len(findings_store.query(inbox_entry_id=entry_id, status="open"))
        data = {
            "inbox_entry_id": entry_id,
            "recorded": recorded,
            "rejected": rejected,
            "withdrawn": withdrawn,
            "withdraw_unknown": withdraw_unknown,
            "open_count": open_count,
        }
        summary = (
            f"记录 {len(recorded)} 条问题，拒绝 {len(rejected)} 条，撤回 {len(withdrawn)} 条；"
            f"该方案未撤回问题共 {open_count} 条。只写审查问题库，不写 Ground。"
        )
        if not recorded and not withdrawn:
            return wrap_error(
                RECORD_ID, "invalid_args",
                "没有问题被记录或撤回：" + _rejection_digest(rejected, withdraw_unknown),
                recovery_hint=(
                    "quote 必须逐字抄自 plan.read 原文；handles/fact_refs 只能抄自 "
                    "plan.locate、review.drawing_evidence_for_plan 或 Ground 检索结果。"
                ),
                details={"rejected": rejected, "withdraw_unknown": withdraw_unknown},
                data=data,
            )
        warnings: list[str] = []
        if rejected:
            warnings.append("部分问题被拒绝：" + _rejection_digest(rejected, ()))
        if withdraw_unknown:
            warnings.append("未知 finding_id 未撤回：" + ", ".join(withdraw_unknown[:5]))
        if any(item["unresolved_handles"] for item in recorded):
            warnings.append("部分 handle/fact_ref 未解析出图框，已从证据中略去。")
        return wrap_ok(
            RECORD_ID, summary, data,
            counts=empty_counts(total=len(findings), returned=len(recorded)),
            warnings=warnings,
            next_hints=[
                {"tool": "ui.reveal_findings", "why": "在图纸上标出刚记录的问题"},
                {"tool": "review.findings.list", "why": "查看已记录问题"},
            ],
        )

    execute_findings_record.capability_id = RECORD_ID
    execute_findings_record.enabled = True
    execute_findings_record.read_only = False
    execute_findings_record.deterministic = True
    return execute_findings_record


def make_findings_list_executor(
    *,
    findings_store: Any | None = None,
    compiler_outputs_dir: Any | None = None,
):
    """Coordinate-free finding cards with severity / drawing counts."""

    def execute_findings_list(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        del context
        invalid = schema_error(LIST_ID, _LIST_VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        if findings_store is None:
            return wrap_error(LIST_ID, "precondition_missing", STORE_MISSING_MESSAGE)
        catalog = drawing_catalog(compiler_outputs_dir)
        drawing_token = str(parameters.get("drawing_id") or "").strip()
        drawing_id = (
            resolve_drawing_id(catalog, drawing_token) or drawing_token
            if drawing_token else None
        )
        status = str(parameters.get("status") or "open")
        requested_limit = int(parameters.get("limit") or LIST_LIMIT_DEFAULT)
        limit = min(requested_limit, LIST_LIMIT_MAX)
        limit_warnings = page_limit_warnings(requested_limit, LIST_LIMIT_MAX, paged=False)
        rows = findings_store.query(
            inbox_entry_id=str(parameters.get("inbox_entry_id") or "").strip() or None,
            drawing_id=drawing_id,
            severities=parameters.get("severities") or None,
            status=status,
        )
        by_severity = {name: 0 for name in FINDING_SEVERITIES}
        by_drawing: dict[str, int] = {}
        for record in rows:
            severity = str(record.get("severity") or "")
            if severity in by_severity:
                by_severity[severity] += 1
            for drawing in finding_drawing_ids(record):
                by_drawing[drawing] = by_drawing.get(drawing, 0) + 1
        cards: list[dict[str, Any]] = []
        used = 0
        for record in rows[:limit]:
            card = finding_card(record, catalog)
            size = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
            if cards and used + size > LIST_MAX_BYTES:
                break
            cards.append(card)
            used += size
        data = {
            "findings": cards,
            "counts": {
                "total": len(rows),
                "by_severity": by_severity,
                "by_drawing": by_drawing,
            },
            "status": status,
        }
        if drawing_id:
            data["drawing_id"] = drawing_id
        counts = empty_counts(
            total=len(rows), returned=len(cards), truncated=len(cards) < len(rows),
        )
        summary = (
            f"审查问题 {len(rows)} 条（严重 {by_severity['critical']}、高 {by_severity['high']}、"
            f"中 {by_severity['medium']}、低 {by_severity['low']}），本次返回 {len(cards)} 条。"
        )
        if not rows:
            return wrap_empty(
                LIST_ID, "没有符合条件的审查问题。", data,
                warnings=limit_warnings,
                next_hints=[{"tool": "review.findings.record", "why": "先记录审查问题"}],
            )
        if len(cards) < len(rows):
            return wrap_truncated(
                LIST_ID, summary, data, counts=counts,
                warnings=[*limit_warnings, "结果已截断：用 severities / drawing_id / inbox_entry_id 缩小范围。"],
            )
        return wrap_ok(LIST_ID, summary, data, counts=counts, warnings=limit_warnings)

    execute_findings_list.capability_id = LIST_ID
    execute_findings_list.enabled = True
    execute_findings_list.read_only = True
    execute_findings_list.deterministic = True
    return execute_findings_list


def finding_card(record: Mapping[str, Any], catalog: Mapping[str, DrawingInfo]) -> dict[str, Any]:
    anchor = record.get("plan_anchor") if isinstance(record.get("plan_anchor"), Mapping) else {}
    evidence = []
    for item in record.get("evidence") or ():
        if not isinstance(item, Mapping):
            continue
        drawing_id = str(item.get("drawing_id") or "")
        info = catalog.get(drawing_id)
        row = {
            "drawing_id": drawing_id,
            "drawing_title": item.get("drawing_title") or (info.title if info else None),
            "handles": list(item.get("handles") or ()),
            "note": item.get("note"),
        }
        if info is not None and info.number:
            row["drawing_number"] = info.number
        evidence.append(row)
    return {
        "finding_id": record.get("finding_id"),
        "title": record.get("title"),
        "label": record.get("label"),
        "severity": record.get("severity"),
        "category": record.get("category"),
        "reason": record.get("reason"),
        "suggestion": record.get("suggestion"),
        "plan_anchor": {"section": anchor.get("section"), "quote": anchor.get("quote")},
        "evidence": evidence,
        "inbox_entry_id": record.get("inbox_entry_id"),
        "recorded_at": record.get("recorded_at"),
        "status": record.get("status"),
    }


def schema_error(
    capability_id: str,
    validator: Draft202012Validator,
    parameters: Mapping[str, Any],
) -> dict[str, Any] | None:
    """First input-schema violation as an ``invalid_args`` envelope (limits stripped by DSH)."""

    errors = sorted(
        validator.iter_errors(dict(parameters)),
        key=lambda item: [str(part) for part in item.absolute_path],
    )
    if not errors:
        return None
    first = errors[0]
    where = _json_path(first.absolute_path) or "参数"
    return wrap_error(
        capability_id,
        "invalid_args",
        f"{where} 不符合约束（{first.validator}={_short(first.validator_value)}）。",
        details={
            "field": where,
            "constraint": str(first.validator),
            "violations": len(errors),
        },
    )


def compact_text(text: str) -> str:
    """NFKC, quotation marks folded, all whitespace removed: the comparison form for verbatim quotes."""

    return "".join(normalize_plan_text(str(text or "")).translate(_QUOTE_FOLD).split())


def section_labels(parsed: Any) -> dict[str, str]:
    """Chapter path → heading as cited ("3.1混凝土质量要求", "三、施工部署")."""

    labels: dict[str, str] = {}
    for section in parsed.sections:
        path = str(section.path or "")
        label = str(getattr(section, "label", "") or "").strip()
        if not label:
            title = str(section.title or "").strip()
            label = f"{path}{title}" if title and title != path else path
        labels.setdefault(path, label)
    return labels


def plan_text_rows(parsed: Any) -> list[tuple[Any, str, str]]:
    """(paragraph, compact full text, section label) for every parsed paragraph."""

    text = str(parsed.normalized_text or "")
    labels = section_labels(parsed)
    rows: list[tuple[Any, str, str]] = []
    for paragraph in parsed.paragraphs:
        start, end = int(paragraph.char_start), int(paragraph.char_end)
        body = text[start:end] if 0 <= start < end <= len(text) else ""
        if len(body) < len(paragraph.text):
            body = paragraph.text
        path = str(paragraph.section_path or "")
        label = str(getattr(paragraph, "section_label", "") or "") or labels.get(path, path)
        rows.append((paragraph, compact_text(body), label))
    return rows


def find_quote(
    rows: Sequence[tuple[Any, str, str]],
    quote: str,
    paragraph_id: str | None = None,
) -> tuple[Any, str, str] | None:
    needle = compact_text(quote)
    if not needle:
        return None
    if paragraph_id:
        for row in rows:
            if row[0].paragraph_id == paragraph_id and needle in row[1]:
                return row
    for row in rows:
        if needle in row[1]:
            return row
    return None


def _prepare_finding(
    raw: Mapping[str, Any],
    position: int,
    *,
    paragraphs: Sequence[tuple[Any, str, str]],
    catalog: Mapping[str, DrawingInfo],
    outputs_dir: Any,
    index: Any,
    project_ref: str,
    inbox_entry_id: str,
    plan_title: str,
    session_ref: str | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    title = str(raw.get("title") or "").strip()
    category = str(raw.get("category") or "")
    anchor = raw.get("plan_anchor") if isinstance(raw.get("plan_anchor"), Mapping) else {}
    quote = str(anchor.get("quote") or "").strip()
    match = find_quote(paragraphs, quote, str(anchor.get("paragraph_id") or "").strip() or None)
    if match is None:
        return {}, {}, {
            "index": position,
            "reason": "quote_not_found",
            "title": title,
            "detail": "quote 去空白后不是方案任何一段的子串",
        }
    paragraph, _body, parsed_section = match
    evidence, resolved, unresolved, dropped = _resolve_evidence(
        raw.get("evidence") or (), catalog=catalog, outputs_dir=outputs_dir, index=index,
    )
    if not evidence and category != "plan_internal":
        rejection: dict[str, Any] = {
            "index": position,
            "reason": "evidence_unresolved",
            "title": title,
            "detail": (
                "没有任何证据解析出图框" if raw.get("evidence") else "缺少图纸证据"
            ),
        }
        if unresolved:
            rejection["unresolved_handles"] = unresolved[:20]
        if dropped:
            rejection["dropped_evidence"] = dropped[:MAX_EVIDENCE_PER_FINDING]
        return {}, {}, rejection
    record = {
        "finding_id": finding_id_for(project_ref, inbox_entry_id, title, evidence, quote),
        "status": "open",
        "provenance": "model_review",
        "project_ref": project_ref,
        "session_ref": session_ref,
        "inbox_entry_id": inbox_entry_id,
        "plan_title": plan_title,
        "severity": raw.get("severity"),
        "category": category,
        "title": title,
        "label": str(raw.get("label") or "").strip() or title[:LABEL_MAX],
        "reason": str(raw.get("reason") or "").strip(),
        "suggestion": str(raw.get("suggestion") or "").strip(),
        "plan_anchor": {
            "paragraph_id": paragraph.paragraph_id,
            "section": parsed_section or str(anchor.get("section") or "").strip() or None,
            "quote": quote,
        },
        "evidence": evidence,
        "source_finding_id": raw.get("source_finding_id"),
    }
    return record, {"resolved_handles": resolved, "unresolved_handles": unresolved}, None


def _resolve_evidence(
    items: Sequence[Mapping[str, Any]],
    *,
    catalog: Mapping[str, DrawingInfo],
    outputs_dir: Any,
    index: Any,
) -> tuple[list[dict[str, Any]], list[str], list[str], list[dict[str, Any]]]:
    evidence: list[dict[str, Any]] = []
    resolved: list[str] = []
    unresolved: list[str] = []
    dropped: list[dict[str, Any]] = []
    for item in items:
        token = str(item.get("drawing_id") or "").strip()
        handles = [str(value).strip() for value in item.get("handles") or () if str(value).strip()]
        fact_refs = [str(value).strip() for value in item.get("fact_refs") or () if str(value).strip()]
        drawing_id = resolve_drawing_id(catalog, token)
        if drawing_id is None:
            unresolved.extend(handles + fact_refs)
            dropped.append({"drawing_id": token, "reason": "unknown_drawing"})
            continue
        resolution = resolve_handle_boxes(outputs_dir, drawing_id, handles)
        frame = resolution.frame_bbox
        boxes: dict[str, Box] = dict(resolution.boxes)
        kept_handles = list(boxes)
        unresolved.extend(resolution.unresolved)
        fact_boxes: list[Box] = []
        kept_facts: list[str] = []
        located = resolve_fact_boxes(index, fact_refs)
        for ref in fact_refs:
            fact = located.get(ref)
            if fact is None or fact.drawing_id.upper() != drawing_id.upper():
                unresolved.append(ref)
                continue
            if fact.handle and fact.handle not in boxes:
                found = resolve_handle_boxes(outputs_dir, drawing_id, [fact.handle]).boxes
                if fact.handle in found:
                    boxes[fact.handle] = found[fact.handle]
                    kept_handles.append(fact.handle)
            if fact.handle and fact.handle in boxes:
                kept_facts.append(ref)
                continue
            inside = clamp_box(fact.box, frame) if fact.box is not None else None
            if inside is None:
                unresolved.append(ref)
                continue
            fact_boxes.append(inside)
            kept_facts.append(ref)
        box_rows = [box_list(boxes[handle]) for handle in kept_handles] + [
            box_list(box) for box in fact_boxes
        ]
        if not box_rows:
            dropped.append({"drawing_id": drawing_id, "reason": "no_box_resolved"})
            continue
        info = catalog.get(drawing_id)
        resolved.extend(kept_handles)
        evidence.append({
            "drawing_id": drawing_id,
            "drawing_title": (info.title if info else "") or None,
            "handles": kept_handles,
            "fact_refs": kept_facts,
            "note": str(item.get("note") or "").strip() or None,
            "boxes": box_rows,
        })
    return evidence, resolved, list(dict.fromkeys(unresolved)), dropped


def _rejection_digest(rejected: Sequence[Mapping[str, Any]], unknown: Sequence[str]) -> str:
    parts = [f"#{item.get('index')} {item.get('reason')}" for item in rejected[:5]]
    if unknown:
        parts.append("未知 finding_id " + ", ".join(list(unknown)[:5]))
    return "；".join(parts) or "无有效输入"


def _json_path(parts: Sequence[Any]) -> str:
    text = ""
    for part in parts:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else str(part))
    return text


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return text if len(text) <= 60 else text[:59] + "…"


__all__ = [
    "LIST_ID",
    "RECORD_DATA_PROPERTIES",
    "RECORD_ID",
    "LIST_DATA_PROPERTIES",
    "REVIEW_FINDINGS_LIST_INPUT",
    "REVIEW_FINDINGS_RECORD_INPUT",
    "compact_text",
    "find_quote",
    "finding_card",
    "findings_executors",
    "make_findings_list_executor",
    "make_findings_record_executor",
    "plan_text_rows",
    "schema_error",
    "section_labels",
]
