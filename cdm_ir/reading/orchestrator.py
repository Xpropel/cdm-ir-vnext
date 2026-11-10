"""读图协奏器（Reading Orchestrator）：S0–S6 阅读阶段的调度与落盘。

对应双通道架构第 3 节的人类读图协议。本模块执行文字通道的 S0 编目
（引用既有图纸目录）、S1 立基准（datums）、S2 表格结构化 + 条款提取
（schedules/notes），生成 knowledge/ 产物；S3–S6 映射到既有的
spatial/assertions/resolution/model 各层，由管线在其后阶段回填状态。
每阶段的输入、输出、状态、LLM 调用数累积为 reading_trace 并落盘
knowledge/reading_trace.json。
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Mapping

from .common import read_jsonl, write_json
from .datums import PROJECT_DATUMS_FILENAME, extract_project_datums
from .notes import NOTES_RULES_FILENAME, extract_notes_rules
from .rebar_notation import parse_pingfa_annotations, resolve_annotation_dir
from .schedules import STRUCTURED_TABLES_FILENAME, build_structured_tables


REBAR_NOTATION_DIRNAME = "rebar-notation"


PROJECT_ROOT = Path(__file__).resolve().parents[2]

READING_TRACE_FILENAME = "reading_trace.json"

DOWNSTREAM_STAGES: tuple[dict[str, str], ...] = (
    {
        "stage": "S3",
        "name": "识构件（按视图分派识别器，绑定处LLM消歧）",
        "mapped_to": "L3_L4_spatial_observations",
    },
    {
        "stage": "S4",
        "name": "查表定型（表格与平面交叉绑定）",
        "mapped_to": "L5_assertions",
    },
    {
        "stage": "S5",
        "name": "立起来（竖向链求解与参数化实体）",
        "mapped_to": "L6_building_model,L7_geometry",
    },
    {
        "stage": "S6",
        "name": "校审（完整性一致性巡检）",
        "mapped_to": "L8_context",
    },
)


def run_reading_stages(
    *,
    documents_dir: str | Path,
    knowledge_dir: str | Path,
    use_llm: bool,
    workspace: str | Path = PROJECT_ROOT,
    annotation_dir: str | Path | None = None,
) -> dict[str, Any]:
    """执行 S0–S2 文字通道阶段，写 knowledge 产物与初始 reading trace。"""

    documents_path = Path(documents_dir).expanduser().resolve()
    knowledge_path = Path(knowledge_dir).expanduser().resolve()
    knowledge_path.mkdir(parents=True, exist_ok=True)

    stages: list[dict[str, Any]] = []

    declared = [
        record
        for record in read_jsonl(documents_path / "documents.jsonl")
        if record.get("object_type") == "DeclaredSheet"
    ]
    materialized = [
        record
        for record in read_jsonl(documents_path / "documents.jsonl")
        if record.get("object_type") == "Sheet"
    ]
    gate = _sheet_reconciliation_gate(documents_path)
    gate_status = str(gate.get("status")) if gate else "unavailable"
    stages.append(
        {
            "stage": "S0",
            "name": "编目（图纸目录与阅读计划）",
            "status": (
                f"directory_gate_{gate_status}"
                if gate
                else "referenced_existing_directory"
            ),
            "inputs": [str(documents_path / "documents.jsonl")],
            "outputs": {
                "declared_sheet_count": len(declared),
                "materialized_sheet_count": len(materialized),
                "missing_declared_sheets": _missing_declared_sheets(
                    declared, materialized
                ),
                "sheet_reconciliation": dict(gate) if gate else None,
            },
            "llm_calls": 0,
        }
    )

    # S1 基准、S2 表格、S2 条款互不依赖，并行发 LLM；平法仍等表格落盘。
    print("[reading] S1/S2 datums+schedules+notes in parallel", flush=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        datums_future = pool.submit(
            extract_project_datums,
            documents_dir=documents_path,
            knowledge_dir=knowledge_path,
            use_llm=use_llm,
            workspace=workspace,
        )
        schedules_future = pool.submit(
            build_structured_tables,
            documents_dir=documents_path,
            knowledge_dir=knowledge_path,
            use_llm=use_llm,
            workspace=workspace,
        )
        notes_future = pool.submit(
            extract_notes_rules,
            documents_dir=documents_path,
            knowledge_dir=knowledge_path,
            use_llm=use_llm,
            workspace=workspace,
        )
        datums = datums_future.result()
        schedules = schedules_future.result()
        notes = notes_future.result()
    datum_llm_calls = 1 if datums["llm"].get("status") == "completed" else 0
    stages.append(
        {
            "stage": "S1",
            "name": "立基准（extract_project_datums）",
            "status": datums["status"],
            "inputs": [str(documents_path / "annotations.jsonl")],
            "outputs": {
                "artifact": PROJECT_DATUMS_FILENAME,
                "candidate_count": datums["candidate_count"],
                "resolved_fields": sorted(
                    field
                    for field, item in datums["datums"].items()
                    if item["status"] == "resolved"
                ),
                "unresolved_fields": sorted(
                    field
                    for field, item in datums["datums"].items()
                    if item["status"] != "resolved"
                ),
            },
            "llm_calls": datum_llm_calls,
        }
    )

    stages.append(
        {
            "stage": "S2",
            "name": "搭骨架（表格结构化 parse_schedule_table + 条款 extract_notes_rules）",
            "status": schedules["status"],
            "inputs": [
                str(documents_path / "tables.jsonl"),
                str(documents_path / "note_items.jsonl"),
            ],
            "outputs": {
                "artifacts": [
                    STRUCTURED_TABLES_FILENAME,
                    NOTES_RULES_FILENAME,
                ],
                "classified_tables": [
                    {
                        "table_id": item["table_id"],
                        "drawing_number": item["drawing_number"],
                        "table_kinds": item["table_kinds"],
                    }
                    for item in schedules["tables"]
                ],
                "unclassified_table_count": schedules["unclassified_count"],
                "notes_total_candidates": notes["total_candidates"],
                "notes_processed_count": notes["processed_count"],
                "notes_validated_rule_count": notes["validated_rule_count"],
            },
            "llm_calls": schedules["llm_call_count"] + notes["llm_call_count"],
        }
    )

    print("[reading] S2b pingfa", flush=True)
    rebar = parse_pingfa_annotations(
        documents_dir=documents_path,
        knowledge_dir=knowledge_path,
        output_dir=knowledge_path / REBAR_NOTATION_DIRNAME,
        use_llm=use_llm,
        workspace=workspace,
        annotation_dir=annotation_dir,
    )
    rebar_summary = rebar.get("summary") or {}
    stages.append(
        {
            "stage": "S2b",
            "name": "平法标注解读（parse_pingfa_annotation：知识卡+三道防伪）",
            "status": rebar.get("status"),
            "inputs": [
                str(
                    resolve_annotation_dir(documents_path, annotation_dir)
                    / "observations.jsonl"
                ),
                str(knowledge_path / STRUCTURED_TABLES_FILENAME),
            ],
            "outputs": {
                "artifact": f"{REBAR_NOTATION_DIRNAME}/rebar_notation.json",
                "candidate_count": rebar_summary.get("candidate_count"),
                "state_counts": rebar_summary.get("state_counts"),
                "main_chain": rebar_summary.get("main_chain"),
                "cross_table": rebar_summary.get("cross_table"),
            },
            "llm_calls": int(rebar_summary.get("llm_call_count") or 0),
        }
    )

    for downstream in DOWNSTREAM_STAGES:
        stages.append(
            {
                **downstream,
                "status": "delegated_to_downstream_layers",
                "inputs": ["knowledge/"],
                "outputs": {},
                "llm_calls": 0,
            }
        )

    trace = {
        "schema_version": "0.1.0",
        "object_type": "ReadingTrace",
        "llm_semantic_proposals_enabled": use_llm,
        "llm_call_total": sum(
            int(stage.get("llm_calls") or 0) for stage in stages
        ),
        "stages": stages,
    }
    write_json(knowledge_path / READING_TRACE_FILENAME, trace)

    summary = {
        "reading_stage_count": len(stages),
        "llm_call_total": trace["llm_call_total"],
        "llm_semantic_tasks": {
            "extract_project_datums": datums["llm"],
            "parse_schedule_table": {
                "task": "parse_schedule_table",
                "status": schedules["status"],
                "call_count": schedules["llm_call_count"],
                "classified_table_count": schedules["classified_count"],
            },
            "extract_notes_rules": {
                "task": "extract_notes_rules",
                "status": notes["status"],
                "call_count": notes["llm_call_count"],
                "validated_rule_count": notes["validated_rule_count"],
                "processed_count": notes["processed_count"],
                "total_candidates": notes["total_candidates"],
            },
            "parse_pingfa_annotation": {
                "task": "parse_pingfa_annotation",
                "status": rebar.get("status"),
                "call_count": rebar_summary.get("llm_call_count", 0),
                "candidate_count": rebar_summary.get("candidate_count", 0),
                "state_counts": rebar_summary.get("state_counts") or {},
            },
        },
        "project_datums_resolved": sorted(
            field
            for field, item in datums["datums"].items()
            if item["status"] == "resolved"
        ),
        "structured_table_kinds": sorted(
            {
                kind
                for item in schedules["tables"]
                for kind in item["table_kinds"]
            }
        ),
    }
    manifest = {
        "schema_version": "0.1.0",
        "package_type": "cdm_ir_reading_knowledge",
        "entrypoint": "cdm_ir.reading.run_reading_stages",
        "inputs": {"documents_dir": str(documents_path)},
        "artifacts": {
            "project_datums": PROJECT_DATUMS_FILENAME,
            "structured_tables": STRUCTURED_TABLES_FILENAME,
            "notes_rules": NOTES_RULES_FILENAME,
            "rebar_notation": f"{REBAR_NOTATION_DIRNAME}/rebar_notation.json",
            "reading_trace": READING_TRACE_FILENAME,
        },
        "summary": summary,
    }
    write_json(knowledge_path / "manifest.json", manifest)
    return manifest


def _missing_declared_sheets(
    declared: list[dict[str, Any]],
    materialized: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按 declared_sheet_ref 找未建链的目录行，避免图号集合差掩盖重复图号。"""

    linked = {
        str(sheet.get("declared_sheet_ref") or "")
        for sheet in materialized
        if sheet.get("declared_sheet_ref")
    }
    return [
        {
            "drawing_number": item.get("drawing_number"),
            "sequence": item.get("sequence"),
            "title": item.get("title"),
        }
        for item in declared
        if str(item.get("declared_sheet_id") or "") not in linked
    ]


