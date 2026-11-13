"""review.findings.record / review.findings.list: model review findings outside Ground.

Findings are model judgments kept in the project review store. Coordinates are
never accepted from the model: evidence names a drawing plus CAD handles,
Ground fact refs or Ledger object refs, and boxes are resolved here from
presenter-view / Ground / Ledger.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.envelope import (
    empty_counts,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.drawing_scope import MISSING_HINT, MISSING_MESSAGE, TOO_MANY_HINT, drawing_ids_schema_message
from cdm_ir.capabilities.member_recognition import UNVERIFIED_LABEL, VERIFIED_LABEL, recognised_handles
from cdm_ir.capabilities.paging import limit_warnings as page_limit_warnings
from cdm_ir.capabilities.plan_tools import _context_scope, _resolve_index
from cdm_ir.disciplines.structure.extractors.readers.sheet_members import SHEAR_WALL_TASK_ID, VERIFIED
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.plan.normalize import normalize_plan_text
from cdm_ir.review.drawing_absence import ABSENCE_CONTRADICTED, ABSENCE_HINT, contradicted_claim
from cdm_ir.review.evidence_boxes import (
    CROSS_DRAWING_FACT_KINDS,
    CROSS_SHEET_VALUE_LABEL,
    MAX_BOXES_PER_EVIDENCE,
    MAX_REF_CHARS,
    REF_OVER_LIST_CAP,
    UNKNOWN_DRAWING,
    UNRESOLVED_REASON_LABELS,
    DrawingInfo,
    EvidenceBoxes,
    EvidenceResolver,
    box_list,
    drawing_catalog,
    looks_like_fact_ref,
    presenter_root,
    resolve_drawing_id,
)
from cdm_ir.review.findings_store import (
    FINDING_CATEGORIES,
    FINDING_SEVERITIES,
    component_labels,
    evidence_components,
    finding_drawing_ids,
    finding_id_for,
)


RECORD_ID = "review.findings.record"
LIST_ID = "review.findings.list"
JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
MAX_FINDINGS_PER_CALL = 20
MAX_WITHDRAW_PER_CALL = 20
MAX_EVIDENCE_PER_FINDING = 6
MAX_REFS_PER_LIST = 12
MAX_HANDLES_PER_EVIDENCE = MAX_REFS_PER_LIST
MAX_FACT_REFS_PER_EVIDENCE = MAX_REFS_PER_LIST
MAX_OBJECT_REFS_PER_EVIDENCE = MAX_REFS_PER_LIST
# Evidence added for the other drawings of a cited component (see _spread_components):
# per finding at most as many items as the model may cite, each under the usual ref and
# box caps.
SPREAD_ITEMS_MAX = MAX_EVIDENCE_PER_FINDING
SPREAD_DRAWINGS_SHOWN = 6
SPREAD_LABELS_SHOWN = 3
REF_LISTS = ("handles", "fact_refs", "object_refs")
# Echoed ref lists are capped per recorded / rejected row and per call so a
# call full of bad refs stays inside the 48 000-byte inline result budget.
UNRESOLVED_REFS_MAX = 20
UNRESOLVED_REFS_PER_CALL = 40
RESOLVED_REFS_MAX = 20
RESOLVED_REFS_PER_CALL = 40
SHOWN_LONG_REF_CHARS = 60
DUPLICATE_IN_CALL = "duplicate_in_call"
MAX_ACCEPT_PER_CALL = 40  # one review.findings.pending page
PENDING_KEY_MAX = 16
NO_PENDING_LIST = (
    "本会话还没有该方案的待记清单（没调过，或桥接重启后清单已失效）：先调 review.findings.pending，"
    "再按其中待记项的 key 记入。"
)
RECOVERY_HINT = (
    "quote 必须逐字抄自 plan.read 原文。证据引用只能抄工具返回值：handles、fact_refs 来自 "
    "plan.locate、review.drawing_evidence_for_plan、extract.column_extractor / "
    "extract.slab_extractor 或 Ground 检索。ui.selection.resolve 的命中：ledger 命中把 stable_key "
    "写进 object_refs；ground_fact 命中把 preview.fact_ref 写进 fact_refs（axis_grid 整套轴网不画框，"
    "改引用具体轴线的命中）；compiler_preview 命中写它的 handle。每项 drawing_id 写构件所在的图，"
    "按 unresolved_refs 的 reason、drawings 与 current_ref 改正。"
)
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
SIZE_VIOLATIONS_SHOWN = 8
STORE_MISSING_MESSAGE = "审查问题库不可用：工程运行目录未就绪。"
# A plan picture's id (plan.images.image_id_for) means nothing to the reader of a finding;
# the wording names the picture by where it sits in the plan instead.
IMAGE_ID_TEXT = re.compile(r"img:[0-9a-fA-F]{16}")
IMAGE_PLACE_UNKNOWN = "方案嵌入图片"
IMAGE_TEXT_FIELDS = (
    ("title", TITLE_MAX), ("label", LABEL_MAX), ("reason", REASON_MAX), ("suggestion", SUGGESTION_MAX),
)
_NUMBERED_SECTION = re.compile(r"\d+(?:\.\d+)*")
_QUOTE_FOLD = str.maketrans({
    **dict.fromkeys("“”„‟〝〞「」『』", '"'),
    **dict.fromkeys("‘’‚‛", "'"),
})


def _text(max_length: int, description: str, *, min_length: int = 0) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string", "maxLength": max_length, "description": description}
    if min_length:
        schema["minLength"] = min_length
    return schema


_LIST_CAP_TEXT = (
    f"去重后只解析前 {MAX_REFS_PER_LIST} 个（多出的逐条列为 {REF_OVER_LIST_CAP}），"
    f"单个超过 {MAX_REF_CHARS} 字符的略去"
)
EVIDENCE_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["drawing_id"],
    "properties": {
        "drawing_id": _text(40, "图纸 drawing_id 或正式图号（如 03/12）", min_length=1),
        "handles": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "该图上的 CAD handle，只能抄工具返回值（含 ui.selection.resolve 的 compiler_preview 命中的 handle）；"
                f"{_LIST_CAP_TEXT}"
            ),
        },
        "fact_refs": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "图纸事实 fact_ref（带 @修订号），只能抄工具返回值：plan.locate、"
                "review.drawing_evidence_for_plan、extract.column_extractor / extract.slab_extractor "
                "返回的柱、板区格、编号板，或 ui.selection.resolve 的 ground_fact 命中的 preview.fact_ref"
                "（轴线、标注、平法标注、索引符号、柱表行按它自己的 handle 在所在图上画框，"
                f"axis_grid 整套轴网不画框）；{_LIST_CAP_TEXT}"
            ),
        },
        "object_refs": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Ledger 对象 stable_key（ui.selection.resolve 的 ledger 命中），只能抄工具返回值；"
                f"按对象几何在该图上的 CAD handle 画框，定位不到的略去并给出原因；{_LIST_CAP_TEXT}；"
                "误填的图纸事实 fact_ref 按 fact_refs 解析"
            ),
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
_RECORD_INPUT_WITH_LIMITS = {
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
        "accept_pending": {
            "type": "array",
            "maxItems": MAX_ACCEPT_PER_CALL,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key"],
                "properties": {
                    "key": _text(PENDING_KEY_MAX, "review.findings.pending 待记项的 key，原样传入", min_length=2),
                    "title": _text(TITLE_MAX, f"可选：改写标题，≤{TITLE_MAX} 字", min_length=1),
                    "severity": {"type": "string", "enum": list(FINDING_SEVERITIES)},
                    "reason": _text(REASON_MAX, "可选：一句理由，替换按该项生成的理由；待复核项必填（读原文后的判断）", min_length=1),
                    "needs_confirmation": {"type": "boolean", "description": "拿不准、但没读到反证时 true：按需确认记入"},
                },
            },
            "description": (
                f"按 review.findings.pending 清单项的 key 直接记入，≤{MAX_ACCEPT_PER_CALL} 条；工具按该项生成"
                "标题、理由、方案原文锚点与图纸证据，照常核对后落库。待记项没读到反证就传；待复核项读原文能确认的才传，并带 reason"
            ),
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
_SIZE_KEYWORDS = frozenset(("minLength", "maxLength", "minItems", "maxItems"))


def _without_size_keywords(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_without_size_keywords(item) for item in schema]
    if not isinstance(schema, Mapping):
        return schema
    return {
        key: (
            {name: _without_size_keywords(child) for name, child in value.items()}
            if key == "properties" and isinstance(value, Mapping)
            else _without_size_keywords(value)
        )
        for key, value in schema.items()
        if key not in _SIZE_KEYWORDS
    }


# The capability runtime checks the published schema before the executor and only answers
# "参数不合法"; the size limits stay in the executor's check (DSH hides them from the model
# anyway) so its error names the field, the actual length and the limit.
REVIEW_FINDINGS_RECORD_INPUT = _without_size_keywords(_RECORD_INPUT_WITH_LIMITS)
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

_RECORD_VALIDATOR = Draft202012Validator(_RECORD_INPUT_WITH_LIMITS)
_LIST_VALIDATOR = Draft202012Validator(REVIEW_FINDINGS_LIST_INPUT)


def findings_executors(
    *,
    findings_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    index: Any | None = None,
    view_service: Any | None = None,
    assist_overlay: Any | None = None,
) -> dict[str, Callable[..., Any]]:
    return {
        RECORD_ID: make_findings_record_executor(
            findings_store=findings_store,
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            bound_index=index,
            view_service=view_service,
            assist_overlay=assist_overlay,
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
    view_service: Any | None = None,
    assist_overlay: Any | None = None,
):
    """Validate quotes against the plan text, resolve evidence boxes, append revisions.

    ``view_service`` (the project ``ViewService``) resolves evidence ``object_refs``;
    without it every object ref is dropped as ``ledger_unavailable``. ``assist_overlay``
    (read-only) stamps ``assist_basis`` (``_assist_basis``).
    """

    def execute_findings_record(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(RECORD_ID, _RECORD_VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        given = list(parameters.get("findings") or ())
        accept = list(parameters.get("accept_pending") or ())
        withdraw_ids = [
            str(item).strip() for item in parameters.get("withdraw_finding_ids") or ()
            if str(item).strip()
        ]
        if not given and not accept and not withdraw_ids:
            return wrap_error(
                RECORD_ID, "invalid_args", "findings、accept_pending 与 withdraw_finding_ids 至少一项非空。",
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
        accepted, accept_rejected = _accepted_findings(
            accept, findings_store=findings_store, context=context, entry_id=entry_id,
            catalog=drawing_catalog(compiler_outputs_dir),
        ) if accept else ({}, [])
        if accepted is None:
            if not given and not withdraw_ids:
                return wrap_error(
                    RECORD_ID, "precondition_missing", NO_PENDING_LIST,
                    recovery_hint="先调 review.findings.pending（inbox_entry_id 同本次）。",
                )
            accepted = {}
        findings, list_notes, overflow = _prepare_ref_lists([*given, *accepted.values()])
        keys = {len(given) + slot: key for slot, key in enumerate(accepted)}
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
        findings, image_note = _with_image_places(findings, image_places(parsed) if parsed is not None else {})
        if image_note:
            list_notes.append(image_note)
        resolver = EvidenceResolver(compiler_outputs_dir, index=index, view_service=view_service)
        cited = [item for finding in findings for item in finding.get("evidence") or ()]
        resolver.prefetch(
            fact_refs=[ref for item in cited for ref in item["fact_refs"]],
            object_refs=[ref for item in cited for ref in item["object_refs"]],
        )
        prepared: list[dict[str, Any]] = []
        outcomes: list[dict[str, Any]] = []
        placed: list[int] = []
        rejected: list[dict[str, Any]] = []
        first_index: dict[str, int] = {}
        recognitions: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
        basis_notes: list[str] = []
        for position, raw in enumerate(findings):
            record, outcome, rejection = _prepare_finding(
                raw,
                position,
                paragraphs=paragraphs,
                catalog=catalog,
                resolver=resolver,
                overflow=overflow.get(position, {}),
                project_ref=project_ref,
                inbox_entry_id=entry_id,
                plan_title=plan_title,
                session_ref=session_ref,
            )
            if rejection is None:
                rejection = _absence_rejection(
                    raw, position, index=index, project_ref=project_ref, catalog=catalog,
                )
            if rejection is None and record["finding_id"] in first_index:
                rejection = _duplicate_rejection(record, position, first_index[record["finding_id"]])
            if rejection is not None:
                rejected.append({**rejection, **({"pending_key": keys[position]} if position in keys else {})})
                continue
            first_index[record["finding_id"]] = position
            basis, note = _assist_basis(record, assist_overlay, project_ref, recognitions)
            if basis:
                record["assist_basis"] = basis
            if note:
                basis_notes.append(note)
            prepared.append(record)
            outcomes.append(outcome)
            placed.append(position)
        written = findings_store.append(prepared) if prepared else []
        withdrawn, withdraw_unknown = (
            findings_store.withdraw(withdraw_ids, session_ref=session_ref)
            if withdraw_ids else ([], [])
        )
        listing = _Listing()
        rejected = [listing.rejected_row(row) for row in [*accept_rejected, *rejected]]
        recorded = [
            {**listing.recorded_row(record, outcome, catalog),
             **({"pending_key": keys[position]} if position in keys else {})}
            for record, outcome, position in zip(written, outcomes, placed)
        ]
        by_key = sum("pending_key" in row for row in recorded)
        open_records = findings_store.query(inbox_entry_id=entry_id, status="open")
        open_count = len(open_records)
        data = {
            "inbox_entry_id": entry_id,
            "recorded": recorded,
            "rejected": rejected,
            "withdrawn": withdrawn,
            "withdraw_unknown": withdraw_unknown,
            "open_count": open_count,
        }
        summary = (
            f"记录 {len(recorded)} 条问题{f'（其中按待记项 key 记入 {by_key} 条）' if by_key else ''}，"
            f"拒绝 {len(rejected)} 条，撤回 {len(withdrawn)} 条；"
            f"该方案未撤回问题共 {open_count} 条。{_spread_note(written, catalog)}"
            "只写审查问题库，不写进图纸事实库。"
        )
        if not recorded and not withdrawn:
            return wrap_error(
                RECORD_ID, "invalid_args",
                "没有问题被记录或撤回：" + _rejection_digest(rejected, withdraw_unknown),
                recovery_hint=_recovery_hint(rejected),
                details={"rejected_count": len(rejected), "withdraw_unknown": withdraw_unknown},
                data=data,
                warnings=list_notes,
            )
        warnings: list[str] = []
        if rejected:
            warnings.append("部分问题被拒绝：" + _rejection_digest(rejected, ()))
        if withdraw_unknown:
            warnings.append("未知 finding_id 未撤回：" + ", ".join(withdraw_unknown[:5]))
        warnings.extend(list_notes)
        warnings.extend(basis_notes)
        if given and session_ref:
            left = _unrecorded_keys(findings_store, context, session_ref, entry_id, open_records, catalog)
            if left:
                warnings.append(
                    f"本会话 review.findings.pending 列出的待记项还有 {len(left)} 条问题库没写到"
                    f"（key：{'、'.join(left[:MAX_ACCEPT_PER_CALL])}{'…' if len(left) > MAX_ACCEPT_PER_CALL else ''}）："
                    "同一问题不必自己写，把这些 key 传进 accept_pending 记入（主题外的也传；没读到反证就记，拿不准的带 "
                    "needs_confirmation: true；读原文找到反证的才不传）。"
                )
        capped = [entry for outcome in outcomes for entry in outcome["capped_boxes"]]
        if capped:
            warnings.append(_box_cap_warning(capped))
        unresolved_rows = [row for outcome in outcomes for row in outcome["unresolved_refs"]]
        if unresolved_rows:
            listed = sum(len(row["unresolved_refs"]) for row in recorded)
            where = "逐条原因见 recorded[].unresolved_refs"
            if listed < len(unresolved_rows):
                where += f"（列出 {listed} 条，另有 {len(unresolved_rows) - listed} 条未列出）"
            warnings.append(
                "部分 handle/fact_ref/object_ref 未解析出图框，已从证据中略去："
                + _unresolved_digest(unresolved_rows) + "。" + where + "。"
            )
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
        resolved = resolve_drawing_id(catalog, drawing_token) if drawing_token else None
        drawing_id = resolved or drawing_token or None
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
            unknown_drawing = bool(drawing_token) and resolved is None and not findings_store.query(
                drawing_id=drawing_token, status="all",
            )
            return wrap_empty(
                LIST_ID, "没有符合条件的审查问题。", data,
                warnings=[
                    f"drawing_id {drawing_token} 不是本项目已知的图纸，也没有问题的证据在这个 id 上；"
                    "请用正式图号（如 03/12），或用 ui.catalog.sheets 查图号。",
                    *limit_warnings,
                ] if unknown_drawing else limit_warnings,
                next_hints=[{"tool": "ui.catalog.sheets", "why": "查图纸的正式图号"}] if unknown_drawing
                else [{"tool": "review.findings.record", "why": "先记录审查问题"}],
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
            "fact_refs": list(item.get("fact_refs") or ()),
            "object_refs": list(item.get("object_refs") or ()),
            "components": component_labels(item),
            "box_count": len(item.get("boxes") or ()),
            "note": item.get("note"),
        }
        if info is not None and info.number:
            row["drawing_number"] = info.number
        if item.get("auto_added") is True:
            row["auto_added"] = True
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
        **({"assist_basis": list(record["assist_basis"])} if record.get("assist_basis") else {}),
    }


def schema_error(
    capability_id: str,
    validator: Draft202012Validator,
    parameters: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Input-schema violations as an ``invalid_args`` envelope (limits stripped by DSH).

    Every size violation is listed with its field, actual length and limit, so one retry
    can fix them all; otherwise the first violation is named.
    """

    errors = sorted(
        validator.iter_errors(dict(parameters)),
        key=lambda item: [(0, part) if isinstance(part, int) else (1, str(part)) for part in item.absolute_path],
    )
    if not errors:
        return None
    classified = [(item, _size_violation(item)) for item in errors]
    sizes = [size for _item, size in classified if size is not None]
    others = [item for item, size in classified if size is None]
    first = errors[0]
    where = _json_path(first.absolute_path) or "参数"
    details: dict[str, Any] = {
        "field": where,
        "constraint": str(first.validator),
        "violations": len(errors),
    }
    scoped = next(filter(None, (
        drawing_ids_schema_message(f"{_json_path(item.absolute_path)} {item.validator} {item.message}") for item in errors
    )), None)
    if scoped is not None:
        reason = "drawing_ids_missing" if scoped == MISSING_MESSAGE else "drawing_ids_invalid"
        return wrap_error(
            capability_id, "invalid_args", scoped,
            recovery_hint=TOO_MANY_HINT if "分批" in scoped else MISSING_HINT, details={**details, "reason": reason},
        )
    if not sizes:
        return wrap_error(
            capability_id,
            "invalid_args",
            f"{where} 不符合约束（{first.validator}={_short(first.validator_value)}）。",
            details=details,
        )
    shown = sizes[:SIZE_VIOLATIONS_SHOWN]
    parts = [item["text"] for item in shown]
    if len(sizes) > len(shown):
        parts.append(f"另有 {len(sizes) - len(shown)} 处超限未列出")
    if others:
        other = others[0]
        other_where = _json_path(other.absolute_path) or "参数"
        parts.append(f"{other_where} 不符合约束（{other.validator}={_short(other.validator_value)}）")
    details.update(
        field=shown[0]["field"], constraint=shown[0]["constraint"],
        actual=shown[0]["actual"], limit=shown[0]["limit"],
        size_violations=[{key: value for key, value in item.items() if key != "text"} for item in shown],
    )
    return wrap_error(
        capability_id,
        "invalid_args",
        "；".join(parts) + "。",
        recovery_hint="把列出的字段改到限值内（过长的删短，为空或过短的补足，列表条目过多就分批发送）后重发，其余内容不用改。",
        details=details,
    )


