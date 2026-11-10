"""通道A（文字语义通道）S1/S2 条款提取：extract_notes_rules（有界批次）。

从 N 系列总说明的 NoteItemObservation（459 条待解析说明）中确定性筛选
带适用范围语义的条款（本工程/所有/除注明/均为/不得/应/严禁 + 数值或
等级），按优先级排序后分批各做一次 LLM 调用，输出
{rule_id, scope_text, subject, requirement, value_text, applicability}。
护栏：value_text 必须是条款原文的逐字片段。处理上限已参数化：
``max_rules=None``（默认）处理全部候选；json 中记录 total_candidates
与 processed_count，如实说明未处理余量（若有）。余量条款按共识以单次
采样处理，输出中标注 sampling=single。
产物落盘 knowledge/notes_rules.json。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.llm import LLMProvider
from cdm_ir.llm.task_runner import (
    LLMTaskRunner,
    TaskBatch,
    build_prompt_envelope,
    closed_evidence_refs,
)

from .common import (
    compact_text,
    normalise_text,
    read_jsonl,
    text_supported_by_texts,
    write_json,
)
from .entity_refs import (
    DocumentSourceIndex,
    enrich_notes_rules,
    load_document_source_index,
    note_item_evidence_refs,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]

NOTES_RULE_TASK = "extract_notes_rules"
NOTES_RULES_FILENAME = "notes_rules.json"

SCOPE_KEYWORD_RE = re.compile(r"本工程|所有|除注明|除图中注明|均为|均按|均采用|不得|严禁|必须|应")
STRONG_KEYWORD_RE = re.compile(r"本工程|所有|除注明|除图中注明|均为|均按|均采用|严禁|必须")
VALUE_TOKEN_RE = re.compile(
    r"\d|[CM]U?\d{2}|HRB\d{3}|HPB\d{3}|P\d|[一二三四]级"
)
BATCH_SIZE = 30
MAX_TEXT_LENGTH = 400


def extract_notes_rules(
    *,
    documents_dir: str | Path,
    knowledge_dir: str | Path,
    use_llm: bool,
    workspace: str | Path = PROJECT_ROOT,
    max_rules: int | None = None,
    batch_size: int = BATCH_SIZE,
) -> dict[str, Any]:
    """筛选条款候选并分批 LLM 结构化，落盘并返回。

    ``max_rules=None`` 处理全部候选（清账常态）；给定整数时保留原有的
    有界行为并如实记录余量。
    """

    documents_path = Path(documents_dir).expanduser().resolve()
    knowledge_path = Path(knowledge_dir).expanduser().resolve()
    document_index = load_document_source_index(documents_path)

    note_items = [
        record
        for record in read_jsonl(documents_path / "note_items.jsonl")
        if record.get("object_type") == "NoteItemObservation"
    ]
    candidates = _filter_candidates(note_items, document_index=document_index)
    selected = candidates if max_rules is None else candidates[:max_rules]
    batches = [
        selected[index : index + batch_size]
        for index in range(0, len(selected), batch_size)
    ]

    rules: list[dict[str, Any]] = []
    llm_calls: list[dict[str, Any]] = []
    if use_llm and batches:
        provider = LLMProvider(workspace=workspace)
        rules, llm_calls = process_rule_batches(batches, provider)

    validated_count = sum(
        1 for rule in rules if rule["state"] == "validated"
    )
    remainder = len(candidates) - len(selected) if use_llm else len(candidates)
    result = {
        "schema_version": "0.1.0",
        "object_type": "NotesRuleSet",
        "task": NOTES_RULE_TASK,
        "status": (
            "not_requested"
            if not use_llm
            else (
                "no_candidates"
                if not batches
                else ("completed" if validated_count else "failed")
            )
        ),
        "note_item_total": len(note_items),
        "total_candidates": len(candidates),
        "processed_count": len(selected) if use_llm else 0,
        "unprocessed_remainder": remainder,
        "bounded_note": (
            "全量处理：全部候选条款均已做LLM结构化，无未处理余量。"
            if use_llm and remainder == 0
            else (
                "有界实现：仅按优先级处理前"
                f"{len(selected) if use_llm else 0}条候选条款，"
                f"其余{remainder}条未做LLM结构化。"
            )
        ),
        "batch_size": batch_size,
        "sampling": "single",
        "llm_call_count": len(llm_calls),
        "llm_calls": llm_calls,
        "rule_count": len(rules),
        "validated_rule_count": validated_count,
        "rules": rules,
    }
    enrich_notes_rules(result, document_index)
    write_json(knowledge_path / NOTES_RULES_FILENAME, result)
    return result


def process_rule_batches(
    batches: Sequence[Sequence[Mapping[str, Any]]],
    provider: LLMProvider,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """并行调用 LLM 结构化条款（单次采样），返回 (rules, llm_calls)。"""

    runner = LLMTaskRunner(provider, task=NOTES_RULE_TASK, sampling_attempts=1)
    task_batches = [
        TaskBatch(index=batch_index, items=tuple(batch), prompt=_build_prompt(batch, batch_index))
        for batch_index, batch in enumerate(batches)
    ]
    rules: list[dict[str, Any]] = []
    llm_calls: list[dict[str, Any]] = []
    for outcome in runner.run(task_batches):
        if not outcome.ok:
            llm_calls.append(runner.call_record(outcome))
            continue
        batch_rules = _validated_rules(
            outcome.decoded(),
            batch=outcome.batch.items,
        )
        rules.extend(batch_rules)
        llm_calls.append(
            runner.call_record(
                outcome,
                item_count=len(outcome.batch.items),
                rule_count=len(batch_rules),
            )
        )
    return rules, llm_calls


def _filter_candidates(
    note_items: Sequence[Mapping[str, Any]],
    *,
    document_index: DocumentSourceIndex | None = None,
) -> list[dict[str, Any]]:
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for index, record in enumerate(note_items):
        drawing_number = str(
            (record.get("document_context") or {}).get("drawing_number") or ""
        )
        if not drawing_number.upper().startswith("N"):
            continue
        text = normalise_text(str(record.get("original_text") or ""))
        if not text or len(text) > MAX_TEXT_LENGTH:
            continue
        if not SCOPE_KEYWORD_RE.search(text):
            continue
        if not VALUE_TOKEN_RE.search(text):
            continue
        evidence_refs = note_item_evidence_refs(record, document_index)
        if not evidence_refs:
            continue
        score = len(STRONG_KEYWORD_RE.findall(text))
        scored.append(
            (
                -score,
                index,
                {
                    "rule_id": str(record.get("observation_id") or ""),
                    "drawing_number": drawing_number,
                    "text": text,
                    "applicability_scope_raw": record.get(
                        "applicability_scope_raw"
                    ),
                    "evidence_refs": evidence_refs,
                },
            )
        )
    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]


def _build_prompt(
    batch: Sequence[Mapping[str, Any]],
    batch_index: int,
) -> str:
    prompt_input = {
        "task": NOTES_RULE_TASK,
        "batch": batch_index,
        "instructions": [
            "输入是结构设计总说明中带适用范围语义的条款原文。",
            "为每条能构成设计规则的条款输出一个 proposal：field=该条款的 rule_id，",
            "value_json 为 JSON 编码字符串：",
            "{\"scope_text\": \"适用范围原文片段\", \"subject\": \"约束对象（如 混凝土保护层/箍筋/后浇带）\", "
            "\"requirement\": \"要求的一句话概括\", \"value_text\": \"关键数值或等级的原文片段\", "
            "\"applicability\": \"适用性表达（如 全楼/本工程所有构件/除注明外/仅地下部分）\"}。",
            "value_text 必须是条款原文的逐字片段（可含单位），没有关键数值/等级时置null。",
            "不构成规则的条款（纯叙述、目录、规范名录）输出 value_json=\"{\\\"state\\\": \\\"skip\\\"}\"。",
            "evidence_refs 只能取自该条款的 evidence_refs，不得跨条款引用。",
            "只使用提供的条款文字，不得引入外部知识。",
        ],
        "items": [
            {
                "rule_id": item["rule_id"],
                "drawing_number": item["drawing_number"],
                "applicability_scope_raw": item.get("applicability_scope_raw"),
                "text": item["text"],
                "evidence_refs": item["evidence_refs"],
            }
            for item in batch
        ],
        "unknown_policy": "不确定的字段置null，不得编造条款中不存在的数值或范围。",
    }
    return build_prompt_envelope("条款结构化", prompt_input)


def _validated_rules(
    data: Any,
    *,
    batch: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {str(item["rule_id"]): item for item in batch}
    return _rules_from_proposals(data, by_id)


_NUMERIC_TOKEN_RE = re.compile(r"[A-Za-z0-9.]*\d[A-Za-z0-9.]*")
_FORBID_POLARITY_RE = re.compile(r"不得|严禁|禁止|不应|不可以")
_REQUIRE_POLARITY_RE = re.compile(r"均为|均应|均采用|必须|应采用")


def _polarity_conflicts(field: str, source: str) -> bool:
    """转述可以换说法，但不能把「均为」改成「严禁」。"""

    source_forbid = bool(_FORBID_POLARITY_RE.search(source))
    source_require = bool(_REQUIRE_POLARITY_RE.search(source))
    field_forbid = bool(_FORBID_POLARITY_RE.search(field))
    field_require = bool(_REQUIRE_POLARITY_RE.search(field))
    if field_forbid and source_require and not source_forbid:
        return True
    if field_require and source_forbid and not field_forbid:
        return True
    return False


def _unsupported_numbers(
    value: str, source_texts: Sequence[str]
) -> list[str]:
    """归纳性字段的数值防伪：含数字的 token 必须逐字见于原文。"""

    forged: list[str] = []
    for token in _NUMERIC_TOKEN_RE.findall(compact_text(value)):
        token = token.strip(".")
        if not token:
            continue
        if not text_supported_by_texts(token, source_texts):
            if token not in forged:
                forged.append(token)
    return forged


def _rules_from_proposals(
    data: Any, by_id: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    if not isinstance(data, Mapping):
        return rules
    for proposal in data.get("proposals") or []:
        if not isinstance(proposal, Mapping):
            continue
        rule_id = str(proposal.get("field") or "")
        source = by_id.get(rule_id)
        if source is None:
            continue
        value = proposal.get("value")
        if not isinstance(value, Mapping) or value.get("state") == "skip":
            continue
        refs = closed_evidence_refs(
            proposal.get("evidence_refs"),
            set(source["evidence_refs"]),
        )
        if not refs:
            continue
        value_text = value.get("value_text")
        state = "validated"
        validation_reason = None
        source_texts = [source["text"]]
        scope_text = value.get("scope_text")
        if scope_text not in (None, "") and not text_supported_by_texts(
            str(scope_text), source_texts
        ):
            state = "unresolved"
            validation_reason = "scope_text_not_found_verbatim_in_source_note"
        if state == "validated" and value_text not in (None, ""):
            if not text_supported_by_texts(str(value_text), source_texts):
                state = "unresolved"
                validation_reason = (
                    "value_text_not_found_verbatim_in_source_note"
                )
        # subject/requirement/applicability 是归纳性描述字段，允许转述；
        # 防伪只卡数字——字段里出现的每个数值必须能在原文逐字找到。
        for field_name in ("subject", "requirement", "applicability"):
            field_value = value.get(field_name)
            if state != "validated" or field_value in (None, ""):
                continue
            forged = _unsupported_numbers(str(field_value), source_texts)
            if forged:
                state = "unresolved"
                validation_reason = (
                    f"{field_name}_contains_numbers_not_in_source_note:"
                    + ",".join(forged)
                )
            elif _polarity_conflicts(str(field_value), source_texts[0]):
                state = "unresolved"
                validation_reason = f"{field_name}_polarity_conflicts_with_source_note"
        rule = {
            "rule_id": rule_id,
            "drawing_number": source["drawing_number"],
            "scope_text": value.get("scope_text"),
            "subject": value.get("subject"),
            "requirement": value.get("requirement"),
            "value_text": value_text,
            "applicability": value.get("applicability"),
            "state": state,
            "source_text": source["text"],
            "evidence_refs": refs,
        }
        if validation_reason:
            rule["validation_reason"] = validation_reason
        rules.append(rule)
    return rules
