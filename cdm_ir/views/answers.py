"""Grounded question answering bound to exact canonical or governance records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cdm_ir.kernel.contracts import canonical_json

from .models import AnswerFact, GroundedAnswer
from .service import ViewNotFound, ViewService


class AnswerPublicationRejected(ValueError):
    pass


def render_fact(subject_ref: str, predicate: str, value: Any) -> str:
    rendered = canonical_json(value) if isinstance(value, (dict, list)) else str(value)
    return f"{subject_ref}：{predicate} = {rendered}"


@dataclass(frozen=True, slots=True)
class AnswerValidator:
    view_service: ViewService

    def validate(self, answer: GroundedAnswer) -> GroundedAnswer:
        failures: list[tuple[int, str]] = []
        for index, fact in enumerate(answer.facts):
            if not fact.text.strip():
                failures.append((index, "empty_fact"))
                continue
            anchors = sum(bool(value) for value in (
                fact.property_ref, fact.relation_revision_ref, fact.issue_ref,
            ))
            standalone_derivation = anchors == 0 and len(fact.derivation_refs) == 1
            if anchors != 1 and not standalone_derivation:
                failures.append((index, "missing_or_ambiguous_record_binding"))
                continue
            try:
                if fact.property_ref:
                    self._validate_property(fact)
                elif fact.relation_revision_ref:
                    self._validate_relation(fact)
                elif fact.issue_ref:
                    self._validate_issue(fact)
                else:
                    self._validate_derivation(fact)
            except (LookupError, ValueError) as exc:
                failures.append((index, str(exc)))
        if failures:
            raise AnswerPublicationRejected(f"answer publication rejected: {failures}")
        return answer

    def _validate_property(self, fact: AnswerFact) -> None:
        if not fact.object_revision_ref:
            raise ValueError("property_missing_object_revision")
        obj = self.view_service.get_object_by_revision(fact.object_revision_ref)
        prop = self.view_service.property_revision(
            fact.object_revision_ref, str(fact.property_ref)
        )
        prop_view = next(
            item for item in obj.properties if item.property_ref == fact.property_ref
        )
        self._assert_exact(
            fact,
            subject_ref=obj.stable_key,
            predicate=prop.property_name,
            value=prop.value,
            state=prop_view.fact_state,
            evidence_refs=prop.evidence_refs,
            derivation_refs=(prop.derivation_ref,) if prop.derivation_ref else (),
        )

    def _validate_relation(self, fact: AnswerFact) -> None:
        if not fact.object_revision_ref:
            raise ValueError("relation_missing_object_revision")
        relation = self.view_service.relation_revision(
            fact.object_revision_ref, str(fact.relation_revision_ref)
        )
        obj = self.view_service.get_object_by_revision(fact.object_revision_ref)
        relation_view = next(
            item for item in obj.relations
            if item.relation_revision_ref == fact.relation_revision_ref
        )
        self._assert_exact(
            fact,
            subject_ref=relation.source_ref,
            predicate=relation.relation_type,
            value=relation.target_ref,
            state=self._relation_state(relation_view),
            evidence_refs=relation.evidence_refs,
            derivation_refs=(relation.derivation_ref,) if relation.derivation_ref else (),
        )

    def _validate_issue(self, fact: AnswerFact) -> None:
        if not fact.object_revision_ref:
            raise ValueError("issue_missing_object_revision")
        obj = self.view_service.get_object_by_revision(fact.object_revision_ref)
        issue = self.view_service.issue_record(
            fact.object_revision_ref, str(fact.issue_ref)
        )
        state = "conflict" if "conflict" in issue.reason_code else "unknown"
        self._assert_exact(
            fact,
            subject_ref=obj.stable_key,
            predicate=issue.reason_code,
            value=issue.description,
            state=state,
            evidence_refs=issue.evidence_refs,
            derivation_refs=(),
        )

    def _validate_derivation(self, fact: AnswerFact) -> None:
        if fact.object_revision_ref:
            raise ValueError("standalone_derivation_must_not_borrow_object_revision")
        derivation = self.view_service.derivation_record(fact.derivation_refs[0])
        self._assert_exact(
            fact,
            subject_ref=derivation.stable_key,
            predicate=derivation.operation,
            value=derivation.result,
            state="deterministic",
            evidence_refs=derivation.evidence_refs,
            derivation_refs=(str(derivation.to_record()["record_id"]),),
        )

    @staticmethod
    def _relation_state(relation: Any) -> str:
        if relation.derivation_ref:
            return "deterministic"
        if relation.value_origin == "llm":
            return "llm_inference"
        return "observed"

    @staticmethod
    def _assert_exact(
        fact: AnswerFact,
        *,
        subject_ref: str,
        predicate: str,
        value: Any,
        state: str,
        evidence_refs: tuple[str, ...],
        derivation_refs: tuple[str, ...],
    ) -> None:
        expected_text = render_fact(subject_ref, predicate, value)
        checks = {
            "subject_mismatch": fact.subject_ref == subject_ref,
            "predicate_mismatch": fact.predicate == predicate,
            "value_mismatch": fact.value == value,
            "state_mismatch": fact.state == state,
            "evidence_mismatch": fact.evidence_refs == evidence_refs,
            "derivation_mismatch": fact.derivation_refs == derivation_refs,
            "text_mismatch": fact.text == expected_text,
        }
        failed = [reason for reason, passed in checks.items() if not passed]
        if failed:
            raise ValueError(";".join(failed))

class GroundedAnswerService:
    def __init__(self, view_service: ViewService) -> None:
        self.view_service = view_service
        self.validator = AnswerValidator(view_service)

    def describe_object(self, stable_key: str) -> GroundedAnswer:
        obj = self.view_service.get_object(stable_key)
        facts = [
            AnswerFact(
                text=render_fact(obj.stable_key, prop.property_name, prop.value),
                state=prop.fact_state,
                subject_ref=obj.stable_key,
                predicate=prop.property_name,
                value=prop.value,
                object_revision_ref=obj.object_revision_ref,
                evidence_refs=prop.evidence_refs,
                derivation_refs=(prop.derivation_ref,) if prop.derivation_ref else (),
                property_ref=prop.property_ref,
            )
            for prop in obj.properties
        ]
        facts.extend(
            AnswerFact(
                text=render_fact(
                    relation.source_ref, relation.relation_type, relation.target_ref
                ),
                state=AnswerValidator._relation_state(relation),
                subject_ref=relation.source_ref,
                predicate=relation.relation_type,
                value=relation.target_ref,
                object_revision_ref=obj.object_revision_ref,
                evidence_refs=relation.evidence_refs,
                derivation_refs=(relation.derivation_ref,) if relation.derivation_ref else (),
                relation_revision_ref=relation.relation_revision_ref,
            )
            for relation in obj.relations
        )
        facts.extend(
            AnswerFact(
                text=render_fact(obj.stable_key, issue.reason_code, issue.description),
                state="conflict" if "conflict" in issue.reason_code else "unknown",
                subject_ref=obj.stable_key,
                predicate=issue.reason_code,
                value=issue.description,
                object_revision_ref=obj.object_revision_ref,
                evidence_refs=issue.evidence_refs,
                issue_ref=issue.record_ref,
            )
            for issue in obj.issues
        )
        try:
            return self.validator.validate(GroundedAnswer(
                question=f"对象 {stable_key} 的正式信息是什么？",
                facts=tuple(facts),
            ))
        except ViewNotFound as exc:
            raise AnswerPublicationRejected(str(exc)) from exc