def _size_violation(error: Any) -> dict[str, Any] | None:
    kind = str(error.validator)
    instance, limit = error.instance, error.validator_value
    where = _json_path(error.absolute_path) or "参数"
    if kind in ("maxLength", "minLength") and isinstance(instance, str):
        actual, unit = len(instance), "字"
    elif kind in ("maxItems", "minItems") and isinstance(instance, list):
        actual, unit = len(instance), "项"
    else:
        return None
    if kind.startswith("max"):
        text = f"{where} {actual} {unit}，超过上限 {limit} {unit}"
    elif actual == 0:
        text = f"{where} 为空，至少 {limit} {unit}"
    else:
        text = f"{where} {actual} {unit}，少于下限 {limit} {unit}"
    return {"field": where, "constraint": kind, "actual": actual, "limit": limit, "text": text}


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


def image_places(parsed: Any) -> dict[str, str]:
    """image_id → where the picture sits in the plan ("1.3 节第 2 张图片"); a picture shown in
    several places is named by its first."""

    labels = section_labels(parsed)
    in_section: dict[str, int] = {}
    places: dict[str, str] = {}
    for anchor in getattr(parsed, "image_anchors", None) or ():
        path = str(anchor.section_path or "")
        in_section[path] = in_section.get(path, 0) + 1
        if anchor.image_id in places:
            continue
        label = labels.get(path, "")
        if _NUMBERED_SECTION.fullmatch(path):
            places[anchor.image_id] = f"{path} 节第 {in_section[path]} 张图片"
        elif path and label and len(label) <= 10:
            places[anchor.image_id] = f"“{label}”一节第 {in_section[path]} 张图片"
        else:
            places[anchor.image_id] = f"方案第 {anchor.ordinal} 张图片"
    return places