def _sheet_reconciliation_gate(documents_path: Path) -> Mapping[str, Any] | None:
    """读取文档层 manifest 中 S0 目录核对闸门的结果（缺失时返回 None）。"""

    for candidate in sorted(documents_path.glob("*manifest*.json")):
        try:
            manifest = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        record = manifest.get("sheet_reconciliation")
        if isinstance(record, Mapping):
            inner = record.get("gate")
            return inner if isinstance(inner, Mapping) else record
    return None


def finalize_reading_trace(
    knowledge_dir: str | Path,
    downstream_status: Mapping[str, Mapping[str, Any]],
) -> None:
    """管线各层完成后回填 S3–S6 的实际状态并重写 reading trace。"""

    knowledge_path = Path(knowledge_dir).expanduser().resolve()
    trace_path = knowledge_path / READING_TRACE_FILENAME
    if not trace_path.is_file():
        return
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    for stage in trace.get("stages") or []:
        update = downstream_status.get(str(stage.get("stage") or ""))
        if update:
            reported = update.get("status") or update.get(
                "level_elevation_resolution_status"
            )
            failed = {
                "fail",
                "failed",
                "error",
                "unresolved",
                "provider_unavailable",
                "warn",
                "partial",
                "degraded",
                "skipped",
            }
            if isinstance(reported, str) and reported.lower() in failed:
                stage["status"] = reported
            else:
                stage["status"] = "completed_by_downstream_layers"
            stage["outputs"] = dict(update)
    write_json(trace_path, trace)
