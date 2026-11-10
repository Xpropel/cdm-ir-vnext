"""Canonical-only object browsing with a separate, explicit preview boundary."""

from __future__ import annotations

from typing import Any

from cdm_ir.governance.models import Decision, Issue
from cdm_ir.governance.store import GovernanceStore
from cdm_ir.ground.models import DeterministicDerivation
from cdm_ir.ground.store import GroundStore
from cdm_ir.kernel.contracts import RecordStatus
from cdm_ir.ledger.models import (
    CanonicalObjectRevision,
    CanonicalRelationRevision,
    DocumentBinding,
    PropertyRevision,
    pick_latest_revision,
)
from cdm_ir.ledger.store import LedgerStore
from cdm_ir.workspace.models import (
    ObjectDraft,
    PropertyHypothesis,
    RelationDraft,
    UnresolvedSlot,
)
from cdm_ir.workspace.store import WorkspaceStore

from .models import (
    CanonicalObjectView,
    DocumentView,
    DraftPreviewView,
    GovernanceView,
    PropertyView,
    RelationView,
)


class ViewNotFound(LookupError):
    pass


class PreviewModeRequired(PermissionError):
    pass


class ViewService:
    """Read models from one Ledger; Workspace is visible only through preview()."""

    def __init__(
        self,
        ledger_store: LedgerStore,
        *,
        ground_store: GroundStore | None = None,
        governance_store: GovernanceStore | None = None,
        workspace_store: WorkspaceStore | None = None,
    ) -> None:
        self.ledger_store = ledger_store
        self.ground_store = ground_store
        self.governance_store = governance_store
        self.workspace_store = workspace_store
        self._accepted_memo: tuple[Any, tuple[CanonicalObjectRevision, ...]] | None = None

    def _stores_version(self) -> Any | None:
        """Combined change token for the stores feeding _accepted_objects."""
        ledger = self.ledger_store.version()
        if ledger is None:
            return None
        governance = (
            self.governance_store.version()
            if self.governance_store is not None else None
        )
        return (ledger, governance)

    def browse_objects(self) -> tuple[CanonicalObjectView, ...]:
        latest = self._latest_accepted_objects()
        return tuple(self._canonical_view(item, current=True) for item in latest)

    def get_object(
        self, stable_key: str, *, revision_ref: str | None = None
    ) -> CanonicalObjectView:
        accepted = self._accepted_objects()
        matches = [item for item in accepted if item.stable_key == stable_key]
        if revision_ref is not None:
            matches = [item for item in matches if self._ref(item) == revision_ref]
        if not matches:
            raise ViewNotFound(f"no accepted canonical object for {stable_key!r}")
        selected = pick_latest_revision(matches)
        current = pick_latest_revision(
            item for item in accepted if item.stable_key == stable_key
        )
        current_ref = self._ref(current)
        return self._canonical_view(selected, current=self._ref(selected) == current_ref)

    def preview(self, stable_key: str, *, preview: bool = False) -> DraftPreviewView:
        if not preview:
            raise PreviewModeRequired("provisional drafts require preview=True")
        if self.workspace_store is None:
            raise ViewNotFound("Workspace preview is not configured")
        decisions = [
            item for item in self._governance_records() if isinstance(item, Decision)
            and item.outcome in {"provisional", "human_review"}
        ]
        draft_by_ref = {
            self._ref(item): item for item in self.workspace_store.iter_records()
            if isinstance(item, ObjectDraft) and item.stable_key == stable_key
        }
        eligible = [
            item for item in decisions if any(ref in draft_by_ref for ref in item.target_refs)
        ]
        if not eligible:
            raise ViewNotFound(f"no provisional preview for {stable_key!r}")
        decision = eligible[-1]
        draft_ref = next(ref for ref in decision.target_refs if ref in draft_by_ref)
        draft = draft_by_ref[draft_ref]
        provisional_records = tuple(
            item for item in self.ledger_store.iter_records()
            if isinstance(item, CanonicalObjectRevision)
            and item.stable_key == stable_key
            and item.status is RecordStatus.PROVISIONAL
            and item.decision_refs == (self._ref(decision),)
            and item.commit_receipt_ref == decision.commit_receipt_ref
        )
        if decision.outcome == "provisional" and not provisional_records:
            raise ViewNotFound("provisional Decision lacks a complete Ledger revision")
        provisional_ref = None
        if provisional_records:
            provisional_ref = self._ref(max(
                provisional_records, key=lambda item: item.revision
            ))
        hypotheses = {
            self._ref(item): item for item in self.workspace_store.iter_records()
            if isinstance(item, PropertyHypothesis)
        }
        slots = {
            self._ref(item): item for item in self.workspace_store.iter_records()
            if isinstance(item, UnresolvedSlot)
        }
        properties = tuple(
            self._hypothesis_view(hypotheses[ref])
            for ref in draft.property_hypothesis_refs if ref in hypotheses
        )
        unresolved_slots = tuple(
            {
                "slot_ref": ref,
                "slot_name": slots[ref].slot_name,
                "reason_code": slots[ref].reason_code,
                "required_for_commit": slots[ref].required_for_commit,
                "evidence_refs": list(slots[ref].evidence_refs),
            }
            for ref in draft.unresolved_slot_refs if ref in slots
        )
        related = self._governance_for_refs({draft_ref, draft.stable_key})
        return DraftPreviewView(
            draft_ref=draft_ref,
            provisional_revision_ref=provisional_ref,
            stable_key=draft.stable_key,
            object_type=draft.proposed_object_type,
            properties=properties,
            geometry_fact_refs=draft.geometry_fact_refs,
            unresolved_slots=unresolved_slots,
            issues=tuple(item for item in related if item.record_type == "Issue"),
            decisions=tuple(item for item in related if item.record_type == "Decision"),
            publication_state=f"{decision.outcome}_preview",
        )

    def evidence(self, reference: str) -> dict[str, Any]:
        if self.ground_store is None:
            raise ViewNotFound("Ground evidence browsing is not configured")
        for item in self.ground_store.iter_records():
            if self._ref(item) == reference:
                return item.to_record()
        raise ViewNotFound(f"unknown Ground reference: {reference!r}")

    def canonical_record(self, revision_ref: str) -> CanonicalObjectRevision:
        for item in self._accepted_objects():
            if self._ref(item) == revision_ref:
                return item
        raise ViewNotFound(f"unknown accepted object revision: {revision_ref!r}")

    def property_revision(
        self, object_revision_ref: str, property_ref: str
    ) -> PropertyRevision:
        obj = self.canonical_record(object_revision_ref)
        for item in obj.properties:
            if self._ref(item) == property_ref and item.subject_ref == obj.stable_key:
                return item
        raise ViewNotFound("property does not belong to the object revision")

    def relation_revision(
        self, object_revision_ref: str, relation_ref: str
    ) -> CanonicalRelationRevision:
        obj = self.canonical_record(object_revision_ref)
        visible = {item.relation_revision_ref for item in self._relations_for(obj)}
        if relation_ref not in visible:
            raise ViewNotFound("relation does not belong to the object revision")
        for item in self.ledger_store.iter_records():
            if isinstance(item, CanonicalRelationRevision) and self._ref(item) == relation_ref:
                return item
        raise ViewNotFound(f"unknown canonical relation: {relation_ref!r}")

    def issue_record(self, object_revision_ref: str, issue_ref: str) -> Issue:
        obj = self.get_object_by_revision(object_revision_ref)
        if issue_ref not in {item.record_ref for item in obj.issues}:
            raise ViewNotFound("Issue does not belong to the object revision")
        for item in self._governance_records():
            if isinstance(item, Issue) and self._ref(item) == issue_ref:
                return item
        raise ViewNotFound(f"unknown Issue: {issue_ref!r}")

    def derivation_record(self, derivation_ref: str) -> DeterministicDerivation:
        if self.ground_store is not None:
            for item in self.ground_store.iter_records():
                if isinstance(item, DeterministicDerivation) and self._ref(item) == derivation_ref:
                    return item
        raise ViewNotFound(f"unknown deterministic derivation: {derivation_ref!r}")

    def get_object_by_revision(self, revision_ref: str) -> CanonicalObjectView:
        record = self.canonical_record(revision_ref)
        latest = {self._ref(item) for item in self._latest_accepted_objects()}
        if revision_ref not in latest:
            raise ViewNotFound("answers may bind only the current accepted revision")
        return self._canonical_view(record, current=True)

    def _accepted_objects(self) -> tuple[CanonicalObjectRevision, ...]:
        # canonical_record / get_object re-derive this set once per lookup;
        # browse does one lookup per object, which turned each browse into an
        # O(objects x ledger) rescan. Memoize per underlying store state.
        memo = self._accepted_memo
        key = self._stores_version()
        if memo is not None and key is not None and memo[0] == key:
            return memo[1]
        decisions = {
            self._ref(item): item for item in self._governance_records()
            if isinstance(item, Decision)
        }
        result = []
        for item in self.ledger_store.iter_records():
            if not isinstance(item, CanonicalObjectRevision):
                continue
            if item.status is not RecordStatus.COMMITTED:
                continue
            if not item.commit_receipt_ref:
                continue
            if not item.decision_refs:
                continue
            if not all(
                ref in decisions
                and decisions[ref].outcome == "accepted"
                and decisions[ref].commit_receipt_ref == item.commit_receipt_ref
                for ref in item.decision_refs
            ):
                continue
            result.append(item)
        accepted = tuple(result)
        # Reading may have primed the ledger cache; recompute so the memo
        # carries a usable token instead of staying permanently cold.
        key = self._stores_version()
        if key is not None:
            self._accepted_memo = (key, accepted)
        return accepted

    def _latest_accepted_objects(self) -> tuple[CanonicalObjectRevision, ...]:
        grouped: dict[str, list[CanonicalObjectRevision]] = {}
        for item in self._accepted_objects():
            grouped.setdefault(item.stable_key, []).append(item)
        latest = {
            key: pick_latest_revision(items)
            for key, items in grouped.items()
        }
        return tuple(latest[key] for key in sorted(latest) if latest[key] is not None)

    def _canonical_view(
        self, item: CanonicalObjectRevision, *, current: bool
    ) -> CanonicalObjectView:
        linked_refs = {self._ref(item), item.stable_key, *item.source_draft_refs}
        if self.workspace_store is not None:
            linked_refs.update(
                self._ref(draft) for draft in self.workspace_store.iter_records()
                if isinstance(draft, ObjectDraft) and draft.stable_key == item.stable_key
            )
        governance = self._governance_for_refs(linked_refs | set(item.issue_refs))
        relations = self._relations_for(item)
        conflict = any(
            entry.record_type == "Issue" and "conflict" in entry.reason_code
            for entry in governance
        )
        properties = tuple(self._property_view(prop, conflict=conflict) for prop in item.properties)
        documents = self._documents_for(item)
        decision_by_ref = {entry.record_ref: entry for entry in governance}
        decisions = tuple(
            decision_by_ref[ref] for ref in item.decision_refs if ref in decision_by_ref
        )
        return CanonicalObjectView(
            object_revision_ref=self._ref(item),
            stable_key=item.stable_key,
            revision=item.revision,
            object_type=item.canonical_object_type,
            properties=properties,
            geometry_binding_refs=item.geometry_binding_refs,
            documents=documents,
            relations=relations,
            issues=tuple(entry for entry in governance if entry.record_type == "Issue"),
            decisions=decisions,
            current=current,
        )

    def _documents_for(self, obj: CanonicalObjectRevision) -> tuple[DocumentView, ...]:
        expected = set(obj.document_binding_refs)
        records = tuple(
            item for item in self.ledger_store.iter_records()
            if isinstance(item, DocumentBinding)
        )
        committed = tuple(
            item for item in records if item.status is RecordStatus.COMMITTED
        )
        latest = {
            item.stable_key: max(
                (
                    candidate for candidate in committed
                    if candidate.stable_key == item.stable_key
                ),
                key=lambda candidate: candidate.revision,
            )
            for item in committed
        }
        return tuple(
            DocumentView(
                document_binding_ref=self._ref(item), role=item.role,
                document_fact_refs=item.document_fact_refs,
                evidence_refs=item.evidence_refs, issue_refs=item.issue_refs,
            )
            for item in committed
            if self._ref(item) in expected
            and item.subject_ref == obj.stable_key
            and item.status is RecordStatus.COMMITTED
            and item.commit_receipt_ref == obj.commit_receipt_ref
            and latest[item.stable_key].revision == item.revision
        )

    def _relations_for(self, obj: CanonicalObjectRevision) -> tuple[RelationView, ...]:
        accepted_decisions = {
            self._ref(item) for item in self._governance_records()
            if isinstance(item, Decision) and item.outcome == "accepted"
        }
        latest: dict[str, CanonicalRelationRevision] = {}
        identity_refs = {obj.stable_key, self._ref(obj)}
        expected_refs = set(obj.relation_refs)
        for item in self.ledger_store.iter_records():
            if not isinstance(item, CanonicalRelationRevision):
                continue
            if not item.decision_refs or not set(item.decision_refs).issubset(accepted_decisions):
                continue
            if self._ref(item) not in expected_refs:
                continue
            if item.status is not RecordStatus.COMMITTED:
                continue
            if item.commit_receipt_ref != obj.commit_receipt_ref:
                continue
            if item.source_ref not in identity_refs and item.target_ref not in identity_refs:
                continue
            if item.stable_key not in latest or item.revision > latest[item.stable_key].revision:
                latest[item.stable_key] = item
        return tuple(
            RelationView(
                relation_revision_ref=self._ref(item),
                relation_type=item.relation_type,
                source_ref=item.source_ref,
                target_ref=item.target_ref,
                value_origin=self._relation_origin(item),
                evidence_refs=item.evidence_refs,
                derivation_ref=item.derivation_ref,
            )
            for item in (latest[key] for key in sorted(latest))
        )

    def _relation_origin(self, relation: CanonicalRelationRevision) -> str:
        if self.workspace_store is None:
            return "unknown"
        origins = {
            item.origin.value for item in self.workspace_store.iter_records()
            if isinstance(item, RelationDraft)
            and self._ref(item) in set(relation.source_draft_refs)
        }
        for origin in ("llm", "human", "code"):
            if origin in origins:
                return origin
        return "unknown"

    def _governance_for_refs(self, refs: set[str]) -> tuple[GovernanceView, ...]:
        result = []
        for item in self._governance_records():
            if isinstance(item, Issue):
                linked = set(item.subject_refs) | {self._ref(item)}
                if not linked.intersection(refs):
                    continue
                result.append(GovernanceView(
                    record_ref=self._ref(item), record_type="Issue",
                    state=item.status.value, reason_code=item.reason_code,
                    description=item.description, evidence_refs=item.evidence_refs,
                ))
            elif isinstance(item, Decision):
                linked = set(item.target_refs) | set(item.issue_refs) | {self._ref(item)}
                if not linked.intersection(refs):
                    continue
                result.append(GovernanceView(
                    record_ref=self._ref(item), record_type="Decision",
                    state=item.outcome, reason_code=item.action,
                    description=item.rationale, evidence_refs=item.evidence_refs,
                ))
        return tuple(result)

    def _governance_records(self) -> tuple[Any, ...]:
        if self.governance_store is None:
            return ()
        return tuple(self.governance_store.iter_records())

    @classmethod
    def _property_view(cls, prop: Any, *, conflict: bool = False) -> PropertyView:
        if conflict and prop.issue_refs:
            state = "conflict"
        elif prop.value is None or prop.value_state in {"unknown", "unresolved"}:
            state = "unknown"
        elif prop.derivation_ref:
            state = "deterministic"
        elif prop.value_origin == "llm":
            state = "llm_inference"
        elif prop.value_origin == "code":
            state = "observed"
        else:
            state = "observed"
        return PropertyView(
            property_ref=cls._ref(prop), property_name=prop.property_name,
            value=prop.value, fact_state=state, value_state=prop.value_state,
            value_origin=prop.value_origin, evidence_refs=prop.evidence_refs,
            derivation_ref=prop.derivation_ref, validator_refs=prop.validator_refs,
            alternatives=prop.alternatives, issue_refs=prop.issue_refs,
        )

    @classmethod
    def _hypothesis_view(cls, prop: PropertyHypothesis) -> PropertyView:
        if prop.value is None or prop.value_state in {"unknown", "unresolved"}:
            state = "unknown"
        elif prop.derivation_ref:
            state = "deterministic"
        elif prop.origin.value == "llm":
            state = "llm_inference"
        else:
            state = "observed"
        return PropertyView(
            property_ref=cls._ref(prop), property_name=prop.property_name,
            value=prop.value, fact_state=state, value_state=prop.value_state,
            value_origin=prop.origin.value, evidence_refs=prop.evidence_refs,
            derivation_ref=prop.derivation_ref, validator_refs=prop.validator_refs,
            alternatives=prop.alternatives, issue_refs=prop.issue_refs,
        )

    @staticmethod
    def _ref(value: Any) -> str:
        # to_record() serializes the whole record (properties included) just to
        # read one key; deserialized models always carry record_id directly.
        record_id = getattr(value, "record_id", None)
        if record_id:
            return str(record_id)
        return str(value.to_record()["record_id"])