def _with_image_places(
    findings: Sequence[Mapping[str, Any]], places: Mapping[str, str],
) -> tuple[list[dict[str, Any]], str | None]:
    """``findings`` with every image id in their wording replaced by the picture's place
    (IMAGE_PLACE_UNKNOWN for an id the plan has not), and a note naming what was replaced."""

    fields: list[str] = []
    named: dict[str, None] = {}

    def place(match: re.Match[str]) -> str:
        found = places.get(match.group(0).lower(), IMAGE_PLACE_UNKNOWN)
        named[found] = None
        return found

    rewritten: list[dict[str, Any]] = []
    for position, raw in enumerate(findings):
        item = dict(raw)
        for key, limit in IMAGE_TEXT_FIELDS:
            text = item.get(key)
            if isinstance(text, str) and IMAGE_ID_TEXT.search(text):
                item[key] = IMAGE_ID_TEXT.sub(place, text)[:limit]
                fields.append(f"findings[{position}].{key}")
        rewritten.append(item)
    if not fields:
        return rewritten, None
    where = "、".join(fields[:5]) + (f" 等 {len(fields)} 处" if len(fields) > 5 else "")
    shown = "、".join(f"“{text}”" for text in list(named)[:3])
    return rewritten, (
        f"{where}里的图片编号（img: 开头）已换成图片位置{shown}后记录；"
        "标题、理由、建议和给用户的答复里直接写图片位置，不写 img: 编号。"
    )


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
    resolver: EvidenceResolver,
    overflow: Mapping[int, Sequence[str]],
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
    resolved = _resolve_evidence(
        raw.get("evidence") or (), catalog=catalog, resolver=resolver, overflow=overflow,
    )
    evidence = resolved.evidence
    if not evidence and category != "plan_internal":
        rejection: dict[str, Any] = {
            "index": position,
            "reason": "evidence_unresolved",
            "title": title,
            "detail": (
                "没有任何证据解析出图框" if raw.get("evidence") else "缺少图纸证据"
            ),
        }
        if resolved.unresolved:
            rejection["unresolved_refs"] = resolved.unresolved
        if resolved.dropped:
            rejection["dropped_evidence"] = resolved.dropped[:MAX_EVIDENCE_PER_FINDING]
        return {}, {}, rejection
    spread = _spread_components(resolved, catalog=catalog, resolver=resolver)
    evidence = [*evidence, *spread]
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
    return record, {
        "resolved_handles": resolved.handles,
        "resolved_object_refs": resolved.object_refs,
        "unresolved_refs": resolved.unresolved,
        "capped_boxes": [(position, slot, count) for slot, count in resolved.capped],
        "also_boxed_on": [item["drawing_id"] for item in spread],
    }, None


