"""Executable vertical slices sharing the production vNext stores and services."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cdm_ir.capabilities import (
    CapabilitySpec,
    GroundedAction,
    ObjectAssemblySpec,
    PropertyAssertion,
    PropertySpec,
)
from cdm_ir.ground import DeterministicDerivation, GroundFact
from cdm_ir.kernel.contracts import RecordOrigin, RecordScope, canonical_hash
from cdm_ir.ledger.models import CanonicalObjectRevision
from cdm_ir.validation import ValidationContext
from cdm_ir.workspace.models import ObjectDraft, PropertyHypothesis, UnresolvedSlot


OPEN_OBJECT = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
}


@dataclass(frozen=True, slots=True)
class SliceExecution:
    path: str
    input_fact_refs: tuple[str, ...]
    draft_ref: str
    validation_report_id: str
    validation_passed: bool
    decision_ref: str
    outcome: str
    revision_ref: str | None
    view: dict[str, Any]
    issue_refs: tuple[str, ...]
    relation_draft_refs: tuple[str, ...] = ()
    document_fact_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "input_fact_refs": list(self.input_fact_refs),
            "draft_ref": self.draft_ref,
            "validation": {
                "report_id": self.validation_report_id,
                "passed": self.validation_passed,
            },
            "decision_ref": self.decision_ref,
            "outcome": self.outcome,
            "revision_ref": self.revision_ref,
            "view": dict(self.view),
            "issue_refs": list(self.issue_refs),
            "relation_draft_refs": list(self.relation_draft_refs),
            "document_fact_refs": list(self.document_fact_refs),
        }


@dataclass(frozen=True, slots=True)
class ClosureAcceptanceSummary:
    paths: tuple[SliceExecution, ...]
    prohibited_attempts: tuple[dict[str, Any], ...]
    shared_ledger_object_refs: tuple[str, ...]

    @property
    def passed(self) -> bool:
        by_path = {item.path: item for item in self.paths}
        paths_ok = (
            set(by_path) == {"deterministic", "hybrid", "llm_led"}
            and by_path["deterministic"].outcome == "accepted"
            and by_path["hybrid"].outcome == "accepted"
            and by_path["llm_led"].outcome == "provisional"
            and by_path["llm_led"].view.get("publication_state")
            == "provisional_preview"
            and by_path["llm_led"].revision_ref
            == by_path["llm_led"].view.get("provisional_revision_ref")
            and all(item.view for item in self.paths)
        )
        attempts_ok = bool(self.prohibited_attempts) and all(
            item["blocked"] and not item["entered_view"]
            for item in self.prohibited_attempts
        )
        return paths_ok and attempts_ok

    def to_dict(self) -> dict[str, Any]:
        body = {
            "passed": self.passed,
            "paths": [item.to_dict() for item in self.paths],
            "prohibited_attempts": [dict(item) for item in self.prohibited_attempts],
            "shared_ledger_object_refs": list(self.shared_ledger_object_refs),
        }
        body["content_hash"] = canonical_hash(body)
        return body


class VerticalSliceRunner:
    """Run three product paths through one Ground/Workspace/Ledger/Governance set."""

    def __init__(self, root: str | Path, fixture_path: str | Path | None = None) -> None:
        self.root = Path(root)
        fixture = Path(fixture_path) if fixture_path else Path(__file__).with_name("fixtures") / "vertical_slices.json"
        payload = json.loads(fixture.read_text(encoding="utf-8"))
        self.scope = RecordScope.from_record(payload["scope"])
        from cdm_ir.vnext import ProjectRuntime

        self.runtime = ProjectRuntime.initialize(self.root, self.scope.project_ref)
        self.ground = self.runtime.ground
        self.workspace = self.runtime.workspace
        self.ledger = self.runtime.ledger
        self.governance = self.runtime.governance
        self.validation = self.runtime.validation
        self.commit = self.runtime.commit
        self.views = self.runtime.views
        self.descriptors = self.runtime.descriptors
        self.answers = self.runtime.answers
        self.facts: dict[str, GroundFact | DeterministicDerivation] = {}
        for raw in payload["facts"]:
            fields = dict(raw)
            name = fields.pop("name")
            fact = GroundFact(
                scope=self.scope,
                source_revision_hash=payload["source_revision_hash"],
                **fields,
            )
            self.ground.append(fact)
            self.facts[name] = fact
        axis_length = DeterministicDerivation(
            stable_key="ground:derivation:axis-a-length", scope=self.scope,
            operation="line_length", result=24000,
            producer="deterministic-geometry-service", producer_version="1.0.0",
            input_refs=(self._ref(self.facts["axis_geometry"]),),
            parameters={"unit": "mm"},
        )
        self.ground.append(axis_length)
        self.facts["axis_length"] = axis_length

    def run_all(self) -> ClosureAcceptanceSummary:
        deterministic = self._run_deterministic()
        hybrid = self._run_hybrid()
        llm_led = self._run_llm_led()
        prohibited = self._run_prohibited_attempts(hybrid)
        refs = tuple(
            self._ref(item) for item in self.ledger.iter_records()
            if isinstance(item, CanonicalObjectRevision)
        )
        return ClosureAcceptanceSummary(
            paths=(deterministic, hybrid, llm_led),
            prohibited_attempts=prohibited,
            shared_ledger_object_refs=refs,
        )

    def _run_deterministic(self) -> SliceExecution:
        inputs = self._facts("axis_label", "axis_geometry", "axis_length")
        capability = self._capability(
            "extract_axis_object", "deterministic_axis_object", deterministic=True,
            risk="low",
        )
        return self._execute(
            path="deterministic", stable_key="canonical:axis:a",
            object_type="axis", origin=RecordOrigin.CODE, capability=capability,
            inputs=inputs, geometry=(self._ref(self.facts["axis_geometry"]),),
            properties=(
                PropertyAssertion(
                    "axis_label", "A", (self._ref(self.facts["axis_label"]),)
                ),
                PropertyAssertion(
                    "length_mm", 24000, (),
                    derivation_ref=self._ref(self.facts["axis_length"]),
                    value_state="derived",
                ),
            ), rationale="deterministic axis line and adjacent label share one parsed region",
        )

    def _run_hybrid(self) -> SliceExecution:
        inputs = self._facts(
            "column_note", "column_schedule", "column_outline", "column_vertical"
        )
        capability = self._capability(
            "compose_column", "semantic_normalization", deterministic=False, risk="low"
        )
        note = self._ref(self.facts["column_note"])
        schedule = self._ref(self.facts["column_schedule"])
        return self._execute(
            path="hybrid", stable_key="canonical:column:kz1",
            object_type="column", origin=RecordOrigin.CODE, capability=capability,
            inputs=inputs,
            geometry=(
                self._ref(self.facts["column_outline"]),
                self._ref(self.facts["column_vertical"]),
            ),
            document_refs=(schedule,),
            relation_candidates=({
                "relation_type": "belongs_to_storey",
                "source_ref": "canonical:column:kz1",
                "target_ref": self.scope.storey_ref,
                "source_role": "structural_member",
                "target_role": "storey",
                "evidence_refs": [note, schedule],
                "derivation_ref": None,
                "document_fact_refs": [schedule],
                "rationale": "column note and schedule are scoped to the 1F plan",
            },),
            properties=(
                PropertyAssertion("mark", "KZ1", (note, schedule)),
                PropertyAssertion("width_mm", 600, (note, schedule)),
                PropertyAssertion("depth_mm", 600, (note, schedule)),
                PropertyAssertion("concrete_grade", "C30", (schedule,)),
            ),
            rationale="LLM associates a parsed outline and mark with the matching schedule row",
        )

    def _run_llm_led(self) -> SliceExecution:
        inputs = self._facts("detail_callout", "detail_indicator")
        capability = self._capability(
            "associate_detail_callout", "cross_drawing_object_assembly",
            deterministic=False, risk="medium",
        )
        callout = self._ref(self.facts["detail_callout"])
        slot = UnresolvedSlot(
            stable_key="slot:detail-3-a:extent", scope=self.scope,
            subject_ref="canonical:detail-association:3-a", slot_name="affected_extent",
            reason_code="extent_not_annotated", evidence_refs=(callout,),
            origin=RecordOrigin.LLM, required_for_commit=False,
        )
        self.workspace.append(slot)
        return self._execute(
            path="llm_led", stable_key="canonical:detail-association:3-a",
            object_type="detail_association", origin=RecordOrigin.LLM,
            capability=capability, inputs=inputs,
            geometry=(self._ref(self.facts["detail_indicator"]),),
            properties=(
                PropertyAssertion("detail_reference", "3/A-501", (callout,)),
                PropertyAssertion("semantic_role", "板边局部加厚", (callout,)),
            ),
            rationale="LLM links the detail callout with its parsed indicator without inventing extent",
            unresolved_slots=({
                "slot_name": "affected_extent", "reason_code": "extent_not_annotated",
                "evidence_refs": [callout], "required_for_commit": False,
            },),
            unresolved_slot_refs=(self._ref(slot),),
        )

    def _execute(
        self,
        *,
        path: str,
        stable_key: str,
        object_type: str,
        origin: RecordOrigin,
        capability: CapabilitySpec,
        inputs: tuple[GroundFact | DeterministicDerivation, ...],
        geometry: tuple[str, ...],
        properties: tuple[PropertyAssertion, ...],
        rationale: str,
        unresolved_slots: tuple[dict[str, Any], ...] = (),
        unresolved_slot_refs: tuple[str, ...] = (),
        document_refs: tuple[str, ...] = (),
        relation_candidates: tuple[dict[str, Any], ...] = (),
        suffix: str = "",
    ) -> SliceExecution:
        input_refs = tuple(self._ref(item) for item in inputs)
        action = GroundedAction(
            action_id=f"action:{path}{suffix}", goal=f"build {object_type}",
            capability_id=capability.capability_id,
            capability_version=capability.version, parameters={}, scope=self.scope,
            allowed_fact_refs=input_refs, allowed_object_types=(object_type,),
            allowed_properties=tuple(
                self._property_spec(item) for item in properties
            ),
            required_validators=("geometry",) + (
                ("member_identity",) if object_type == "column" else ()
            ),
            skill_ref=f"skill:{path}@1.0.0",
            skill_content_hash=canonical_hash({"skill": path, "version": "1.0.0"}),
            context_snapshot_hash=canonical_hash({"path": path, "facts": input_refs, "suffix": suffix}),
            schema_content_hashes=self._schema_hashes(),
            model_version_hash=canonical_hash({
                "origin": origin.value, "model": "fixture" if origin is RecordOrigin.LLM else "none",
            }),
        )
        assembly = ObjectAssemblySpec(
            object_type=object_type, geometry_fact_refs=geometry,
            document_fact_refs=document_refs, properties=properties,
            relation_candidates=relation_candidates,
            unresolved_slots=unresolved_slots, assembly_rationale=rationale,
        )
        execution = self.runtime.execute_assembly(
            stable_key=stable_key, scope=self.scope, origin=origin,
            capability=capability, action=action, assembly=assembly,
            ground_records=inputs, unresolved_slot_refs=unresolved_slot_refs,
        )
        draft = execution.draft
        report = execution.validation
        result = execution.commit
        if result.outcome == "accepted" and result.canonical_ref:
            view = self.views.get_object(stable_key).to_dict()
        elif result.outcome in {"provisional", "human_review"}:
            view = self.views.preview(stable_key, preview=True).to_dict()
        else:
            try:
                view = self.views.get_object(stable_key).to_dict()
            except LookupError:
                view = {
                    "canonical": False,
                    "publication_state": "rejected",
                    "visible": False,
                }
        return SliceExecution(
            path=path, input_fact_refs=input_refs, draft_ref=self._ref(draft),
            validation_report_id=report.report_id, validation_passed=report.passed,
            decision_ref=result.decision_ref, outcome=result.outcome,
            revision_ref=result.canonical_ref, view=view, issue_refs=result.issue_refs,
            relation_draft_refs=draft.relation_draft_refs,
            document_fact_refs=draft.document_fact_refs,
        )

    def _run_prohibited_attempts(
        self, hybrid: SliceExecution
    ) -> tuple[dict[str, Any], ...]:
        attempts: list[dict[str, Any]] = []
        for name, factory in (
            ("property_without_evidence", lambda: PropertyAssertion("mark", "KZ9", ())),
            ("llm_coordinates", lambda: PropertyAssertion(
                "coordinates", [1, 2, 3], (self._ref(self.facts["column_note"]),)
            )),
        ):
            before = {
                item.object_revision_ref for item in self.views.browse_objects()
            }
            try:
                factory()
                blocked = False
                reason = "contract unexpectedly accepted payload"
            except ValueError as exc:
                blocked = True
                reason = str(exc)
            after = {
                item.object_revision_ref for item in self.views.browse_objects()
            }
            attempts.append({
                "attempt": name, "blocked": blocked,
                "entered_view": after != before,
                "reason": reason,
            })

        note = self._ref(self.facts["column_note"])
        old_schedule = self._ref(self.facts["column_schedule"])
        conflict = self._ref(self.facts["conflicting_schedule"])
        capability = self._capability(
            "compose_column", "semantic_normalization", deterministic=False, risk="low"
        )
        result = self._execute(
            path="conflict_attempt", stable_key="canonical:column:kz1",
            object_type="column", origin=RecordOrigin.LLM, capability=capability,
            inputs=self._facts(
                "column_note", "column_schedule", "column_outline", "column_vertical",
                "conflicting_schedule",
            ),
            geometry=(
                self._ref(self.facts["column_outline"]),
                self._ref(self.facts["column_vertical"]),
            ),
            properties=(
                PropertyAssertion("mark", "KZ1", (note, old_schedule, conflict)),
                PropertyAssertion("width_mm", 600, (note, old_schedule, conflict)),
                PropertyAssertion("depth_mm", 600, (note, old_schedule, conflict)),
                PropertyAssertion("concrete_grade", "C35", (conflict,)),
            ),
            rationale="attempted update from a conflicting schedule row",
            suffix=":conflict",
        )
        visible = self.views.get_object("canonical:column:kz1")
        visible_grade = next(
            item.value for item in visible.properties if item.property_name == "concrete_grade"
        )
        attempts.append({
            "attempt": "conflict_overwrite", "blocked": result.outcome == "rejected",
            "entered_view": visible_grade != "C30", "reason": result.outcome,
            "retained_value": visible_grade, "decision_ref": result.decision_ref,
            "issue_refs": list(result.issue_refs),
        })

        invented = self._run_invented_number_attempt()
        attempts.append(invented)
        return tuple(attempts)

    def _run_invented_number_attempt(self) -> dict[str, Any]:
        capability = self._capability(
            "compose_fake_column", "semantic_normalization", deterministic=False, risk="low"
        )
        fact = self.facts["column_note"]
        ref = self._ref(fact)
        stable_key = "canonical:column:invented"
        assertion = PropertyAssertion("width_mm", 700, (ref,))
        hypothesis = PropertyHypothesis(
            stable_key="hypothesis:invented-width", scope=self.scope,
            subject_ref=stable_key, property_name="width_mm", value=700,
            value_state="proposed", evidence_refs=(ref,), origin=RecordOrigin.LLM,
        )
        self.workspace.append(hypothesis)
        assembly = ObjectAssemblySpec(
            object_type="column", geometry_fact_refs=(), document_fact_refs=(),
            properties=(assertion,), relation_candidates=(), unresolved_slots=(),
            assembly_rationale="negative anti-spoof attempt",
        )
        draft = ObjectDraft(
            stable_key=stable_key, scope=self.scope, proposed_object_type="column",
            property_hypothesis_refs=(self._ref(hypothesis),), evidence_refs=(ref,),
            origin=RecordOrigin.LLM, assembly_rationale=assembly.assembly_rationale,
        )
        self.workspace.append(draft)
        action = GroundedAction(
            action_id="action:invented-number", goal="negative attempt",
            capability_id=capability.capability_id, capability_version=capability.version,
            parameters={}, scope=self.scope, allowed_fact_refs=(ref,),
            allowed_object_types=("column",),
            allowed_properties=(self._property_spec(assertion),),
            required_validators=("member_identity",),
            skill_ref="skill:negative@1",
            skill_content_hash=canonical_hash({"skill": "negative", "version": 1}),
            context_snapshot_hash=canonical_hash({"attempt": "invented-number"}),
            schema_content_hashes=self._schema_hashes(),
            model_version_hash=canonical_hash({"model": "fixture-negative"}),
        )
        report = self.validation.validate(ValidationContext(
            action=action, capability=capability, assembly=assembly, draft=draft,
            property_hypotheses=(hypothesis,), ground_records=(fact,),
            ledger_records=tuple(
                item for item in self.ledger.iter_records()
                if isinstance(item, CanonicalObjectRevision)
            ),
        ))
        result = self.commit.commit_object(
            action=action, capability=capability, assembly=assembly, draft=draft,
            property_hypotheses=(hypothesis,), ground_facts=(fact,), validation=report,
        )
        entered = any(
            item.stable_key == stable_key for item in self.views.browse_objects()
        )
        return {
            "attempt": "unsourced_number", "blocked": result.outcome == "rejected",
            "entered_view": entered, "reason": result.outcome,
            "decision_ref": result.decision_ref, "issue_refs": list(result.issue_refs),
        }

    def _capability(
        self, capability_id: str, purpose: str, *, deterministic: bool, risk: str
    ) -> CapabilitySpec:
        return CapabilitySpec(
            capability_id=capability_id, version="1.0.0", category="workspace",
            discipline="structure",
            purpose=purpose, input_schema=OPEN_OBJECT, output_schema=OPEN_OBJECT,
            scopes=(
                "project_ref", "drawing_ref", "sheet_ref", "region_ref",
                "building_ref", "storey_ref", "discipline",
            ),
            prerequisites=(), consumes=("GroundFact",), emits=("ObjectDraft",),
            read_only=True, deterministic=deterministic, idempotent=True,
            concurrency_safe=True, risk=risk, timeout_seconds=30,
            validators=(), invalidation=("ground", "capability", "skill", "schema"),
            failure_modes=("unsupported_claim",),
            evidence_requirements=("closed_fact_refs",),
            derivation_outputs=("ObjectDraft",),
        )

    def _facts(
        self, *names: str
    ) -> tuple[GroundFact | DeterministicDerivation, ...]:
        return tuple(self.facts[name] for name in names)

    @staticmethod
    def _schema_hashes() -> tuple[str, ...]:
        schema_root = Path(__file__).parents[2] / "schemas" / "vnext"
        return tuple(
            canonical_hash(json.loads((schema_root / name).read_text(encoding="utf-8")))
            for name in ("grounded-action.schema.json", "object-assembly.schema.json")
        )

    @staticmethod
    def _property_spec(assertion: PropertyAssertion) -> PropertySpec:
        value = assertion.value
        if isinstance(value, bool):
            value_kind = "boolean"
        elif isinstance(value, int):
            value_kind = "integer"
        elif isinstance(value, float):
            value_kind = "number"
        else:
            value_kind = "string"
        name = assertion.property_name.casefold()
        semantic_role = "numeric" if value_kind in {"integer", "number"} else "text"
        if any(token in name for token in ("mark", "reference", "identifier")):
            semantic_role = "identity"
        provenance = "derivation" if assertion.derivation_ref else "evidence"
        return PropertySpec(
            name=assertion.property_name, value_kind=value_kind,
            semantic_role=semantic_role, provenance=provenance,
            unit="mm" if name.endswith("_mm") else None,
        )

    @staticmethod
    def _ref(value: Any) -> str:
        return str(value.to_record()["record_id"])


def generate_closure_summary(root: str | Path) -> dict[str, Any]:
    """Execute the real closure and return a content-hashed machine-readable summary."""

    return VerticalSliceRunner(root).run_all().to_dict()
