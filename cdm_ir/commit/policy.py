"""Source- and risk-sensitive commit policy."""

from __future__ import annotations

from dataclasses import dataclass

from cdm_ir.capabilities.models import CapabilitySpec
from cdm_ir.kernel.contracts import RecordOrigin
from cdm_ir.validation.models import ValidationReport
from cdm_ir.workspace.models import ObjectDraft


@dataclass(frozen=True, slots=True)
class CommitPolicy:
    policy_ref: str = "policy:vnext-commit@1.0.0"

    def decide(
        self,
        draft: ObjectDraft,
        capability: CapabilitySpec,
        validation: ValidationReport,
    ) -> tuple[str, str]:
        if not validation.passed:
            return "rejected", "one or more required deterministic validators failed"
        if draft.origin is RecordOrigin.HUMAN:
            return "accepted", "validated human draft"
        if draft.origin is RecordOrigin.LLM:
            if capability.capability_id == "workspace.compose":
                if capability.risk in {"low", "medium"}:
                    return "provisional", "LLM compose is never auto-accepted"
                return "human_review", "high-risk LLM draft requires human authority"
            if capability.risk == "low":
                return "provisional", "LLM low-risk assembly requires a stronger commit signal"
            if capability.risk == "medium":
                return "provisional", "LLM multi-evidence assembly remains provisional"
            return "human_review", "high-risk LLM draft requires human authority"
        if capability.risk in {"high", "critical"}:
            return "human_review", "high-risk code draft requires human authority"
        purpose = capability.purpose.casefold().replace("-", "_").replace(" ", "_")
        if (
            capability.risk == "low"
            and "semantic_normalization" in purpose
            and draft.origin not in {RecordOrigin.CODE, RecordOrigin.DETERMINISTIC}
        ):
            return "provisional", "semantic_normalization auto-accept requires deterministic/code origin"
        return "accepted", "validated deterministic/code draft within policy risk"