def _assist_basis(
    record: Mapping[str, Any],
    overlay: Any | None,
    project_ref: str,
    recognitions: dict[tuple[str, str], dict[str, list[dict[str, Any]]]],
) -> tuple[list[dict[str, Any]], str | None]:
    """The stored model recognitions the finding's cited handles belong to (§4.2), one entry
    per recognised item: ``status`` ``verified`` (code-verified, drawing evidence through
    those handles) or ``unverified`` (a clue). When some cited handle belongs to clues only and
    the finding is neither ``needs_confirmation`` nor says the scope is the model's, the note
    asks for one of them. ``recognitions`` caches each drawing's lookup for the call."""

    if overlay is None:
        return [], None
    entries: dict[tuple[Any, ...], dict[str, Any]] = {}
    clue_only: set[tuple[str, str]] = set()
    for item in record.get("evidence") or ():
        drawing = str(item.get("drawing_id") or "")
        cited = sorted({str(handle).upper() for handle in item.get("handles") or ()})
        if not drawing or not cited:
            continue
        key = (SHEAR_WALL_TASK_ID, drawing)
        if key not in recognitions:
            recognitions[key] = recognised_handles(overlay, SHEAR_WALL_TASK_ID, project_ref, drawing)
        for handle in cited:
            found = recognitions[key].get(handle, ())
            if found and not any(entry["status"] == VERIFIED for entry in found):
                clue_only.add((drawing, handle))
            for entry in found:
                slot = (drawing, entry["status"], entry.get("assist_ref"), entry.get("category"), entry.get("mark"), tuple(entry["handles"]))
                stamp = entries.setdefault(slot, {
                    "kind": "drawing_recognition",
                    "status": entry["status"],
                    "label": VERIFIED_LABEL if entry["status"] == VERIFIED else UNVERIFIED_LABEL,
                    "task_id": SHEAR_WALL_TASK_ID,
                    "drawing_id": drawing,
                    "assist_ref": entry.get("assist_ref"),
                    "category": entry.get("category"),
                    "mark": entry.get("mark"),
                    "handles": [],
                })
                stamp["handles"].append(handle)
    note = None
    if clue_only and record.get("category") != "needs_confirmation" and "模型辅助判定" not in str(record.get("reason") or ""):
        note = (
            f"assist_clue_basis：问题「{record.get('title')}」引用的 {len(clue_only)} 个句柄只出自“模型识别·待核对”的线索；"
            "结论依赖这些构件关联时，问题类别改为 needs_confirmation，或在理由里写明“范围为模型辅助判定”（重新记录同一问题即可）。"
        )
    return list(entries.values()), note


