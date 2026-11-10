"""Publish the shared layer, object, relation, and state vocabulary."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .vocabulary import (
    COORDINATE_UNIT_POLICY,
    IDENTITY_VERSION_POLICY,
    LAYERS,
    OBJECT_CONTRACTS,
    PROVENANCE_POLICY,
    REFERENCE_POLICY,
    RELATION_FAMILIES,
    SCHEMA_REFERENCES,
    SCHEMA_VERSION,
    STATE_DOMAINS,
    STRUCTURAL_FAMILIES,
    UNKNOWN_CONFLICT_POLICY,
)


def build_semantic_contract(output_dir: str | Path) -> dict[str, Any]:
    """Write one shared semantic contract used by every project layer."""

    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    contract = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "CDMIRSemanticContract",
        "dependency_rule": "upper_layers_reference_lower_layers_without_overwriting_them",
        "schema_references": dict(SCHEMA_REFERENCES),
        "identity_version_policy": dict(IDENTITY_VERSION_POLICY),
        "reference_policy": dict(REFERENCE_POLICY),
        "coordinate_unit_policy": dict(COORDINATE_UNIT_POLICY),
        "provenance_policy": dict(PROVENANCE_POLICY),
        "unknown_conflict_policy": dict(UNKNOWN_CONFLICT_POLICY),
        "layers": list(LAYERS),
        "object_contracts": list(OBJECT_CONTRACTS),
        "state_domains": list(STATE_DOMAINS),
        "relation_families": list(RELATION_FAMILIES),
        "structural_families": list(STRUCTURAL_FAMILIES),
    }
    _write_json(destination / "semantic_contract.json", contract)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "layers": len(LAYERS),
        "object_types": len(OBJECT_CONTRACTS),
        "state_domains": len(STATE_DOMAINS),
        "relation_families": len(RELATION_FAMILIES),
        "structural_families": len(STRUCTURAL_FAMILIES),
        "coordinate_unit_policy": True,
        "provenance_policy": True,
        "unknown_conflict_policy": True,
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-semantic-contract",
        "outputs": {
            "semantic_contract": "semantic_contract.json",
            "summary": "summary.json",
        },
        "schema_references": dict(SCHEMA_REFERENCES),
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


from cdm_ir.core.io import write_json as _write_json  # noqa: E402（IO 收敛到 core）
