"""Ordered, proof-producing validation between Workspace and Canonical Ledger."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Mapping

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.models import (
    CapabilitySpec,
    GroundedAction,
    ObjectAssemblySpec,
    PropertySpec,
)
from cdm_ir.governance.models import Issue
from cdm_ir.governance.store import GovernanceStore
from cdm_ir.ground.models import DeterministicDerivation, GroundFact
from cdm_ir.kernel.contracts import RecordOrigin, canonical_hash, normalize_refs, stable_id
from cdm_ir.ledger.models import CanonicalObjectRevision, pick_latest_revision
from cdm_ir.workspace.models import Claim, ObjectDraft, PropertyHypothesis, RelationDraft

from .hooks import BUILTIN_VALIDATOR_HOOKS, ValidatorHook
from .authority import ValidationAuthority
from .models import (
    ValidationReport,
    ValidationResult,
    compute_validation_input_hash,
    compute_permission_header_hash,
    ground_content_bindings,
)
from .policies import ObjectTypePolicyRegistry


VALIDATOR_VERSION = "2.0.0"
VALIDATION_ORDER = (
    "schema",
    "allowlist",
    "reference_closure",
    "scope",
    "literal_anti_spoof",
    "deterministic_derivation",
    "geometry_binding",
    "domain",
    "duplicate_identity",
    "canonical_conflict",
)
NUMBER_TOKEN = re.compile(r"[-+]?\d+(?:\.\d+)?")
IDENTITY_TOKEN = re.compile(r"[A-Za-z]+[-_]?\d+[A-Za-z0-9_-]*")


@dataclass(frozen=True, slots=True)
class ValidationContext:
    action: GroundedAction
    capability: CapabilitySpec
    assembly: ObjectAssemblySpec
    draft: ObjectDraft
    property_hypotheses: tuple[PropertyHypothesis, ...]
    ground_records: tuple[GroundFact | DeterministicDerivation, ...]
    relation_drafts: tuple[RelationDraft, ...] = ()
    claims: tuple[Claim, ...] = ()
    ledger_records: tuple[CanonicalObjectRevision, ...] = ()


class ValidationEngine:
    def __init__(
        self,
        governance_store: GovernanceStore,
        *,
        authority: ValidationAuthority,
        policy_registry: ObjectTypePolicyRegistry | None = None,
        validator_hooks: Iterable[ValidatorHook] = (),
        schema_dir: str | Path | None = None,
    ) -> None:
        self.governance_store = governance_store
        self.__authority = authority
        self.policy_registry = policy_registry or ObjectTypePolicyRegistry.builtin()
        hooks = tuple(BUILTIN_VALIDATOR_HOOKS) + tuple(validator_hooks)
        if len({item.validator_id for item in hooks}) != len(hooks):
            raise ValueError("validator hook ids must be unique")
        self.validator_hooks = {item.validator_id: item for item in hooks}
        self.schema_dir = Path(schema_dir or Path(__file__).parents[2] / "schemas" / "vnext")

    def validate(self, context: ValidationContext) -> ValidationReport:
        checks = {
            "schema": self._schema,
            "allowlist": self._allowlist,
            "reference_closure": self._reference_closure,
            "scope": self._scope,
            "literal_anti_spoof": self._literal_anti_spoof,
            "deterministic_derivation": self._deterministic_derivation,
            "geometry_binding": self._geometry_binding,
            "domain": self._domain,
            "duplicate_identity": self._duplicate_identity,
            "canonical_conflict": self._canonical_conflict,
        }
        declared = normalize_refs(
            tuple(context.action.required_validators) + tuple(context.capability.validators)
        )
        required_ids = normalize_refs(tuple(VALIDATION_ORDER) + declared)
        results = [
            self._run_check(context, validator_id, checks[validator_id], VALIDATOR_VERSION)
            for validator_id in VALIDATION_ORDER
        ]
        for validator_id in declared:
            if validator_id in VALIDATION_ORDER:
                continue
            hook = self.validator_hooks.get(validator_id)
            if hook is None:
                results.append(self._failed_result(
                    context, validator_id, "unknown_validator",
                    f"required validator is not registered: {validator_id}", {}, VALIDATOR_VERSION,
                ))
            else:
                results.append(self._run_hook(context, hook))
        report = ValidationReport(
            subject_ref=self._record_ref(context.draft),
            context_snapshot_hash=context.action.context_snapshot_hash,
            action_hash=canonical_hash(context.action.to_dict()),
            capability_content_hash=context.capability.content_hash,
            skill_content_hash=context.action.skill_content_hash,
            schema_content_hashes=context.action.schema_content_hashes,
            model_version_hash=context.action.model_version_hash,
            ground_content_hashes=ground_content_bindings(context.ground_records),
            validation_input_hash=compute_validation_input_hash(
                context.action, context.capability, context.assembly, context.draft,
                context.property_hypotheses, context.ground_records, context.relation_drafts,
                context.claims,
            ),
            required_validator_ids=required_ids,
            results=tuple(results),
        )
        registry_hash = canonical_hash({
            "engine_version": VALIDATOR_VERSION,
            "validation_order": list(VALIDATION_ORDER),
            "hooks": sorted(
                (item.validator_id, item.version) for item in self.validator_hooks.values()
            ),
            "object_type_policies": self.policy_registry.content_hash,
        })
        receipt = self.__authority.issue(
            report=report,
            assembly_hash=canonical_hash(context.assembly.to_dict()),
            scope_hash=canonical_hash(context.action.scope.to_record()),
            permission_header_hash=compute_permission_header_hash(context.action),
            validator_registry_hash=registry_hash,
        )
        return replace(report, execution_receipt=receipt)

    def _run_check(self, context, validator_id, check, version) -> ValidationResult:
        try:
            passed, code, message, details = check(context)
        except Exception as exc:
            passed, code, message, details = (
                False, "validator_error",
                f"validator raised {type(exc).__name__}: {exc}", {},
            )
        return self._result(context, validator_id, passed, code, message, details, version)

    def _run_hook(self, context: ValidationContext, hook: ValidatorHook) -> ValidationResult:
        try:
            outcome = hook.validate(context)
            return self._result(
                context, hook.validator_id, outcome.passed, outcome.reason_code,
                outcome.message, outcome.details, hook.version,
            )
        except Exception as exc:
            return self._failed_result(
                context, hook.validator_id, "validator_error",
                f"validator hook raised {type(exc).__name__}: {exc}", {}, hook.version,
            )

    def _result(self, context, validator_id, passed, code, message, details, version):
        issue_ref = None
        if not passed:
            issue_ref = self._record_issue(context, validator_id, code, message, details)
        return ValidationResult(
            validator_id=validator_id, validator_version=version, passed=passed, required=True,
            reason_code=code, message=message, subject_ref=self._record_ref(context.draft),
            evidence_refs=context.draft.evidence_refs, issue_ref=issue_ref, details=details,
        )

    def _failed_result(self, context, validator_id, code, message, details, version):
        return self._result(context, validator_id, False, code, message, details, version)

    def _schema(self, context: ValidationContext):
        action_schema = self._load_schema("grounded-action.schema.json")
        assembly_schema = self._load_schema("object-assembly.schema.json")
        Draft202012Validator(action_schema).validate(context.action.to_dict())
        Draft202012Validator(assembly_schema).validate(context.assembly.to_dict())
        mismatches = []
        actual_schema_hashes = {
            canonical_hash(action_schema), canonical_hash(assembly_schema)
        }
        if not actual_schema_hashes.issubset(context.action.schema_content_hashes):
            mismatches.append("schema_content_hashes")
        if context.draft.proposed_object_type != context.assembly.object_type:
            mismatches.append("object_type")
        if context.draft.geometry_fact_refs != context.assembly.geometry_fact_refs:
            mismatches.append("geometry_fact_refs")
        if context.draft.document_fact_refs != context.assembly.document_fact_refs:
            mismatches.append("document_fact_refs")
        if set(context.draft.property_hypothesis_refs) != {
            self._record_ref(item) for item in context.property_hypotheses
        }:
            mismatches.append("property_hypothesis_refs")
        if set(context.draft.relation_draft_refs) != {
            self._record_ref(item) for item in context.relation_drafts
        }:
            mismatches.append("relation_draft_refs")
        actual_relations = sorted(
            (self._relation_payload(item) for item in context.relation_drafts),
            key=canonical_hash,
        )
        expected_relations = sorted(
            (dict(item) for item in context.assembly.relation_candidates), key=canonical_hash
        )
        if actual_relations != expected_relations:
            mismatches.append("relation_candidates")
        hypothesis_by_name = {item.property_name: item for item in context.property_hypotheses}
        for assertion in context.assembly.properties:
            hypothesis = hypothesis_by_name.get(assertion.property_name)
            if hypothesis is None or not self._assertion_matches_hypothesis(assertion, hypothesis):
                mismatches.append(f"property:{assertion.property_name}")
        if mismatches:
            return False, "draft_assembly_mismatch", "Workspace draft differs from assembly", {
                "mismatches": sorted(set(mismatches))
            }
        return True, "schema_valid", "strict schemas and Workspace projection match", {}

    def _allowlist(self, context: ValidationContext):
        failures = []
        if context.action.capability_id != context.capability.capability_id:
            failures.append("capability_id")
        if context.action.capability_version != context.capability.version:
            failures.append("capability_version")
        if context.assembly.object_type not in context.action.allowed_object_types:
            failures.append("object_type")
        try:
            object_policy = self.policy_registry.resolve(context.assembly.object_type)
        except KeyError:
            object_policy = None
            failures.append(f"unknown_object_type_policy:{context.assembly.object_type}")
        registry_policies = {
            item.name: item for item in object_policy.properties
        } if object_policy is not None else {}
        action_policies = {item.name: item for item in context.action.allowed_properties}
        policies = {
            name: policy for name, policy in registry_policies.items()
            if name in action_policies
        }
        for assertion in context.assembly.properties:
            policy = policies.get(assertion.property_name)
            if policy is None:
                failures.append(f"undeclared_property:{assertion.property_name}")
                continue
            if not self._value_matches_kind(assertion.value, policy.value_kind):
                failures.append(f"value_kind:{assertion.property_name}")
            if policy.value_kind == "enumeration" and assertion.value not in policy.allowed_values:
                failures.append(f"enumeration:{assertion.property_name}")
            if policy.provenance == "evidence" and not assertion.evidence_refs:
                failures.append(f"evidence_required:{assertion.property_name}")
            if policy.provenance == "derivation" and not assertion.derivation_ref:
                failures.append(f"derivation_required:{assertion.property_name}")
            if assertion.value_state == "normalized" and not assertion.derivation_ref:
                failures.append(f"normalized_derivation_required:{assertion.property_name}")
        if failures:
            return False, "allowlist_denied", "assembly exceeds positive property authority", {
                "failures": failures
            }
        return True, "allowlist_valid", "capability, object, and property policies allow assembly", {}

    def _reference_closure(self, context: ValidationContext):
        ground = self._ground_map(context)
        asserted = set(context.draft.evidence_refs)
        asserted.update(context.assembly.geometry_fact_refs)
        asserted.update(context.assembly.document_fact_refs)
        for prop in context.assembly.properties:
            asserted.update(prop.evidence_refs)
            if prop.derivation_ref:
                asserted.add(prop.derivation_ref)
        for relation in context.assembly.relation_candidates:
            asserted.update(relation.get("evidence_refs") or ())
            asserted.update(relation.get("document_fact_refs") or ())
            if relation.get("derivation_ref"):
                asserted.add(str(relation["derivation_ref"]))
        for slot in context.assembly.unresolved_slots:
            asserted.update(slot.get("evidence_refs") or ())
        allowed = set(context.action.allowed_fact_refs)
        unknown = sorted(asserted - set(ground))
        disallowed = sorted(asserted - allowed)
        if unknown or disallowed:
            return False, "reference_closure_failed", "facts are unknown or outside task closure", {
                "unknown_refs": unknown, "disallowed_refs": disallowed
            }
        return True, "reference_closure_valid", "all factual references are known and allowed", {
            "reference_count": len(asserted)
        }

    def _scope(self, context: ValidationContext):
        expected = context.action.scope.to_record()
        if context.draft.scope.to_record() != expected:
            return False, "draft_scope_mismatch", "draft scope differs from grounded action", {}
        mismatches = []
        for reference, record in self._ground_map(context).items():
            if reference not in context.action.allowed_fact_refs:
                continue
            actual = record.scope.to_record()
            for key in set(expected) & set(actual):
                if expected[key] != actual[key]:
                    mismatches.append({"ref": reference, "field": key, "actual": actual[key]})
        for relation in context.relation_drafts:
            if relation.scope.to_record() != expected:
                mismatches.append({"ref": self._record_ref(relation), "field": "relation_scope"})
        if mismatches:
            return False, "scope_violation", "referenced records cross authorized scope", {
                "mismatches": mismatches
            }
        return True, "scope_valid", "draft and references remain in authorized scope", {}

    def _literal_anti_spoof(self, context: ValidationContext):
        ground = self._ground_map(context)
        policies = self._property_policies(context)
        failures = []
        for assertion in context.assembly.properties:
            if getattr(assertion, "value_state", "") == "retracted":
                continue
            policy = policies.get(assertion.property_name)
            if policy is None:
                continue
            corpus = " ".join(
                self._flatten_text(self._evidence_payload(ground[ref]))
                for ref in assertion.evidence_refs if ref in ground
            )
            value_text = self._scalar_text(assertion.value)
            if policy.semantic_role == "identity":
                evidence_ids = self._identity_tokens(corpus)
                value_ids = self._identity_tokens(value_text)
                if not evidence_ids.intersection(value_ids):
                    failures.append({
                        "property": assertion.property_name, "kind": "identity",
                        "value": value_text, "evidence_identities": sorted(evidence_ids),
                    })
            elif policy.semantic_role == "numeric" and not assertion.derivation_ref:
                corpus_numbers = set(self._number_tokens(corpus))
                missing = [
                    token for token in self._number_tokens(value_text)
                    if token not in corpus_numbers
                ]
                if missing:
                    failures.append({
                        "property": assertion.property_name, "kind": "number", "missing": missing
                    })
            elif policy.semantic_role in {"text", "enumeration"} and not assertion.derivation_ref:
                if self._normalize(value_text) not in self._normalize(corpus):
                    failures.append({
                        "property": assertion.property_name, "kind": policy.semantic_role,
                        "value": value_text,
                    })
        if failures:
            return False, "literal_spoof_detected", "claim lacks role-specific source support", {
                "failures": failures
            }
        return True, "literal_support_valid", "role-specific literal claims are supported", {}

    def _deterministic_derivation(self, context: ValidationContext):
        ground = self._ground_map(context)
        policies = self._property_policies(context)
        failures = []
        for assertion in context.assembly.properties:
            if not assertion.derivation_ref:
                continue
            derivation = ground.get(assertion.derivation_ref)
            policy = policies.get(assertion.property_name)
            if not isinstance(derivation, DeterministicDerivation) or policy is None:
                failures.append({"property": assertion.property_name, "reason": "not_derivation"})
                continue
            missing = sorted(set(derivation.input_refs) - set(context.action.allowed_fact_refs))
            if missing:
                failures.append({
                    "property": assertion.property_name, "reason": "inputs_not_closed", "refs": missing
                })
            source_refs = set(derivation.input_refs) | set(derivation.evidence_refs)
            if not set(assertion.evidence_refs).issubset(source_refs):
                failures.append({
                    "property": assertion.property_name, "reason": "evidence_not_in_derivation"
                })
            result_value, result_unit = self._derivation_value(derivation)
            if not self._equivalent(assertion.value, result_value, policy.value_kind):
                failures.append({
                    "property": assertion.property_name, "reason": "result_value_mismatch",
                    "asserted": assertion.value, "derived": result_value,
                })
            if not self._value_matches_kind(result_value, policy.value_kind):
                failures.append({"property": assertion.property_name, "reason": "result_type_mismatch"})
            if policy.unit and result_unit != policy.unit:
                failures.append({
                    "property": assertion.property_name, "reason": "unit_mismatch",
                    "expected": policy.unit, "actual": result_unit,
                })
            if assertion.value_state == "normalized":
                if derivation.operation not in policy.normalizer_operations:
                    failures.append({
                        "property": assertion.property_name, "reason": "normalizer_not_allowed",
                        "operation": derivation.operation,
                    })
                if policy.semantic_role == "identity":
                    corpus = " ".join(
                        self._flatten_text(self._evidence_payload(ground[ref]))
                        for ref in assertion.evidence_refs if ref in ground
                    )
                    if not self._identity_tokens(corpus).intersection(
                        self._identity_tokens(self._scalar_text(result_value))
                    ):
                        failures.append({
                            "property": assertion.property_name,
                            "reason": "normalized_identity_changed",
                        })
        for relation in context.relation_drafts:
            if relation.derivation_ref:
                derivation = ground.get(relation.derivation_ref)
                if not isinstance(derivation, DeterministicDerivation):
                    failures.append({
                        "relation": self._record_ref(relation), "reason": "not_derivation"
                    })
                elif set(derivation.input_refs) - set(context.action.allowed_fact_refs):
                    failures.append({
                        "relation": self._record_ref(relation), "reason": "inputs_not_closed"
                    })
        if failures:
            return False, "derivation_invalid", "derivation value, type, unit, or inputs disagree", {
                "failures": failures
            }
        return True, "derivation_valid", "all derivations match their claims and closed inputs", {}

    def _geometry_binding(self, context: ValidationContext):
        ground = self._ground_map(context)
        failures = []
        for reference in context.assembly.geometry_fact_refs:
            item = ground.get(reference)
            if not isinstance(item, GroundFact):
                failures.append({"ref": reference, "reason": "not_ground_fact"})
                continue
            kind = item.fact_kind.lower()
            if not any(token in kind for token in ("geometry", "entity", "line", "poly", "bbox", "profile")):
                failures.append({"ref": reference, "reason": "not_geometry_kind"})
            if not item.coordinate_system_ref:
                failures.append({"ref": reference, "reason": "missing_coordinate_system"})
        for reference in context.assembly.document_fact_refs:
            if not isinstance(ground.get(reference), GroundFact):
                failures.append({"ref": reference, "reason": "document_not_ground_fact"})
        if failures:
            return False, "geometry_binding_invalid", "bindings are not backed by Ground facts", {
                "failures": failures
            }
        return True, "geometry_binding_valid", "geometry and document bindings are Ground-only", {}

    def _domain(self, context: ValidationContext):
        failures = [
            {"slot": slot.get("slot_name"), "reason": slot.get("reason_code")}
            for slot in context.assembly.unresolved_slots if slot.get("required_for_commit")
        ]
        if failures:
            return False, "domain_rule_failed", "required slots remain unresolved", {
                "failures": failures
            }
        return True, "domain_rules_valid", "built-in commit readiness rules passed", {}

    def _duplicate_identity(self, context: ValidationContext):
        same = [item for item in context.ledger_records if item.stable_key == context.draft.stable_key]
        wrong = [item for item in same if item.canonical_object_type != context.assembly.object_type]
        if wrong:
            return False, "identity_type_collision", "stable identity has another object type", {
                "existing_types": sorted({item.canonical_object_type for item in wrong})
            }
        return True, "identity_valid", "no duplicate identity/type collision", {
            "existing_revision_count": len(same)
        }

    def _canonical_conflict(self, context: ValidationContext):
        latest = self._latest_object(context)
        if latest is None:
            return True, "canonical_conflict_absent", "no existing canonical object conflicts", {}
        existing = {
            item.property_name: item.value
            for item in latest.properties
            if getattr(item, "value_state", "") != "retracted"
        }
        conflicts = [
            {"property": item.property_name, "existing": existing[item.property_name],
             "proposed": item.value}
            for item in context.assembly.properties
            if item.property_name in existing
            and existing[item.property_name] != item.value
            and getattr(item, "value_state", "") != "retracted"
        ]
        if conflicts:
            return False, "canonical_value_conflict", "draft conflicts with committed values", {
                "conflicts": conflicts, "canonical_ref": self._record_ref(latest)
            }
        return True, "canonical_conflict_absent", "draft does not overwrite canonical values", {}

    def _record_issue(self, context, validator_id, reason_code, message, details):
        draft_ref = self._record_ref(context.draft)
        key = stable_id(
            "validation-issue", draft_ref, context.action.context_snapshot_hash,
            validator_id, reason_code, details,
        )
        issue = Issue(
            stable_key=key, scope=context.draft.scope, issue_kind="validation_failure",
            subject_refs=(draft_ref,), reason_code=reason_code, description=message,
            origin=RecordOrigin.CODE, evidence_refs=context.draft.evidence_refs,
            validator_refs=(f"validator:{validator_id}@{VALIDATOR_VERSION}",),
        )
        issue_ref = self._record_ref(issue)
        existing = {self._record_ref(item) for item in self.governance_store.iter_records()}
        if issue_ref not in existing:
            self.governance_store.append(issue)
        return issue_ref

    def _load_schema(self, name):
        return json.loads((self.schema_dir / name).read_text(encoding="utf-8"))

    @staticmethod
    def _record_ref(value):
        return str(value.to_record()["record_id"])

    def _ground_map(self, context):
        return {self._record_ref(item): item for item in context.ground_records}

    @staticmethod
    def _property_policies(context) -> dict[str, PropertySpec]:
        return {item.name: item for item in context.action.allowed_properties}

    def _latest_object(self, context):
        matches = [item for item in context.ledger_records if item.stable_key == context.draft.stable_key]
        return pick_latest_revision(matches)

    @staticmethod
    def _assertion_matches_hypothesis(assertion, hypothesis):
        return (
            assertion.value == hypothesis.value
            and assertion.value_state == hypothesis.value_state
            and assertion.evidence_refs == hypothesis.evidence_refs
            and assertion.derivation_ref == hypothesis.derivation_ref
            and assertion.alternatives == hypothesis.alternatives
        )

    @staticmethod
    def _relation_payload(item: RelationDraft):
        return {
            "relation_type": item.relation_type, "source_ref": item.source_ref,
            "target_ref": item.target_ref, "evidence_refs": list(item.evidence_refs),
            "rationale": item.rationale, "source_role": item.source_role,
            "target_role": item.target_role, "derivation_ref": item.derivation_ref,
            "document_fact_refs": list(item.document_fact_refs),
        }

    @staticmethod
    def _value_matches_kind(value, kind):
        if kind in {"string", "enumeration"}:
            return isinstance(value, str)
        if kind == "boolean":
            return isinstance(value, bool)
        if kind == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if kind == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        return False

    @classmethod
    def _equivalent(cls, left, right, kind):
        if kind in {"number", "integer"}:
            try:
                return Decimal(str(left)) == Decimal(str(right))
            except (InvalidOperation, ValueError):
                return False
        return type(left) is type(right) and left == right

    @staticmethod
    def _derivation_value(derivation):
        result = derivation.result
        if isinstance(result, Mapping) and "value" in result:
            return result["value"], result.get("unit") or derivation.parameters.get("unit")
        return result, derivation.parameters.get("unit")

    @classmethod
    def _flatten_text(cls, value):
        if isinstance(value, Mapping):
            return " ".join(cls._flatten_text(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return " ".join(cls._flatten_text(item) for item in value)
        return cls._scalar_text(value)

    @staticmethod
    def _evidence_payload(value):
        if isinstance(value, GroundFact):
            return value.value
        if isinstance(value, DeterministicDerivation):
            return value.result
        return None

    @staticmethod
    def _scalar_text(value):
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return "null"
        return str(value)

    @staticmethod
    def _normalize(value):
        return re.sub(r"\s+", "", value).casefold()

    @classmethod
    def _identity_tokens(cls, value):
        tokens = {item.casefold() for item in IDENTITY_TOKEN.findall(value)}
        if not tokens and cls._normalize(value):
            tokens.add(cls._normalize(value))
            tokens.update(
                cls._normalize(word) for word in str(value).split() if str(word).strip()
            )
        return tokens

    @staticmethod
    def _number_tokens(value):
        tokens = []
        for match in NUMBER_TOKEN.finditer(value):
            previous = value[match.start() - 1] if match.start() else ""
            if previous.isalpha() and previous.casefold() != "x":
                continue
            tokens.append(match.group(0))
        return tuple(tokens)