def _absence_rejection(
    raw: Mapping[str, Any],
    position: int,
    *,
    index: Any,
    project_ref: str,
    catalog: Mapping[str, DrawingInfo],
) -> dict[str, Any] | None:
    """The finding says the drawings lack something that drawing text shows."""

    found = contradicted_claim(raw, index=index, project_ref=project_ref, catalog=catalog)
    if found is None:
        return None
    where = "、".join(dict.fromkeys(hit.get("drawing_number") or hit["drawing_id"] for hit in found["hits"]))
    return {
        "index": position,
        "reason": ABSENCE_CONTRADICTED,
        "title": str(raw.get("title") or "").strip(),
        "detail": f"写的是“{found['claim']}”，但 {where} 上有“{found['object']}”。{ABSENCE_HINT}",
        "claim": found["claim"],
        "object": found["object"],
        "hits": found["hits"],
    }


def _recovery_hint(rejected: Sequence[Mapping[str, Any]]) -> str:
    reasons = {row.get("reason") for row in rejected}
    if ABSENCE_CONTRADICTED not in reasons:
        return RECOVERY_HINT
    return ABSENCE_HINT if reasons == {ABSENCE_CONTRADICTED} else RECOVERY_HINT + ABSENCE_HINT


def _accepted_findings(
    accept: Sequence[Mapping[str, Any]],
    *,
    findings_store: Any,
    context: Any,
    entry_id: str,
    catalog: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]] | None, list[dict[str, Any]]]:
    """The findings ``accept_pending`` asks for (key → finding), worded from this session's pending list for
    the plan, and the keys turned away before validation. None for the findings when the session has no
    list for the plan: every key is turned away then."""

    from .findings_pending_tools import accepted, list_project, pending_item, recorded_by  # it imports this module

    project = list_project(findings_store, context)
    session = str(getattr(context, "session_ref", "") or "").strip()
    findings: dict[str, dict[str, Any]] = {}
    rejected: list[dict[str, Any]] = []
    records: list[Mapping[str, Any]] | None = None
    for entry in accept:
        key = str(entry.get("key") or "").strip().upper()
        row = {"pending_key": key}
        try:
            item = pending_item(project, session, entry_id, key)
        except KeyError:
            return None, [
                {"pending_key": str(entry.get("key") or "").strip().upper(), "reason": "pending_list_missing",
                 "detail": NO_PENDING_LIST}
                for entry in accept
            ]
        if item is None:
            detail = "本会话的待记清单里没有这个 key：照最近一次 review.findings.pending 列出的 key 原样传入。"
            rejected.append({**row, "reason": "pending_key_unknown", "detail": detail})
            continue
        if not item.urged and not str(entry.get("reason") or "").strip():
            detail = f"这是待复核项（{item.ref}）：读原文能确认的，按 key 传入时带一句 reason（读原文后的判断）。"
            rejected.append({**row, "reason": "pending_needs_review", "detail": detail})
            continue
        if key in findings:
            rejected.append({**row, "reason": DUPLICATE_IN_CALL, "detail": "本次调用里重复传了这个 key，只记一次。"})
            continue
        if item.anchor is None:
            detail = f"没有可直接引的方案原文（{item.anchor_note}）：先 plan.read 找到那句，用 findings 自己写这一条。"
            rejected.append({**row, "reason": "pending_no_anchor", "detail": detail})
            continue
        if records is None:
            records = findings_store.query(inbox_entry_id=entry_id, status="open")
        title = recorded_by(item, records, catalog)
        if title:
            rejected.append({**row, "reason": "pending_recorded", "detail": f"已由问题“{title}”记过，不再记入。"})
            continue
        findings[key] = accepted(
            item, title=str(entry.get("title") or "").strip(), severity=str(entry.get("severity") or ""),
            reason=str(entry.get("reason") or "").strip(), unsure=entry.get("needs_confirmation") is True,
        )
    return findings, rejected


