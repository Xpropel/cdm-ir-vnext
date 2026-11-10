"""通道A（文字语义通道）S1 立基准：extract_project_datums。

候选收集范围（2026-08-14 共识补漏）：结构设计总说明（general_notes
图纸）的标注文字 + 全部表格表头单元格（source_kind=table_header，
覆盖如 F01 桩表表头"桩顶85高程(m)"）+ F/W 系列图纸的标注文字。
确定性收集候选句后用一次 LLM 调用提取工程基准（±0.000 对应绝对高程、
高程系统、设计使用年限、安全等级、抗震设防烈度、结构类型等）。护栏：
数值必须逐字出现在被引用证据文本中，文本结论必须是证据文本的子串。
产物落盘 knowledge/project_datums.json。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.llm import LLMProvider
from cdm_ir.llm.task_runner import (
    LLMTaskRunner,
    TaskBatch,
    build_prompt_envelope,
    closed_evidence_refs,
)

from .common import (
    digest,
    normalise_text,
    number_supported_by_texts,
    read_jsonl,
    sheet_numbers,
    source_record_refs,
    text_supported_by_texts,
    to_number,
    write_json,
)
from .entity_refs import (
    DocumentSourceIndex,
    enrich_project_datums,
    load_document_source_index,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]

PROJECT_DATUM_TASK = "extract_project_datums"
PROJECT_DATUMS_FILENAME = "project_datums.json"

DATUM_KEYWORD_RE = re.compile(
    r"±0\.000|绝对标高|绝对高程|85高程|1985|黄海|吴淞|高程系统|"
    r"使用年限|工作年限|安全等级|抗震设防|设防烈度|设防类别|烈度|抗震等级|"
    r"结构类型|结构体系|框架结构|基础形式|嵌固"
)
GENERAL_NOTES_CATEGORIES = {"general_notes", "notes_and_directory"}
# 补漏扩展：F（基础）/W（上部结构）系列图纸的标注也纳入候选收集。
EXTRA_ANNOTATION_SHEET_PREFIXES = ("F", "W")
MAX_CANDIDATE_TEXT_LENGTH = 300
MAX_CANDIDATES = 80

DATUM_FIELDS: dict[str, dict[str, Any]] = {
    "zero_datum_absolute_elevation_m": {
        "kind": "number",
        "unit": "m",
        "description": "±0.000 标高对应的绝对高程数值（米）",
    },
    "elevation_system": {
        "kind": "text",
        "unit": None,
        "description": "高程系统名称原文（如 1985国家高程基准/85高程/黄海高程），证据未说明则unknown",
    },
    "design_working_life_years": {
        "kind": "number",
        "unit": "year",
        "description": "设计工作年限/设计使用年限（年）",
    },
    "safety_grade": {
        "kind": "text",
        "unit": None,
        "description": "建筑结构安全等级原文（如 二级）",
    },
    "seismic_precautionary_intensity": {
        "kind": "number",
        "unit": "度",
        "description": "抗震设防烈度（度）",
    },
    "seismic_grade": {
        "kind": "text",
        "unit": None,
        "description": "抗震等级原文（如 三级）",
    },
    "structure_type": {
        "kind": "text",
        "unit": None,
        "description": "结构类型原文（如 框架结构）",
    },
    "foundation_type": {
        "kind": "text",
        "unit": None,
        "description": "基础形式原文（如 桩基+承台）",
    },
    "embedment_position": {
        "kind": "text",
        "unit": None,
        "description": "上部结构嵌固部位原文（如 基础顶）",
    },
}


def extract_project_datums(
    *,
    documents_dir: str | Path,
    knowledge_dir: str | Path,
    use_llm: bool,
    workspace: str | Path = PROJECT_ROOT,
) -> dict[str, Any]:
    """收集基准候选句并用一次 LLM 调用提取工程基准，落盘并返回。"""

    documents_path = Path(documents_dir).expanduser().resolve()
    knowledge_path = Path(knowledge_dir).expanduser().resolve()
    document_index = load_document_source_index(documents_path)
    candidates = _collect_candidates(documents_path, document_index=document_index)

    unresolved = {
        field: {
            "status": "unresolved_no_llm_proposal",
            "value": None,
            "unit": spec["unit"],
            "evidence_refs": [],
        }
        for field, spec in DATUM_FIELDS.items()
    }
    llm_meta: dict[str, Any] = {
        "task": PROJECT_DATUM_TASK,
        "status": "not_requested",
    }
    datums = unresolved

    if use_llm and candidates:
        runner = LLMTaskRunner(
            LLMProvider(workspace=workspace),
            task=PROJECT_DATUM_TASK,
        )
        outcome = runner.run_single(
            TaskBatch(
                index=0,
                items=tuple(candidates),
                prompt=_build_prompt(candidates),
            )
        )
        if not outcome.ok:
            llm_meta = {
                "task": PROJECT_DATUM_TASK,
                "status": "provider_unavailable",
                "error": outcome.error,
            }
        else:
            datums = _validated_datums(
                outcome.decoded(),
                candidates=candidates,
                fallback=unresolved,
            )
            llm_meta = {
                "task": PROJECT_DATUM_TASK,
                "status": "completed",
                "model": outcome.model,
                "reasoning_effort": outcome.reasoning_effort,
                "attempts": 1,
                "resolved_field_count": sum(
                    1
                    for item in datums.values()
                    if item["status"] == "resolved"
                ),
            }
    elif use_llm:
        llm_meta = {
            "task": PROJECT_DATUM_TASK,
            "status": "no_candidate_evidence",
        }

    result = {
        "schema_version": "0.1.0",
        "object_type": "ProjectDatums",
        "task": PROJECT_DATUM_TASK,
        "status": llm_meta["status"],
        "datums": datums,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "llm": llm_meta,
    }
    enrich_project_datums(result, document_index)
    write_json(knowledge_path / PROJECT_DATUMS_FILENAME, result)
    return result


def load_project_datums(
    knowledge_dir: str | Path | None,
) -> dict[str, Any] | None:
    if knowledge_dir is None:
        return None
    path = Path(knowledge_dir).expanduser() / PROJECT_DATUMS_FILENAME
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _collect_candidates(
    documents_path: Path,
    *,
    document_index: DocumentSourceIndex | None = None,
) -> list[dict[str, Any]]:
    sheet_map = sheet_numbers(documents_path)
    notes_sheets = {
        str(record.get("drawing_number") or "")
        for record in read_jsonl(documents_path / "sheet_contexts.jsonl")
        if record.get("object_type") == "SheetContext"
        and str(record.get("sheet_category") or "") in GENERAL_NOTES_CATEGORIES
    }
    seen: dict[str, dict[str, Any]] = {}

    def _add(
        drawing_number: str,
        text: str,
        evidence_refs: list[str],
        source_kind: str,
    ) -> None:
        if not text or len(text) > MAX_CANDIDATE_TEXT_LENGTH:
            return
        if not DATUM_KEYWORD_RE.search(text):
            return
        if not evidence_refs:
            return
        key = text + "|" + drawing_number
        if key in seen:
            for ref in evidence_refs:
                if ref not in seen[key]["evidence_refs"]:
                    seen[key]["evidence_refs"].append(ref)
            return
        seen[key] = {
            "candidate_id": "project-datum-candidate:" + digest(key),
            "drawing_number": drawing_number,
            "source_kind": source_kind,
            "text": text,
            "evidence_refs": list(evidence_refs),
        }

    for record in read_jsonl(documents_path / "annotations.jsonl"):
        drawing_number = sheet_map.get(str(record.get("sheet_ref") or ""), "")
        in_notes = not notes_sheets or drawing_number in notes_sheets
        in_extra = drawing_number.upper().startswith(
            EXTRA_ANNOTATION_SHEET_PREFIXES
        )
        if not in_notes and not in_extra:
            continue
        _add(
            drawing_number,
            normalise_text(str(record.get("text") or "")),
            source_record_refs(
                record.get("source_refs"),
                revision=None if document_index is None else document_index.revision,
                document_index=document_index,
            ),
            "annotation",
        )

    # 全部表格表头单元格：基准术语常出现在表头（如 F01 桩表"桩顶85高程(m)"）。
    table_sheets: dict[str, str] = {}
    table_cells: list[dict[str, Any]] = []
    for record in read_jsonl(documents_path / "tables.jsonl"):
        if record.get("object_type") == "Table":
            table_sheets[str(record.get("table_id") or "")] = sheet_map.get(
                str(record.get("sheet_ref") or ""),
                "",
            )
        elif record.get("object_type") == "TableCell":
            table_cells.append(record)
    for record in table_cells:
        _add(
            table_sheets.get(str(record.get("table_ref") or ""), ""),
            normalise_text(str(record.get("text") or "")),
            source_record_refs(
                record.get("source_refs"),
                revision=None if document_index is None else document_index.revision,
                document_index=document_index,
            ),
            "table_header",
        )

    ordered = sorted(
        seen.values(),
        key=lambda item: (str(item["drawing_number"]), str(item["text"])),
    )
    return ordered[:MAX_CANDIDATES]


def _build_prompt(candidates: list[dict[str, Any]]) -> str:
    prompt_input = {
        "task": PROJECT_DATUM_TASK,
        "instructions": [
            "本任务模拟结构工程师通读结构设计总说明、建立工程基准的动作。",
            "只使用 evidence 中提供的文字，不得引入外部知识或补充缺失设计信息。",
            "为 fields 中每个字段输出一个 proposal：field=字段名，",
            "value_json 为 JSON 编码字符串：可解时 {\"value\": 数值或原文文本, \"reason\": \"一句话依据\"}，",
            "证据不足时 {\"state\": \"unknown\"}。",
            "数值字段的数值必须能在所引用证据文本中逐字找到；"
            "文本字段的结论必须是所引用证据文本的原文片段，不得改写。",
            "evidence_refs 只能取自所引用候选证据的 evidence_refs。",
        ],
        "fields": {
            field: spec["description"] for field, spec in DATUM_FIELDS.items()
        },
        "evidence": candidates,
        "unknown_policy": "宁可返回unknown，也不得编造说明中不存在的基准信息。",
    }
    return build_prompt_envelope("工程基准提取", prompt_input)


def _validated_datums(
    data: Any,
    *,
    candidates: list[dict[str, Any]],
    fallback: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    results = {field: dict(item) for field, item in fallback.items()}
    if not isinstance(data, Mapping):
        return results
    evidence_texts: dict[str, list[str]] = {}
    for candidate in candidates:
        for ref in candidate["evidence_refs"]:
            evidence_texts.setdefault(str(ref), []).append(
                str(candidate["text"])
            )
    for proposal in data.get("proposals") or []:
        if not isinstance(proposal, Mapping):
            continue
        field = str(proposal.get("field") or "")
        if field not in results:
            continue
        value = proposal.get("value")
        refs = closed_evidence_refs(
            proposal.get("evidence_refs"), evidence_texts
        )
        reason = (
            value.get("reason") if isinstance(value, Mapping) else None
        ) or proposal.get("reason")
        if not isinstance(value, Mapping) or "value" not in value:
            results[field].update(
                {"status": "unknown", "reason": reason, "evidence_refs": refs}
            )
            continue
        if str(value.get("state") or "").strip().lower() == "unknown":
            results[field].update(
                {
                    "status": "unknown",
                    "reason": reason or "proposal_state_unknown",
                    "evidence_refs": refs,
                }
            )
            continue
        raw = value.get("value")
        texts = [
            text for ref in refs for text in evidence_texts.get(ref, ())
        ]
        spec = DATUM_FIELDS[field]
        if not refs or raw in (None, ""):
            results[field].update(
                {
                    "status": "unknown",
                    "reason": "proposal_missing_value_or_evidence",
                    "evidence_refs": refs,
                }
            )
            continue
        if spec["kind"] == "number":
            number = to_number(raw)
            if number is None or not number_supported_by_texts(number, texts):
                results[field].update(
                    {
                        "status": "rejected_number_not_in_cited_evidence",
                        "reason": reason,
                        "raw_value": raw,
                        "evidence_refs": refs,
                    }
                )
                continue
            resolved_value: Any = number
        else:
            if not text_supported_by_texts(str(raw), texts):
                results[field].update(
                    {
                        "status": "rejected_text_not_in_cited_evidence",
                        "reason": reason,
                        "raw_value": raw,
                        "evidence_refs": refs,
                    }
                )
                continue
            resolved_value = normalise_text(str(raw))
        results[field].update(
            {
                "status": "resolved",
                "value": resolved_value,
                "unit": spec["unit"],
                "origin": "document_evidence_llm_proposal",
                "evidence_refs": refs,
                "reason": reason,
            }
        )
    return results
