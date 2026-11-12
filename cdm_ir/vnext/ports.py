"""Concrete application adapters joining Harness ports to vNext services."""

from __future__ import annotations

import inspect
import json
import re
from math import isfinite
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.capabilities import (
    CapabilityRegistry, CapabilitySpec, GroundedAction, ObjectAssemblySpec,
    governance_validation_capability_spec,
    make_governance_validation_executor,
    ToolRuntime as CapabilityRuntime, ToolRuntimeDenied,
)
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.ground.store import GroundStore
from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS, build_full_catalog
from cdm_ir.capabilities.context import CapabilityContext
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScopeError,
    drawing_ids_property,
    elsewhere_hints,
    elsewhere_warning,
    resolve_drawing_scope,
    scope_error,
)
from cdm_ir.capabilities.envelope import (
    COMPOSE_DATA_PROPERTIES,
    GROUND_DATA_PROPERTIES,
    envelope_output_schema,
    fact_card,
)
from cdm_ir.capabilities.models import ResultSizePolicy, ToolCallRequest
from cdm_ir.capabilities.extract_tools import hits_elsewhere
from cdm_ir.capabilities.paging import limit_warnings, page_policy
from cdm_ir.capabilities.stubs import not_enabled_executor
from cdm_ir.capabilities.ui_tools import NullDisplayPort, UiCapabilityFactory
from cdm_ir.capabilities.view_tools import (
    ViewCapabilityExecutor, ViewCapabilityFactory, view_capability_specs,
)
from cdm_ir.ground.index import GroundIndex
from cdm_ir.harness import (
    CommitResult as HarnessCommitResult, ModelConfig, PermissionHeader,
    FactCandidate, FactQuery, RequestHeader, ToolExecutionRequest,
    ToolExecutionResult, ToolSchema, ValidationReport as HarnessValidationReport,
)
from cdm_ir.harness.runtime import extract_fact_refs
from cdm_ir.kernel import RecordOrigin, RecordScope, canonical_hash, deserialize_record, stable_id
from cdm_ir.review.evidence_boxes import drawing_catalog
from cdm_ir.validation.engine import VALIDATION_ORDER

from .runtime import PreparedAssembly, ProjectRuntime


JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
JSON_OBJECT = {"$schema": JSON_SCHEMA, "type": "object"}
GROUND_QUERY_LIMIT_DEFAULT = 20
GROUND_QUERY_LIMIT_MAX = 50
GROUND_QUERY_REFS_MAX = 50
# An expand card keeps the fact's full text (up to ~9 KB): the 4 heaviest real
# facts render to ~40 KB, under the DSH host's 50,000-byte inline limit.
GROUND_EXPAND_REFS_MAX = 4
GROUND_QUERY_INPUT_SCHEMA = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "fact_refs": {
            "type": "array", "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
            "description": f"每次最多 {GROUND_QUERY_REFS_MAX} 个，超出只查前 {GROUND_QUERY_REFS_MAX} 个",
        },
        "text": {"type": "string"},
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"最多 {GROUND_QUERY_LIMIT_MAX} 条，超出按 {GROUND_QUERY_LIMIT_MAX} 返回",
        },
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"不给 fact_refs 时必填，1～{DRAWING_IDS_MAX} 张：只在这几张图的事实里查（写 ui.catalog.sheets 的 drawing_id，"
            "标题栏图号也认）；其他图上还有命中时会提示在哪些图"
        ),
    },
}
GROUND_EXPAND_INPUT_SCHEMA = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["fact_refs"],
    "properties": {
        "fact_refs": {
            "type": "array", "items": {"type": "string", "minLength": 1},
            "minItems": 1, "uniqueItems": True,
            "description": f"每次最多 {GROUND_EXPAND_REFS_MAX} 个，超出只展开前 {GROUND_EXPAND_REFS_MAX} 个",
        },
    },
}
GROUND_OUTPUT_SCHEMA = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["facts"],
    "properties": {"facts": {"type": "array", "items": {"type": "object"}}},
}
SCHEMA_DIR = Path(__file__).parents[2] / "schemas" / "vnext"
WORKSPACE_COMPOSE_INPUT_SCHEMA = json.loads(
    (SCHEMA_DIR / "object-assembly.schema.json").read_text(encoding="utf-8")
)
WORKSPACE_COMPOSE_OUTPUT_SCHEMA = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["assembly_spec"],
    "properties": {
        "assembly_spec": {"type": "object"},
        "draft_ref": {"type": "string", "minLength": 1},
        "object_type": {"type": "string", "minLength": 1},
        "property_names": {"type": "array", "items": {"type": "string"}},
        "unresolved_slots": {"type": "array"},
        "persisted": {"type": "boolean"},
    },
}
ALL_SCOPE_FIELDS = (
    "project_ref", "drawing_ref", "sheet_ref", "region_ref", "building_ref",
    "storey_ref", "discipline",
)
VALIDATOR_ALIASES = {
    "evidence_closure": "reference_closure",
    "geometry_reference": "geometry_binding",
    "mark_verbatim": "literal_anti_spoof",
    "text_verbatim": "literal_anti_spoof",
}