def _unrecorded_keys(
    findings_store: Any, context: Any, session_ref: str, entry_id: str,
    records: Sequence[Mapping[str, Any]], catalog: Mapping[str, Any],
) -> list[str]:
    from .findings_pending_tools import list_project, unrecorded_keys  # it imports this module

    return unrecorded_keys(list_project(findings_store, context), session_ref, entry_id, records, catalog)


def _duplicate_rejection(record: Mapping[str, Any], position: int, first: int) -> dict[str, Any]:
    return {
        "index": position,
        "reason": DUPLICATE_IN_CALL,
        "title": record.get("title"),
        "detail": (
            f"与 findings[{first}] 的标题、方案原文相同，证据也落在同一批图纸位置（finding_id "
            f"{record.get('finding_id')}），本条未记录；同一问题只报一次，不同问题请改标题或引用不同构件"
        ),
    }


@dataclass
class _ResolvedEvidence:
    evidence: list[dict[str, Any]] = field(default_factory=list)
    handles: list[str] = field(default_factory=list)
    object_refs: list[str] = field(default_factory=list)
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    capped: list[tuple[int, int]] = field(default_factory=list)
    # (drawing_id, fact_ref) of each fact ref the model cited that drew a box there.
    cited_facts: list[tuple[str, str]] = field(default_factory=list)


def _resolve_evidence(
    items: Sequence[Mapping[str, Any]],
    *,
    catalog: Mapping[str, DrawingInfo],
    resolver: EvidenceResolver,
    overflow: Mapping[int, Sequence[str]] | None = None,
) -> _ResolvedEvidence:
    """Resolve each evidence item; ``overflow`` (slot → refs cut from its lists) is reported per ref."""

    found = _ResolvedEvidence()
    for slot, item in enumerate(items):
        token = str(item.get("drawing_id") or "").strip()
        handles, fact_refs, object_refs = (list(item.get(name) or ()) for name in REF_LISTS)
        drawing_id = resolve_drawing_id(catalog, token)
        cut = [
            _unresolved_row(ref, drawing_id or token, REF_OVER_LIST_CAP)
            for ref in (overflow or {}).get(slot, ())
        ]
        if drawing_id is None:
            found.unresolved.extend(
                _unresolved_row(ref, token, UNKNOWN_DRAWING)
                for ref in dict.fromkeys((*handles, *fact_refs, *object_refs))
            )
            found.unresolved.extend(cut)
            found.dropped.append({"drawing_id": token, "reason": UNKNOWN_DRAWING})
            continue
        boxes = resolver.resolve(
            drawing_id, handles=handles, fact_refs=fact_refs, object_refs=object_refs,
        )
        found.unresolved.extend(
            _unresolved_row(miss.ref, drawing_id, miss.reason, miss.drawings, miss.current_ref)
            for miss in boxes.unresolved
        )
        found.unresolved.extend(cut)
        if boxes.dropped_boxes:
            found.capped.append((slot, boxes.dropped_boxes))
        if not boxes.boxes:
            found.dropped.append({"drawing_id": drawing_id, "reason": "no_box_resolved"})
            continue
        found.handles.extend(boxes.handles)
        found.object_refs.extend(ref for ref in boxes.object_refs if ref not in found.object_refs)
        found.cited_facts.extend((drawing_id, ref) for ref in boxes.fact_refs if ref in fact_refs)
        found.evidence.append(
            _evidence_row(drawing_id, boxes, catalog, str(item.get("note") or "").strip() or None)
        )
    return found


def _evidence_row(
    drawing_id: str, boxes: EvidenceBoxes, catalog: Mapping[str, DrawingInfo], note: str | None,
) -> dict[str, Any]:
    info = catalog.get(drawing_id)
    return {
        "drawing_id": drawing_id,
        "drawing_title": (info.title if info else "") or None,
        "handles": list(boxes.handles),
        "fact_refs": list(boxes.fact_refs),
        "object_refs": list(boxes.object_refs),
        "components": [component.as_dict() for component in boxes.components],
        "note": note,
        "boxes": [box_list(box) for box in boxes.boxes],
    }


