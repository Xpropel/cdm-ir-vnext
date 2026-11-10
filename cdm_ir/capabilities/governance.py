"""Real governance.validate capability adapter over ValidationEngine."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Mapping

from .envelope import VALIDATE_DATA_PROPERTIES, envelope_output_schema
from .models import CapabilitySpec


VALIDATION_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["context_token"],
    "properties": {"context_token": {"type": "string", "minLength": 1}},
}
VALIDATION_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "report_id", "subject_ref", "context_snapshot_hash", "action_hash",
        "capability_content_hash", "skill_content_hash", "schema_content_hashes",
        "model_version_hash", "ground_content_hashes", "validation_input_hash",
        "required_validator_ids", "passed", "validator_refs", "validator_proofs",
        "issue_refs", "results", "content_hash",
    ],
    "properties": {
        "report_id": {"type": "string", "minLength": 1},
        "subject_ref": {"type": "string", "minLength": 1},
        "context_snapshot_hash": {"$ref": "#/$defs/hash"},
        "action_hash": {"$ref": "#/$defs/hash"},
        "capability_content_hash": {"$ref": "#/$defs/hash"},
        "skill_content_hash": {"$ref": "#/$defs/hash"},
        "schema_content_hashes": {"$ref": "#/$defs/hashes"},
        "model_version_hash": {"$ref": "#/$defs/hash"},
        "ground_content_hashes": {
            "type": "array",
            "items": {
                "type": "array", "prefixItems": [
                    {"type": "string", "minLength": 1}, {"$ref": "#/$defs/hash"}
                ], "items": False, "minItems": 2, "maxItems": 2
            },
        },
        "validation_input_hash": {"$ref": "#/$defs/hash"},
        "required_validator_ids": {"$ref": "#/$defs/refs"},
        "passed": {"type": "boolean"},
        "validator_refs": {"$ref": "#/$defs/refs"},
        "validator_proofs": {
            "type": "object", "additionalProperties": {"type": "string", "minLength": 1}
        },
        "issue_refs": {"$ref": "#/$defs/refs"},
        "results": {"type": "array", "items": {"type": "object"}},
        "content_hash": {"$ref": "#/$defs/hash"},
    },
    "$defs": {
        "hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "hashes": {"type": "array", "minItems": 1, "uniqueItems": True,
                   "items": {"$ref": "#/$defs/hash"}},
        "refs": {"type": "array", "uniqueItems": True,
                 "items": {"type": "string", "minLength": 1}},
    },
}


def governance_validation_capability_spec(
    *, required_validators: tuple[str, ...]
) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="governance.validate",
        version="2.0.0",
        category="governance",
        discipline="common",
        purpose="run deterministic ValidationEngine over a prepared closed context",
        input_schema=VALIDATION_INPUT_SCHEMA,
        output_schema=envelope_output_schema(VALIDATE_DATA_PROPERTIES),
        scopes=(
            "project_ref", "drawing_ref", "sheet_ref", "region_ref",
            "building_ref", "storey_ref", "discipline",
        ),
        prerequisites=("workspace.compose",),
        consumes=("ValidationContext",),
        emits=("ValidationReport",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30.0,
        validators=required_validators,
        invalidation=("ground", "capability", "skill", "schema", "model"),
        failure_modes=("unknown_context", "deterministic_validation_failed"),
        evidence_requirements=("prepared_validation_context", "validator_proofs"),
        derivation_outputs=("ValidationReport",),
    )


def make_governance_validation_executor(
    validation_engine: Any,
    context_resolver: Callable[[str], Any],
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """Resolve a server-side context token and execute the real engine."""

    def execute(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        del context
        token = str(parameters["context_token"])
        prepared = context_resolver(token)
        if prepared is None:
            raise LookupError(f"unknown validation context token: {token}")
        return validation_engine.validate(prepared).to_dict()

    return execute