class IndexedFactQueryPort:
    """FactQueryProvider backed only by GroundIndex locators and canonical Ground."""

    def __init__(self, index: GroundIndex) -> None:
        self.index = index

    def summaries(self, query: FactQuery) -> tuple[FactCandidate, ...]:
        rows_by_ref: dict[str, Mapping[str, Any]] = {}
        for term in _goal_search_terms(query.goal):
            for row in self.index.search(
                term,
                project_ref=query.scope.project_ref,
                drawing_ref=query.scope.drawing_ref,
                sheet_ref=query.scope.sheet_ref,
                discipline=query.scope.discipline,
                limit=query.limit,
            ):
                rows_by_ref[str(row["record_id"])] = row
                if len(rows_by_ref) >= query.limit:
                    break
            if len(rows_by_ref) >= query.limit:
                break
        if len(rows_by_ref) < query.limit:
            for row in self.index.query(
                project_ref=query.scope.project_ref,
                drawing_ref=query.scope.drawing_ref,
                sheet_ref=query.scope.sheet_ref,
                region_ref=query.scope.region_ref,
                discipline=query.scope.discipline,
                limit=query.limit - len(rows_by_ref),
            ):
                rows_by_ref.setdefault(str(row["record_id"]), row)
        rows = tuple(rows_by_ref.values())
        candidates = []
        for row in rows:
            record = self.index.get(str(row["record_id"]))
            if record is None:
                continue
            candidate = _candidate(record, query)
            if _scope_matches(query.scope, candidate.scope):
                candidates.append(candidate)
        return tuple(candidates)

    def expand(self, fact_refs: tuple[str, ...]) -> tuple[FactCandidate, ...]:
        values = []
        for reference in fact_refs:
            record = self.index.get(reference)
            if record is not None:
                values.append(_candidate(record))
        return tuple(values)


class CapabilityToolPort:
    """Harness ToolRuntime to the real allowlisted Capability Runtime."""

    def __init__(
        self,
        registry: CapabilityRegistry,
        *,
        store: GroundStore | None = None,
        index: GroundIndex | None = None,
        workspace_store: Any | None = None,
    ) -> None:
        self.registry = registry
        self.runtime = CapabilityRuntime(
            registry, approved_ground_writers=APPROVED_GROUND_WRITERS,
        )
        self._specs = {item.capability_id: item for item in registry.specs()}
        self._store = store
        self._index = index
        self._workspace_store = workspace_store

    def schemas(
        self, allowed_ids: Sequence[str] | None = None,
    ) -> tuple[ToolSchema, ...]:
        specs = self.registry.specs()
        if allowed_ids is not None:
            allowed = {str(item) for item in allowed_ids}
            spec_map = {spec.capability_id: spec for spec in specs}
            specs = tuple(
                spec_map[name] for name in sorted(allowed) if name in spec_map
            )
        return tuple(
            ToolSchema(
                name=spec.capability_id,
                version=spec.version,
                description=spec.purpose,
                input_schema=spec.input_schema,
                output_schema=spec.output_schema,
                read_only=spec.read_only,
            )
            for spec in specs
        )

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionResult:
        try:
            permission = PermissionHeader.from_dict(request.permission_header)
        except (KeyError, TypeError, ValueError) as error:
            return ToolExecutionResult(
                call_id=request.call.call_id, tool_name=request.call.tool_name,
                ok=False, output={"reason": str(error)},
                error_code="invalid_permission_header",
            )
        if (
            permission.header_hash != request.permission_header_hash
            or permission.allowed_fact_refs != request.allowed_fact_refs
            or permission.allowed_capabilities != request.allowed_capabilities
            or permission.scope != request.scope.to_record()
            or permission.goal != request.goal
        ):
            return ToolExecutionResult(
                call_id=request.call.call_id, tool_name=request.call.tool_name,
                ok=False, output={}, error_code="permission_header_mismatch",
            )
        spec = self._specs.get(request.call.tool_name)
        version = spec.version if spec is not None else "unknown"
        if request.call.tool_name not in request.allowed_capabilities:
            return ToolExecutionResult(
                call_id=request.call.call_id,
                tool_name=request.call.tool_name,
                ok=False,
                output={"allowed_capabilities": list(request.allowed_capabilities)},
                error_code="capability_outside_permission_header",
            )
        leaked = extract_fact_refs(request.call.arguments) - set(request.allowed_fact_refs)
        if leaked:
            return ToolExecutionResult(
                call_id=request.call.call_id, tool_name=request.call.tool_name,
                ok=False, output={"rejected_refs": sorted(leaked)},
                error_code="fact_ref_outside_closed_context",
            )
        if request.call.tool_name in {"ground.query", "ground.expand"}:
            requested = tuple(request.call.arguments.get("fact_refs") or ())
            if not requested:
                return ToolExecutionResult(
                    call_id=request.call.call_id, tool_name=request.call.tool_name,
                    ok=False, output={}, error_code="closed_fact_refs_required",
                )
        if _scope_conflicts(request.call.arguments, request.scope.to_record()):
            return ToolExecutionResult(
                call_id=request.call.call_id, tool_name=request.call.tool_name,
                ok=False, output={}, error_code="scope_outside_permission_header",
            )
        envelope = ToolCallRequest(
            action_id=request.call.call_id,
            capability_id=request.call.tool_name,
            capability_version=version if spec is not None else "unknown",
            goal_ref=request.goal,
            skill_ref=request.skill_ref,
            scope_refs=tuple(
                str(item) for item in request.scope.to_record().values() if item
            ),
            allowed_fact_refs=request.allowed_fact_refs,
            context_snapshot_hash=request.context_snapshot_hash,
            arguments=request.call.arguments,
            permission_header_hash=request.permission_header_hash,
        )
        action = GroundedAction(
            action_id=request.call.call_id,
            goal=request.goal,
            capability_id=request.call.tool_name,
            capability_version=version,
            parameters=request.call.arguments,
            scope=request.scope,
            allowed_fact_refs=request.allowed_fact_refs,
            allowed_object_types=request.allowed_object_types,
            allowed_properties=(),
            required_validators=spec.validators if spec is not None else (),
            skill_ref=request.skill_ref,
            skill_content_hash=canonical_hash({"skill_ref": request.skill_ref}),
            context_snapshot_hash=request.context_snapshot_hash,
            schema_content_hashes=(
                canonical_hash({
                    "input_schema": spec.input_schema,
                    "output_schema": spec.output_schema,
                }) if spec is not None
                else canonical_hash({"capability_id": request.call.tool_name})
            ,),
            model_version_hash=canonical_hash({
                "runtime": "deterministic-capability-tool-port@1.0.0"
            }),
            permission_header_hash=request.permission_header_hash,
            session_ref=request.session_id,
        )
        writer = None
        if (
            spec is not None
            and self._store is not None
            and spec.capability_id in APPROVED_GROUND_WRITERS
        ):
            writer = CapabilityGroundWriter(self._store, spec)
        bound = CapabilityContext(
            spec=spec, action=action, request=envelope, scope=request.scope,
            allowed_fact_refs=request.allowed_fact_refs,
            session_ref=request.session_id,
            writer=writer,
            index=self._index,
        ) if spec is not None else None
        try:
            record = self.runtime.execute(action, bound)
        except ToolRuntimeDenied as error:
            return ToolExecutionResult(
                call_id=request.call.call_id, tool_name=request.call.tool_name,
                ok=False, output={"tool_call_record": error.record.to_dict()},
                error_code=error.code,
                retryable=error.code in {"execution_timeout"},
            )
        payload = record.output if isinstance(record.output, Mapping) else {"result": record.output}
        return ToolExecutionResult(
            call_id=request.call.call_id, tool_name=request.call.tool_name,
            ok=True, output={"result": payload, "tool_call_record": record.to_dict()},
        )

    def resolve_record(self, fact_ref: str) -> Mapping[str, Any] | None:
        """Resolve an emitted ref against Ground index/store or workspace artifacts."""

        if self._index is not None:
            record = self._index.get(fact_ref)
            if record is not None:
                return record
        if self._store is not None:
            found = _record_by_ref(self._store, fact_ref)
            if found is not None:
                return found
        if self._workspace_store is not None:
            return _record_by_ref(self._workspace_store, fact_ref)
        return None