def _spread_components(
    found: _ResolvedEvidence,
    *,
    catalog: Mapping[str, DrawingInfo],
    resolver: EvidenceResolver,
) -> list[dict[str, Any]]:
    """``auto_added`` evidence on the other drawings of the component facts the model cited.

    A cited fact ref of ``CROSS_DRAWING_FACT_KINDS`` that drew a box spreads to the drawings
    its own fact places it on (``occurrences[]``), the same fact_ref and never another fact
    with the same mark, unless the finding already boxes it there. One item per drawing, at
    most ``SPREAD_ITEMS_MAX`` items and ``MAX_REFS_PER_LIST`` refs each; a drawing where it
    draws no box is left out without a note, the model did not cite it there.
    """

    boxed = {(drawing.upper(), ref) for drawing, ref in found.cited_facts}
    wanted: dict[str, list[str]] = {}
    for _drawing, ref in found.cited_facts:
        fact = resolver.fact(ref)
        if fact is None or fact.kind not in CROSS_DRAWING_FACT_KINDS:
            continue
        for token in fact.drawings:
            drawing_id = resolve_drawing_id(catalog, token)
            if drawing_id is None or (drawing_id.upper(), ref) in boxed:
                continue
            refs = wanted.setdefault(drawing_id, [])
            if ref not in refs and len(refs) < MAX_REFS_PER_LIST:
                refs.append(ref)
    added: list[dict[str, Any]] = []
    for drawing_id, refs in wanted.items():
        if len(added) >= SPREAD_ITEMS_MAX:
            break
        boxes = resolver.resolve(drawing_id, fact_refs=refs)
        if boxes.boxes:
            added.append({**_evidence_row(drawing_id, boxes, catalog, None), "auto_added": True})
    return added


def _unresolved_row(
    ref: str, drawing_id: str, reason: str, drawings: Sequence[str] = (), current_ref: str = "",
) -> dict[str, Any]:
    shown = ref if len(ref) <= MAX_REF_CHARS else ref[:SHOWN_LONG_REF_CHARS] + "…"
    row: dict[str, Any] = {"ref": shown, "drawing_id": drawing_id, "reason": reason}
    if drawings:
        row["drawings"] = list(drawings)
    if current_ref:
        row["current_ref"] = current_ref
    return row


def _tokens(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    return list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))


def _prepare_ref_lists(
    raw_findings: Sequence[Any],
) -> tuple[list[dict[str, Any]], list[str], dict[int, dict[int, list[str]]]]:
    """Evidence ref lists de-duplicated, fact refs routed out of ``object_refs``, cut to the cap.

    Returns the findings, the warnings describing what was moved or cut, and
    the cut refs by finding position and evidence slot.
    """

    findings: list[dict[str, Any]] = []
    cut: list[tuple[str, int]] = []
    overflow: dict[int, dict[int, list[str]]] = {}
    routed = 0
    for position, raw in enumerate(raw_findings):
        finding = dict(raw)
        items = finding.get("evidence")
        if isinstance(items, (list, tuple)):
            evidence = []
            for slot, item in enumerate(items):
                lists = {name: _tokens(item.get(name)) for name in REF_LISTS}
                moved = [ref for ref in lists["object_refs"] if looks_like_fact_ref(ref)]
                if moved:
                    routed += len(moved)
                    lists["object_refs"] = [ref for ref in lists["object_refs"] if ref not in moved]
                    lists["fact_refs"] = list(dict.fromkeys([*lists["fact_refs"], *moved]))
                for name, refs in lists.items():
                    if len(refs) > MAX_REFS_PER_LIST:
                        cut.append((f"findings[{position}].evidence[{slot}].{name}", len(refs)))
                        overflow.setdefault(position, {}).setdefault(slot, []).extend(refs[MAX_REFS_PER_LIST:])
                        lists[name] = refs[:MAX_REFS_PER_LIST]
                evidence.append({**item, **lists})
            finding["evidence"] = evidence
        findings.append(finding)
    notes: list[str] = []
    if routed:
        notes.append(
            f"object_refs 里有 {routed} 个图纸事实引用，已按 fact_refs 解析；"
            "ui.selection.resolve 的 ground_fact 命中请把 preview.fact_ref 写进 fact_refs，"
            "只有 ledger 命中的 stable_key 写进 object_refs。"
        )
    if cut:
        shown = "、".join(f"{where} 有 {count} 个" for where, count in cut[:5])
        more = f" 等 {len(cut)} 处" if len(cut) > 5 else ""
        skipped = sum(count - MAX_REFS_PER_LIST for _where, count in cut)
        notes.append(
            f"引用列表超过 {MAX_REFS_PER_LIST} 个，只解析了前 {MAX_REFS_PER_LIST} 个："
            f"{shown}{more}；其余 {skipped} 个引用未解析（逐条列在 unresolved_refs，"
            f"reason={REF_OVER_LIST_CAP}），需要时拆成多项证据或多条问题。"
        )
    return findings, notes, overflow


