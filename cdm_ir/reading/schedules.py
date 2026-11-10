"""通道A（文字语义通道）S2 表格结构化。

对 L2 文档图谱中的 Table/TableCell 网格做两步处理：确定性关键词分类
（层高表/桩表/柱表/混凝土强度表），再对每张目标表执行一次
``parse_schedule_table`` LLM 任务得到结构化行。护栏：结构化行中的任何
数值字段必须能在该行引用的单元格文本中逐字找到，失败的行降级为
unresolved 并保留原文。产物落盘 knowledge/structured_tables.json。
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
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
    enrich_structured_tables,
    load_document_source_index,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]

SCHEDULE_TABLE_TASK = "parse_schedule_table"
STRUCTURED_TABLES_FILENAME = "structured_tables.json"
MAX_ATTEMPTS_PER_TABLE = 2

ROW_SCHEMAS: dict[str, dict[str, Any]] = {
    "storey_table": {
        "fields": [
            "storey_label",
            "floor_elevation_m",
            "storey_height_m",
            "note",
        ],
        "numeric_fields": ("floor_elevation_m", "storey_height_m"),
        "description": (
            "结构层楼面标高表：每行一个楼层，floor_elevation_m 为该层结构楼面标高(m)，"
            "storey_height_m 为该层层高(m)，note 为该行备注（如嵌固端/基础顶/实际高度等，可空）。"
            "另外单独输出 field=storey_table:embedment_note 的 proposal，"
            "value_json 为 {\"embedment_note\": \"上部结构嵌固部位原文\"}（若表中存在）。"
        ),
    },
    "pile_schedule": {
        "fields": [
            "pile_mark",
            "pile_length_m",
            "top_elevation_1985_m",
            "top_elevation_relative_m",
            "pile_type_text",
            "count",
            "capacity_text",
            "bearing_layer",
        ],
        "numeric_fields": (
            "pile_length_m",
            "top_elevation_1985_m",
            "top_elevation_relative_m",
            "count",
        ),
        "description": (
            "桩表：每行一根桩型号。pile_length_m 桩长(m)，top_elevation_1985_m 桩顶85高程(m)，"
            "top_elevation_relative_m 桩顶相对±0.000标高(m)，count 桩数量(根)。"
            "注意：数据行中空单元格（如图例格）可能被跳过导致列号左移，"
            "请按数值语义与表头对齐，不要机械按列号对位。"
        ),
    },
    "column_schedule": {
        "fields": [
            "column_mark",
            "elevation_range_text",
            "section_text",
            "longitudinal_text",
            "stirrup_text",
        ],
        "numeric_fields": (),
        "description": (
            "柱表：每行一个标高段配筋。column_mark 柱编号（无则 null），"
            "elevation_range_text 标高范围原文（如 基础顶~8.400），section_text 截面 bxh 原文，"
            "longitudinal_text 纵筋原文（含角筋/中部筋），stirrup_text 箍筋原文。"
            "%%132/%%130 等为钢筋符号转义，保留原样。"
        ),
    },
    "concrete_grade_table": {
        "fields": [
            "member_text",
            "location_text",
            "grade_text",
            "remark_text",
        ],
        "numeric_fields": (),
        "description": (
            "混凝土强度等级表：member_text 构件，location_text 位置（可空），"
            "grade_text 强度等级原文（如 C30 / C30抗渗P8），remark_text 备注（可空）。"
            "有的行强度等级直接写在位置列，请按语义归位。"
        ),
    },
}


def build_structured_tables(
    *,
    documents_dir: str | Path,
    knowledge_dir: str | Path,
    use_llm: bool,
    workspace: str | Path = PROJECT_ROOT,
) -> dict[str, Any]:
    """分类 + LLM 结构化全部目标表格，落盘并返回结构化记录。"""

    documents_path = Path(documents_dir).expanduser().resolve()
    knowledge_path = Path(knowledge_dir).expanduser().resolve()
    document_index = load_document_source_index(documents_path)
    tables = _load_tables(documents_path, document_index=document_index)

    structured: list[dict[str, Any]] = []
    unclassified: list[dict[str, Any]] = []
    llm_call_count = 0
    provider = LLMProvider(workspace=workspace) if use_llm else None

    classified: list[tuple[dict[str, Any], list[str], dict[str, list[str]]]] = []
    for table in tables:
        kinds, basis = _classify_table(table)
        if not kinds:
            unclassified.append(
                {
                    "table_id": table["table_id"],
                    "drawing_number": table["drawing_number"],
                    "title": table["title"],
                    "table_kind": "unclassified",
                    "reason": "no_classification_keyword_match",
                }
            )
            continue
        classified.append((table, kinds, basis))

    if classified and (provider is None or len(classified) == 1):
        for table, kinds, basis in classified:
            record, calls = _parse_table(table, kinds, basis, provider)
            llm_call_count += calls
            structured.append(record)
    elif classified:
        with ThreadPoolExecutor(max_workers=min(5, len(classified))) as pool:
            futures = [
                pool.submit(_parse_table, table, kinds, basis, provider)
                for table, kinds, basis in classified
            ]
            for future in futures:
                record, calls = future.result()
                llm_call_count += calls
                structured.append(record)

    result = {
        "schema_version": "0.1.0",
        "object_type": "StructuredTableSet",
        "task": SCHEDULE_TABLE_TASK,
        "status": (
            "completed"
            if use_llm
            else "not_requested_llm_disabled"
        ),
        "documents_dir": str(documents_path),
        "table_count": len(tables),
        "classified_count": len(structured),
        "unclassified_count": len(unclassified),
        "llm_call_count": llm_call_count,
        "tables": structured,
        "unclassified": unclassified,
    }
    enrich_structured_tables(result, document_index)
    write_json(knowledge_path / STRUCTURED_TABLES_FILENAME, result)
    return result


def load_structured_tables(
    knowledge_dir: str | Path | None,
) -> dict[str, Any] | None:
    if knowledge_dir is None:
        return None
    path = Path(knowledge_dir).expanduser() / STRUCTURED_TABLES_FILENAME
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def storey_table_derived_elevations(
    structured_tables: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """从结构化层高表行确定性推导各层顶标高（floor + height）。"""

    derived: list[dict[str, Any]] = []
    for table in structured_tables.get("tables") or []:
        section = (table.get("sections") or {}).get("storey_table") or {}
        for row in section.get("rows") or []:
            if row.get("state") != "validated":
                continue
            values = row.get("values") or {}
            floor = to_number(values.get("floor_elevation_m"))
            height = to_number(values.get("storey_height_m"))
            if floor is None or height is None:
                continue
            top = round(floor + height, 6)
            derived.append(
                {
                    "kind": "storey_table_derived",
                    "table_id": table.get("table_id"),
                    "drawing_number": table.get("drawing_number"),
                    "storey_label": values.get("storey_label"),
                    "floor_elevation_m": floor,
                    "storey_height_m": height,
                    "top_elevation_m": top,
                    "formula": (
                        f"{_format_number(floor)} + {_format_number(height)}"
                        f" = {_format_number(top)}"
                    ),
                    "cells": list(row.get("cells") or []),
                    "evidence_refs": list(row.get("evidence_refs") or []),
                }
            )
    return derived


def pile_schedule_top_elevations(
    structured_tables: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """收集结构化桩表中逐字可查的桩顶相对标高。"""

    findings: list[dict[str, Any]] = []
    for table in structured_tables.get("tables") or []:
        section = (table.get("sections") or {}).get("pile_schedule") or {}
        for row in section.get("rows") or []:
            if row.get("state") != "validated":
                continue
            values = row.get("values") or {}
            top = to_number(values.get("top_elevation_relative_m"))
            if top is None:
                continue
            findings.append(
                {
                    "kind": "schedule_value",
                    "table_id": table.get("table_id"),
                    "drawing_number": table.get("drawing_number"),
                    "pile_mark": values.get("pile_mark"),
                    "top_elevation_relative_m": top,
                    "pile_length_m": to_number(values.get("pile_length_m")),
                    "row_text": str(row.get("source_text") or ""),
                    "evidence_refs": list(row.get("evidence_refs") or []),
                }
            )
    return findings


def _format_number(value: float) -> str:
    text = f"{value:.3f}"
    return text


def _load_tables(
    documents_path: Path,
    *,
    document_index: DocumentSourceIndex | None = None,
) -> list[dict[str, Any]]:
    sheet_map = sheet_numbers(documents_path)
    tables: dict[str, dict[str, Any]] = {}
    cells: dict[str, list[dict[str, Any]]] = {}
    for record in read_jsonl(documents_path / "tables.jsonl"):
        if record.get("object_type") == "Table":
            table_id = str(record.get("table_id") or "")
            tables[table_id] = {
                "table_id": table_id,
                "drawing_number": sheet_map.get(
                    str(record.get("sheet_ref") or ""),
                    "unknown",
                ),
                "title": normalise_text(str(record.get("title") or "")),
                "row_count": record.get("row_count"),
                "column_count": record.get("column_count"),
            }
        elif record.get("object_type") == "TableCell":
            cells.setdefault(str(record.get("table_ref") or ""), []).append(
                record
            )
    result: list[dict[str, Any]] = []
    for table_id, table in tables.items():
        table_cells = sorted(
            cells.get(table_id, []),
            key=lambda cell: (
                int(cell.get("row_index") or 0),
                int(cell.get("column_index") or 0),
            ),
        )
        grid = [
            {
                "cell_ref": (
                    f"r{int(cell.get('row_index') or 0)}"
                    f"c{int(cell.get('column_index') or 0)}"
                ),
                "row": int(cell.get("row_index") or 0),
                "col": int(cell.get("column_index") or 0),
                "text": normalise_text(str(cell.get("text") or "")),
                "evidence_refs": source_record_refs(
                    cell.get("source_refs"),
                    revision=None if document_index is None else document_index.revision,
                    document_index=document_index,
                ),
            }
            for cell in table_cells
        ]
        result.append({**table, "grid": grid, "cell_count": len(grid)})
    result.sort(key=lambda item: (item["drawing_number"], item["table_id"]))
    return result


def _classify_table(
    table: Mapping[str, Any],
) -> tuple[list[str], dict[str, list[str]]]:
    compact_cells = [compact_text(cell["text"]) for cell in table["grid"]]
    compact_title = compact_text(str(table.get("title") or ""))
    joined = "|".join(compact_cells)

    kinds: list[str] = []
    basis: dict[str, list[str]] = {}
    if (
        "层高" in joined
        and ("标高" in joined or "楼面" in joined)
        and "结构层" in joined
    ):
        kinds.append("storey_table")
        basis["storey_table"] = ["结构层", "层高"]
    elif "标高(m)" in joined and "层高(m)" in joined:
        kinds.append("storey_table")
        basis["storey_table"] = ["标高(m)", "层高(m)"]
    if "桩长" in joined and "桩顶" in joined:
        kinds.append("pile_schedule")
        basis["pile_schedule"] = ["桩长", "桩顶"]
    if "全部纵筋" in joined or "框架柱配筋" in compact_title:
        kinds.append("column_schedule")
        basis["column_schedule"] = (
            ["全部纵筋"] if "全部纵筋" in joined else ["框架柱配筋"]
        )
    if "混凝土强度等级" in compact_cells and "构件" in compact_cells:
        kinds.append("concrete_grade_table")
        basis["concrete_grade_table"] = ["混凝土强度等级", "构件"]
    return kinds, basis


def _parse_table(
    table: Mapping[str, Any],
    kinds: Sequence[str],
    basis: Mapping[str, list[str]],
    provider: LLMProvider | None,
) -> tuple[dict[str, Any], int]:
    record: dict[str, Any] = {
        "table_id": table["table_id"],
        "drawing_number": table["drawing_number"],
        "title": table["title"],
        "table_kinds": list(kinds),
        "classification_basis": {k: list(v) for k, v in basis.items()},
        "cell_count": table["cell_count"],
        "sections": {},
        "llm": {"task": SCHEDULE_TABLE_TASK, "status": "not_requested"},
    }
    if provider is None:
        return record, 0

    cell_index = {cell["cell_ref"]: cell for cell in table["grid"]}
    runner = LLMTaskRunner(provider, task=SCHEDULE_TABLE_TASK)
    batch = TaskBatch(
        index=0,
        items=tuple(table["grid"]),
        prompt=_build_prompt(table, kinds),
    )
    attempts = 0
    model = None
    last_error: str | None = None
    sections: dict[str, Any] = {}
    for outcome in runner.retry_samples(
        batch, max_attempts=MAX_ATTEMPTS_PER_TABLE
    ):
        attempts += 1
        if not outcome.ok:
            last_error = outcome.error
            continue
        model = outcome.model
        sections = _validated_sections(
            outcome.decoded(),
            kinds=kinds,
            cell_index=cell_index,
        )
        if all(
            any(
                row.get("state") == "validated"
                for row in (sections.get(kind) or {}).get("rows") or []
            )
            for kind in kinds
        ):
            break
    record["sections"] = sections
    has_validated = any(
        row.get("state") == "validated"
        for section in sections.values()
        for row in (section.get("rows") or [])
    )
    record["llm"] = {
        "task": SCHEDULE_TABLE_TASK,
        "status": (
            "completed"
            if has_validated
            else ("failed" if sections else "provider_unavailable")
        ),
        "model": model,
        "attempts": attempts,
        "error": last_error if not sections else None,
    }
    return record, attempts


def _build_prompt(
    table: Mapping[str, Any],
    kinds: Sequence[str],
) -> str:
    prompt_input = {
        "task": SCHEDULE_TABLE_TASK,
        "instructions": [
            "输入是一张图纸表格的网格单元（cell_ref 形如 r行c列），已按行列排好。",
            "请把表格内容结构化为目标类型的行记录。同一张表可能混排多个目标类型的分区，"
            "请按各分区表头分别结构化。",
            "输出 proposals：每个结构化行一个 proposal，field 形如 \"<类型>:row:<序号>\"（序号从0起），",
            "value_json 为 JSON 编码字符串，内容为该行的字段对象；缺失/为空的字段用 null。",
            "evidence_refs 必须是该行取值来源单元格的 cell_ref 列表（如 [\"r10c0\",\"r10c1\"]），"
            "不得引用不存在的 cell_ref。",
            "所有数值字段的数值必须能在所引用单元格文本中逐字找到，绝不允许推算或补全数值。",
            "纯表头行、说明行不要输出为数据行。无法判断的行不要猜测，直接跳过。",
        ],
        "table": {
            "table_id": table["table_id"],
            "drawing_number": table["drawing_number"],
            "title": table["title"],
            "target_types": {
                kind: ROW_SCHEMAS[kind]["description"] for kind in kinds
            },
            "row_fields": {
                kind: ROW_SCHEMAS[kind]["fields"] for kind in kinds
            },
            "grid": [
                {
                    "cell_ref": cell["cell_ref"],
                    "row": cell["row"],
                    "col": cell["col"],
                    "text": cell["text"],
                }
                for cell in table["grid"]
            ],
        },
        "unknown_policy": "证据不足时省略该行或字段置null，不得编造表中不存在的内容。",
    }
    return build_prompt_envelope("表格结构化", prompt_input)


# 表格一行的复合文本字段（如承载力"1480KN；740KN"）常由多个单元格
# 拼接而成。防伪按分隔符切段：每段都必须逐字见于所引用单元格。
_TEXT_SEGMENT_SPLIT_RE = re.compile(r"[；;、，,/｜|]+")


def _text_segments_supported(
    value: str, cell_texts: Sequence[str]
) -> bool:
    segments = [
        segment.strip()
        for segment in _TEXT_SEGMENT_SPLIT_RE.split(value)
        if segment.strip()
    ]
    if not segments:
        return text_supported_by_texts(value, cell_texts)
    return all(
        text_supported_by_texts(segment, cell_texts) for segment in segments
    )


def _validated_sections(
    data: Any,
    *,
    kinds: Sequence[str],
    cell_index: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    sections: dict[str, Any] = {
        kind: {"rows": []} for kind in kinds
    }
    if not isinstance(data, Mapping):
        return sections
    for proposal in data.get("proposals") or []:
        if not isinstance(proposal, Mapping):
            continue
        field = str(proposal.get("field") or "")
        kind = field.split(":", 1)[0]
        if kind not in sections:
            continue
        cell_refs = closed_evidence_refs(
            proposal.get("evidence_refs"), cell_index
        )
        cells = [cell_index[ref] for ref in cell_refs]
        cell_texts = [str(cell["text"]) for cell in cells]
        evidence_refs: list[str] = []
        for cell in cells:
            for ref in cell["evidence_refs"]:
                if ref not in evidence_refs:
                    evidence_refs.append(ref)
        value = proposal.get("value")
        if field.endswith(":embedment_note") and kind == "storey_table":
            note = (
                value.get("embedment_note")
                if isinstance(value, Mapping)
                else None
            )
            if note and cell_texts:
                sections[kind]["embedment_note"] = {
                    "text": str(note),
                    "state": (
                        "validated"
                        if any(
                            compact_text(str(note)) in compact_text(text)
                            for text in cell_texts
                        )
                        else "unresolved"
                    ),
                    "cells": cell_refs,
                    "evidence_refs": evidence_refs,
                }
            continue
        if not isinstance(value, Mapping):
            continue
        numeric_fields = ROW_SCHEMAS[kind]["numeric_fields"]
        failures: list[str] = []
        values: dict[str, Any] = {}
        for name in ROW_SCHEMAS[kind]["fields"]:
            values[name] = value.get(name)
        for name in ROW_SCHEMAS[kind]["fields"]:
            raw = values.get(name)
            if raw in (None, ""):
                continue
            if name in numeric_fields:
                number = to_number(raw)
                if number is None or not number_supported_by_texts(
                    number,
                    cell_texts,
                ):
                    failures.append(name)
            elif not _text_segments_supported(str(raw), cell_texts):
                failures.append(name)
        all_null = all(values.get(name) in (None, "") for name in ROW_SCHEMAS[kind]["fields"])
        if all_null:
            failures.append("<row>")
        state = "validated" if cell_refs and not failures else "unresolved"
        row: dict[str, Any] = {
            "field": field,
            "state": state,
            "values": values,
            "cells": cell_refs,
            "evidence_refs": evidence_refs,
            "source_text": " | ".join(cell_texts),
        }
        if all_null:
            row["validation"] = {"reason": "all_fields_null"}
        elif failures:
            numeric_failures = [name for name in failures if name in numeric_fields]
            row["validation"] = {
                "failed_fields": [name for name in failures if name != "<row>"],
                "failed_numeric_fields": numeric_failures,
                "reason": "value_not_found_verbatim_in_cited_cells",
            }
        if not cell_refs:
            row["validation"] = {
                "reason": "no_valid_cell_refs_cited",
            }
        sections[kind]["rows"].append(row)
    return sections
