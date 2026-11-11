"""Shared closed-set admission for Supervisor and DeterministicRunner."""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence

from cdm_ir.kernel import RecordScope, canonical_hash, normalize_refs

from .contracts import ContextItem, ContextSnapshot, PermissionHeader
from .runtime import ToolExecutionResult


EMITTED_REF_LIMIT = 50
TOOL_RESULT_REF_PREFIX = "toolresult:"
TOOL_RESULT_EVIDENCE_NOTE = (
    "ok result is evidence; cite cite_ref; do not repeat this call"
)
REPEATED_IDENTICAL_CALL_LIMIT = 3
REPEATED_IDENTICAL_CALL_CODE = "repeated_identical_call"
REPEATED_IDENTICAL_CALL_MESSAGE = "结果已在上下文，请引用收口"
EMPTY_CITATION_REWRITE = "模型未提供可核查引用，无法形成事实性回答。"
STACK_OUTSIDE_CAPABILITY_MESSAGE = "当前任务栈未授权该能力，请换栈。"
EMPTY_CLOSURE_MESSAGE = "当前闭合范围内没有足够的图纸事实，无法形成有依据的回答。"
SUMMARY_PAIR_LIMIT = 24
FACT_ASSERTION_KEYS = (
    "fact_assertions",
    "drawing_facts",
    "asserts_facts",
    "fact_claims",
)
_GROUND_REF_PREFIXES = ("ground:", "derivation:", "ground.", "derivation.")
_CAPABILITY_REQUEST_ALIASES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("图签", "title_block"), "extract.title_block_extractor", "图签提取"),
    (("图纸分区", "分区提取", "提取分区"), "extract.region_extractor", "分区提取"),
    (("图纸普查", "sheet_census"), "extract.sheet_census", "图纸普查"),
)
ANSWER_KIND_CHAT = "chat"
ANSWER_KIND_GROUNDED = "grounded"
_DRAWING_CLAIM_RE = re.compile(
    r"("
    r"图号|图名|图签|轴号|轴网|配筋图|开间|柱编号|梁编号|板号|构件号|"
    r"(?:共有|一共|共)\s*\d+|"
    r"\d+\s*张(?:图|页)|"
    r"\b(?:[A-Z]\d{2}|KL\d+|KZ\d+|LB\d+|WB\d+)\b|"
    r"\d+\s*[×xX]\s*\d+|"
    r"\d+(?:\.\d+)?\s*mm"
    r")",
    re.IGNORECASE,
)
_PROJECT_GROUNDED_GOAL_RE = re.compile(
    r"("
    r"柱编号|梁编号|板号|构件号|"
    r"读取图纸|图纸中的|"
    r"\b(?:[A-Z]\d{2}|KL\d+|KZ\d+|LB\d+|WB\d+)\b|"
    r"(?:一共|共有|这个项目).{0,16}(?:几张|多少|张图)|"
    r"(?:这[页张幅]|本页|本图).{0,20}(?:多少|几|间距|尺寸|编号|轴网)|"
    r"(?:提取|读出).{0,12}(?:图签|分区|轴网)|"
    r"(?:图签|分区).{0,12}(?:提取|读出|字段)"
    r")",
    re.IGNORECASE,
)
_PROJECT_FACT_ASSERT_RE = re.compile(
    r"("
    r"(?:[A-Z]\d{2}|KL\d+|KZ\d+|LB\d+|WB\d+).{0,32}"
    r"(?:\d+(?:\.\d+)?\s*(?:mm|m)|C\d{2}|\d+\s*[×xX]\s*\d+)|"
    r"(?:轴网间距|开间).{0,16}\d+"
    r")",
    re.IGNORECASE,
)


_RESOLVED_SUMMARY_KEYS = (
    "title", "drawing_number", "drawing_id", "scale",
    "name", "mark", "object_type", "kind", "labels",
)


def resolved_record_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    payload = value.get("payload") if isinstance(value.get("payload"), Mapping) else value
    if not isinstance(payload, Mapping):
        payload = {}
    summary: dict[str, Any] = {"source": "ground_or_workspace"}
    for key in _RESOLVED_SUMMARY_KEYS:
        raw = payload.get(key)
        if raw is None:
            raw = record.get(key)
        if raw is not None and raw != "":
            summary[key] = raw
    if "drawing_id" not in summary:
        if "drawing_number" in summary:
            summary["drawing_id"] = summary["drawing_number"]
        else:
            scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
            drawing_ref = str(scope.get("drawing_ref") or "")
            if drawing_ref.startswith("drawing:"):
                summary["drawing_id"] = drawing_ref.split(":", 1)[-1]
    return summary


