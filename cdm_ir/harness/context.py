"""Goal-scoped, budgeted Context Compiler over a query provider, never files."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping, Protocol

from cdm_ir.kernel import RecordScope, canonical_hash, normalize_refs

from .contracts import ContextItem, ContextSnapshot, PermissionHeader, RequestHeader
from .skills import SkillStack


@dataclass(frozen=True, slots=True)
class FactCandidate:
    fact_ref: str
    fact_kind: str
    scope: RecordScope
    summary: Mapping[str, Any]
    detail: Mapping[str, Any]
    related_refs: tuple[str, ...] = ()
    relevance_score: float = 0.0
    satisfies_required_evidence: tuple[str, ...] = ()
    expandable: bool = True

    def __post_init__(self) -> None:
        if not self.fact_ref.strip() or not self.fact_kind.strip():
            raise ValueError("fact_ref and fact_kind are required")
        object.__setattr__(self, "related_refs", normalize_refs(self.related_refs))
        object.__setattr__(
            self,
            "satisfies_required_evidence",
            normalize_refs(self.satisfies_required_evidence),
        )
        if not 0.0 <= self.relevance_score <= 1.0:
            raise ValueError("fact relevance_score must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class FactQuery:
    goal: str
    scope: RecordScope
    discipline: str | None
    skill_ids: tuple[str, ...]
    required_evidence: tuple[str, ...]
    candidate_pool_limit: int
    allowed_expansion_policy: str
    max_expansion_facts: int

    @property
    def limit(self) -> int:
        """Compatibility alias; providers must still honor the richer query contract."""

        return self.candidate_pool_limit


class FactQueryProvider(Protocol):
    """A Ground/read-model integration supplies scoped facts, not file paths."""

    def summaries(self, query: FactQuery) -> tuple[FactCandidate, ...]: ...

    def expand(self, fact_refs: tuple[str, ...]) -> tuple[FactCandidate, ...]: ...


class ContextCompiler:
    def __init__(self, provider: FactQueryProvider) -> None:
        self.provider = provider

    def compile(
        self,
        header: RequestHeader,
        skill: SkillStack,
        *,
        token_budget: int,
        max_facts: int = 64,
    ) -> ContextSnapshot:
        if token_budget < 1 or max_facts < 1:
            raise ValueError("context token and fact limits must be positive")
        required = tuple(
            sorted({value for spec in skill.specs for value in spec.required_evidence})
        )
        candidates = self.provider.summaries(
            FactQuery(
                goal=header.goal,
                scope=header.scope,
                discipline=header.scope.discipline,
                skill_ids=skill.skill_ids,
                required_evidence=required,
                candidate_pool_limit=max_facts * 4,
                allowed_expansion_policy="selected_fact_refs_only",
                max_expansion_facts=max_facts,
            )
        )
        selected: list[FactCandidate] = []
        used = 0
        for candidate in sorted(
            candidates,
            key=lambda item: (-item.relevance_score, item.fact_kind, item.fact_ref),
        ):
            self._check_scope(header.scope, candidate.scope)
            unknown_satisfaction = set(candidate.satisfies_required_evidence) - set(required)
            if unknown_satisfaction:
                raise ValueError(
                    "query provider claimed unknown required-evidence satisfaction"
                )
            if candidate.relevance_score <= 0:
                continue
            estimate = _estimate_tokens(candidate.summary) + 24
            if selected and used + estimate > token_budget:
                continue
            if estimate > token_budget:
                continue
            selected.append(candidate)
            used += estimate
            if len(selected) >= max_facts:
                break
        refs = normalize_refs(item.fact_ref for item in selected)
        expansion_refs = normalize_refs(
            item.fact_ref for item in selected if item.expandable
        )
        satisfied = normalize_refs(
            value
            for item in selected
            for value in item.satisfies_required_evidence
        )
        missing = normalize_refs(set(required) - set(satisfied))
        validators = tuple(sorted({value for spec in skill.specs for value in spec.validators}))
        permission = PermissionHeader(
            goal=header.goal,
            scope=header.scope.to_record(),
            skill_ids=skill.skill_ids,
            allowed_capabilities=skill.allowed_capabilities,
            allowed_fact_refs=refs,
            allowed_expansion_refs=expansion_refs,
            required_evidence=required,
            required_validators=validators,
        )
        items = tuple(
            ContextItem(
                fact_ref=item.fact_ref,
                fact_kind=item.fact_kind,
                scope=item.scope.to_record(),
                summary=dict(item.summary),
                related_refs=tuple(ref for ref in item.related_refs if ref in refs),
                drawing_text_untrusted=_is_drawing_text(item.fact_kind),
                relevance_score=item.relevance_score,
            )
            for item in selected
        )
        identity = canonical_hash(
            {"request_id": header.request_id, "skill_ids": skill.skill_ids, "refs": refs}
        )[:20]
        return ContextSnapshot(
            snapshot_id=f"context:{identity}",
            goal=header.goal,
            scope=header.scope.to_record(),
            skill_ids=skill.skill_ids,
            items=items,
            allowed_fact_refs=refs,
            token_budget=token_budget,
            estimated_tokens=used,
            permission_header=permission.to_dict(),
            satisfied_required_evidence=satisfied,
            missing_required_evidence=missing,
        )

    def expand(
        self,
        snapshot: ContextSnapshot,
        fact_refs: tuple[str, ...],
        *,
        additional_token_budget: int,
    ) -> ContextSnapshot:
        requested = normalize_refs(fact_refs)
        permission = PermissionHeader.from_dict(snapshot.permission_header)
        if not set(requested).issubset(permission.allowed_expansion_refs):
            raise ValueError("context expansion requested refs outside allowed expansion closure")
        returned = {item.fact_ref: item for item in self.provider.expand(requested)}
        if set(returned) != set(requested):
            raise ValueError("query provider did not return exactly the requested facts")
        remaining = additional_token_budget
        updated: list[ContextItem] = []
        for item in snapshot.items:
            candidate = returned.get(item.fact_ref)
            if candidate is None:
                updated.append(item)
                continue
            self._check_scope(RecordScope.from_record(snapshot.scope), candidate.scope)
            estimate = _estimate_tokens(candidate.detail)
            if estimate > remaining:
                updated.append(item)
                continue
            remaining -= estimate
            updated.append(replace(item, detail=dict(candidate.detail)))
        spent = additional_token_budget - remaining
        return ContextSnapshot(
            snapshot_id=f"{snapshot.snapshot_id}:expanded:{canonical_hash(requested)[:12]}",
            goal=snapshot.goal,
            scope=snapshot.scope,
            skill_ids=snapshot.skill_ids,
            items=tuple(updated),
            allowed_fact_refs=snapshot.allowed_fact_refs,
            token_budget=snapshot.token_budget + additional_token_budget,
            estimated_tokens=snapshot.estimated_tokens + spent,
            permission_header=snapshot.permission_header,
            satisfied_required_evidence=snapshot.satisfied_required_evidence,
            missing_required_evidence=snapshot.missing_required_evidence,
        )

    @staticmethod
    def _check_scope(requested: RecordScope, actual: RecordScope) -> None:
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


class FakeFactQueryProvider:
    def __init__(self, facts: tuple[FactCandidate, ...]) -> None:
        self._facts = {item.fact_ref: item for item in facts}
        self.queries: list[FactQuery] = []

    def summaries(self, query: FactQuery) -> tuple[FactCandidate, ...]:
        self.queries.append(query)
        return tuple(self._facts.values())

    def expand(self, fact_refs: tuple[str, ...]) -> tuple[FactCandidate, ...]:
        return tuple(self._facts[ref] for ref in fact_refs if ref in self._facts)


def _estimate_tokens(value: Mapping[str, Any]) -> int:
    from cdm_ir.kernel.contracts import canonical_json

    return max(1, len(canonical_json(value)) // 4)


def _is_drawing_text(fact_kind: str) -> bool:
    normalized = fact_kind.lower()
    return any(token in normalized for token in ("text", "note", "annotation", "cell"))
