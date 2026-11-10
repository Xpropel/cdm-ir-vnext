"""LLM disambiguation for label assignments that stay ambiguous.

Deterministic scoring in :mod:`cdm_ir.observations.candidates` runs first.
Only assignments that remain ``ambiguous`` while still offering scored
alternatives are handed to the ``propose_label_assignment`` LLM task; an
assignment without any evidence-anchored alternative stays ambiguous because
there is nothing the model could legitimately choose from.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.llm import LLMProvider, LLMProviderError
from cdm_ir.llm.proposals import (
    SEMANTIC_PROPOSAL_OUTPUT_SCHEMA,
    decode_semantic_proposal,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]

LABEL_ASSIGNMENT_TASK = "propose_label_assignment"


def disambiguate_label_assignments(
    *,
    label_assignments: Sequence[dict[str, Any]],
    candidate_groups: Sequence[dict[str, Any]],
    use_llm: bool,
    workspace: str | Path = PROJECT_ROOT,
) -> dict[str, Any]:
    """Ask the LLM to pick among scored alternatives for ambiguous labels.

    Chosen proposals are validated against the deterministic alternatives and
    written back onto both the assignment record and the linked candidate
    group.  Returns call metadata for the build summary.
    """

    eligible = [
        item
        for item in label_assignments
        if str(item.get("status")) == "ambiguous"
        and (item.get("alternatives") or [])
    ]
    if not eligible:
        return {
            "task": LABEL_ASSIGNMENT_TASK,
            "status": "not_required",
            "eligible_assignment_count": 0,
        }
    if not use_llm:
        return {
            "task": LABEL_ASSIGNMENT_TASK,
            "status": "not_requested",
            "eligible_assignment_count": len(eligible),
        }

    prompt = _build_prompt(eligible)
    try:
        response = LLMProvider(workspace=workspace).complete(
            prompt,
            output_schema=SEMANTIC_PROPOSAL_OUTPUT_SCHEMA,
        )
    except LLMProviderError as error:
        return {
            "task": LABEL_ASSIGNMENT_TASK,
            "status": "provider_unavailable",
            "eligible_assignment_count": len(eligible),
            "error": str(error)[:400],
        }

    adopted = _apply_proposals(
        decode_semantic_proposal(response.data),
        eligible=eligible,
        candidate_groups=candidate_groups,
    )
    return {
        "task": LABEL_ASSIGNMENT_TASK,
        "status": "completed",
        "proposal_origin": "llm",
        "model": response.model,
        "reasoning_effort": response.reasoning_effort,
        "eligible_assignment_count": len(eligible),
        "adopted_assignment_count": adopted,
    }


def _build_prompt(eligible: Sequence[Mapping[str, Any]]) -> str:
    assignments_input = [
        {
            "assignment_id": str(item.get("assignment_id") or ""),
            "label_role": str(item.get("label_role") or ""),
            "candidate_group_ref": item.get("candidate_group_ref"),
            "reason_code": item.get("reason_code"),
            "alternatives": [
                {
                    "label_ref": alternative.get("label_ref"),
                    "value": alternative.get("value"),
                    "distance": alternative.get("distance"),
                    "spatial_relation": alternative.get("spatial_relation"),
                    "block_relation": alternative.get("block_relation"),
                    "layer_relation": alternative.get("layer_relation"),
                    "score": alternative.get("score"),
                    "evidence_refs": list(
                        alternative.get("evidence_refs") or []
                    ),
                }
                for alternative in item.get("alternatives") or []
            ],
        }
        for item in eligible
    ]
    prompt_input = {
        "task": LABEL_ASSIGNMENT_TASK,
        "instructions": [
            "每个 assignment 给出了确定性打分后仍无法唯一确定的候选标签绑定。",
            "只能从该 assignment 的 alternatives 中选择一个 label_ref，或返回 unknown。",
            "依据空间关系（contained/adjacent 优先）、距离、图层与块关系综合判断。",
            "输出 proposals：field=assignment_id，value_json 为 JSON 编码字符串：",
            "可判定时 value_json=\"{\\\"label_ref\\\": \\\"所选项\\\", \\\"reason\\\": \\\"一句话\\\"}\"，",
            "evidence_refs 只能取自所选 alternative 的 evidence_refs。",
            "无法判断时 value_json=\"{\\\"state\\\": \\\"unknown\\\"}\"，不得选择列表之外的标签。",
        ],
        "assignments": assignments_input,
        "unknown_policy": "证据不足时返回unknown，保持歧义状态。",
    }
    return (
        "请执行下面的受控标签绑定消歧任务，并严格按输出Schema返回JSON：\n"
        + json.dumps(prompt_input, ensure_ascii=False, indent=2)
    )


def _apply_proposals(
    data: Any,
    *,
    eligible: Sequence[dict[str, Any]],
    candidate_groups: Sequence[dict[str, Any]],
) -> int:
    if not isinstance(data, Mapping):
        return 0
    assignments_by_id = {
        str(item.get("assignment_id")): item for item in eligible
    }
    candidates_by_assignment = {
        str(item.get("label_assignment_ref")): item
        for item in candidate_groups
        if item.get("label_assignment_ref")
    }
    adopted = 0
    for proposal in data.get("proposals") or []:
        if not isinstance(proposal, Mapping):
            continue
        assignment = assignments_by_id.get(str(proposal.get("field") or ""))
        if assignment is None:
            continue
        value = proposal.get("value")
        if not isinstance(value, Mapping) or not value.get("label_ref"):
            continue
        label_ref = str(value["label_ref"])
        chosen = next(
            (
                alternative
                for alternative in assignment.get("alternatives") or []
                if str(alternative.get("label_ref")) == label_ref
            ),
            None,
        )
        if chosen is None:
            continue
        assignment["status"] = "chosen"
        assignment["chosen"] = dict(chosen)
        assignment["reason_code"] = "llm_proposal_among_scored_alternatives"
        assignment["resolution_origin"] = "llm_label_assignment_proposal"
        assignment["resolution_reason"] = value.get("reason")
        candidate = candidates_by_assignment.get(
            str(assignment.get("assignment_id"))
        )
        if candidate is not None:
            candidate["label_assignment_status"] = "chosen"
            candidate["member_mark_candidates"] = [
                {
                    "value": chosen.get("value"),
                    "role": str(assignment.get("label_role") or "column_mark"),
                    "basis": "llm_label_assignment_proposal",
                    "confidence": chosen.get("score"),
                    "assignment_ref": assignment.get("assignment_id"),
                    "evidence_refs": list(chosen.get("evidence_refs") or []),
                }
            ]
            basis = candidate.get("recognition_basis")
            if isinstance(basis, dict):
                basis["label_assignment_status"] = "chosen"
                basis["member_mark_basis"] = "llm_label_assignment_proposal"
        adopted += 1
    return adopted