def context_item_from_resolved_record(
    ref: str,
    record: Mapping[str, Any],
    snapshot: ContextSnapshot,
) -> ContextItem:
    scope = record.get("scope")
    if not isinstance(scope, Mapping):
        scope = snapshot.scope
    return ContextItem(
        fact_ref=str(record.get("record_id") or ref),
        fact_kind=str(record.get("fact_kind") or record.get("record_type") or "admitted_fact"),
        scope=dict(scope),
        summary=resolved_record_summary(record),
        related_refs=(),
    )


def extract_emitted_fact_refs(output: Mapping[str, Any]) -> tuple[str, ...]:
    if not isinstance(output, Mapping):
        return ()
    collected: list[str] = []
    for container in _admission_containers(output):
        refs_box = container.get("refs")
        if isinstance(refs_box, Mapping) and isinstance(refs_box.get("facts"), (list, tuple)):
            collected.extend(str(item) for item in refs_box["facts"] if item)
        raw = container.get("emitted_fact_refs")
        if isinstance(raw, (list, tuple)):
            collected.extend(str(item) for item in raw if item)
        data = container.get("data")
        if isinstance(data, Mapping):
            nested_refs = data.get("emitted_fact_refs")
            if isinstance(nested_refs, (list, tuple)):
                collected.extend(str(item) for item in nested_refs if item)
    refs = [
        item for item in collected
        if isinstance(item, str) and item.startswith(_GROUND_REF_PREFIXES)
    ]
    return normalize_refs(refs)[:EMITTED_REF_LIMIT]


def _admission_containers(output: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    rows: list[Mapping[str, Any]] = [output]
    nested = output.get("result")
    if isinstance(nested, Mapping):
        rows.append(nested)
    return tuple(rows)


def tool_result_cite_ref(action_id: str) -> str:
    token = str(action_id or "").strip()
    if not token:
        raise ValueError("tool result cite ref requires action_id")
    return f"{TOOL_RESULT_REF_PREFIX}{token}"


def tool_call_signature(tool_name: str, arguments: Mapping[str, Any] | None) -> str:
    return canonical_hash({
        "tool_name": str(tool_name or ""),
        "arguments": dict(arguments or {}),
    })


def asks_same_call_again(result: Any) -> bool:
    """A result that asks for the same call later (``data.assist.poll_after_s``): the next one is a poll, not a repeat.

    ``assist.resolve`` stops offering it once the session's wait budget is spent, so polling cannot loop.
    """

    data = result.get("data") if isinstance(result, Mapping) else None
    assist = data.get("assist") if isinstance(data, Mapping) else None
    poll = assist.get("poll_after_s") if isinstance(assist, Mapping) else None
    return isinstance(poll, int) and not isinstance(poll, bool) and poll >= 0


def has_fact_assertion_field(output: Mapping[str, Any]) -> bool:
    for key in FACT_ASSERTION_KEYS:
        value = output.get(key)
        if value is True:
            return True
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, (list, tuple, Mapping)) and value:
            return True
    return False


def looks_like_drawing_fact_claim(answer: str) -> bool:
    return bool(_DRAWING_CLAIM_RE.search(str(answer or "")))


def looks_like_project_grounded_request(goal: str) -> bool:
    return bool(_PROJECT_GROUNDED_GOAL_RE.search(str(goal or "")))


def looks_like_project_fact_assertion(answer: str) -> bool:
    return bool(_PROJECT_FACT_ASSERT_RE.search(str(answer or "")))


def normalize_answer_kind(output: Mapping[str, Any]) -> str | None:
    raw = str(output.get("answer_kind") or "").strip().casefold()
    if raw in {ANSWER_KIND_CHAT, ANSWER_KIND_GROUNDED}:
        return raw
    return None


def is_chat_answer(output: Mapping[str, Any]) -> bool:
    return normalize_answer_kind(output) == ANSWER_KIND_CHAT


def requested_labels_outside_stack(
    goal: str,
    allowed_capabilities: Sequence[str] | None,
) -> tuple[str, ...]:
    text = str(goal or "")
    allowed = set(allowed_capabilities or ())
    found: list[str] = []
    for aliases, capability_id, label in _CAPABILITY_REQUEST_ALIASES:
        if capability_id in allowed:
            continue
        if any(token in text for token in aliases) and label not in found:
            found.append(label)
    return tuple(found)