class ValidationCommitPort:
    """Stateful per-run bridge preserving validate-before-commit ordering."""

    def __init__(
        self,
        runtime: ProjectRuntime,
        header: RequestHeader,
        *,
        model_config: ModelConfig | None = None,
    ) -> None:
        self.runtime = runtime
        self.header = header
        self.model_config = model_config
        self.prepared: PreparedAssembly | None = None
        self._draft_hash: str | None = None

    def validate(
        self, draft: Mapping[str, Any], context: Any,
        required_validators: tuple[str, ...],
    ) -> HarnessValidationReport:
        try:
            permission = PermissionHeader.from_dict(context.permission_header)
            if required_validators != permission.required_validators:
                raise ValueError("validator request differs from PermissionHeader")
            if "workspace.compose" not in permission.allowed_capabilities:
                raise PermissionError("PermissionHeader does not allow workspace.compose")
            assembly = ObjectAssemblySpec.from_dict(draft)
            registry = self.runtime.capability_registry()
            capability, _ = registry.resolve("workspace.compose", "1.0.0")
            object_policy = self.runtime.validation.policy_registry.resolve(
                assembly.object_type
            )
            evidence = tuple(sorted({
                ref for item in assembly.properties for ref in item.evidence_refs
            } | set(assembly.geometry_fact_refs) | set(assembly.document_fact_refs)))
            stable_key = stable_id(
                "canonical-object", self.header.scope.project_ref,
                assembly.object_type, evidence,
            )
            action = GroundedAction(
                action_id=f"{self.header.request_id}:compose",
                goal=self.header.goal,
                capability_id=capability.capability_id,
                capability_version=capability.version,
                parameters=assembly.to_dict(),
                scope=self.header.scope,
                allowed_fact_refs=context.allowed_fact_refs,
                allowed_object_types=self.header.allowed_object_types,
                allowed_properties=object_policy.properties,
                required_validators=tuple(
                    VALIDATOR_ALIASES.get(item, item)
                    for item in required_validators
                ),
                skill_ref="+".join(self.header.skill_ids),
                skill_content_hash=_skill_content_hash(self.header.skill_ids),
                context_snapshot_hash=context.snapshot_hash,
                schema_content_hashes=_validation_schema_hashes(),
                model_version_hash=canonical_hash(
                    self.model_config.to_dict() if self.model_config is not None
                    else {"provider": "unspecified", "model": "unspecified"}
                ),
                permission_header_hash=permission.header_hash,
                session_ref=self.header.session_id,
            )
            ground_records = []
            index = self.runtime.ground_index()
            for reference in context.allowed_fact_refs:
                raw = index.get(reference)
                if raw is not None:
                    ground_records.append(deserialize_record(raw))
            self.prepared = self.runtime.prepare_assembly(
                stable_key=stable_key, scope=self.header.scope,
                origin=RecordOrigin.LLM, capability=capability, action=action,
                assembly=assembly, ground_records=ground_records,
            )
            self._draft_hash = canonical_hash(draft)
            report = self.prepared.validation
            conflict = any(
                not item.passed and item.validator_id == "canonical_conflict"
                for item in report.results
            )
            validator_proofs = {
                requested: report.validator_proofs[VALIDATOR_ALIASES.get(requested, requested)]
                for requested in required_validators
                if VALIDATOR_ALIASES.get(requested, requested) in report.validator_proofs
            }
            return HarnessValidationReport(
                passed=report.passed,
                commit_eligible=report.passed,
                validator_refs=report.validator_refs,
                issue_refs=report.issue_refs,
                reason_code=None if report.passed else "deterministic_validation_failed",
                conflict_unresolved=conflict,
                human_review_required=False,
                validator_proofs=validator_proofs,
            )
        except Exception as error:
            self.prepared = None
            return HarnessValidationReport(
                passed=False, commit_eligible=False,
                validator_refs=(),
                reason_code=f"assembly_contract_rejected:{type(error).__name__}",
            )

    def commit(
        self, draft: Mapping[str, Any], validation: HarnessValidationReport
    ) -> HarnessCommitResult:
        if self.prepared is None:
            return HarnessCommitResult(
                committed=False, decision_ref="decision:not-created",
                reason_code="no_validated_prepared_assembly",
            )
        if not validation.passed or not validation.commit_eligible:
            return HarnessCommitResult(
                committed=False, decision_ref="decision:not-created",
                issue_refs=validation.issue_refs,
                reason_code="validation_not_commit_eligible",
            )
        if canonical_hash(draft) != self._draft_hash:
            return HarnessCommitResult(
                committed=False, decision_ref="decision:not-created",
                reason_code="draft_changed_after_validation",
            )
        try:
            result = self.runtime.commit_prepared(self.prepared)
        except Exception:
            return HarnessCommitResult(
                committed=False, decision_ref="decision:not-created",
                reason_code="commit_engine_failed",
            )
        return HarnessCommitResult(
            committed=result.outcome == "accepted",
            decision_ref=result.decision_ref,
            committed_refs=(result.canonical_ref,) if result.canonical_ref else (),
            issue_refs=result.issue_refs,
            reason_code=None if result.outcome == "accepted" else result.outcome,
        )


