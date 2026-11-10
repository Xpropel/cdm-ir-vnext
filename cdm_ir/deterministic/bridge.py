"""CODE-origin validate+commit bridge. Commit is not a capability."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.capabilities.models import GroundedAction, ObjectAssemblySpec
from cdm_ir.harness.contracts import ContextSnapshot, PermissionHeader, RequestHeader
from cdm_ir.harness.skills import SkillRegistry
from cdm_ir.kernel import RecordOrigin, canonical_hash, deserialize_record, stable_id
from cdm_ir.validation.engine import VALIDATION_ORDER


SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas" / "vnext"
VALIDATOR_ALIASES = {
    "evidence_closure": "reference_closure",
    "geometry_reference": "geometry_binding",
    "mark_verbatim": "literal_anti_spoof",
    "text_verbatim": "literal_anti_spoof",
}


class DeterministicCommitBridge:
    """prepare_assembly(origin=CODE) then ValidationEngine then CommitEngine."""

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime
        self.prepared: Any | None = None

    def prepare_assembly(
        self,
        header: RequestHeader,
        snapshot: ContextSnapshot,
        assembly: ObjectAssemblySpec,
        permission: PermissionHeader,
    ) -> Any:
        registry = self.runtime.capability_registry()
        capability, _ = registry.resolve("workspace.compose", "1.0.0")
        object_policy = self.runtime.validation.policy_registry.resolve(assembly.object_type)
        evidence = tuple(sorted({
            ref for item in assembly.properties for ref in item.evidence_refs
        } | set(assembly.geometry_fact_refs) | set(assembly.document_fact_refs)))
        stable_key = stable_id(
            "canonical-object", header.scope.project_ref,
            assembly.object_type, evidence,
        )
        required = tuple(
            VALIDATOR_ALIASES.get(item, item) for item in permission.required_validators
        ) or tuple(VALIDATION_ORDER)
        action = GroundedAction(
            action_id=f"{header.request_id}:compose",
            goal=header.goal,
            capability_id=capability.capability_id,
            capability_version=capability.version,
            parameters=assembly.to_dict(),
            scope=header.scope,
            allowed_fact_refs=snapshot.allowed_fact_refs,
            allowed_object_types=header.allowed_object_types or (assembly.object_type,),
            allowed_properties=object_policy.properties,
            required_validators=required,
            skill_ref="+".join(header.skill_ids) if header.skill_ids else (
                "task.deterministic_axis_grid@1.0.0"
            ),
            skill_content_hash=_skill_content_hash(
                header.skill_ids or (
                    "constitution.grounded",
                    "task.deterministic_axis_grid",
                )
            ),
            context_snapshot_hash=snapshot.snapshot_hash,
            schema_content_hashes=_validation_schema_hashes(),
            model_version_hash=canonical_hash({
                "runtime": "deterministic-capability-tool-port@1.0.0"
            }),
            permission_header_hash=permission.header_hash,
            session_ref=header.session_id,
        )
        ground_records = _hydrate_ground_records(self.runtime, snapshot.allowed_fact_refs)
        self.prepared = self.runtime.prepare_assembly(
            stable_key=stable_key,
            scope=header.scope,
            origin=RecordOrigin.CODE,
            capability=capability,
            action=action,
            assembly=assembly,
            ground_records=ground_records,
        )
        return self.prepared

    def commit_prepared(self, prepared: Any | None = None) -> Any:
        item = prepared if prepared is not None else self.prepared
        if item is None:
            raise RuntimeError("no prepared assembly to commit")
        return self.runtime.commit_prepared(item)


def _skill_content_hash(skill_ids: tuple[str, ...]) -> str:
    stack = SkillRegistry.builtin().compose(skill_ids)
    return canonical_hash([item.to_dict() for item in stack.specs])


def _validation_schema_hashes() -> tuple[str, ...]:
    return tuple(
        canonical_hash(json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8")))
        for name in ("grounded-action.schema.json", "object-assembly.schema.json")
    )


def _hydrate_ground_records(runtime: Any, refs: tuple[str, ...]) -> tuple[Any, ...]:
    wanted = set(refs)
    found: dict[str, Any] = {}
    index = None
    if getattr(runtime, "layout", None) is not None and runtime.layout.ground_index.is_file():
        index = runtime.ground_index()
    if index is not None:
        for ref in refs:
            raw = index.get(ref)
            if raw is None:
                continue
            try:
                found[ref] = deserialize_record(raw)
            except Exception:
                continue
    store = getattr(runtime, "ground", None)
    if store is not None and hasattr(store, "iter_records"):
        for item in store.iter_records():
            raw = item.to_record() if hasattr(item, "to_record") else item
            if not isinstance(raw, Mapping):
                continue
            ref = str(raw.get("record_id") or "")
            if ref in wanted:
                found[ref] = item
    return tuple(found[ref] for ref in refs if ref in found)


__all__ = ["DeterministicCommitBridge"]