def evidence_insufficient_guidance(
    *,
    goal: str,
    allowed_capabilities: Sequence[str] | None,
    empty_closure: bool,
    answer: str = "",
) -> str:
    missing = requested_labels_outside_stack(goal, allowed_capabilities)
    if missing:
        return f"当前任务栈未授权{'、'.join(missing)}，请换栈。"
    if empty_closure:
        return EMPTY_CLOSURE_MESSAGE
    return str(answer or "现有证据不足，结论保持 unknown。")


def allows_zero_citation_completed(
    output: Mapping[str, Any],
    *,
    had_tool_result_evidence: bool,
) -> bool:
    if str(output.get("status") or "") != "completed":
        return False
    if has_fact_assertion_field(output):
        return False
    kind = normalize_answer_kind(output)
    if kind == ANSWER_KIND_CHAT:
        return True
    if kind == ANSWER_KIND_GROUNDED:
        return False
    if had_tool_result_evidence:
        return False
    return not looks_like_drawing_fact_claim(str(output.get("answer") or ""))


def tool_result_summary(tool_name: str, output: Mapping[str, Any] | None) -> dict[str, Any]:
    payload = dict(output or {})
    nested = payload.get("result") if isinstance(payload.get("result"), Mapping) else {}
    if not isinstance(nested, Mapping):
        nested = {}
    data = {}
    if isinstance(nested.get("data"), Mapping):
        data = dict(nested["data"])
    elif isinstance(payload.get("data"), Mapping):
        data = dict(payload["data"])
    summary: dict[str, Any] = {
        "source": "tool_result",
        "tool_name": tool_name,
    }
    if nested.get("summary") or payload.get("summary"):
        summary["message"] = nested.get("summary") or payload.get("summary")
    counts = nested.get("counts") if isinstance(nested.get("counts"), Mapping) else payload.get("counts")
    if isinstance(counts, Mapping):
        if counts.get("returned") is not None:
            summary.setdefault("count", counts["returned"])
        if counts.get("total") is not None:
            summary.setdefault("sheet_count", counts["total"])
    for key in (
        "count", "sheet_count", "labels", "title", "drawing_id",
        "status", "ok", "message",
    ):
        value = data[key] if key in data else nested[key] if key in nested else payload.get(key)
        if value is not None:
            summary[key] = value
    sheets = (
        data.get("sheets") if "sheets" in data
        else nested.get("sheets") if "sheets" in nested
        else payload.get("sheets")
    )
    if isinstance(sheets, (list, tuple)):
        paired_sheets = _paired_rows(
            sheets,
            id_keys=("drawing_id", "id"),
            label_keys=("title", "label"),
            extra_keys=("default_region_id", "default_kind"),
        )
        if paired_sheets:
            summary["sheets"] = paired_sheets
            summary.setdefault("sheet_count", len(paired_sheets))
            summary.pop("drawing_ids", None)
            summary.pop("labels", None)
            summary.pop("sheet_defaults", None)
    regions = (
        data.get("regions") if "regions" in data
        else nested.get("regions") if "regions" in nested
        else payload.get("regions")
    )
    if isinstance(regions, (list, tuple)):
        paired_regions = _paired_rows(
            regions,
            id_keys=("region_id", "id", "label"),
            label_keys=("label",),
        )
        if paired_regions:
            summary["regions"] = paired_regions
            summary.setdefault("region_count", len(paired_regions))
            summary.pop("region_ids", None)
    _cap_summary_lists(summary)
    return summary


