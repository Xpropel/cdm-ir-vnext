"""Resolve numeric elevations for semantic Levels from document evidence.

实现住 ``cdm_ir.extractors.common``；``observations.levels`` 再导出。

The collector mirrors how a structural engineer reads a drawing set: the
DrawingDirectory fixes the sheet order, the general-notes sheets are read
first because they define project datums (for example the absolute elevation
of ±0.000), then schedule tables (storey table, column schedule) and finally
the in-plan annotations.  Every candidate keeps its sheet role, reading phase,
and source-record evidence references so the downstream LLM proposal and the
L5 assertion both stay evidence-bound.

双通道架构 v2（通道A S2 接入点）：当管线提供 knowledge 目录时，本模块
额外合并读图协奏器产出的结构化表格先验——结构层楼面标高表的确定性
推导候选（kind=storey_table_derived，楼面标高+层高的算式）与桩表逐字
数值候选（kind=schedule_value）。数值防伪校验相应放宽为「逐字出现于
被引用证据文本 OR 等于某 derived 候选的推导值」。knowledge 缺失时行为
与既有实现完全一致。

桩顶语义 Level（2026-08-14 共识落地，2026-08-15 分号补齐）：
结构化桩表行给出 top_elevation_relative_m 时，``ensure_pile_top_levels``
生成桩顶 Level（level_kind=pile_top_datum，证据链指向桩表单元格）：
唯一桩顶 → 一条 ``桩顶``；多值按桩号分设 ``桩顶ZH1`` / ``桩顶ZH2``，
不再因多值而写成 available_but_no_level_record。标高由
``resolve_level_elevations`` 的确定性通路落定
（origin=schedule_structured_value，不经 LLM）。
平面无逐桩编号时仍不把表行派到桩实例。
管线接线：在 observations/builder.py 计算 unresolved_levels 之前调用
``ensure_pile_top_levels(spatial_objects, knowledge_dir)``。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.llm import LLMProvider, LLMProviderError, LLMRequest
from cdm_ir.llm.proposals import (
    SEMANTIC_PROPOSAL_OUTPUT_SCHEMA,
    decode_semantic_proposal,
)
from cdm_ir.reading.common import normalise_text, number_supported_by_texts
from cdm_ir.reading.schedules import (
    load_structured_tables,
    pile_schedule_top_elevations,
    storey_table_derived_elevations,
)
from cdm_ir.spatial import Level
from cdm_ir.extractors.common.storey_height import (
    collect_storey_height_schedule,
    schedule_derived_candidates,
    schedule_resolutions as storey_schedule_resolutions,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]

LEVEL_ELEVATION_TASK = "resolve_level_elevation"

PILE_TOP_LEVEL_NAME = "桩顶"
PILE_TOP_LEVEL_KIND = "pile_top_datum"

# Reading phases in the order a human engineer works through a structural set.
READING_PHASES: tuple[tuple[str, frozenset[str]], ...] = (
    ("design_notes_text", frozenset({"general_notes", "notes_and_directory"})),
    ("schedule_tables", frozenset({"schedule"})),
    ("plan_drawings", frozenset({"foundation_plan", "structural_plan"})),
)
DEFAULT_PHASE = "plan_drawings"
PHASE_RANK = {name: rank for rank, (name, _) in enumerate(READING_PHASES)}

ELEVATION_KEYWORD_RE = re.compile(
    r"标高|高程|嵌固|基础顶|桩顶|承台顶|梁顶|板顶|柱顶|楼面|结构层"
)
NOISE_KEYWORD_RE = re.compile(
    r"荷载|KN|kN|kPa|系数|风压|积雪|雪分布|活载|恒载|水位|太阳能"
)
SIGNED_DECIMAL_RE = re.compile(r"[-−±+＋]?\d+(?:\.\d+)?")
STRICT_DECIMAL_RE = re.compile(r"[-−±+＋]?\d+\.\d{2,3}")
MAX_CANDIDATE_TEXT_LENGTH = 200
MAX_CANDIDATES = 60
# Sampling variance mitigation: the task runs twice and a level resolves only
# when the validated attempts agree on a single value.
LLM_ATTEMPTS = 2


def resolve_level_elevations(
    *,
    levels: Sequence[Mapping[str, Any]],
    documents_dir: str | Path,
    use_llm: bool,
    workspace: str | Path = PROJECT_ROOT,
    knowledge_dir: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve numeric elevations for semantic Levels lacking a value.

    Returns ``(resolution_record, llm_call_metadata)``.  Levels stay
    unresolved unless the LLM proposal cites collected evidence and the
    proposed number literally appears in at least one cited evidence text
    (or equals the arithmetic result of a derived storey-table candidate).
    """

    level_index = {
        str(item.get("spatial_object_id") or item.get("level_id")): item
        for item in levels
    }
    if not level_index:
        return (
            _resolution_record(
                status="not_required",
                levels={},
                candidates=[],
                reading_plan=[],
            ),
            {"task": LEVEL_ELEVATION_TASK, "status": "not_required"},
        )

    document_path = Path(documents_dir).expanduser().resolve()
    reading_plan = _reading_plan(document_path)
    knowledge_candidates, knowledge_summary, schedule_resolutions = (
        _knowledge_inputs(
            knowledge_dir,
            reading_plan=reading_plan,
            levels=list(level_index.values()),
        )
    )
    storey_schedule = collect_storey_height_schedule(document_path)
    knowledge_candidates.extend(schedule_derived_candidates(storey_schedule))
    storey_resolved = storey_schedule_resolutions(
        list(level_index.values()),
        storey_schedule,
    )
    for level_id, outcome in storey_resolved.items():
        schedule_resolutions.setdefault(level_id, outcome)
    knowledge_summary = {
        **knowledge_summary,
        "storey_height_schedule_status": storey_schedule.get("status"),
        "storey_height_derived_count": len(
            storey_schedule.get("derived_elevations") or []
        ),
    }
    candidates = collect_level_elevation_candidates(
        documents_dir=document_path,
        levels=list(level_index.values()),
        reading_plan=reading_plan,
        knowledge_candidates=knowledge_candidates,
    )

    unresolved = {
        level_id: {
            "status": "unresolved_no_llm_proposal",
            "level_name": str(level.get("name") or ""),
            "elevation_m": None,
            "evidence_refs": [],
        }
        for level_id, level in level_index.items()
    }
    # 结构化桩表确定性通路：schedule 已给出逐字数值的语义 Level 不经 LLM。
    unresolved.update(
        {
            level_id: dict(outcome)
            for level_id, outcome in schedule_resolutions.items()
            if level_id in unresolved
        }
    )
    pending_index = {
        level_id: level
        for level_id, level in level_index.items()
        if level_id not in schedule_resolutions
    }

    schedule_resolved_count = sum(
        1 for item in unresolved.values() if item["status"] == "resolved"
    )
    if not use_llm:
        return (
            _resolution_record(
                status=(
                    "resolved" if schedule_resolved_count else "not_requested"
                ),
                levels=unresolved,
                candidates=candidates,
                reading_plan=reading_plan,
                knowledge=knowledge_summary,
            ),
            {
                "task": LEVEL_ELEVATION_TASK,
                "status": "not_requested",
                "proposal_origin": "deterministic",
                "schedule_resolved_count": schedule_resolved_count,
            },
        )
    if not pending_index:
        return (
            _resolution_record(
                status=(
                    "resolved" if schedule_resolved_count else "not_required"
                ),
                levels=unresolved,
                candidates=candidates,
                reading_plan=reading_plan,
                knowledge=knowledge_summary,
            ),
            {
                "task": LEVEL_ELEVATION_TASK,
                "status": "not_required_all_resolved_from_schedule",
                "proposal_origin": "deterministic",
                "schedule_resolved_count": schedule_resolved_count,
            },
        )
    if not candidates:
        return (
            _resolution_record(
                status="unknown",
                levels=unresolved,
                candidates=candidates,
                reading_plan=reading_plan,
                knowledge=knowledge_summary,
            ),
            {
                "task": LEVEL_ELEVATION_TASK,
                "status": "no_candidate_evidence",
                "proposal_origin": "deterministic",
                "schedule_resolved_count": schedule_resolved_count,
            },
        )

    prompt = _build_prompt(pending_index, candidates, reading_plan)
    provider = LLMProvider(workspace=workspace)
    attempt_results: list[dict[str, dict[str, Any]]] = []
    model = None
    reasoning_effort = None
    last_error: str | None = None
    for result in provider.complete_many(
        [
            LLMRequest(
                prompt=prompt,
                output_schema=SEMANTIC_PROPOSAL_OUTPUT_SCHEMA,
                sample_index=attempt,
            )
            for attempt in range(LLM_ATTEMPTS)
        ]
    ):
        if isinstance(result, BaseException):
            last_error = str(result)[:400]
            continue
        model = result.model
        reasoning_effort = result.reasoning_effort
        attempt_results.append(
            _validated_results(
                decode_semantic_proposal(result.data),
                level_index=pending_index,
                candidates=candidates,
                fallback=unresolved,
            )
        )
    if not attempt_results:
        return (
            _resolution_record(
                status="provider_unavailable",
                levels=unresolved,
                candidates=candidates,
                reading_plan=reading_plan,
                knowledge=knowledge_summary,
            ),
            {
                "task": LEVEL_ELEVATION_TASK,
                "status": "provider_unavailable",
                "proposal_origin": "deterministic_fallback",
                "error": last_error,
            },
        )

    results = _merge_attempts(attempt_results, fallback=unresolved)
    # 确定性通路优先：schedule 落定的 Level 不受 LLM 采样结果影响。
    results.update(
        {
            level_id: dict(outcome)
            for level_id, outcome in schedule_resolutions.items()
            if level_id in results
        }
    )
    resolved_count = sum(
        1 for item in results.values() if item["status"] == "resolved"
    )
    return (
        _resolution_record(
            status="resolved" if resolved_count else "unknown",
            levels=results,
            candidates=candidates,
            reading_plan=reading_plan,
            knowledge=knowledge_summary,
        ),
        {
            "task": LEVEL_ELEVATION_TASK,
            "status": "completed",
            "proposal_origin": "llm",
            "model": model,
            "reasoning_effort": reasoning_effort,
            "attempts": len(attempt_results),
            "resolved_level_count": resolved_count,
            "schedule_resolved_count": schedule_resolved_count,
        },
    )


