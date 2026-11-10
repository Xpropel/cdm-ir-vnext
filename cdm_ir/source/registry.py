"""Reference-only fusion registry for LibreDWG and ObjectARX facts."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .access import READINESS_STATES, source_query_catalog
from .models import SCHEMA_VERSION, canonical_dxf_type, normalise_handle


ENGINES = ("libredwg", "objectarx")
READINESS_CHUNK_SIZE = 512
STRONG_SEMANTIC_KINDS = frozenset(
    {
        "TextPayload",
        "MTextPayload",
        "AttributePayload",
        "AttributeDefinitionPayload",
        "DimensionPayload",
        "BlockPayload",
        "InsertPayload",
        "LayoutPayload",
        "ViewportPayload",
        "XRecordPayload",
    }
)


# Derived views are recomputable from the two L1 packages; by default they
# are no longer materialized (202MB -> core only).  ``load_registry_views``
# re-derives them on demand, byte-identical to the legacy files.
DERIVED_VIEW_FILENAMES = {
    "fusion_relations": "fusion_relations.jsonl",
    "source_graph_relations": "source_graph_relations.jsonl",
    "source_readiness": "source_readiness.jsonl",
    "source_readiness_chunks": "source_readiness_chunks.jsonl",
}


def compute_source_registry(
    libredwg_dir: str | Path,
    objectarx_dir: str | Path,
) -> Dict[str, Any]:
    """Compute registry core and every derived view without writing files."""

    roots = {
        "libredwg": Path(libredwg_dir).expanduser().resolve(),
        "objectarx": Path(objectarx_dir).expanduser().resolve(),
    }
    manifests = {
        engine: _read_json(root / "manifest.json") for engine, root in roots.items()
    }
    revisions = {
        str(manifest.get("artifact_revision_id") or "")
        for manifest in manifests.values()
    }
    if len(revisions) != 1 or not next(iter(revisions)):
        raise ValueError("source fact packages must describe the same artifact revision")
    artifact_revision_id = next(iter(revisions))
    source_sha256 = artifact_revision_id.removeprefix("artifact-revision:sha256:")

    records = {
        engine: list(_read_jsonl(root / manifest["outputs"]["source_records"]))
        for engine, (root, manifest) in (
            (name, (roots[name], manifests[name])) for name in ENGINES
        )
    }
    by_handle: Dict[str, Dict[str, Mapping[str, Any]]] = {engine: {} for engine in ENGINES}
    leftover_records: Dict[str, List[Mapping[str, Any]]] = {engine: [] for engine in ENGINES}
    for engine, values in records.items():
        seen: Dict[str, Mapping[str, Any]] = {}
        for record in values:
            handle = normalise_handle(record.get("handle"))
            if not handle:
                leftover_records[engine].append(record)
                continue
            if handle in seen:
                leftover_records[engine].append(record)
                continue
            seen[handle] = record
        by_handle[engine] = seen

    registry_objects: List[Dict[str, Any]] = []
    memberships: List[Dict[str, Any]] = []
    fusion_relations: List[Dict[str, Any]] = []
    readiness_records: List[Dict[str, Any]] = []
    record_to_registry: Dict[Tuple[str, str], str] = {}
    handle_to_registry: Dict[Tuple[str, str], str] = {}

    def add_group(members: Sequence[Mapping[str, Any]], match_kind: str) -> None:
        registry_object = _registry_object(
            artifact_revision_id=artifact_revision_id,
            members=members,
            match_kind=match_kind,
        )
        registry_objects.append(registry_object)
        registry_id = registry_object["source_registry_object_id"]
        for member in members:
            engine = str(member["engine"])
            source_record_id = str(member["source_record_id"])
            handle = str(member.get("handle") or "")
            record_to_registry[(engine, source_record_id)] = registry_id
            if handle:
                handle_to_registry[(engine, handle)] = registry_id
            memberships.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "object_type": "SourceRegistryMembership",
                    "source_membership_id": "source-membership:"
                    + _digest("|".join([registry_id, engine, source_record_id])),
                    "source_registry_object_id": registry_id,
                    "engine": engine,
                    "source_record_id": source_record_id,
                    "handle": handle,
                    "reference_kind": "typed_source_record",
                }
            )
        object_fusion_relations = _fusion_relations(
            registry_object_id=registry_id,
            members=members,
            match_kind=match_kind,
        )
        fusion_relations.extend(object_fusion_relations)
        readiness_records.append(
            _source_readiness(
                registry_object=registry_object,
                members=members,
                fusion_relations=object_fusion_relations,
            )
        )

    common_handles = sorted(
        set(by_handle["libredwg"]) & set(by_handle["objectarx"])
    )
    for handle in common_handles:
        add_group(
            [by_handle["libredwg"][handle], by_handle["objectarx"][handle]],
            "same_handle",
        )

    libre_unmatched = [
        record
        for handle, record in by_handle["libredwg"].items()
        if handle not in by_handle["objectarx"]
    ]
    objectarx_unmatched = [
        record
        for handle, record in by_handle["objectarx"].items()
        if handle not in by_handle["libredwg"]
    ]
    semantic_pairs = _unique_semantic_geometry_pairs(
        libre_unmatched, objectarx_unmatched
    )
    paired_ids = {
        str(record["source_record_id"])
        for pair in semantic_pairs
        for record in pair
    }
    for libre_record, objectarx_record in semantic_pairs:
        add_group(
            [libre_record, objectarx_record],
            "semantic_geometry_match",
        )
    for engine, unmatched in (
        ("libredwg", libre_unmatched),
        ("objectarx", objectarx_unmatched),
    ):
        for record in unmatched:
            if str(record["source_record_id"]) in paired_ids:
                continue
            add_group([record], "single_engine")
    for engine, extras in leftover_records.items():
        for record in extras:
            if str(record["source_record_id"]) in paired_ids:
                continue
            handle = normalise_handle(record.get("handle"))
            kind = (
                "duplicate_handle"
                if handle and handle in by_handle[engine]
                else "single_engine"
            )
            add_group([record], kind)

    native_relations, native_summary = _consolidate_native_relations(
        roots=roots,
        manifests=manifests,
        record_to_registry=record_to_registry,
        handle_to_registry=handle_to_registry,
    )

    registry_objects.sort(key=lambda item: item["source_registry_object_id"])
    memberships.sort(key=lambda item: item["source_membership_id"])
    fusion_relations.sort(key=lambda item: item["fusion_relation_id"])
    native_relations.sort(key=lambda item: item["source_graph_relation_id"])
    readiness_records.sort(key=lambda item: item["source_readiness_id"])
    readiness_chunks = _readiness_chunks(readiness_records)

    presence_counts = Counter(item["presence_status"] for item in registry_objects)
    fusion_counts = Counter(item["relation_type"] for item in fusion_relations)
    readiness_state_counts = Counter(
        state
        for item in readiness_records
        for state in item.get("readiness_states") or []
    )
    readiness_type_counts = Counter(
        str(item.get("canonical_dxf_type") or "TYPE_VARIANT")
        for item in readiness_records
    )
    common_registry = [
        item for item in registry_objects if item["presence_status"] == "multi_engine"
    ]
    summary = {
        "schema_version": SCHEMA_VERSION,
        "artifact_revision_id": artifact_revision_id,
        "source_records": {
            "libredwg": len(records["libredwg"]),
            "objectarx": len(records["objectarx"]),
            "memberships": len(memberships),
        },
        "registry_objects": {
            "total": len(registry_objects),
            "by_presence": dict(sorted(presence_counts.items())),
            "same_handle": sum(
                item["match_kind"] == "same_handle" for item in registry_objects
            ),
            "semantic_geometry_match": sum(
                item["match_kind"] == "semantic_geometry_match"
                for item in registry_objects
            ),
        },
        "cross_engine_agreement": {
            "canonical_type": sum(
                item["agreement"]["canonical_type"] for item in common_registry
            ),
            "semantic_content_hash": sum(
                item["agreement"]["semantic_content_hash"] for item in common_registry
            ),
            "geometry_hash": sum(
                item["agreement"]["geometry_hash"] is True for item in common_registry
            ),
            "geometry_not_comparable": sum(
                item["agreement"]["geometry_hash"] is None for item in common_registry
            ),
            "content_hash": sum(
                item["agreement"]["content_hash"] for item in common_registry
            ),
        },
        "fusion_relations": {
            "total": len(fusion_relations),
            "by_type": dict(sorted(fusion_counts.items())),
        },
        "source_graph_relations": native_summary,
        "source_readiness": {
            "total": len(readiness_records),
            "by_state": dict(sorted(readiness_state_counts.items())),
            "by_canonical_dxf_type": dict(sorted(readiness_type_counts.items())),
            "reference_chunks": len(readiness_chunks),
            "reference_chunk_size": READINESS_CHUNK_SIZE,
        },
    }
    return {
        "roots": roots,
        "manifests": manifests,
        "artifact_revision_id": artifact_revision_id,
        "source_sha256": source_sha256,
        "registry_objects": registry_objects,
        "memberships": memberships,
        "fusion_relations": fusion_relations,
        "source_graph_relations": native_relations,
        "source_readiness": readiness_records,
        "source_readiness_chunks": readiness_chunks,
        "summary": summary,
    }


def build_source_registry(
    libredwg_dir: str | Path,
    objectarx_dir: str | Path,
    output_dir: str | Path,
    *,
    materialize_derived_views: bool = False,
) -> Dict[str, Any]:
    """Fuse two L1 packages without copying their typed or raw payloads.

    Only the reconciliation core (registry objects + memberships) is
    materialized.  Fusion relations, the merged source relation graph, and
    readiness records are deterministic re-exports of the two L1 packages;
    they are derived on demand via ``load_registry_views`` unless
    ``materialize_derived_views=True`` (legacy layout / rollback switch).
    """

    computation = compute_source_registry(libredwg_dir, objectarx_dir)
    destination = Path(output_dir).expanduser().resolve()
    roots = computation["roots"]
    manifests = computation["manifests"]
    summary = computation["summary"]

    destination.mkdir(parents=True, exist_ok=True)
    _write_jsonl(
        destination / "source_registry.jsonl", computation["registry_objects"]
    )
    _write_jsonl(
        destination / "source_memberships.jsonl", computation["memberships"]
    )
    if materialize_derived_views:
        for view_name, filename in DERIVED_VIEW_FILENAMES.items():
            _write_jsonl(destination / filename, computation[view_name])
    else:
        for filename in DERIVED_VIEW_FILENAMES.values():
            stale = destination / filename
            if stale.exists():
                stale.unlink()
    _write_json(destination / "query_catalog.json", source_query_catalog())

    view_reference = (
        {name: filename for name, filename in DERIVED_VIEW_FILENAMES.items()}
        if materialize_derived_views
        else {
            name: f"derived://cdm_ir.source.registry.load_registry_views#{name}"
            for name in DERIVED_VIEW_FILENAMES
        }
    )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-source-registry",
        "artifact_revision_id": computation["artifact_revision_id"],
        "source": {
            "dwg_sha256": computation["source_sha256"],
            "fact_packages": {
                engine: {
                    "manifest_ref": str(roots[engine] / "manifest.json"),
                    "source_records_ref": str(
                        roots[engine] / manifests[engine]["outputs"]["source_records"]
                    ),
                    "source_relations_ref": str(
                        roots[engine] / manifests[engine]["outputs"]["source_relations"]
                    ),
                }
                for engine in ENGINES
            },
        },
        "layers": {
            "registry": {
                "objects": "source_registry.jsonl",
                "memberships": "source_memberships.jsonl",
            },
            "cross_engine_fusion": {
                "relations": view_reference["fusion_relations"],
                "relation_types": [
                    "SAME_SOURCE_OBJECT",
                    "SEMANTICALLY_EQUIVALENT",
                    "ENGINE_VARIANT",
                ],
            },
            "source_relation_graph": {
                "relations": view_reference["source_graph_relations"],
                "provenance": "merged reference edges from both engines",
            },
            "query_access": {
                "catalog": "query_catalog.json",
                "python_api": "cdm_ir.source.SourceFactAccess",
                "cli": "tools/query_source.py",
            },
            "source_readiness": {
                "records": view_reference["source_readiness"],
                "reference_chunks": view_reference["source_readiness_chunks"],
                "states": list(READINESS_STATES),
            },
        },
        "reference_policy": {
            "payloads_copied": False,
            "raw_records_copied": False,
            "source_records_are_references": True,
            "native_relations_are_provenance_references": True,
            "derived_views_materialized": materialize_derived_views,
        },
        "outputs": {
            "source_registry": "source_registry.jsonl",
            "source_memberships": "source_memberships.jsonl",
            **(
                dict(DERIVED_VIEW_FILENAMES)
                if materialize_derived_views
                else {}
            ),
            "query_catalog": "query_catalog.json",
            "summary": "summary.json",
        },
        "derived_views": {
            "derivation": "cdm_ir.source.registry.load_registry_views",
            "export": "cdm_ir.source.registry.export_registry_views",
            "views": {
                name: {
                    "legacy_filename": filename,
                    "materialized": materialize_derived_views,
                }
                for name, filename in DERIVED_VIEW_FILENAMES.items()
            },
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def load_registry_views(registry_dir: str | Path) -> Dict[str, Any]:
    """Materialized-or-derived access to the four registry view record sets.

    When the legacy files exist they are read back; otherwise the views are
    recomputed from the two L1 packages referenced by the registry manifest.
    Both paths produce identical record sequences.
    """

    root = Path(registry_dir).expanduser().resolve()
    if all(
        (root / filename).is_file()
        for filename in DERIVED_VIEW_FILENAMES.values()
    ):
        return {
            name: list(_read_jsonl(root / filename))
            for name, filename in DERIVED_VIEW_FILENAMES.items()
        }
    manifest = _read_json(root / "manifest.json")
    fact_packages = (manifest.get("source") or {}).get("fact_packages") or {}
    directories = {}
    for engine in ENGINES:
        reference = str(
            (fact_packages.get(engine) or {}).get("manifest_ref") or ""
        )
        if not reference:
            raise ValueError(
                f"registry manifest lacks fact package reference for {engine}"
            )
        directories[engine] = Path(reference).parent
    computation = compute_source_registry(
        directories["libredwg"], directories["objectarx"]
    )
    return {name: computation[name] for name in DERIVED_VIEW_FILENAMES}


def export_registry_views(
    registry_dir: str | Path,
    destination_dir: str | Path,
) -> Dict[str, str]:
    """Export the derived views as legacy-format JSONL files (交换格式)."""

    views = load_registry_views(registry_dir)
    destination = Path(destination_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    written: Dict[str, str] = {}
    for name, filename in DERIVED_VIEW_FILENAMES.items():
        path = destination / filename
        _write_jsonl(path, views[name])
        written[name] = str(path)
    return written


def _registry_object(
    *,
    artifact_revision_id: str,
    members: Sequence[Mapping[str, Any]],
    match_kind: str,
) -> Dict[str, Any]:
    references = sorted((_record_reference(item) for item in members), key=lambda item: item["engine"])
    handles = {item["engine"]: item["handle"] for item in references}
    unique_handles = sorted(set(handles.values()))
    canonical_types = sorted(set(item["canonical_dxf_type"] for item in references))
    presence = "multi_engine" if len(references) > 1 else references[0]["engine"] + "_only"
    if match_kind == "same_handle":
        confidence = 1.0
        match_basis = ["artifact_revision_id", "persistent_handle"]
    elif match_kind == "semantic_geometry_match":
        confidence = 0.92
        match_basis = ["canonical_dxf_type", "semantic_content_hash", "geometry_hash"]
    elif match_kind == "duplicate_handle":
        confidence = 0.0
        match_basis = ["duplicate_persistent_handle"]
    else:
        confidence = 0.0
        match_basis = ["single_engine_identity"]
    agreement = _agreement(references)
    registry_id = _registry_id(artifact_revision_id, references)
    result: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "SourceRegistryObject",
        "source_registry_object_id": registry_id,
        "artifact_revision_id": artifact_revision_id,
        "canonical_handle": unique_handles[0] if len(unique_handles) == 1 else None,
        "handles": handles,
        "canonical_dxf_type": canonical_types[0] if len(canonical_types) == 1 else None,
        "canonical_dxf_type_variants": canonical_types,
        "presence_status": presence,
        "missing_engines": [engine for engine in ENGINES if engine not in handles],
        "match_kind": match_kind,
        "match_confidence": confidence,
        "match_basis": match_basis,
        "agreement": agreement,
        "source_record_refs": references,
    }
    if match_kind == "duplicate_handle":
        result["unmatched_reason"] = "duplicate_handle_in_same_engine"
    elif presence != "multi_engine":
        result["unmatched_reason"] = "persistent_handle_not_exported_by_other_engine"
    return result


def _source_readiness(
    *,
    registry_object: Mapping[str, Any],
    members: Sequence[Mapping[str, Any]],
    fusion_relations: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    references = registry_object.get("source_record_refs") or []
    payload_kinds = [str(item.get("payload_kind") or "OpaquePayload") for item in references]
    agreement = registry_object.get("agreement") or {}
    states: List[str] = []
    if any(kind != "OpaquePayload" for kind in payload_kinds):
        states.append("typed_semantic_ready")
    if any(kind == "OpaquePayload" for kind in payload_kinds):
        states.append("opaque_preserved")
    if any(_private_or_proxy(member) for member in members):
        states.append("private_or_proxy")
    if agreement.get("canonical_type") is False:
        states.append("canonical_type_variant")
    if agreement.get("semantic_content_hash") is False:
        states.append("semantic_variant")
    if agreement.get("geometry_hash") is False:
        states.append("geometry_variant")
    if agreement.get("geometry_hash") is None:
        states.append("geometry_not_comparable")
    if registry_object.get("presence_status") != "multi_engine":
        states.append("single_engine")
    states = [state for state in READINESS_STATES if state in states]
    difference_refs = [
        str(item["fusion_relation_id"])
        for item in fusion_relations
        if item.get("relation_type") == "ENGINE_VARIANT"
    ]
    identity_refs = [
        str(item["fusion_relation_id"])
        for item in fusion_relations
        if item.get("relation_type") in {
            "SAME_SOURCE_OBJECT",
            "SEMANTICALLY_EQUIVALENT",
        }
    ]
    registry_id = str(registry_object["source_registry_object_id"])
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "SourceReadiness",
        "source_readiness_id": "source-readiness:" + _digest(registry_id),
        "registry_ref": registry_id,
        "handle": registry_object.get("canonical_handle"),
        "canonical_dxf_type": registry_object.get("canonical_dxf_type"),
        "canonical_dxf_type_variants": list(
            registry_object.get("canonical_dxf_type_variants") or []
        ),
        "primary_state": _primary_readiness_state(states),
        "readiness_states": states,
        "capability_status": {
            "typed_payload_engines": sorted(
                str(member.get("engine"))
                for member in members
                if str((member.get("payload") or {}).get("kind") or "OpaquePayload")
                != "OpaquePayload"
            ),
            "opaque_payload_engines": sorted(
                str(member.get("engine"))
                for member in members
                if str((member.get("payload") or {}).get("kind") or "OpaquePayload")
                == "OpaquePayload"
            ),
            "cross_engine_identity": registry_object.get("presence_status")
            == "multi_engine",
            "semantic_comparable": agreement.get("semantic_content_hash") is not None,
            "geometry_comparable": agreement.get("geometry_hash") is not None,
        },
        "hash_agreement": {
            "content_hash": agreement.get("content_hash"),
            "semantic_content_hash": agreement.get("semantic_content_hash"),
            "geometry_hash": agreement.get("geometry_hash"),
        },
        "engine_refs": [
            {
                "engine": member.get("engine"),
                "source_record_id": member.get("source_record_id"),
                "dxf_type": member.get("dxf_type"),
                "payload_kind": (member.get("payload") or {}).get("kind"),
                "capability_flags": list(member.get("capabilities") or []),
            }
            for member in sorted(members, key=lambda item: str(item.get("engine") or ""))
        ],
        "identity_relation_refs": identity_refs,
        "difference_relation_refs": difference_refs,
    }


def _primary_readiness_state(states: Sequence[str]) -> str:
    priority = (
        "single_engine",
        "private_or_proxy",
        "opaque_preserved",
        "canonical_type_variant",
        "semantic_variant",
        "geometry_variant",
        "geometry_not_comparable",
        "typed_semantic_ready",
    )
    return next((state for state in priority if state in states), "opaque_preserved")


def _private_or_proxy(record: Mapping[str, Any]) -> bool:
    values = "|".join(
        str(record.get(key) or "").upper()
        for key in ("dxf_type", "source_type", "class")
    )
    engine_payload = record.get("engine_payload") or {}
    return (
        "PROXY" in values
        or str(record.get("dxf_type") or "").upper().startswith("TCH_")
        or str(record.get("dxf_type") or "").upper() == "VLO-VL"
        or bool(engine_payload.get("is_proxy"))
        or bool(engine_payload.get("private_payload"))
    )


def _readiness_chunks(
    records: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for record in records:
        reference = str(record["source_readiness_id"])
        for state in record.get("readiness_states") or []:
            groups[("state", str(state))].append(reference)
        canonical_type = str(record.get("canonical_dxf_type") or "TYPE_VARIANT")
        groups[("canonical_dxf_type", canonical_type)].append(reference)
    result: List[Dict[str, Any]] = []
    for (group_kind, group_value), references in sorted(groups.items()):
        unique = sorted(set(references))
        for start in range(0, len(unique), READINESS_CHUNK_SIZE):
            chunk_index = start // READINESS_CHUNK_SIZE
            chunk_id = "source-readiness-chunk:" + _digest(
                "|".join([group_kind, group_value, str(chunk_index)])
            )
            result.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "object_type": "SourceReadinessReferenceChunk",
                    "source_readiness_chunk_id": chunk_id,
                    "group_kind": group_kind,
                    "group_value": group_value,
                    "chunk_index": chunk_index,
                    "reference_count": len(
                        unique[start : start + READINESS_CHUNK_SIZE]
                    ),
                    "source_readiness_refs": unique[
                        start : start + READINESS_CHUNK_SIZE
                    ],
                }
            )
    return result


def _record_reference(record: Mapping[str, Any]) -> Dict[str, Any]:
    payload = record.get("payload") or {}
    return {
        "engine": str(record.get("engine") or ""),
        "source_record_id": str(record.get("source_record_id") or ""),
        "handle": str(record.get("handle") or ""),
        "dxf_type": str(record.get("dxf_type") or "UNKNOWN"),
        "canonical_dxf_type": canonical_dxf_type(str(record.get("dxf_type") or "UNKNOWN")),
        "payload_kind": str(payload.get("kind") or "OpaquePayload"),
        "content_hash": str(record.get("content_hash") or ""),
        "semantic_content_hash": str(record.get("semantic_content_hash") or ""),
        "geometry_hash": record.get("geometry_hash"),
    }


def _agreement(references: Sequence[Mapping[str, Any]]) -> Dict[str, Optional[bool]]:
    if len(references) < 2:
        return {
            "canonical_type": None,
            "semantic_content_hash": None,
            "geometry_hash": None,
            "content_hash": None,
        }
    geometry_values = [item.get("geometry_hash") for item in references]
    geometry_agreement: Optional[bool]
    if any(value is None for value in geometry_values):
        geometry_agreement = None
    else:
        geometry_agreement = len(set(geometry_values)) == 1
    return {
        "canonical_type": len({item["canonical_dxf_type"] for item in references}) == 1,
        "semantic_content_hash": len({item["semantic_content_hash"] for item in references}) == 1,
        "geometry_hash": geometry_agreement,
        "content_hash": len({item["content_hash"] for item in references}) == 1,
    }


def _fusion_relations(
    *,
    registry_object_id: str,
    members: Sequence[Mapping[str, Any]],
    match_kind: str,
) -> List[Dict[str, Any]]:
    if len(members) != 2:
        return []
    by_engine = {str(item["engine"]): item for item in members}
    if set(by_engine) != set(ENGINES):
        return []
    source = by_engine["libredwg"]
    target = by_engine["objectarx"]
    source_ref = _record_reference(source)
    target_ref = _record_reference(target)
    result: List[Dict[str, Any]] = []
    if match_kind == "same_handle":
        result.append(
            _fusion_relation(
                relation_type="SAME_SOURCE_OBJECT",
                registry_object_id=registry_object_id,
                source=source_ref,
                target=target_ref,
                confidence=1.0,
                basis=["artifact_revision_id", "persistent_handle"],
                differences=[],
            )
        )
    if _semantically_equivalent(source_ref, target_ref):
        geometry_match = (
            source_ref.get("geometry_hash") is not None
            and source_ref.get("geometry_hash") == target_ref.get("geometry_hash")
        )
        result.append(
            _fusion_relation(
                relation_type="SEMANTICALLY_EQUIVALENT",
                registry_object_id=registry_object_id,
                source=source_ref,
                target=target_ref,
                confidence=0.99 if geometry_match else 0.95,
                basis=[
                    "canonical_dxf_type",
                    "semantic_content_hash",
                    *( ["geometry_hash"] if geometry_match else [] ),
                ],
                differences=[],
            )
        )
    differences = _difference_flags(source_ref, target_ref)
    if differences:
        result.append(
            _fusion_relation(
                relation_type="ENGINE_VARIANT",
                registry_object_id=registry_object_id,
                source=source_ref,
                target=target_ref,
                confidence=1.0 if match_kind == "same_handle" else 0.92,
                basis=(
                    ["artifact_revision_id", "persistent_handle"]
                    if match_kind == "same_handle"
                    else ["semantic_content_hash", "geometry_hash"]
                ),
                differences=differences,
            )
        )
    return result


def _semantically_equivalent(
    source: Mapping[str, Any], target: Mapping[str, Any]
) -> bool:
    if source["payload_kind"] != target["payload_kind"]:
        return False
    if source["payload_kind"] == "OpaquePayload":
        return False
    if source["canonical_dxf_type"] != target["canonical_dxf_type"]:
        return False
    if not source["semantic_content_hash"] or (
        source["semantic_content_hash"] != target["semantic_content_hash"]
    ):
        return False
    source_geometry = source.get("geometry_hash")
    target_geometry = target.get("geometry_hash")
    if source_geometry is None or target_geometry is None:
        return False
    return source_geometry == target_geometry


def _difference_flags(
    source: Mapping[str, Any], target: Mapping[str, Any]
) -> List[str]:
    result: List[str] = []
    for field, label in (
        ("content_hash", "complete_content_differs"),
        ("dxf_type", "engine_dxf_type_differs"),
        ("payload_kind", "typed_payload_kind_differs"),
        ("semantic_content_hash", "semantic_projection_differs"),
    ):
        if source.get(field) != target.get(field):
            result.append(label)
    source_geometry = source.get("geometry_hash")
    target_geometry = target.get("geometry_hash")
    if (source_geometry is None) != (target_geometry is None):
        result.append("geometry_coverage_differs")
    elif source_geometry is not None and source_geometry != target_geometry:
        result.append("geometry_projection_differs")
    return result


def _fusion_relation(
    *,
    relation_type: str,
    registry_object_id: str,
    source: Mapping[str, Any],
    target: Mapping[str, Any],
    confidence: float,
    basis: Sequence[str],
    differences: Sequence[str],
) -> Dict[str, Any]:
    relation_id = "fusion-relation:" + _digest(
        "|".join(
            [relation_type, str(source["source_record_id"]), str(target["source_record_id"])]
        )
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "SourceFusionRelation",
        "fusion_relation_id": relation_id,
        "relation_type": relation_type,
        "source_registry_object_id": registry_object_id,
        "source_record_ref": {
            "engine": source["engine"],
            "source_record_id": source["source_record_id"],
        },
        "target_record_ref": {
            "engine": target["engine"],
            "source_record_id": target["source_record_id"],
        },
        "match_confidence": confidence,
        "match_basis": list(basis),
        "difference_flags": list(differences),
    }


def _unique_semantic_geometry_pairs(
    libre_records: Sequence[Mapping[str, Any]],
    objectarx_records: Sequence[Mapping[str, Any]],
) -> List[Tuple[Mapping[str, Any], Mapping[str, Any]]]:
    indexes: Dict[str, Dict[Tuple[str, str, str, str], List[Mapping[str, Any]]]] = {}
    for engine, values in (
        ("libredwg", libre_records),
        ("objectarx", objectarx_records),
    ):
        index: Dict[Tuple[str, str, str, str], List[Mapping[str, Any]]] = defaultdict(list)
        for record in values:
            payload_kind = str((record.get("payload") or {}).get("kind") or "OpaquePayload")
            semantic_hash = str(record.get("semantic_content_hash") or "")
            geometry_hash = str(record.get("geometry_hash") or "")
            if payload_kind == "OpaquePayload" or not semantic_hash or not geometry_hash:
                continue
            signature = (
                canonical_dxf_type(str(record.get("dxf_type") or "UNKNOWN")),
                payload_kind,
                semantic_hash,
                geometry_hash,
            )
            index[signature].append(record)
        indexes[engine] = index
    result = []
    for signature in sorted(set(indexes["libredwg"]) & set(indexes["objectarx"])):
        libre_values = indexes["libredwg"][signature]
        objectarx_values = indexes["objectarx"][signature]
        if len(libre_values) == 1 and len(objectarx_values) == 1:
            result.append((libre_values[0], objectarx_values[0]))
    return result


def _consolidate_native_relations(
    *,
    roots: Mapping[str, Path],
    manifests: Mapping[str, Mapping[str, Any]],
    record_to_registry: Mapping[Tuple[str, str], str],
    handle_to_registry: Mapping[Tuple[str, str], str],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    grouped: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    input_counts: Counter = Counter()
    for engine in ENGINES:
        relation_path = roots[engine] / manifests[engine]["outputs"]["source_relations"]
        for relation in _read_jsonl(relation_path):
            input_counts[engine] += 1
            source_record_id = str(relation.get("source_record_id") or "")
            source_handle = str(relation.get("source_handle") or "")
            target_record_id = str(relation.get("target_record_id") or "")
            target_handle = str(relation.get("target_handle") or "")
            source_registry_id = record_to_registry.get((engine, source_record_id)) or handle_to_registry.get((engine, source_handle))
            if source_registry_id is None:
                continue
            target_registry_id = record_to_registry.get((engine, target_record_id)) or handle_to_registry.get((engine, target_handle))
            if target_registry_id is None and target_handle:
                candidates = {
                    value
                    for (candidate_engine, handle), value in handle_to_registry.items()
                    if handle == target_handle
                }
                if len(candidates) == 1:
                    target_registry_id = next(iter(candidates))
            relation_type = str(relation.get("relation_type") or "UNKNOWN")
            target_key = target_registry_id or target_handle or str(relation.get("target_name") or "")
            key = (relation_type, source_registry_id, target_key, target_handle)
            group = grouped.setdefault(
                key,
                {
                    "schema_version": SCHEMA_VERSION,
                    "object_type": "SourceGraphRelation",
                    "relation_type": relation_type,
                    "source_registry_object_id": source_registry_id,
                    "target_registry_object_id": target_registry_id,
                    "target_handle": target_handle or None,
                    "target_name": relation.get("target_name"),
                    "engine_presence": set(),
                    "source_relation_refs": [],
                },
            )
            group["engine_presence"].add(engine)
            group["source_relation_refs"].append(
                {
                    "engine": engine,
                    "source_relation_id": relation.get("source_relation_id"),
                    "source_record_id": source_record_id,
                    "target_record_id": target_record_id or None,
                }
            )
    result: List[Dict[str, Any]] = []
    by_type: Counter = Counter()
    provenance: Counter = Counter()
    for key, group in grouped.items():
        engines = sorted(group.pop("engine_presence"))
        status = "corroborated" if len(engines) > 1 else engines[0] + "_only"
        group["engine_presence"] = engines
        group["corroboration_status"] = status
        group["source_graph_relation_id"] = "source-graph-relation:" + _digest(
            "|".join(key)
        )
        group["source_relation_refs"].sort(
            key=lambda item: (item["engine"], str(item["source_relation_id"]))
        )
        result.append(group)
        by_type[group["relation_type"]] += 1
        provenance[status] += 1
    summary = {
        "input_edges": dict(sorted(input_counts.items())),
        "consolidated": len(result),
        "by_type": dict(sorted(by_type.items())),
        "by_provenance": dict(sorted(provenance.items())),
    }
    return result, summary


def _registry_id(
    artifact_revision_id: str, references: Sequence[Mapping[str, Any]]
) -> str:
    handles = sorted(set(str(item["handle"]) for item in references))
    revision_key = artifact_revision_id[-64:][:16]
    if len(handles) == 1 and handles[0]:
        return f"source-registry:{revision_key}:{handles[0]}"
    seed = "|".join(
        [artifact_revision_id]
        + sorted(f"{item['engine']}:{item['handle']}" for item in references)
    )
    return f"source-registry:{revision_key}:fusion-{_digest(seed)}"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl_strict as _read_jsonl,
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