def _paired_rows(
    items: Sequence[Any],
    *,
    id_keys: Sequence[str],
    label_keys: Sequence[str],
    extra_keys: Sequence[str] = (),
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        row_id = ""
        for key in id_keys:
            row_id = str(item.get(key) or "").strip()
            if row_id:
                break
        if not row_id:
            continue
        row: dict[str, Any] = {"id": row_id}
        for key in label_keys:
            label = str(item.get(key) or "").strip()
            if label:
                row["label"] = label
                break
        for key in extra_keys:
            value = item.get(key)
            if value is not None and value != "":
                row[key] = value
        rows.append(row)
        if len(rows) >= SUMMARY_PAIR_LIMIT:
            break
    return rows


def _cap_summary_lists(summary: dict[str, Any]) -> None:
    for key in ("sheets", "regions", "labels", "drawing_ids", "region_ids"):
        value = summary.get(key)
        if isinstance(value, list) and len(value) > SUMMARY_PAIR_LIMIT:
            summary[key] = value[:SUMMARY_PAIR_LIMIT]


def summarize_tool_result_round(
    items: Sequence[tuple[str, Mapping[str, Any] | None]],
    *,
    max_chars: int | None = None,
) -> list[dict[str, Any]]:
    """Summarize each sibling result, then cap the round to maxParallel=4 worst case."""

    from cdm_ir.capabilities.concurrency import (
        PARALLEL_ROUND_MODEL_BUDGET_CHARS,
        cap_parallel_envelopes,
    )

    budget = PARALLEL_ROUND_MODEL_BUDGET_CHARS if max_chars is None else max_chars
    rows = [tool_result_summary(name, output) for name, output in items]
    return cap_parallel_envelopes(rows, max_chars=budget)


def admit_tool_result_ref(
    *,
    snapshot: ContextSnapshot,
    permission: PermissionHeader,
    cite_ref: str,
    tool_name: str,
    summary: Mapping[str, Any] | None = None,
    on_admitted: Callable[[ContextSnapshot], None] | None = None,
) -> tuple[ContextSnapshot, PermissionHeader]:
    ref = str(cite_ref or "").strip()
    if not ref.startswith(TOOL_RESULT_REF_PREFIX):
        return snapshot, permission
    if ref in set(snapshot.allowed_fact_refs):
        return snapshot, permission
    item_summary = dict(summary or {"source": "tool_result", "tool_name": tool_name})
    item_summary.setdefault("source", "tool_result")
    item_summary.setdefault("tool_name", tool_name)
    item_summary["cite_ref"] = ref
    items = list(snapshot.items)
    items.append(ContextItem(
        fact_ref=ref,
        fact_kind="tool_result",
        scope=dict(snapshot.scope),
        summary=item_summary,
        relevance_score=1.0,
    ))
    closed = normalize_refs(item.fact_ref for item in items)
    new_permission = PermissionHeader(
        goal=permission.goal,
        scope=permission.scope,
        skill_ids=permission.skill_ids,
        allowed_capabilities=permission.allowed_capabilities,
        allowed_fact_refs=closed,
        allowed_expansion_refs=normalize_refs(
            (*permission.allowed_expansion_refs, ref)
        ),
        required_evidence=permission.required_evidence,
        required_validators=permission.required_validators,
    )
    admitted = ContextSnapshot(
        snapshot_id=f"{snapshot.snapshot_id}:admitted:{canonical_hash([ref])[:12]}",
        goal=snapshot.goal,
        scope=snapshot.scope,
        skill_ids=snapshot.skill_ids,
        items=tuple(items),
        allowed_fact_refs=closed,
        token_budget=snapshot.token_budget,
        estimated_tokens=snapshot.estimated_tokens + 8,
        permission_header=new_permission.to_dict(),
        satisfied_required_evidence=snapshot.satisfied_required_evidence,
        missing_required_evidence=snapshot.missing_required_evidence,
    )
    if on_admitted is not None:
        on_admitted(admitted)
    return admitted, PermissionHeader.from_dict(admitted.permission_header)


def admit_emitted_fact_refs(
    *,
    snapshot: ContextSnapshot,
    permission: PermissionHeader,
    result: ToolExecutionResult,
    expand: Callable[[tuple[str, ...]], Any] | None = None,
    resolve_record: Callable[[str], Mapping[str, Any] | None] | None = None,
    on_unresolvable: Callable[[list[str]], None] | None = None,
    on_admitted: Callable[[ContextSnapshot], None] | None = None,
) -> tuple[ContextSnapshot, PermissionHeader]:
    emitted = extract_emitted_fact_refs(result.output)
    new_refs = tuple(ref for ref in emitted if ref not in set(snapshot.allowed_fact_refs))
    if not new_refs:
        return snapshot, permission
    hydrated: dict[str, Any] = {}
    if callable(expand):
        try:
            for candidate in expand(new_refs):
                try:
                    _check_admit_scope(
                        RecordScope.from_record(snapshot.scope), candidate.scope
                    )
                except ValueError:
                    continue
                hydrated[candidate.fact_ref] = candidate
        except Exception:
            hydrated = {}
    items = list(snapshot.items)
    added: list[str] = []
    dropped: list[str] = []
    for ref in new_refs:
        candidate = hydrated.get(ref)
        record = None
        if candidate is None and callable(resolve_record):
            try:
                record = resolve_record(ref)
            except Exception:
                record = None
        if candidate is None and not isinstance(record, Mapping):
            dropped.append(ref)
            continue
        if candidate is not None:
            summary = dict(candidate.summary)
            if not isinstance(record, Mapping) and callable(resolve_record):
                try:
                    record = resolve_record(ref)
                except Exception:
                    record = None
            if isinstance(record, Mapping):
                for key, value in resolved_record_summary(record).items():
                    summary.setdefault(key, value)
            items.append(ContextItem(
                fact_ref=candidate.fact_ref,
                fact_kind=candidate.fact_kind,
                scope=candidate.scope.to_record(),
                summary=summary,
                related_refs=(),
                drawing_text_untrusted=False,
                relevance_score=candidate.relevance_score,
            ))
        else:
            items.append(context_item_from_resolved_record(ref, record, snapshot))
        added.append(ref)
    if dropped and on_unresolvable is not None:
        on_unresolvable(dropped)
    if not added:
        return snapshot, permission
    closed = normalize_refs(item.fact_ref for item in items)
    new_permission = PermissionHeader(
        goal=permission.goal,
        scope=permission.scope,
        skill_ids=permission.skill_ids,
        allowed_capabilities=permission.allowed_capabilities,
        allowed_fact_refs=closed,
        allowed_expansion_refs=normalize_refs(
            (*permission.allowed_expansion_refs, *added)
        ),
        required_evidence=permission.required_evidence,
        required_validators=permission.required_validators,
    )
    admitted = ContextSnapshot(
        snapshot_id=f"{snapshot.snapshot_id}:admitted:{canonical_hash(added)[:12]}",
        goal=snapshot.goal,
        scope=snapshot.scope,
        skill_ids=snapshot.skill_ids,
        items=tuple(items),
        allowed_fact_refs=closed,
        token_budget=snapshot.token_budget,
        estimated_tokens=snapshot.estimated_tokens + 8 * len(added),
        permission_header=new_permission.to_dict(),
        satisfied_required_evidence=snapshot.satisfied_required_evidence,
        missing_required_evidence=snapshot.missing_required_evidence,
    )
    if on_admitted is not None:
        on_admitted(admitted)
    return admitted, PermissionHeader.from_dict(admitted.permission_header)


def _check_admit_scope(requested: RecordScope, actual: RecordScope) -> None:
    if actual.project_ref != requested.project_ref:
        raise ValueError("query provider returned a fact from another project")
    for name in (
        "drawing_ref", "sheet_ref", "region_ref", "building_ref", "storey_ref",
        "discipline",
    ):
        required = getattr(requested, name)
        observed = getattr(actual, name)
        if required is not None and observed != required:
            raise ValueError(f"query provider returned a fact outside requested {name}")


__all__ = [
    "ANSWER_KIND_CHAT",
    "ANSWER_KIND_GROUNDED",
    "EMPTY_CITATION_REWRITE",
    "EMPTY_CLOSURE_MESSAGE",
    "EMITTED_REF_LIMIT",
    "FACT_ASSERTION_KEYS",
    "REPEATED_IDENTICAL_CALL_CODE",
    "REPEATED_IDENTICAL_CALL_LIMIT",
    "REPEATED_IDENTICAL_CALL_MESSAGE",
    "STACK_OUTSIDE_CAPABILITY_MESSAGE",
    "SUMMARY_PAIR_LIMIT",
    "TOOL_RESULT_EVIDENCE_NOTE",
    "TOOL_RESULT_REF_PREFIX",
    "admit_emitted_fact_refs",
    "admit_tool_result_ref",
    "allows_zero_citation_completed",
    "asks_same_call_again",
    "context_item_from_resolved_record",
    "evidence_insufficient_guidance",
    "extract_emitted_fact_refs",
    "has_fact_assertion_field",
    "is_chat_answer",
    "looks_like_drawing_fact_claim",
    "looks_like_project_fact_assertion",
    "looks_like_project_grounded_request",
    "normalize_answer_kind",
    "requested_labels_outside_stack",
    "tool_call_signature",
    "summarize_tool_result_round",
    "tool_result_cite_ref",
    "tool_result_summary",
    "resolved_record_summary",
]