def _merge_attempts(
    attempt_results: Sequence[Mapping[str, dict[str, Any]]],
    *,
    fallback: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Merge validated attempts; resolve only on a single agreed value.

    A validated resolved value wins over over-cautious unknowns because the
    deterministic evidence guard already ran, but two different validated
    values are a genuine disagreement and stay ambiguous.
    """

    merged: dict[str, dict[str, Any]] = {}
    for level_id, default in fallback.items():
        resolved = [
            attempt[level_id]
            for attempt in attempt_results
            if attempt[level_id]["status"] == "resolved"
        ]
        distinct_values = sorted(
            {round(float(item["elevation_m"]), 6) for item in resolved}
        )
        if len(distinct_values) == 1 and len(resolved) >= 2:
            outcome = dict(resolved[0])
            evidence_refs = list(outcome.get("evidence_refs") or [])
            for item in resolved[1:]:
                for ref in item.get("evidence_refs") or []:
                    if ref not in evidence_refs:
                        evidence_refs.append(ref)
            outcome["evidence_refs"] = evidence_refs
            outcome["agreement"] = f"{len(resolved)}/{len(attempt_results)}"
            merged[level_id] = outcome
        elif len(distinct_values) == 1:
            merged[level_id] = {
                **dict(default),
                "status": "unknown",
                "reason": "single_validated_sample",
                "agreement": f"{len(resolved)}/{len(attempt_results)}",
            }
        elif len(distinct_values) > 1:
            merged[level_id] = {
                **dict(default),
                "status": "ambiguous_conflicting_proposals",
                "alternatives": distinct_values,
                "reason": "validated_attempts_disagree_on_value",
            }
        else:
            non_resolved = next(
                (
                    attempt[level_id]
                    for attempt in attempt_results
                    if attempt[level_id]["status"] != "resolved"
                ),
                dict(default),
            )
            merged[level_id] = dict(non_resolved)
    return merged


def apply_level_resolutions(
    spatial_objects: Sequence[dict[str, Any]],
    resolution: Mapping[str, Any],
) -> int:
    """Write resolved elevations onto Level records in place."""

    results = resolution.get("levels") or {}
    updated = 0
    for record in spatial_objects:
        if record.get("object_type") != "Level":
            continue
        level_id = str(record.get("spatial_object_id") or "")
        outcome = results.get(level_id)
        if not outcome:
            continue
        record["elevation_resolution"] = {
            "task": LEVEL_ELEVATION_TASK,
            "status": outcome["status"],
            "origin": outcome.get("origin"),
            "schedule_origin": outcome.get("schedule_origin"),
            "elevation_semantics": outcome.get("elevation_semantics"),
            "elevation_components": [
                dict(item)
                for item in (outcome.get("elevation_components") or [])
                if isinstance(item, Mapping)
            ],
            "evidence_refs": list(outcome.get("evidence_refs") or []),
            "reason": outcome.get("reason"),
        }
        if outcome["status"] != "resolved":
            continue
        value = float(outcome["elevation_m"])
        record["elevation"] = {
            "value": value,
            "unit": "m",
            "datum_kind": "drawing_relative_elevation",
        }
        if outcome.get("elevation_semantics"):
            record["elevation"]["semantics"] = outcome["elevation_semantics"]
        record["datum_kind"] = "drawing_relative_elevation"
        record["elevation_basis"] = (
            "schedule_structured_value"
            if outcome.get("origin") == "schedule_structured_value"
            else (
                "storey_height_schedule"
                if outcome.get("origin") == "storey_height_schedule"
                else "document_evidence_llm_proposal"
            )
        )
        existing_refs = list(record.get("evidence_refs") or [])
        for ref in outcome.get("evidence_refs") or []:
            if ref not in existing_refs:
                existing_refs.append(ref)
        record["evidence_refs"] = existing_refs
        updated += 1
    return updated


def ensure_pile_top_levels(
    spatial_objects: list[dict[str, Any]],
    knowledge_dir: str | Path | None,
) -> list[dict[str, Any]]:
    """结构化桩表给出桩顶标高而语义 Level 缺失时，生成桩顶 Level 记录。

    唯一桩顶标高 → 一条 ``桩顶``（既有行为）。多个桩顶按桩号分设
    ``桩顶ZH1`` / ``桩顶ZH2``，不再因多值而空过。无桩号的多值行不造
    匿名 Level。新记录不带 elevation——标高由
    ``resolve_level_elevations`` 的确定性 schedule 通路落定。
    返回新创建的记录列表（已就地追加到 ``spatial_objects``）。
    """

    structured = load_structured_tables(knowledge_dir)
    if not structured:
        return []
    findings = [
        item
        for item in pile_schedule_top_elevations(structured)
        if item.get("top_elevation_relative_m") is not None
    ]
    if not findings:
        return []

    building_id = _building_ref_from_spatial(spatial_objects)
    if not building_id:
        return []
    existing = _pile_top_level_index(spatial_objects)
    distinct_tops = {
        round(float(item["top_elevation_relative_m"]), 6) for item in findings
    }
    created: list[dict[str, Any]] = []
    if len(distinct_tops) == 1:
        if existing:
            return []
        record = _make_pile_top_level(
            building_id,
            PILE_TOP_LEVEL_NAME,
            findings,
            aliases=(PILE_TOP_LEVEL_NAME,),
        )
        spatial_objects.append(record)
        return [record]

    by_mark: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in findings:
        mark = str(item.get("pile_mark") or "").strip()
        if mark:
            by_mark[mark].append(item)
    for mark, items in sorted(by_mark.items()):
        tops = {
            round(float(item["top_elevation_relative_m"]), 6) for item in items
        }
        if len(tops) != 1:
            continue
        name = f"{PILE_TOP_LEVEL_NAME}{mark}"
        if _level_has_name(existing, name):
            continue
        record = _make_pile_top_level(
            building_id,
            name,
            items,
            aliases=(name, PILE_TOP_LEVEL_NAME, mark),
        )
        spatial_objects.append(record)
        created.append(record)
        existing[str(record.get("spatial_object_id") or record.get("level_id"))] = (
            record
        )
    return created


def _building_ref_from_spatial(
    spatial_objects: Sequence[Mapping[str, Any]],
) -> str | None:
    building_id = None
    for record in spatial_objects:
        if record.get("object_type") == "Building":
            building_id = record.get("spatial_object_id") or building_id
        elif record.get("object_type") == "Level":
            building_id = building_id or record.get("building_ref")
    return str(building_id) if building_id else None


def _pile_top_level_index(
    levels: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for record in levels:
        object_type = record.get("object_type")
        if object_type not in {None, "Level"}:
            continue
        if not _is_pile_top_level(record):
            continue
        level_id = str(record.get("spatial_object_id") or record.get("level_id") or "")
        if level_id:
            result[level_id] = record
    return result


def _is_pile_top_level(record: Mapping[str, Any]) -> bool:
    if str(record.get("level_kind") or "") == PILE_TOP_LEVEL_KIND:
        return True
    return PILE_TOP_LEVEL_NAME in " ".join(_level_names(record))


def _level_names(record: Mapping[str, Any]) -> list[str]:
    names = [str(record.get("name") or "")]
    names.extend(str(value or "") for value in (record.get("aliases") or ()))
    return [name for name in names if name]


def _level_has_name(
    levels: Mapping[str, Mapping[str, Any]],
    name: str,
) -> bool:
    return any(name in _level_names(record) for record in levels.values())


def _make_pile_top_level(
    building_id: str,
    name: str,
    findings: Sequence[Mapping[str, Any]],
    *,
    aliases: tuple[str, ...],
) -> dict[str, Any]:
    evidence_refs: list[str] = []
    table_ids: list[str] = []
    pile_marks: list[str] = []
    for item in findings:
        for ref in item.get("evidence_refs") or []:
            if ref not in evidence_refs:
                evidence_refs.append(str(ref))
        table_id = str(item.get("table_id") or "")
        if table_id and table_id not in table_ids:
            table_ids.append(table_id)
        mark = str(item.get("pile_mark") or "").strip()
        if mark and mark not in pile_marks:
            pile_marks.append(mark)
    building_key = str(building_id).removeprefix("building:")
    level_id = (
        f"level:{building_key}:"
        + _digest("|".join([PILE_TOP_LEVEL_KIND, name, *sorted(table_ids)]))
    )
    record = Level(
        level_id=level_id,
        building_ref=str(building_id),
        name=name,
        level_kind=PILE_TOP_LEVEL_KIND,
        aliases=aliases,
        elevation_value=None,
        elevation_unit=None,
        datum_kind="drawing_relative_elevation",
        evidence_refs=tuple(evidence_refs),
    ).to_record()
    record["level_origin"] = {
        "kind": "schedule_structured_value",
        "source": "pile_schedule",
        "table_ids": table_ids,
        "pile_marks": pile_marks,
    }
    return record


def match_pile_top_level(
    item: Mapping[str, Any],
    pile_top_levels: Mapping[str, Mapping[str, Any]],
    distinct_tops: set[float],
) -> str | None:
    """按桩号优先匹配 ``桩顶ZH1``；唯一桩顶时才回退到单独的 ``桩顶``。"""

    mark = str(item.get("pile_mark") or "").strip()
    named = f"{PILE_TOP_LEVEL_NAME}{mark}" if mark else None
    for level_id, level in pile_top_levels.items():
        names = _level_names(level)
        if named and named in names:
            return level_id
        if mark and mark in names and any(
            name.startswith(PILE_TOP_LEVEL_NAME) for name in names
        ):
            return level_id
    if len(distinct_tops) == 1 and len(pile_top_levels) == 1:
        return next(iter(pile_top_levels))
    return None


def collect_level_elevation_candidates(
    *,
    documents_dir: Path,
    levels: Sequence[Mapping[str, Any]],
    reading_plan: Sequence[Mapping[str, Any]],
    knowledge_candidates: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Deterministically collect elevation-bearing texts with evidence refs."""

    level_tokens = _level_tokens(levels)
    sheet_roles = {
        str(item["drawing_number"]): item for item in reading_plan
    }
    sheet_by_ref = _sheet_numbers(documents_dir)

    raw_candidates: list[dict[str, Any]] = []
    raw_candidates.extend(
        _annotation_candidates(documents_dir, sheet_by_ref, level_tokens)
    )
    raw_candidates.extend(
        _table_cell_candidates(documents_dir, sheet_by_ref, level_tokens)
    )
    raw_candidates.extend(
        _sheet_title_candidates(documents_dir, level_tokens)
    )
    raw_candidates.extend(_column_ladder_candidates(documents_dir))

    deduped: dict[str, dict[str, Any]] = {}
    for candidate in raw_candidates:
        drawing_number = str(candidate["drawing_number"])
        role = sheet_roles.get(drawing_number, {})
        phase = str(role.get("reading_phase") or DEFAULT_PHASE)
        key = candidate["text"] + "|" + drawing_number
        if key in deduped:
            existing = deduped[key]
            merged = list(existing["evidence_refs"])
            for ref in candidate["evidence_refs"]:
                if ref not in merged:
                    merged.append(ref)
            existing["evidence_refs"] = merged
            continue
        entry = {
            "candidate_id": "level-elevation-candidate:" + _digest(key),
            "drawing_number": drawing_number,
            "sheet_title": str(role.get("title") or ""),
            "sheet_role": str(role.get("sheet_category") or "unknown"),
            "view_type": str(role.get("view_type") or "unknown"),
            "reading_phase": phase,
            "reading_sequence": role.get("sequence"),
            "source_kind": candidate["source_kind"],
            "text": candidate["text"],
            "evidence_refs": list(candidate["evidence_refs"]),
        }
        if candidate.get("derived_value") is not None:
            entry["derived_value"] = float(candidate["derived_value"])
            entry["derivation"] = str(candidate.get("derivation") or "")
        deduped[key] = entry

    merged = [dict(item) for item in knowledge_candidates]
    merged_keys = {
        str(item["text"]) + "|" + str(item["drawing_number"])
        for item in merged
    }
    merged.extend(
        item for key, item in deduped.items() if key not in merged_keys
    )
    ordered = sorted(
        merged,
        key=lambda item: (
            PHASE_RANK.get(str(item["reading_phase"]), len(PHASE_RANK)),
            item["reading_sequence"] if item["reading_sequence"] is not None else 999,
            str(item["drawing_number"]),
            str(item["text"]),
        ),
    )
    return ordered[:MAX_CANDIDATES]


def _knowledge_inputs(
    knowledge_dir: str | Path | None,
    *,
    reading_plan: Sequence[Mapping[str, Any]],
    levels: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    """Load structured-table priors from the reading orchestrator output.

    Returns ``(knowledge_candidates, knowledge_summary,
    schedule_resolutions)``.  ``schedule_resolutions`` maps pile-top Level
    ids to deterministic resolved outcomes taken verbatim from the
    structured pile schedule (origin=schedule_structured_value).  Missing
    knowledge keeps everything empty so the legacy behavior is unchanged.
    """

    structured = load_structured_tables(knowledge_dir)
    if not structured:
        return (
            [],
            {
                "structured_tables_available": False,
                "derived_candidate_count": 0,
                "schedule_findings": [],
            },
            {},
        )
    roles = {str(item["drawing_number"]): item for item in reading_plan}
    candidates: list[dict[str, Any]] = []

    for item in storey_table_derived_elevations(structured):
        drawing_number = str(item.get("drawing_number") or "unknown")
        role = roles.get(drawing_number, {})
        text = (
            f"结构层楼面标高表推导：楼层{item.get('storey_label')} "
            f"楼面标高{item['floor_elevation_m']}m 层高{item['storey_height_m']}m，"
            f"层顶标高 = {item['formula']}"
        )
        candidates.append(
            {
                "candidate_id": "level-elevation-candidate:"
                + _digest("derived|" + text + "|" + drawing_number),
                "drawing_number": drawing_number,
                "sheet_title": str(role.get("title") or ""),
                "sheet_role": str(role.get("sheet_category") or "schedule"),
                "view_type": "structured_table",
                "reading_phase": "schedule_tables",
                "reading_sequence": role.get("sequence"),
                "source_kind": "storey_table_derived",
                "text": text,
                "evidence_refs": list(item.get("evidence_refs") or []),
                "derived_value": float(item["top_elevation_m"]),
                "derivation": str(item["formula"]),
            }
        )

    pile_findings = pile_schedule_top_elevations(structured)
    for item in pile_findings:
        drawing_number = str(item.get("drawing_number") or "unknown")
        role = roles.get(drawing_number, {})
        text = (
            f"结构化桩表行（{item.get('pile_mark')}）："
            f"{item.get('row_text')}"
        )
        candidates.append(
            {
                "candidate_id": "level-elevation-candidate:"
                + _digest("schedule|" + text + "|" + drawing_number),
                "drawing_number": drawing_number,
                "sheet_title": str(role.get("title") or ""),
                "sheet_role": str(role.get("sheet_category") or "schedule"),
                "view_type": "structured_table",
                "reading_phase": "schedule_tables",
                "reading_sequence": role.get("sequence"),
                "source_kind": "schedule_value",
                "text": text,
                "evidence_refs": list(item.get("evidence_refs") or []),
            }
        )

    pile_top_levels = _pile_top_level_index(levels)
    distinct_tops = {
        round(float(item["top_elevation_relative_m"]), 6)
        for item in pile_findings
        if item.get("top_elevation_relative_m") is not None
    }
    findings: list[dict[str, Any]] = []
    schedule_resolutions: dict[str, dict[str, Any]] = {}
    for item in pile_findings:
        top = item.get("top_elevation_relative_m")
        matched_level_id = match_pile_top_level(
            item, pile_top_levels, distinct_tops
        )
        if matched_level_id is not None and top is not None:
            level = pile_top_levels[matched_level_id]
            level_name = str(level.get("name") or PILE_TOP_LEVEL_NAME)
            outcome = schedule_resolutions.setdefault(
                matched_level_id,
                {
                    "status": "resolved",
                    "level_name": level_name,
                    "elevation_m": float(top),
                    "origin": "schedule_structured_value",
                    "evidence_refs": [],
                    "reason": (
                        "结构化桩表行逐字给出桩顶相对±0.000标高，"
                        "确定性落定，不经LLM。"
                    ),
                },
            )
            for ref in item.get("evidence_refs") or []:
                if ref not in outcome["evidence_refs"]:
                    outcome["evidence_refs"].append(ref)
            findings.append(
                {
                    "semantic_target": level_name,
                    "status": "resolved_from_schedule",
                    "level_ref": matched_level_id,
                    "pile_mark": item.get("pile_mark"),
                    "top_elevation_relative_m": top,
                    "pile_length_m": item.get("pile_length_m"),
                    "source": "pile_schedule",
                    "table_id": item.get("table_id"),
                    "evidence_refs": list(item.get("evidence_refs") or []),
                    "note": (
                        "语义Level（桩顶）已存在，标高由结构化桩表逐字数值"
                        "确定性落定（origin=schedule_structured_value）。"
                    ),
                }
            )
            continue
        findings.append(
            {
                "semantic_target": (
                    f"{PILE_TOP_LEVEL_NAME}{item.get('pile_mark')}"
                    if item.get("pile_mark")
                    else PILE_TOP_LEVEL_NAME
                ),
                "status": "available_but_no_level_record",
                "pile_mark": item.get("pile_mark"),
                "top_elevation_relative_m": top,
                "pile_length_m": item.get("pile_length_m"),
                "source": "pile_schedule",
                "table_id": item.get("table_id"),
                "evidence_refs": list(item.get("evidence_refs") or []),
                "note": (
                    "桩表证据明确给出桩顶相对±0.000标高，但当前语义Level集合"
                    "中没有与该桩号对应的桩顶记录；无平面编号时不把表行派到"
                    "桩实例，仅如实登记。"
                ),
            }
        )
    summary = {
        "structured_tables_available": True,
        "derived_candidate_count": sum(
            1
            for item in candidates
            if item["source_kind"] == "storey_table_derived"
        ),
        "schedule_value_candidate_count": sum(
            1
            for item in candidates
            if item["source_kind"] == "schedule_value"
        ),
        "schedule_findings": findings,
    }
    return candidates, summary, schedule_resolutions


def level_elevation_assertion_inputs(
    spatial_objects: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Project resolved Levels into inputs for L5 assertion emission."""

    inputs: list[dict[str, Any]] = []
    for record in spatial_objects:
        if record.get("object_type") != "Level":
            continue
        resolution = record.get("elevation_resolution")
        if not isinstance(resolution, Mapping):
            continue
        if resolution.get("status") != "resolved":
            continue
        elevation = record.get("elevation") or {}
        inputs.append(
            {
                "level_ref": str(record.get("spatial_object_id") or ""),
                "level_name": str(record.get("name") or ""),
                "value": elevation.get("value"),
                "unit": elevation.get("unit") or "m",
                "basis": str(
                    record.get("elevation_basis")
                    or "document_evidence_llm_proposal"
                ),
                "evidence_refs": list(resolution.get("evidence_refs") or []),
                "reason": resolution.get("reason"),
            }
        )
    return inputs


def _reading_plan(documents_dir: Path) -> list[dict[str, Any]]:
    declared_sequence: dict[str, int] = {}
    documents_path = documents_dir / "documents.jsonl"
    if documents_path.is_file():
        for record in _read_jsonl(documents_path):
            if record.get("object_type") != "DeclaredSheet":
                continue
            number = str(record.get("drawing_number") or "")
            sequence = record.get("sequence")
            if number and isinstance(sequence, int):
                declared_sequence.setdefault(number, sequence)

    plan: list[dict[str, Any]] = []
    contexts_path = documents_dir / "sheet_contexts.jsonl"
    if contexts_path.is_file():
        for record in _read_jsonl(contexts_path):
            if record.get("object_type") != "SheetContext":
                continue
            number = str(record.get("drawing_number") or "")
            category = str(record.get("sheet_category") or "unknown")
            plan.append(
                {
                    "drawing_number": number,
                    "title": str(
                        record.get("normalized_title")
                        or record.get("original_title")
                        or ""
                    ),
                    "sheet_category": category,
                    "view_type": str(record.get("view_type") or "unknown"),
                    "reading_phase": _phase_for_category(category),
                    "sequence": declared_sequence.get(number),
                }
            )
    plan.sort(
        key=lambda item: (
            PHASE_RANK.get(str(item["reading_phase"]), len(PHASE_RANK)),
            item["sequence"] if item["sequence"] is not None else 999,
            str(item["drawing_number"]),
        )
    )
    return plan


def _phase_for_category(category: str) -> str:
    for phase, categories in READING_PHASES:
        if category in categories:
            return phase
    return DEFAULT_PHASE


def _level_tokens(levels: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    tokens: list[str] = []
    for level in levels:
        for value in (level.get("name"), *(level.get("aliases") or ())):
            token = _normalise_text(str(value or ""))
            if token and token not in tokens:
                tokens.append(token)
    return tuple(tokens)


def _annotation_candidates(
    documents_dir: Path,
    sheet_by_ref: Mapping[str, str],
    level_tokens: Sequence[str],
) -> list[dict[str, Any]]:
    path = documents_dir / "annotations.jsonl"
    if not path.is_file():
        return []
    result: list[dict[str, Any]] = []
    for record in _read_jsonl(path):
        text = _normalise_text(str(record.get("text") or ""))
        if not _is_candidate_text(text, level_tokens):
            continue
        evidence_refs = _source_record_refs(record.get("source_refs"))
        if not evidence_refs:
            continue
        result.append(
            {
                "drawing_number": sheet_by_ref.get(
                    str(record.get("sheet_ref") or ""),
                    "unknown",
                ),
                "source_kind": "annotation",
                "text": text,
                "evidence_refs": evidence_refs,
            }
        )
    return result


def _table_cell_candidates(
    documents_dir: Path,
    sheet_by_ref: Mapping[str, str],
    level_tokens: Sequence[str],
) -> list[dict[str, Any]]:
    path = documents_dir / "tables.jsonl"
    if not path.is_file():
        return []
    tables: dict[str, str] = {}
    cells: list[Mapping[str, Any]] = []
    for record in _read_jsonl(path):
        if record.get("object_type") == "Table":
            tables[str(record.get("table_id") or "")] = sheet_by_ref.get(
                str(record.get("sheet_ref") or ""),
                "unknown",
            )
        elif record.get("object_type") == "TableCell":
            cells.append(record)
    result: list[dict[str, Any]] = []
    for record in cells:
        text = _normalise_text(str(record.get("text") or ""))
        if not _is_candidate_text(text, level_tokens):
            continue
        evidence_refs = _source_record_refs(record.get("source_refs"))
        if not evidence_refs:
            continue
        result.append(
            {
                "drawing_number": tables.get(
                    str(record.get("table_ref") or ""),
                    "unknown",
                ),
                "source_kind": "table_cell",
                "text": text,
                "evidence_refs": evidence_refs,
            }
        )
    return result


_LADDER_SEGMENT_RE = re.compile(
    r"^(?P<low>基础顶|[-−]?\d+\.\d{2,3})(?:标高)?\s*[~～\-−–—]\s*"
    r"(?P<high>[-−]?\d+\.\d{2,3})(?:标高)?.*柱.*图$"
)


def _column_ladder_candidates(
    documents_dir: Path,
) -> list[dict[str, Any]]:
    """柱配筋图竖向分段拼接推导：无层高表的图纸集里，
    "基础顶~4.450 / 4.450~8.950 / 8.950~13.500" 这类图名连续衔接时，
    各分段顶就是楼层结构标高序列（最高段顶为屋面结构标高）。

    推导值走 derived_value 白名单校验；楼层名的归属仍交 LLM 判断。"""

    path = documents_dir / "documents.jsonl"
    if not path.is_file():
        return []
    segments: list[dict[str, Any]] = []
    for record in _read_jsonl(path):
        if record.get("object_type") != "Sheet":
            continue
        title = _normalise_text(str(record.get("title") or ""))
        match = _LADDER_SEGMENT_RE.match(title.replace(" ", ""))
        if match is None:
            continue
        low_text = match.group("low").replace("−", "-")
        high = float(match.group("high").replace("−", "-"))
        evidence_refs = _source_record_refs(record.get("source_refs"))
        if not evidence_refs:
            continue
        segments.append(
            {
                "drawing_number": str(record.get("drawing_number") or ""),
                "title": title,
                "low": None if low_text == "基础顶" else float(low_text),
                "low_text": low_text,
                "high": high,
                "evidence_refs": evidence_refs,
            }
        )
    if not segments:
        return []
    # 单段（整楼一张柱配筋图）也成立：段顶即屋面结构标高。
    segments.sort(key=lambda item: item["high"])
    for previous, current in zip(segments, segments[1:]):
        if current["low"] is None or abs(current["low"] - previous["high"]) > 1e-6:
            return []
    chain_text = " / ".join(
        f"{item['low_text']}~{_format_ladder_number(item['high'])}"
        for item in segments
    )
    tops = [item["high"] for item in segments]
    merged_refs: list[str] = []
    for item in segments:
        for ref in item["evidence_refs"]:
            if ref not in merged_refs:
                merged_refs.append(ref)
    text = (
        f"柱配筋图竖向分段拼接推导：{chain_text} 连续衔接，"
        f"楼层结构标高序列为 {'、'.join(_format_ladder_number(v) for v in tops)}"
        "（第k段顶即其上一层的结构标高，最高段顶为屋面结构标高）。"
    )
    return [
        {
            "candidate_id": "level-elevation-candidate:"
            + _digest("column-ladder|" + text + "|" + _format_ladder_number(top)),
            "drawing_number": segments[index]["drawing_number"],
            "sheet_title": segments[index]["title"],
            "sheet_role": "structural_plan",
            "view_type": "column_plan",
            "reading_phase": "plan_drawings",
            "reading_sequence": None,
            "source_kind": "column_ladder_derived",
            "text": text,
            "evidence_refs": list(merged_refs),
            "derived_value": float(top),
            "derivation": chain_text,
        }
        for index, top in enumerate(tops)
    ]


def _format_ladder_number(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _sheet_title_candidates(
    documents_dir: Path,
    level_tokens: Sequence[str],
) -> list[dict[str, Any]]:
    """图名候选：如"基础顶~4.450标高柱配筋图"，多张竖向分段图的
    图名连起来就是楼层标高梯，是无层高表图纸集的关键证据。"""

    path = documents_dir / "documents.jsonl"
    if not path.is_file():
        return []
    result: list[dict[str, Any]] = []
    for record in _read_jsonl(path):
        if record.get("object_type") != "Sheet":
            continue
        text = _normalise_text(str(record.get("title") or ""))
        if not _is_candidate_text(text, level_tokens):
            continue
        evidence_refs = _source_record_refs(record.get("source_refs"))
        if not evidence_refs:
            continue
        result.append(
            {
                "drawing_number": str(record.get("drawing_number") or "unknown"),
                "source_kind": "sheet_title",
                "text": text,
                "evidence_refs": evidence_refs,
            }
        )
    return result


def _is_candidate_text(text: str, level_tokens: Sequence[str]) -> bool:
    if not text or len(text) > MAX_CANDIDATE_TEXT_LENGTH:
        return False
    if NOISE_KEYWORD_RE.search(text):
        return False
    has_level_token = any(token and token in text for token in level_tokens)
    has_elevation_keyword = ELEVATION_KEYWORD_RE.search(text) is not None
    has_number = STRICT_DECIMAL_RE.search(text) is not None
    if has_level_token and (has_elevation_keyword or has_number):
        return True
    return has_elevation_keyword and has_number


def _build_prompt(
    level_index: Mapping[str, Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    reading_plan: Sequence[Mapping[str, Any]],
) -> str:
    levels_input = [
        {
            "level_ref": level_id,
            "name": str(level.get("name") or ""),
            "aliases": list(level.get("aliases") or []),
            "level_kind": str(level.get("level_kind") or ""),
        }
        for level_id, level in sorted(level_index.items())
    ]
    evidence_by_phase: dict[str, list[dict[str, Any]]] = {}
    for candidate in candidates:
        evidence_by_phase.setdefault(
            str(candidate["reading_phase"]),
            [],
        ).append(
            {
                "candidate_id": candidate["candidate_id"],
                "drawing_number": candidate["drawing_number"],
                "sheet_title": candidate.get("sheet_title") or "",
                "sheet_role": candidate["sheet_role"],
                "view_type": candidate.get("view_type") or "unknown",
                "source_kind": candidate["source_kind"],
                "text": candidate["text"],
                "evidence_refs": list(candidate["evidence_refs"]),
            }
        )
    prompt_input = {
        "task": LEVEL_ELEVATION_TASK,
        "reading_protocol": [
            "本任务模拟结构工程师的读图顺序：先读设计说明确立标高基准（如±0.000对应的绝对高程），",
            "再读层高表/柱表等表格确立楼层标高体系，最后用平面图标注确定具体构件顶面数值。",
            "证据已按 design_notes_text（说明文字）、schedule_tables（表格）、plan_drawings（平面标注）分组。",
            "source_kind=storey_table_derived 的候选是由结构层楼面标高表某行的",
            "楼面标高+层高做确定性算术推导得到的该层层顶标高（算式在候选文本中），可信度高；",
            "该推导值可作为对应语义层顶面（若楼层表表明建筑只有一个结构层，该层层顶即屋面结构标高）的直接依据。",
            "source_kind=schedule_value 的候选是结构化表格行中的逐字数值（如桩表的桩顶相对标高）。",
            "source_kind=storey_height_derived 的候选是由总说明层高条款与柱配筋图分段",
            "做确定性算术推导得到的楼层/基础顶标高（算式在候选文本中），可信度高。",
            "source_kind=column_ladder_derived 的候选是由多张柱配筋图图名的竖向分段",
            "（如“基础顶~4.450”“4.450~8.950”）做确定性连续拼接推导得到的楼层结构标高序列，",
            "序列数值可直接作为对应楼层结构标高的依据（第k段顶即其上一层的结构标高，",
            "最高段顶为屋面结构标高），不受“范围端点不得作为标高依据”规则的限制。",
        ],
        "instructions": [
            "为每个 level_ref 判定其相对±0.000的结构标高数值（单位：米）。",
            "只能使用 evidence 分组中提供的文字，不得引入任何外部知识或补充缺失设计信息。",
            "重要：形如“A~B”的表达式是竖向范围（A为下端点Level，B为上端点标高），",
            "范围端点数值不得作为A或B自身标高的直接依据，例如“基础顶~8.400”不代表基础顶=8.400。",
            "按以下判定程序逐个Level处理：",
            "(1) 若说明文字明确建立了该Level与某类构件顶面的绑定关系",
            "（例如“嵌固端为基础顶”+“基础形式为桩基+承台”将基础顶绑定到基础平面图的承台/联系梁顶面），",
            "且平面图中该类顶面标注数值唯一，则必须输出该数值，不得返回unknown；",
            "(2) 若仅有构件标注而说明文字未建立绑定（如仅屋面梁配筋图中的个别梁顶标高），返回unknown；",
            "(3) 数值是否矛盾只在绑定所指向的图纸类型内评估：每条证据都带 drawing_number/sheet_title/view_type，",
            "例如判断基础顶时只考虑基础类平面图（承台/桩平面图）上的顶面标注，",
            "屋面梁配筋图等其他楼层图纸上的标注与基础顶无关，不构成矛盾；",
            "(4) 若同一图纸类型内绑定数值仍互相矛盾，返回unknown并说明矛盾。",
            "结论数值必须能在所引用证据文字中直接找到（允许符号归一化，如-0.700），",
            "或等于所引用 storey_table_derived / column_ladder_derived 候选声明的推导值。",
            "引用纪律：evidence_refs 必须包含结论数值逐字出现处（或推导声明处）",
            "那条候选的 evidence_refs，只引用说明性候选而漏掉数值所在候选会导致校验拒绝。",
            "输出 proposals：每项 field=level_ref，value_json 为 JSON 编码字符串：",
            "可解时 value_json=\"{\\\"elevation_m\\\": 数值, \\\"reason\\\": \\\"推理依据一句话\\\"}\"，",
            "evidence_refs 只能取自所引用候选证据的 evidence_refs。",
            "证据不足或存在多个互相矛盾的数值时 value_json=\"{\\\"state\\\": \\\"unknown\\\"}\" 并在 reason 中说明，不得猜测。",
            "输出必须自洽：若你的 reason 结论是绑定成立且数值唯一，value_json 必须给出 elevation_m，"
            "不得在肯定结论下仍返回 unknown。",
        ],
        "levels": levels_input,
        "evidence": evidence_by_phase,
        "sheet_reading_plan": list(reading_plan),
        "unknown_policy": "宁可返回unknown，也不得编造图纸中不存在的标高数值。",
    }
    return (
        "请执行下面的受控语义标高解析任务，并严格按输出Schema返回JSON：\n"
        + json.dumps(prompt_input, ensure_ascii=False, indent=2)
    )


def _validated_results(
    data: Any,
    *,
    level_index: Mapping[str, Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    fallback: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    results = {level_id: dict(item) for level_id, item in fallback.items()}
    if not isinstance(data, Mapping):
        return results
    evidence_texts: dict[str, list[str]] = {}
    derived_values: dict[str, set[float]] = {}
    for candidate in candidates:
        derived = candidate.get("derived_value")
        for ref in candidate["evidence_refs"]:
            evidence_texts.setdefault(str(ref), []).append(
                str(candidate["text"])
            )
            if derived is not None:
                derived_values.setdefault(str(ref), set()).add(
                    round(float(derived), 6)
                )
    for proposal in data.get("proposals") or []:
        if not isinstance(proposal, Mapping):
            continue
        level_id = str(proposal.get("field") or "")
        if level_id not in results:
            continue
        value = proposal.get("value")
        refs = [
            str(ref)
            for ref in (proposal.get("evidence_refs") or [])
            if str(ref) in evidence_texts
        ]
        reason = None
        if isinstance(value, Mapping):
            reason = value.get("reason")
        if not isinstance(value, Mapping) or "elevation_m" not in value:
            results[level_id].update(
                {
                    "status": "unknown",
                    "reason": reason or proposal.get("reason"),
                    "evidence_refs": refs,
                }
            )
            continue
        number = _number(value.get("elevation_m"))
        if number is None or not refs:
            results[level_id].update(
                {
                    "status": "unknown",
                    "reason": "proposal_missing_valid_number_or_evidence",
                    "evidence_refs": refs,
                }
            )
            continue
        supported = _number_supported_by_evidence(
            number,
            refs,
            evidence_texts,
            derived_values,
        )
        citation_repair = None
        if not supported:
            # 引用修复：数值确实逐字存在于候选证据全集时，补全该候选的
            # 引用并放行——防伪不变量是"数值必须存在于图纸证据"，而非
            # 模型引用礼仪。修复来源如实登记。
            repair = _find_supporting_candidate(number, candidates)
            if repair is not None:
                for ref in repair["evidence_refs"]:
                    if str(ref) not in refs:
                        refs.append(str(ref))
                citation_repair = str(repair.get("candidate_id") or "")
                supported = True
        if not supported:
            results[level_id].update(
                {
                    "status": "rejected_number_not_in_cited_evidence",
                    "reason": reason,
                    "evidence_refs": refs,
                }
            )
            continue
        outcome = {
            "status": "resolved",
            "elevation_m": number,
            "origin": "document_evidence_llm_proposal",
            "evidence_refs": refs,
            "reason": reason,
        }
        if citation_repair:
            outcome["citation_repair"] = citation_repair
        results[level_id].update(outcome)
    return results


def _find_supporting_candidate(
    value: float,
    candidates: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """在候选全集中找逐字（或推导声明）支撑该数值的候选。"""

    for candidate in candidates:
        derived = candidate.get("derived_value")
        if derived is not None and abs(float(derived) - value) <= 1e-6:
            return candidate
        if number_supported_by_texts(value, (str(candidate["text"]),)):
            return candidate
    return None


def _number_supported_by_evidence(
    value: float,
    refs: Sequence[str],
    evidence_texts: Mapping[str, Sequence[str]],
    derived_values: Mapping[str, set[float]] | None = None,
) -> bool:
    # Relaxation for reading-channel priors: a number also counts as
    # evidence-supported when it equals the declared arithmetic result of a
    # cited storey-table derived candidate.
    if derived_values:
        for ref in refs:
            if any(
                abs(value - derived) <= 1e-6
                for derived in derived_values.get(ref, ())
            ):
                return True
    for ref in refs:
        texts = evidence_texts.get(ref, ())
        if number_supported_by_texts(value, texts):
            return True
    return False


def _resolution_record(
    *,
    status: str,
    levels: Mapping[str, Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    reading_plan: Sequence[Mapping[str, Any]],
    knowledge: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0",
        "object_type": "LevelElevationResolution",
        "task": LEVEL_ELEVATION_TASK,
        "status": status,
        "levels": {key: dict(value) for key, value in levels.items()},
        "candidate_count": len(candidates),
        "candidates": [dict(item) for item in candidates],
        "sheet_reading_plan": [dict(item) for item in reading_plan],
        "knowledge": dict(knowledge) if knowledge is not None else {
            "structured_tables_available": False,
            "derived_candidate_count": 0,
            "schedule_findings": [],
        },
    }


def _sheet_numbers(documents_dir: Path) -> dict[str, str]:
    path = documents_dir / "documents.jsonl"
    if not path.is_file():
        return {}
    return {
        str(record["sheet_id"]): str(record.get("drawing_number") or "")
        for record in _read_jsonl(path)
        if record.get("object_type") == "Sheet" and record.get("sheet_id")
    }


def _source_record_refs(source_refs: Any) -> list[str]:
    refs: list[str] = []
    for item in source_refs or ():
        if isinstance(item, Mapping) and item.get("source_record_id"):
            ref = str(item["source_record_id"])
            if ref not in refs:
                refs.append(ref)
    return refs


def _normalise_text(value: str) -> str:
    return normalise_text(value)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number == number and abs(number) < 1e6 else None
    if isinstance(value, str):
        try:
            return _number(float(value))
        except ValueError:
            return None
    return None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


from cdm_ir.core.io import iter_jsonl_strict as _read_jsonl  # noqa: E402（IO 收敛到 core）


MANIFEST = {
    "id": "level_elevation",
    "title": "标高提取器",
    "discipline": "common",
    "grammar_layer": "discipline_notation",
    "depends_on": ("storey_height", "documents"),
    "consumes": ("storey_height", "documents"),
    "emits": ("level_elevation",),
    "code_paths": ("cdm_ir/extractors/common/level_elevation.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "resolve_level_elevations",
}