def build_capability_registry(
    index: GroundIndex | None, *, validation_engine: Any | None = None,
    validation_context_resolver: Any | None = None,
    view_service: Any | None = None,
    view_scope: RecordScope | None = None,
    view_renderer: Any | None = None,
    display_port: Any | None = None,
    intake_port: Any | None = None,
    workspace_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    findings_store: Any | None = None,
    assist: Any | None = None,
) -> CapabilityRegistry:
    registry = CapabilityRegistry()

    def query(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        del context
        if index is None:
            raise RuntimeError("Ground index is absent; run the index command first")
        refs = tuple(str(item) for item in (parameters.get("fact_refs") or ()) if str(item).strip())
        if refs:
            served = refs[:GROUND_QUERY_REFS_MAX]
            return {
                "facts": _ground_cards(index, served, extra=False),
                "queried_refs": list(served),
                "warnings": _fact_refs_cap_warnings(refs, GROUND_QUERY_REFS_MAX, "查"),
            }
        text = str(parameters.get("text") or "")
        requested = max(1, int(parameters.get("limit") or GROUND_QUERY_LIMIT_DEFAULT))
        limit = min(requested, GROUND_QUERY_LIMIT_MAX)
        catalog = drawing_catalog(compiler_outputs_dir)
        try:
            drawings = resolve_drawing_scope(parameters.get(DRAWING_IDS_FIELD), catalog)
        except DrawingScopeError as error:
            return scope_error("ground.query", error)
        rows = [
            row for drawing in drawings.ids
            for row in (index.search(text, drawing=drawing, limit=limit + 1) if text else index.query(drawing=drawing, limit=limit + 1))
        ]
        truncated = len(rows) > limit
        rows = rows[:limit]
        locators = [str(row.get("record_id") or "") for row in rows if str(row.get("record_id") or "")]
        warnings = limit_warnings(
            requested, GROUND_QUERY_LIMIT_MAX, paged=False,
            more="还有结果未返回，请用更具体的 text 再查。" if truncated else "",
        )
        if truncated:
            warnings.append("result_size_truncated")
        hints: list[dict[str, Any]] = []
        if text:
            found = hits_elsewhere(index, text, None, drawings, substring=False)
            outside = elsewhere_warning(found, catalog, what=f"「{text.strip()}」的命中")
            if outside:
                warnings.append(outside)
            hints = elsewhere_hints(found, catalog, tool="ground.query", args=parameters, what=f"「{text.strip()}」的命中")
        return {
            "facts": _ground_cards(index, locators, extra=False, locators=rows),
            "warnings": warnings,
            "truncated": truncated,
            **({"next_hints": hints} if hints else {}),
        }

    def expand(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        del context
        if index is None:
            raise RuntimeError("Ground index is absent; run the index command first")
        refs = tuple(str(item) for item in (parameters.get("fact_refs") or ()) if str(item).strip())
        served = refs[:GROUND_EXPAND_REFS_MAX]
        return {
            "facts": _ground_cards(index, served, extra=True),
            "queried_refs": list(served),
            "warnings": _fact_refs_cap_warnings(refs, GROUND_EXPAND_REFS_MAX, "展开"),
        }

    def compose(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        try:
            assembly = ObjectAssemblySpec.from_dict(parameters)
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError(f"invalid_args: {error}") from error
        spec = assembly.to_dict()
        payload: dict[str, Any] = {
            "assembly_spec": spec,
            "object_type": assembly.object_type,
            "property_names": [item.property_name for item in assembly.properties],
            "unresolved_slots": [dict(item) for item in assembly.unresolved_slots],
            "persisted": False,
        }
        if workspace_store is not None:
            draft_ref = _persist_compose_draft(workspace_store, assembly, context)
            payload["draft_ref"] = draft_ref
            payload["persisted"] = True
        return payload

    executors = {
        "ground.query": query,
        "ground.expand": expand,
        "workspace.compose": compose,
        "governance.validate": make_governance_validation_executor(
            validation_engine, validation_context_resolver
        ) if (
            validation_engine is not None
            and validation_context_resolver is not None
        ) else _validation_unavailable,
    }
    for spec in _core_capabilities():
        registry.register(spec, executors[spec.capability_id], disposition="llm", enabled=True)
    build_full_catalog(
        registry,
        index=index,
        view_service=view_service,
        view_scope=view_scope,
        view_renderer=view_renderer,
        validation_engine=validation_engine,
        validation_context_resolver=validation_context_resolver,
        executors=executors,
        intake_port=intake_port,
        plan_inbox=plan_inbox,
        findings_store=findings_store,
        compiler_outputs_dir=compiler_outputs_dir,
        **_assist_kwargs(assist),
    )
    if view_service is not None:
        scope = view_scope or _infer_view_scope(view_service)
        _BoundViewCapabilityFactory(
            view_service,
            renderer=view_renderer or _UnsupportedArtifactRenderer(),
        ).register_into(registry, scope)
    else:
        for spec in view_capability_specs():
            registry.register(
                spec, not_enabled_executor(spec.capability_id),
                disposition="llm", enabled=False,
            )
    UiCapabilityFactory(
        display_port if display_port is not None else NullDisplayPort(),
        view_service=view_service,
        compiler_outputs_dir=compiler_outputs_dir,
        findings_store=findings_store,
    ).register_into(registry)
    return registry


def _assist_kwargs(assist: Any | None) -> dict[str, Any]:
    """``{"assist": assist}`` once ``build_full_catalog`` takes it (INT-0 adds the parameter)."""

    if assist is None or "assist" not in inspect.signature(build_full_catalog).parameters:
        return {}
    return {"assist": assist}


def _core_capabilities() -> tuple[CapabilitySpec, ...]:
    specs = []
    for capability_id, purpose, input_schema, output_schema in (
        (
            "ground.query",
            f"query structured Ground facts by closed references; fact_refs 每次最多 {GROUND_QUERY_REFS_MAX} 个，"
            f"超出只查前 {GROUND_QUERY_REFS_MAX} 个，其余分批再查；不给 fact_refs 时必须给 drawing_ids（1～{DRAWING_IDS_MAX} 张），"
            "只在这几张图里查；按 text 查询时 limit 默认 "
            f"{GROUND_QUERY_LIMIT_DEFAULT}，最多 {GROUND_QUERY_LIMIT_MAX}，超出按 {GROUND_QUERY_LIMIT_MAX} 返回，不分页",
            GROUND_QUERY_INPUT_SCHEMA,
            envelope_output_schema(GROUND_DATA_PROPERTIES),
        ),
        (
            "ground.expand",
            f"expand allowlisted structured Ground facts with their full text; fact_refs 每次最多 "
            f"{GROUND_EXPAND_REFS_MAX} 个，超出只展开前 {GROUND_EXPAND_REFS_MAX} 个，其余分批再展开",
            GROUND_EXPAND_INPUT_SCHEMA,
            envelope_output_schema(GROUND_DATA_PROPERTIES),
        ),
        ("workspace.compose", "compose a proof-carrying object assembly draft", WORKSPACE_COMPOSE_INPUT_SCHEMA, envelope_output_schema(COMPOSE_DATA_PROPERTIES)),
        ("governance.validate", "request deterministic validation of a Workspace draft", JSON_OBJECT, JSON_OBJECT),
    ):
        category = {
            "ground.query": "ground_query",
            "ground.expand": "ground_query",
            "workspace.compose": "workspace",
            "governance.validate": "governance",
        }[capability_id]
        derivation_outputs = {
            "ground.query": ("none",),
            "ground.expand": ("none",),
            "workspace.compose": ("ObjectDraft",),
            "governance.validate": ("ValidationReport",),
        }[capability_id]
        risk = "medium" if capability_id == "workspace.compose" else "low"
        specs.append(CapabilitySpec(
            capability_id=capability_id, version="1.0.0", category=category,
            discipline="common",
            purpose=purpose, input_schema=input_schema, output_schema=output_schema,
            scopes=ALL_SCOPE_FIELDS, prerequisites=(), consumes=("GroundFact",),
            emits=("ObjectDraft",) if capability_id == "workspace.compose" else (),
            read_only=capability_id != "workspace.compose", deterministic=True,
            idempotent=True, concurrency_safe=True, risk=risk, timeout_seconds=30,
            validators=VALIDATION_ORDER, invalidation=("ground", "capability", "schema"),
            failure_modes=("invalid_input", "evidence_outside_closure"),
            evidence_requirements=("permission_header", "closed_fact_refs", "scope"),
            derivation_outputs=derivation_outputs,
            result_size_policy=(
                page_policy(GROUND_QUERY_LIMIT_MAX)
                if capability_id == "ground.query"
                else page_policy(GROUND_EXPAND_REFS_MAX)
                if capability_id == "ground.expand"
                else ResultSizePolicy()
            ),
        ))
    validate_spec = governance_validation_capability_spec(
        required_validators=VALIDATION_ORDER
    )
    return tuple(
        validate_spec if item.capability_id == "governance.validate" else item
        for item in specs
    )


def _fact_refs_cap_warnings(refs: Sequence[str], cap: int, verb: str) -> list[str]:
    if len(refs) <= cap:
        return []
    return [
        f"fact_refs 共 {len(refs)} 个，超过单次上限 {cap}，只{verb}了前 {cap} 个；"
        f"其余 {len(refs) - cap} 个请分批再{verb}。"
    ]


def _ground_cards(
    index: GroundIndex,
    refs: Sequence[str],
    *,
    extra: bool,
    locators: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    by_id = {
        str(row.get("record_id") or ""): row
        for row in (locators or ())
        if str(row.get("record_id") or "")
    }
    cards: list[dict[str, Any]] = []
    for reference in refs:
        record = index.get(str(reference))
        if record is not None:
            cards.append(fact_card(record, extra=extra))
            continue
        locator = by_id.get(str(reference))
        if locator is not None:
            cards.append(fact_card(locator, extra=extra))
    return cards


def _candidate(
    record: Mapping[str, Any], query: FactQuery | None = None
) -> FactCandidate:
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    payload = value.get("payload") if isinstance(value.get("payload"), Mapping) else value
    summary = {
        key: _sanitize(payload[key])
        for key in (
            "id", "record_id", "object_id", "object_type", "kind", "handle",
            "raw_text", "text", "name", "mark", "relation_type",
        )
        if key in payload
    }
    if not summary:
        summary = {"content_hash": record.get("content_hash"), "producer": record.get("producer")}
    related = tuple(
        sorted(set(record.get("input_refs") or ()) | set(record.get("evidence_refs") or ()))
    )
    relevance = _relevance(record, query)
    satisfies = _satisfied_evidence(record, query)
    return FactCandidate(
        fact_ref=str(record["record_id"]), fact_kind=str(record.get("fact_kind") or "GroundFact"),
        scope=RecordScope.from_record(record["scope"]), summary=summary,
        detail=_redact_geometry(_sanitize(record)), related_refs=related,
        relevance_score=relevance,
        satisfies_required_evidence=satisfies,
    )


def _skill_content_hash(skill_ids: tuple[str, ...]) -> str:
    from cdm_ir.harness import SkillRegistry

    stack = SkillRegistry.builtin().compose(skill_ids)
    return canonical_hash([item.to_dict() for item in stack.specs])


def _validation_schema_hashes() -> tuple[str, ...]:
    return tuple(
        canonical_hash(json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8")))
        for name in ("grounded-action.schema.json", "object-assembly.schema.json")
    )


def _relevance(record: Mapping[str, Any], query: FactQuery | None) -> float:
    if query is None:
        return 1.0
    corpus = json.dumps(_sanitize(record), ensure_ascii=False).casefold()
    tokens = {
        item for item in re.findall(r"[a-z0-9_:-]+|[\u4e00-\u9fff]{2,}", query.goal.casefold())
        if len(item) > 1
    }
    return 1.0 if any(item in corpus for item in tokens) else 0.6


def _satisfied_evidence(
    record: Mapping[str, Any], query: FactQuery | None
) -> tuple[str, ...]:
    if query is None:
        return ()
    corpus = json.dumps(_sanitize(record), ensure_ascii=False).casefold()
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    payload = value.get("payload") if isinstance(value.get("payload"), Mapping) else value
    keys = {str(key).casefold() for key in payload}
    fact_kind = str(record.get("fact_kind") or "").casefold()
    scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
    has_text = bool(keys.intersection({
        "raw_text", "text", "mark", "label", "identifier", "object_id",
    }))
    has_identity = bool(keys.intersection({
        "mark", "label", "identifier", "name", "object_id",
    }))
    has_geometry = bool(record.get("coordinate_system_ref")) or bool(keys.intersection({
        "geometry", "bbox", "points", "vertices", "center", "radius",
    })) or any(token in fact_kind for token in ("geometry", "entity", "line", "polyline"))
    axis_like = any(token in fact_kind for token in ("axis", "grid")) or any(
        token in corpus
        for token in (
            ":axis:", "axis_", "axis-", "axis_member", "axis_grid", "gridaxis",
            "unresolved axis",
        )
    )
    object_like = (
        has_identity
        or any(token in fact_kind for token in ("profile", "card", "canonical"))
        or "object_type" in keys
    )
    unreadiness = any(
        token in corpus
        for token in ("unreadiness", "unready", "not_ready", "not ready")
    )
    plan_like = (
        bool(scope.get("region_ref"))
        or bool(keys.intersection({"bbox", "region", "extents", "bounds"}))
        or has_geometry
        or "unresolved plan" in corpus
        or "plan region" in corpus
    )
    satisfied = []
    for requirement in query.required_evidence:
        lowered = requirement.casefold()
        if "closed groundfact" in lowered:
            satisfied.append(requirement)
        elif "drawing scope" in lowered and scope.get("discipline"):
            satisfied.append(requirement)
        elif "mark" in lowered and (has_text or "unresolved mark" in corpus):
            satisfied.append(requirement)
        elif "geometry" in lowered and (has_geometry or "unresolved geometry" in corpus):
            satisfied.append(requirement)
        elif any(token in lowered for token in ("table", "schedule")) and any(
            token in corpus for token in ("table", "schedule", "cell", "row")
        ):
            satisfied.append(requirement)
        elif any(token in lowered for token in ("detail", "cross reference")) and any(
            token in corpus for token in ("detail", "callout", "reference")
        ):
            satisfied.append(requirement)
        elif "directly relevant groundfact" in lowered and _relevance(record, query) >= 1.0:
            satisfied.append(requirement)
        elif "verbatim text groundfact" in lowered and has_text:
            satisfied.append(requirement)
        elif "verbatim" in lowered and has_text:
            satisfied.append(requirement)
        elif any(token in lowered for token in ("axis", "grid")) and (
            axis_like or "unresolved axis" in corpus
        ):
            satisfied.append(requirement)
        elif "identity" in lowered and (
            has_identity or "unresolved identity" in corpus
        ):
            satisfied.append(requirement)
        elif "plan_param" in lowered and fact_kind in {
            "plan_param", "plan_doc", "plan_section",
        }:
            satisfied.append(requirement)
        elif "plan region" in lowered and plan_like:
            satisfied.append(requirement)
        elif (
            "object card" in lowered or "unreadiness" in lowered
        ) and (object_like or unreadiness):
            satisfied.append(requirement)
    return tuple(satisfied)


_REDACT_NONPOINT_GEOMETRY_KEYS = frozenset((
    "mesh", "matrix", "transform", "control_points", "bulges",
    "polyline", "polygon",
))


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _is_coordinate_tuple(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) in (2, 3)
        and all(_is_finite_number(item) for item in value)
    )


def _is_coordinate_ring(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and bool(value)
        and all(_is_coordinate_tuple(item) for item in value)
    )


def _coordinate_summary(points: list[Any] | tuple[Any, ...]) -> dict[str, Any]:
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return {
        "bbox": [min(xs), min(ys), max(xs), max(ys)],
        "n_points": len(points),
    }


def _redact_geometry(value: Any) -> Any:
    """Replace any 2/3-number point (or list of them) with a bbox/n_points summary."""

    if _is_coordinate_tuple(value):
        return _coordinate_summary((value,))
    if _is_coordinate_ring(value):
        return _coordinate_summary(value)
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).casefold()
            if lowered in _REDACT_NONPOINT_GEOMETRY_KEYS or lowered.endswith("_matrix"):
                if _is_coordinate_tuple(item) or _is_coordinate_ring(item):
                    redacted[key] = _redact_geometry(item)
                elif isinstance(item, list) and "vertex_count" not in redacted:
                    redacted["vertex_count"] = len(item)
                continue
            if lowered == "bbox":
                redacted[key] = _bbox_summary(item)
                continue
            redacted[key] = _redact_geometry(item)
        return redacted
    if isinstance(value, list):
        return [_redact_geometry(item) for item in value]
    return value


def _bbox_summary(value: Any) -> Any:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            return [float(item) for item in value]
        except (TypeError, ValueError):
            return None
    if isinstance(value, Mapping):
        keys = ("min_x", "min_y", "max_x", "max_y")
        if all(key in value for key in keys):
            try:
                return [float(value[key]) for key in keys]
            except (TypeError, ValueError):
                return None
    return None


def _sanitize(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize(item) for key, item in value.items()
            if not any(token in str(key).lower() for token in ("image", "thumbnail", "preview", "raster", "screenshot"))
        }
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    if isinstance(value, str) and len(value) > 4000:
        return value[:4000] + "...[truncated]"
    return value


def _scope_matches(requested: RecordScope, actual: RecordScope) -> bool:
    if requested.project_ref != actual.project_ref:
        return False
    return all(
        getattr(requested, field) is None or getattr(requested, field) == getattr(actual, field)
        for field in ALL_SCOPE_FIELDS if field != "project_ref"
    )


def _scope_conflicts(value: Any, expected: Mapping[str, Any]) -> bool:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key in ALL_SCOPE_FIELDS and child is not None:
                if expected.get(key) is None or child != expected.get(key):
                    return True
            if _scope_conflicts(child, expected):
                return True
    elif isinstance(value, (tuple, list)):
        return any(_scope_conflicts(item, expected) for item in value)
    return False


def _persist_compose_draft(store: Any, assembly: ObjectAssemblySpec, context: Any) -> str:
    from cdm_ir.workspace import ObjectDraft

    scope = getattr(context, "scope", None) or RecordScope(project_ref="project:unbound")
    evidence = list(assembly.geometry_fact_refs) + list(assembly.document_fact_refs)
    for item in assembly.properties:
        evidence.extend(item.evidence_refs)
    evidence_refs = tuple(dict.fromkeys(str(item) for item in evidence if str(item).strip()))
    origin = RecordOrigin.CODE
    digest = canonical_hash(assembly.to_dict())[:16]
    stable_key = f"draft:{assembly.object_type}:{digest}"
    latest = None
    for record in store.iter_records():
        if getattr(record, "stable_key", None) == stable_key:
            latest = record
    draft = ObjectDraft(
        stable_key=stable_key,
        revision=1 if latest is None else int(getattr(latest, "revision", 0)) + 1,
        supersedes_refs=() if latest is None else (latest.to_record()["record_id"],),
        scope=scope,
        proposed_object_type=assembly.object_type,
        property_hypothesis_refs=(),
        evidence_refs=evidence_refs,
        origin=origin,
        geometry_fact_refs=assembly.geometry_fact_refs,
        document_fact_refs=assembly.document_fact_refs,
        assembly_rationale=assembly.assembly_rationale,
    )
    store.append(draft)
    return str(draft.to_record()["record_id"])


def _validation_unavailable(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    del parameters, context
    raise PermissionError(
        "governance.validate is unavailable without a server-side prepared "
        "context; supervisor validation uses ValidationCommitPort"
    )


class _UnsupportedArtifactRenderer:
    def request(
        self, *, request_kind: str, descriptor: Mapping[str, Any], format: str
    ) -> Mapping[str, Any]:
        return {
            "artifact_ref": "artifact:unsupported:" + canonical_hash({
                "request_kind": request_kind,
                "descriptor": descriptor,
                "format": format,
            }),
            "status": "unsupported",
            "warnings": ["deterministic renderer/exporter is not configured"],
        }

    def request_scene(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return {
            "artifact_ref": "artifact:unsupported:" + canonical_hash({
                "request_kind": "scene",
                "request": dict(request),
            }),
            "status": "unsupported",
            "warnings": ["deterministic renderer/exporter is not configured"],
        }


class _BoundViewCapabilityExecutor(ViewCapabilityExecutor):
    def _request_artifact(
        self, request_kind: str, descriptor: Mapping[str, Any], format: str
    ) -> dict[str, Any]:
        if isinstance(self.factory.renderer, _UnsupportedArtifactRenderer):
            return dict(self.factory.renderer.request(
                request_kind=request_kind, descriptor=descriptor, format=format
            ))
        return super()._request_artifact(request_kind, descriptor, format)


class _BoundViewCapabilityFactory(ViewCapabilityFactory):
    def executor(self, authorized_scope: RecordScope) -> ViewCapabilityExecutor:
        return _BoundViewCapabilityExecutor(self, authorized_scope)


def _infer_view_scope(view_service: Any) -> RecordScope:
    for store in (
        view_service.ledger_store, view_service.ground_store,
        view_service.governance_store, view_service.workspace_store,
    ):
        if store is not None:
            for record in store.iter_records():
                if hasattr(record, "scope"):
                    return record.scope
    return RecordScope(project_ref="project:unbound")


def _record_by_ref(store: Any, fact_ref: str) -> Mapping[str, Any] | None:
    lookup = getattr(store, "get_record", None)
    if callable(lookup):
        found = lookup(fact_ref)
        raw = found.to_record() if hasattr(found, "to_record") else found
        return raw if isinstance(raw, Mapping) else None
    if store is None or not hasattr(store, "iter_records"):
        return None
    for item in store.iter_records():
        raw = item.to_record() if hasattr(item, "to_record") else item
        if isinstance(raw, Mapping) and str(raw.get("record_id")) == fact_ref:
            return raw
    return None


def _goal_search_terms(goal: str) -> tuple[str, ...]:
    identifiers = re.findall(r"(?i)\b[A-Z]{1,8}[-_]?[A-Z0-9]{0,4}\d+[A-Z0-9_-]*\b", goal)
    words = re.findall(r"[\u4e00-\u9fff]{2,8}|[A-Za-z]{3,}", goal)
    ordered = identifiers + words
    return tuple(dict.fromkeys(item.strip() for item in ordered if item.strip()))


__all__ = [
    "CapabilityToolPort", "IndexedFactQueryPort", "ValidationCommitPort",
    "build_capability_registry",
]
