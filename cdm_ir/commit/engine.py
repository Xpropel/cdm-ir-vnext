"""Receipt-bound atomic publication from Workspace to Canonical Ledger."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from cdm_ir.capabilities.models import CapabilitySpec, GroundedAction, ObjectAssemblySpec
from cdm_ir.dependency.graph import DependencyGraph, mandatory_consumer_dependencies
from cdm_ir.governance.models import Decision, Issue
from cdm_ir.governance.store import GovernanceStore
from cdm_ir.ground.models import DeterministicDerivation, GroundFact
from cdm_ir.kernel.commit import CommitAuthority
from cdm_ir.kernel.contracts import RecordOrigin, RecordStatus, canonical_hash, stable_id
from cdm_ir.ledger.models import (
    CanonicalObjectRevision,
    CanonicalRelationRevision,
    DocumentBinding,
    GeometryBinding,
    PropertyRevision,
    pick_latest_revision,
)
from cdm_ir.ledger.store import LedgerStore
from cdm_ir.validation.models import (
    ValidationReport,
    compute_validation_input_hash,
    compute_permission_header_hash,
    ground_content_bindings,
)
from cdm_ir.validation.authority import ValidationVerifier
from cdm_ir.workspace.models import Claim, ObjectDraft, PropertyHypothesis, RelationDraft

from .policy import CommitPolicy

_COMMIT_WRITE_LOCKS: dict[str, threading.Lock] = {}
_COMMIT_WRITE_LOCKS_GUARD = threading.Lock()


def _commit_write_lock(root: str | Path) -> threading.Lock:
    key = str(Path(root).expanduser().resolve())
    with _COMMIT_WRITE_LOCKS_GUARD:
        lock = _COMMIT_WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _COMMIT_WRITE_LOCKS[key] = lock
        return lock


@dataclass(frozen=True, slots=True)
class CommitResult:
    outcome: str
    rationale: str
    decision_ref: str
    canonical_ref: str | None = None
    ledger_refs: tuple[str, ...] = ()
    issue_refs: tuple[str, ...] = ()
    receipt_ref: str | None = None
    transaction_id: str | None = None
    invalidation_metadata: Mapping[str, Any] = field(default_factory=dict)


class CommitEngine:
    def __init__(
        self,
        ledger_store: LedgerStore,
        governance_store: GovernanceStore,
        *,
        authority: CommitAuthority,
        validation_verifier: ValidationVerifier,
        policy: CommitPolicy | None = None,
        dependency_graph: DependencyGraph | None = None,
    ) -> None:
        if ledger_store.trusted_authority is not authority:
            raise ValueError("CommitEngine and LedgerStore must share one CommitAuthority")
        if governance_store.trusted_authority is not authority:
            raise ValueError("CommitEngine and GovernanceStore must share one CommitAuthority")
        if ledger_store.bundle_root != governance_store.bundle_root:
            raise ValueError("Ledger and Governance stores must share one commit bundle root")
        self.ledger_store = ledger_store
        self.governance_store = governance_store
        self.authority = authority
        if not isinstance(validation_verifier, ValidationVerifier):
            raise TypeError("CommitEngine requires a verify-only ValidationVerifier")
        self.validation_verifier = validation_verifier
        self.policy = policy or CommitPolicy()
        self.dependency_graph = dependency_graph or DependencyGraph()

    def commit_object(
        self,
        *,
        action: GroundedAction,
        capability: CapabilitySpec,
        assembly: ObjectAssemblySpec,
        draft: ObjectDraft,
        property_hypotheses: Iterable[PropertyHypothesis],
        ground_facts: Iterable[GroundFact | DeterministicDerivation],
        validation: ValidationReport,
        relation_drafts: Iterable[RelationDraft] = (),
        claims: Iterable[Claim] = (),
        actor_ref: str = "commit-engine:vnext@2.0.0",
        failpoint: str | None = None,
    ) -> CommitResult:
        hypotheses = tuple(property_hypotheses)
        ground_records = tuple(ground_facts)
        relations = tuple(relation_drafts)
        claim_records = tuple(claims)
        self._verify_commit_inputs(
            action, capability, assembly, draft, hypotheses, ground_records,
            relations, claim_records, validation,
        )
        with _commit_write_lock(self.ledger_store.bundle_root):
            outcome, rationale = self.policy.decide(draft, capability, validation)
            issue_refs = list(validation.issue_refs)
            if outcome in {"provisional", "human_review"}:
                issue_refs.append(self._policy_issue(draft, outcome, rationale))

            ground_hashes = tuple(content_hash for _, content_hash in validation.ground_content_hashes)
            ticket = self.authority.issue_ticket(validation.content_hash, ground_hashes)
            target_refs = (self._ref(draft),) + tuple(self._ref(item) for item in relations)
            decision = Decision(
                stable_key=stable_id(
                    "commit-decision", self._ref(draft), validation.report_id, outcome
                ),
                scope=draft.scope,
                target_refs=target_refs,
                action="commit_object",
                outcome=outcome,
                rationale=rationale,
                policy_ref=self.policy.policy_ref,
                actor_ref=actor_ref,
                validator_refs=validation.validator_refs,
                origin=RecordOrigin.COMMIT,
                evidence_refs=draft.evidence_refs,
                issue_refs=tuple(issue_refs),
                validation_report_hash=validation.content_hash,
                input_ground_hashes=ground_hashes,
                commit_receipt_ref=ticket.receipt_ref,
            )
            decision_ref = self._ref(decision)

            records: tuple[Any, ...] = ()
            if outcome in {"accepted", "provisional"}:
                status = (
                    RecordStatus.COMMITTED if outcome == "accepted" else RecordStatus.PROVISIONAL
                )
                records = self._build_records(
                    ticket.receipt_ref, decision_ref, status, assembly, draft, hypotheses,
                    ground_records, relations, claim_records, validation, tuple(issue_refs),
                )
            invalidation_metadata: Mapping[str, Any] = {}
            dependency_manifest: Mapping[str, Any] = {
                "manifest_version": "1.0.0", "entries": []
            }
            if records:
                dependency_manifest, invalidation_metadata = self._build_dependency_manifest(
                    action, capability, ground_records, records
                )
            bundle = self.authority.finalize(
                ticket, decision, records, dependency_manifest=dependency_manifest
            )
            receipt_ref = self.ledger_store.publish_bundle(
                bundle, dependency_graph=self.dependency_graph, failpoint=failpoint
            )
            canonical = next(
                (item for item in records if isinstance(item, CanonicalObjectRevision)), None
            )
            return CommitResult(
                outcome=outcome,
                rationale=rationale,
                decision_ref=decision_ref,
                canonical_ref=self._ref(canonical) if canonical else None,
                ledger_refs=tuple(self._ref(item) for item in records),
                issue_refs=tuple(sorted(set(issue_refs))),
                receipt_ref=receipt_ref,
                transaction_id=ticket.transaction_id,
                invalidation_metadata=invalidation_metadata,
            )

    def _verify_commit_inputs(
        self,
        action: GroundedAction,
        capability: CapabilitySpec,
        assembly: ObjectAssemblySpec,
        draft: ObjectDraft,
        hypotheses: tuple[PropertyHypothesis, ...],
        ground_records: tuple[GroundFact | DeterministicDerivation, ...],
        relations: tuple[RelationDraft, ...],
        claims: tuple[Claim, ...],
        validation: ValidationReport,
    ) -> None:
        if not isinstance(draft, ObjectDraft):
            raise TypeError("Commit Engine accepts ObjectDraft workspace records only")
        self.validation_verifier.verify(
            validation.execution_receipt,
            report=validation,
            assembly_hash=canonical_hash(assembly.to_dict()),
            scope_hash=canonical_hash(action.scope.to_record()),
            permission_header_hash=compute_permission_header_hash(action),
        )
        if validation.subject_ref != self._ref(draft):
            raise ValueError("validation report belongs to another draft")
        if validation.context_snapshot_hash != action.context_snapshot_hash:
            raise ValueError("validation report belongs to another context snapshot")
        if validation.capability_content_hash != capability.content_hash:
            raise ValueError("validation report capability hash changed before commit")
        if (
            validation.skill_content_hash != action.skill_content_hash
            or validation.schema_content_hashes != action.schema_content_hashes
            or validation.model_version_hash != action.model_version_hash
        ):
            raise ValueError("validation environment version hashes changed before commit")
        if validation.action_hash != self._hash(action.to_dict()):
            raise ValueError("validation report action hash changed before commit")
        current_ground = ground_content_bindings(ground_records)
        if validation.ground_content_hashes != current_ground:
            raise ValueError("Ground content changed after validation")
        expected_input_hash = compute_validation_input_hash(
            action, capability, assembly, draft, hypotheses, ground_records,
            relations, claims,
        )
        if validation.validation_input_hash != expected_input_hash:
            raise ValueError("validation report does not bind this exact commit input")
        if set(validation.required_validator_ids) - set(validation.validator_proofs):
            raise ValueError("validation report is missing required validator proofs")
        spec_props = {item.property_name: item for item in assembly.properties}
        hypothesis_by_name = {item.property_name: item for item in hypotheses}
        if len(hypothesis_by_name) != len(hypotheses) or set(spec_props) != set(hypothesis_by_name):
            raise ValueError("assembly properties and Workspace hypotheses must match exactly")
        for name, assertion in spec_props.items():
            hypothesis = hypothesis_by_name[name]
            if (
                assertion.value != hypothesis.value
                or assertion.value_state != hypothesis.value_state
                or assertion.evidence_refs != hypothesis.evidence_refs
                or assertion.derivation_ref != hypothesis.derivation_ref
            ):
                raise ValueError(f"Workspace hypothesis differs from validated assembly: {name}")
        if set(draft.relation_draft_refs) != {self._ref(item) for item in relations}:
            raise ValueError("RelationDraft set differs from validated ObjectDraft")
        if claims:
            claim_by_predicate = {item.predicate: item for item in claims}
            if len(claim_by_predicate) != len(claims) or set(claim_by_predicate) != set(spec_props):
                raise ValueError("Claim set differs from validated assembly properties")
            for name, assertion in spec_props.items():
                claim = claim_by_predicate[name]
                if (
                    claim.subject_ref != draft.stable_key
                    or claim.value != assertion.value
                    or claim.evidence_refs != assertion.evidence_refs
                    or claim.derivation_ref != assertion.derivation_ref
                ):
                    raise ValueError(f"Claim differs from validated assembly: {name}")

    def _build_records(
        self,
        receipt_ref: str,
        decision_ref: str,
        status: RecordStatus,
        assembly: ObjectAssemblySpec,
        draft: ObjectDraft,
        hypotheses: tuple[PropertyHypothesis, ...],
        ground_records: tuple[GroundFact | DeterministicDerivation, ...],
        relation_drafts: tuple[RelationDraft, ...],
        claims: tuple[Claim, ...],
        validation: ValidationReport,
        issue_refs: tuple[str, ...],
    ) -> tuple[Any, ...]:
        properties, new_properties = self._properties(
            receipt_ref, status, draft, assembly, hypotheses, claims, validation, issue_refs
        )
        geometries = self._geometry_bindings(
            receipt_ref, status, draft, assembly, ground_records, validation, issue_refs
        )
        documents = self._document_bindings(
            receipt_ref, decision_ref, status, draft, assembly, validation, issue_refs
        )
        relations = self._relations(
            receipt_ref, decision_ref, status, relation_drafts, validation, issue_refs
        )
        latest = self._latest(CanonicalObjectRevision, draft.stable_key)
        canonical = CanonicalObjectRevision(
            stable_key=draft.stable_key,
            revision=1 if latest is None else latest.revision + 1,
            supersedes_refs=() if latest is None else (self._ref(latest),),
            scope=draft.scope,
            canonical_object_type=assembly.object_type,
            properties=properties,
            source_draft_refs=(self._ref(draft),),
            decision_refs=(decision_ref,),
            validator_refs=validation.validator_refs,
            geometry_binding_refs=tuple(self._ref(item) for item in geometries),
            document_binding_refs=tuple(self._ref(item) for item in documents),
            relation_refs=tuple(self._ref(item) for item in relations),
            issue_refs=issue_refs,
            status=status,
            commit_receipt_ref=receipt_ref,
        )
        return (*new_properties, *geometries, *documents, *relations, canonical)

    def _properties(
        self, receipt_ref, status, draft, assembly, hypotheses, claims, validation, issue_refs
    ) -> tuple[tuple[PropertyRevision, ...], tuple[PropertyRevision, ...]]:
        by_name = {item.property_name: item for item in hypotheses}
        claims_by_predicate = {item.predicate: item for item in claims}
        result = []
        newly_written = []
        for assertion in assembly.properties:
            key = stable_id("canonical-property", draft.stable_key, assertion.property_name)
            previous = self._latest(PropertyRevision, key)
            if (
                previous is not None
                and previous.value == assertion.value
                and previous.value_state == assertion.value_state
            ):
                result.append(previous)
                continue
            created = PropertyRevision(
                stable_key=key,
                revision=1 if previous is None else previous.revision + 1,
                supersedes_refs=() if previous is None else (self._ref(previous),),
                scope=draft.scope,
                subject_ref=draft.stable_key,
                property_name=assertion.property_name,
                value=assertion.value,
                value_state=assertion.value_state,
                value_origin=draft.origin.value,
                evidence_refs=assertion.evidence_refs,
                derivation_ref=assertion.derivation_ref,
                claim_refs=(
                    (self._ref(claims_by_predicate[assertion.property_name]),)
                    if assertion.property_name in claims_by_predicate else
                    (self._ref(by_name[assertion.property_name]),)
                ),
                validator_refs=validation.validator_refs,
                alternatives=assertion.alternatives,
                issue_refs=issue_refs,
                status=status,
                commit_receipt_ref=receipt_ref,
            )
            result.append(created)
            newly_written.append(created)
        return tuple(result), tuple(newly_written)

    def _geometry_bindings(
        self, receipt_ref, status, draft, assembly, ground_records, validation, issue_refs
    ) -> tuple[GeometryBinding, ...]:
        by_ref = {self._ref(item): item for item in ground_records}
        result = []
        for geometry_ref in assembly.geometry_fact_refs:
            fact = by_ref[geometry_ref]
            key = stable_id("geometry-binding", draft.stable_key, geometry_ref)
            previous = self._latest(GeometryBinding, key)
            result.append(GeometryBinding(
                stable_key=key,
                revision=1 if previous is None else previous.revision + 1,
                supersedes_refs=() if previous is None else (self._ref(previous),),
                scope=draft.scope,
                subject_ref=draft.stable_key,
                geometry_fact_refs=(geometry_ref,),
                coordinate_system_ref=str(fact.coordinate_system_ref),
                validator_refs=validation.validator_refs,
                issue_refs=issue_refs,
                status=status,
                commit_receipt_ref=receipt_ref,
            ))
        return tuple(result)

    def _document_bindings(
        self, receipt_ref, decision_ref, status, draft, assembly, validation, issue_refs
    ) -> tuple[DocumentBinding, ...]:
        result = []
        for document_ref in assembly.document_fact_refs:
            key = stable_id("document-binding", draft.stable_key, document_ref)
            previous = self._latest(DocumentBinding, key)
            result.append(DocumentBinding(
                stable_key=key,
                revision=1 if previous is None else previous.revision + 1,
                supersedes_refs=() if previous is None else (self._ref(previous),),
                scope=draft.scope,
                subject_ref=draft.stable_key,
                document_fact_refs=(document_ref,),
                role="source_document",
                evidence_refs=(document_ref,),
                validator_refs=validation.validator_refs,
                issue_refs=issue_refs,
                source_draft_refs=(self._ref(draft),),
                decision_refs=(decision_ref,),
                status=status,
                commit_receipt_ref=receipt_ref,
            ))
        return tuple(result)

    def _relations(
        self, receipt_ref, decision_ref, status, relation_drafts, validation, issue_refs
    ) -> tuple[CanonicalRelationRevision, ...]:
        result = []
        for draft in relation_drafts:
            previous = self._latest(CanonicalRelationRevision, draft.stable_key)
            result.append(CanonicalRelationRevision(
                stable_key=draft.stable_key,
                revision=1 if previous is None else previous.revision + 1,
                supersedes_refs=() if previous is None else (self._ref(previous),),
                scope=draft.scope,
                relation_type=draft.relation_type,
                source_ref=draft.source_ref,
                target_ref=draft.target_ref,
                evidence_refs=draft.evidence_refs,
                derivation_ref=draft.derivation_ref,
                source_draft_refs=(self._ref(draft),),
                decision_refs=(decision_ref,),
                validator_refs=validation.validator_refs,
                issue_refs=issue_refs,
                status=status,
                commit_receipt_ref=receipt_ref,
            ))
        return tuple(result)

    def _policy_issue(self, draft: ObjectDraft, outcome: str, rationale: str) -> str:
        issue = Issue(
            stable_key=stable_id("commit-policy-issue", self._ref(draft), outcome, rationale),
            scope=draft.scope,
            issue_kind="commit_policy_hold",
            subject_refs=(self._ref(draft),),
            reason_code=outcome,
            description=rationale,
            origin=RecordOrigin.COMMIT,
            evidence_refs=draft.evidence_refs,
        )
        reference = self._ref(issue)
        existing = {self._ref(item) for item in self.governance_store.iter_records()}
        if reference not in existing:
            self.governance_store.append(issue)
        return reference

    def _build_dependency_manifest(self, action, capability, ground_records, records):
        sources = tuple(sorted({
            *(self._ref(item) for item in ground_records),
            f"action:{self._hash(action.to_dict())}",
            f"skill:{action.skill_content_hash}",
            f"capability:{capability.content_hash}",
            *(f"schema:{item}" for item in action.schema_content_hashes),
            f"model:{action.model_version_hash}",
        }))
        targets = tuple(self._ref(item) for item in records)
        entries = []
        for item, target in zip(records, targets):
            revision_sources = tuple(sorted(set(
                sources + tuple(getattr(item, "supersedes_refs", ()))
            )))
            entries.append({
                "dependent_ref": target,
                "input_refs": list(revision_sources),
                "target_kind": "revision",
            })
        canonical = next(
            item for item in records if isinstance(item, CanonicalObjectRevision)
        )
        consumers = mandatory_consumer_dependencies(
            stable_key=canonical.stable_key,
            canonical_ref=self._ref(canonical),
            record_refs=targets,
            supersedes_refs=canonical.supersedes_refs,
            geometry_binding_refs=canonical.geometry_binding_refs,
            property_revision_refs=(
                self._ref(item) for item in canonical.properties
            ),
        )
        for consumer_ref, (kind, consumer_sources) in consumers.items():
            entries.append({
                "dependent_ref": consumer_ref,
                "input_refs": list(consumer_sources),
                "target_kind": kind,
            })
        manifest = {
            "manifest_version": "1.0.0",
            "entries": sorted(entries, key=lambda item: item["dependent_ref"]),
        }
        metadata = {
            "dependency_sources": sources,
            "registered_revision_refs": targets,
            "registered_consumer_refs": tuple(consumers),
        }
        return manifest, metadata

    def _latest(self, model_type, stable_key):
        matches = [
            item for item in self.ledger_store.iter_records()
            if isinstance(item, model_type) and item.stable_key == stable_key
        ]
        return pick_latest_revision(matches)

    @staticmethod
    def _ref(value: Any) -> str:
        return str(value.to_record()["record_id"])

    @staticmethod
    def _hash(value: Any) -> str:
        return canonical_hash(value)