class _Listing:
    """Per-call budget for the ref lists echoed in ``recorded[]`` / ``rejected[]``."""

    def __init__(self) -> None:
        self.left = {
            "unresolved_refs": UNRESOLVED_REFS_PER_CALL,
            "resolved_handles": RESOLVED_REFS_PER_CALL,
            "resolved_object_refs": RESOLVED_REFS_PER_CALL,
        }

    def take(self, name: str, items: Sequence[Any], per_row: int) -> tuple[list[Any], int]:
        room = max(0, min(per_row, self.left[name]))
        shown = list(items[:room])
        self.left[name] -= len(shown)
        return shown, len(items) - len(shown)

    def unresolved(self, rows: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], list[str]]:
        shown, hidden = self.take("unresolved_refs", rows, UNRESOLVED_REFS_MAX)
        fields = {
            "unresolved_handles": list(dict.fromkeys(str(row["ref"]) for row in shown)),
            "unresolved_refs": shown,
            "unresolved_count": len(rows),
        }
        return fields, ([f"unresolved_refs 另有 {hidden} 条未列出"] if hidden else [])

    def recorded_row(
        self,
        record: Mapping[str, Any],
        outcome: Mapping[str, Any],
        catalog: Mapping[str, DrawingInfo],
    ) -> dict[str, Any]:
        handles, hidden_handles = self.take(
            "resolved_handles", outcome["resolved_handles"], RESOLVED_REFS_MAX,
        )
        objects, hidden_objects = self.take(
            "resolved_object_refs", outcome["resolved_object_refs"], RESOLVED_REFS_MAX,
        )
        unresolved, notes = self.unresolved(outcome["unresolved_refs"])
        if hidden_handles:
            notes.append(f"resolved_handles 另有 {hidden_handles} 个未列出")
        if hidden_objects:
            notes.append(f"resolved_object_refs 另有 {hidden_objects} 个未列出")
        drawing_ids = finding_drawing_ids(record)
        numbers = {
            drawing: catalog[drawing].number
            for drawing in drawing_ids
            if drawing in catalog and catalog[drawing].number
        }
        row = {
            "finding_id": record["finding_id"],
            "revision": record["revision"],
            "title": record["title"],
            "severity": record["severity"],
            "drawing_ids": drawing_ids,
            **({"drawing_numbers": numbers} if numbers else {}),
            **({"also_boxed_on": list(outcome["also_boxed_on"])} if outcome.get("also_boxed_on") else {}),
            "resolved_handles": handles,
            "unresolved_handles": unresolved["unresolved_handles"],
            "resolved_object_refs": objects,
            "unresolved_refs": unresolved["unresolved_refs"],
            "unresolved_count": unresolved["unresolved_count"],
        }
        if record.get("assist_basis"):
            row["assist_basis"] = [
                {key: entry[key] for key in ("status", "label", "category", "mark", "drawing_id") if entry.get(key) is not None}
                for entry in record["assist_basis"]
            ]
        if notes:
            row["unlisted"] = "；".join(notes) + "。"
        return row

    def rejected_row(self, rejection: Mapping[str, Any]) -> dict[str, Any]:
        row = {key: value for key, value in rejection.items() if key != "dropped_evidence"}
        rows = row.pop("unresolved_refs", None)
        if rows:
            unresolved, notes = self.unresolved(rows)
            row.update(unresolved)
            if notes:
                row["unlisted"] = "；".join(notes) + "。"
        if rejection.get("dropped_evidence"):
            row["dropped_evidence"] = rejection["dropped_evidence"]
        return row


def _spread_note(records: Sequence[Mapping[str, Any]], catalog: Mapping[str, DrawingInfo]) -> str:
    """``另在 03/12 框出同一构件（筏板 FB1，自动补框）。`` for this call's ``auto_added`` evidence;
    for cross-sheet values alone, the other drawings that state the value."""

    drawings: dict[str, None] = {}
    labels: dict[str, None] = {}
    for record in records:
        for item in record.get("evidence") or ():
            if item.get("auto_added") is not True:
                continue
            drawing = str(item.get("drawing_id") or "")
            info = catalog.get(drawing)
            drawings.setdefault((info.number if info else "") or drawing, None)
            labels.update(dict.fromkeys(row["label"] for row in evidence_components(item.get("components"))))
    if not drawings:
        return ""
    shown = list(drawings)[:SPREAD_DRAWINGS_SHOWN]
    where = "、".join(shown) + (f" 等 {len(drawings)} 张图" if len(drawings) > len(shown) else "")
    names = list(labels)[:SPREAD_LABELS_SHOWN]
    what = "、".join(names) + ("等" if len(labels) > len(names) else "")
    cross = bool(labels) and all(label.startswith(CROSS_SHEET_VALUE_LABEL) for label in labels)
    return f"另在 {where} 框出{'同一取值的其他说法' if cross else '同一构件'}（{what + '，' if what else ''}自动补框）。"


def _box_cap_warning(capped: Sequence[tuple[int, int, int]]) -> str:
    shown = "、".join(
        f"findings[{position}].evidence[{slot}] 少画 {count} 个" for position, slot, count in capped[:3]
    )
    more = f" 等 {len(capped)} 项" if len(capped) > 3 else ""
    return (
        f"每项证据最多画 {MAX_BOXES_PER_EVIDENCE} 个框（每个引用至少一个），超出的未画出：{shown}{more}。"
    )


def _unresolved_digest(rows: Sequence[Mapping[str, Any]]) -> str:
    """``事实不在该图上 2 个（所在图纸：6DC25、6D8D4）；…`` grouped by reason code."""

    counts: dict[str, int] = {}
    drawings: dict[str, list[str]] = {}
    for row in rows:
        reason = str(row.get("reason") or "")
        counts[reason] = counts.get(reason, 0) + 1
        bucket = drawings.setdefault(reason, [])
        for drawing in row.get("drawings") or ():
            if str(drawing) not in bucket:
                bucket.append(str(drawing))
    parts = []
    for reason, count in counts.items():
        text = f"{UNRESOLVED_REASON_LABELS.get(reason, reason)} {count} 个"
        if drawings.get(reason):
            text += f"（所在图纸：{'、'.join(drawings[reason][:6])}）"
        parts.append(text)
    return "；".join(parts)


def _rejection_digest(rejected: Sequence[Mapping[str, Any]], unknown: Sequence[str]) -> str:
    parts = [
        f"key {item['pending_key']} {item.get('detail') if str(item.get('reason')).startswith('pending_') else item.get('reason')}"
        if item.get("pending_key") else f"#{item.get('index')} {item.get('reason')}"
        for item in rejected[:5]
    ]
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
