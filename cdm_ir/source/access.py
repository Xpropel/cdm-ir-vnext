"""Compact read API for one dual-engine source registry package."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence

from .models import SCHEMA_VERSION


FUSION_RELATION_TYPES = (
    "SAME_SOURCE_OBJECT",
    "SEMANTICALLY_EQUIVALENT",
    "ENGINE_VARIANT",
)
READINESS_STATES = (
    "typed_semantic_ready",
    "opaque_preserved",
    "private_or_proxy",
    "canonical_type_variant",
    "semantic_variant",
    "geometry_variant",
    "geometry_not_comparable",
    "single_engine",
)
UNSUPPORTED_READINESS_STATES = tuple(
    state for state in READINESS_STATES if state != "typed_semantic_ready"
)
RELATION_SHORTCUTS = {
    "owner": ("owned_by",),
    "layer": ("on_layer",),
    "block": (
        "defined_in_block",
        "contains_entity",
        "references_block",
        "uses_block",
    ),
}


class SourceFactAccess:
    """Lazy, reference-only access to registry identity and relation files."""

    def __init__(self, registry_dir: str | Path) -> None:
        self.registry_dir = Path(registry_dir).expanduser().resolve()
        self.manifest = _read_json(self.registry_dir / "manifest.json")
        outputs = self.manifest.get("outputs") or {}
        self._registry_path = self.registry_dir / str(
            outputs.get("source_registry") or "source_registry.jsonl"
        )
        self._fusion_path = self.registry_dir / str(
            outputs.get("fusion_relations") or "fusion_relations.jsonl"
        )
        self._graph_path = self.registry_dir / str(
            outputs.get("source_graph_relations") or "source_graph_relations.jsonl"
        )
        self._readiness_path = self.registry_dir / str(
            outputs.get("source_readiness") or "source_readiness.jsonl"
        )
        self._objects_by_id: Optional[Dict[str, Dict[str, Any]]] = None
        self._objects_by_handle: Optional[Dict[str, Dict[str, Any]]] = None
        self._source_record_to_object: Optional[Dict[str, str]] = None
        self._fusion_by_object: Optional[Dict[str, list[Dict[str, Any]]]] = None
        self._outgoing: Optional[Dict[str, list[Dict[str, Any]]]] = None
        self._incoming: Optional[Dict[str, list[Dict[str, Any]]]] = None
        self._readiness_by_object: Optional[Dict[str, Dict[str, Any]]] = None
        self._readiness_records: Optional[list[Dict[str, Any]]] = None
        self._derived_views: Optional[Dict[str, Any]] = None

    def get_identity(
        self,
        *,
        handle: str | None = None,
        source_object_id: str | None = None,
    ) -> Dict[str, Any] | None:
        """Return one registry identity and compact engine-record references."""

        record = self._resolve(handle=handle, source_object_id=source_object_id)
        return _identity_view(record) if record is not None else None

    def list_engine_records(
        self,
        *,
        handle: str | None = None,
        source_object_id: str | None = None,
    ) -> Dict[str, Any] | None:
        """List source record IDs and hashes for one identity."""

        record = self._resolve(handle=handle, source_object_id=source_object_id)
        if record is None:
            return None
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "SourceEngineRecordList",
            "source_object_id": record["source_registry_object_id"],
            "handle": record.get("canonical_handle"),
            "presence_status": record.get("presence_status"),
            "missing_engines": list(record.get("missing_engines") or []),
            "engine_records": [
                dict(reference) for reference in record.get("source_record_refs") or []
            ],
        }

    def compare_hashes(
        self,
        *,
        handle: str | None = None,
        source_object_id: str | None = None,
    ) -> Dict[str, Any] | None:
        """Compare complete, semantic and geometry hashes without payload access."""

        record = self._resolve(handle=handle, source_object_id=source_object_id)
        if record is None:
            return None
        references = record.get("source_record_refs") or []
        comparisons = {}
        for field in ("content_hash", "semantic_content_hash", "geometry_hash"):
            values = {
                str(reference.get("engine")): reference.get(field)
                for reference in references
            }
            present = [value for value in values.values() if value is not None]
            missing = any(value is None for value in values.values())
            comparisons[field] = {
                "agreement": (
                    None
                    if missing or len(values) <= 1
                    else len(set(present)) == 1
                ),
                "by_engine": values,
            }
        difference_flags = sorted(
            {
                str(flag)
                for relation in self._fusion_relations_for(record)
                if relation.get("relation_type") == "ENGINE_VARIANT"
                for flag in relation.get("difference_flags") or []
            }
        )
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "SourceHashComparison",
            "source_object_id": record["source_registry_object_id"],
            "handle": record.get("canonical_handle"),
            "presence_status": record.get("presence_status"),
            "hashes": comparisons,
            "difference_flags": difference_flags,
        }

    def get_fusion_relations(
        self,
        *,
        handle: str | None = None,
        source_object_id: str | None = None,
        relation_types: Sequence[str] | None = None,
    ) -> Dict[str, Any] | None:
        """Return SAME_SOURCE_OBJECT, semantic-equivalence and variant edges."""

        record = self._resolve(handle=handle, source_object_id=source_object_id)
        if record is None:
            return None
        allowed = {
            str(value).upper() for value in relation_types or FUSION_RELATION_TYPES
        }
        relations = [
            _fusion_view(item)
            for item in self._fusion_relations_for(record)
            if str(item.get("relation_type") or "").upper() in allowed
        ]
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "SourceFusionRelationList",
            "source_object_id": record["source_registry_object_id"],
            "handle": record.get("canonical_handle"),
            "relations": relations,
        }

    def list_single_engine(
        self,
        *,
        engine: str = "objectarx",
        dxf_type: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """List identities that are present in only one engine."""

        self._load_registry()
        expected_status = str(engine).lower() + "_only"
        selected = []
        canonical_type = str(dxf_type or "").upper()
        for record in self._objects_by_id.values():
            if record.get("presence_status") != expected_status:
                continue
            refs = record.get("source_record_refs") or []
            if canonical_type and not any(
                str(item.get("dxf_type") or "").upper() == canonical_type
                or str(item.get("canonical_dxf_type") or "").upper()
                == canonical_type
                for item in refs
            ):
                continue
            selected.append(_single_engine_view(record))
        selected.sort(
            key=lambda item: (
                str(item.get("dxf_type") or ""),
                str(item.get("handle") or ""),
            )
        )
        start = max(int(offset), 0)
        size = max(int(limit), 0)
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "SingleEngineSourceObjectList",
            "engine": str(engine).lower(),
            "dxf_type_filter": canonical_type or None,
            "total": len(selected),
            "offset": start,
            "limit": size,
            "items": selected[start : start + size],
        }

    def get_readiness(
        self,
        *,
        handle: str | None = None,
        source_object_id: str | None = None,
    ) -> Dict[str, Any] | None:
        """Return the compact SourceReadiness record for one identity."""

        record = self._resolve(handle=handle, source_object_id=source_object_id)
        if record is None:
            return None
        self._load_readiness()
        value = self._readiness_by_object.get(
            str(record["source_registry_object_id"])
        )
        return dict(value) if value is not None else None

    def list_readiness(
        self,
        *,
        states: Sequence[str] | None = None,
        dxf_type: str | None = None,
        unsupported_only: bool = False,
        primary_only: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """List readiness records by any state and canonical/source type."""

        self._load_readiness()
        requested = {
            str(value).lower()
            for value in (
                UNSUPPORTED_READINESS_STATES if unsupported_only else states or []
            )
        }
        invalid = requested - set(READINESS_STATES)
        if invalid:
            raise ValueError("unknown readiness states: " + ", ".join(sorted(invalid)))
        requested_type = str(dxf_type or "").upper()
        selected = []
        for record in self._readiness_records:
            record_states = set(record.get("readiness_states") or [])
            if requested:
                if primary_only:
                    if record.get("primary_state") not in requested:
                        continue
                elif not (record_states & requested):
                    continue
            type_values = {
                str(value).upper()
                for value in (
                    record.get("canonical_dxf_type_variants") or []
                )
            }
            if record.get("canonical_dxf_type"):
                type_values.add(str(record["canonical_dxf_type"]).upper())
            type_values.update(
                str(reference.get("dxf_type") or "").upper()
                for reference in record.get("engine_refs") or []
            )
            if requested_type and requested_type not in type_values:
                continue
            selected.append(record)
        selected.sort(
            key=lambda item: (
                str(item.get("primary_state") or ""),
                str(item.get("canonical_dxf_type") or ""),
                str(item.get("handle") or ""),
            )
        )
        start = max(int(offset), 0)
        size = max(int(limit), 0)
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "SourceReadinessList",
            "states": sorted(requested),
            "unsupported_only": bool(unsupported_only),
            "primary_only": bool(primary_only),
            "dxf_type_filter": requested_type or None,
            "total": len(selected),
            "offset": start,
            "limit": size,
            "items": [dict(value) for value in selected[start : start + size]],
        }

    def neighbors(
        self,
        *,
        handle: str | None = None,
        source_object_id: str | None = None,
        relation_types: Sequence[str] | None = None,
        relation_shortcuts: Sequence[str] | None = None,
        direction: str = "outgoing",
        limit: int = 100,
    ) -> Dict[str, Any] | None:
        """Traverse compact owner/layer/block or other source graph edges."""

        record = self._resolve(handle=handle, source_object_id=source_object_id)
        if record is None:
            return None
        self._load_graph()
        source_object_id = str(record["source_registry_object_id"])
        allowed = {str(value) for value in relation_types or []}
        shortcuts = [str(value).lower() for value in relation_shortcuts or []]
        for shortcut in shortcuts:
            allowed.update(RELATION_SHORTCUTS.get(shortcut, ()))
        mode = str(direction).lower()
        values: list[Dict[str, Any]] = []
        if mode in {"outgoing", "both"}:
            values.extend(
                _neighbor_view(item, source_object_id, "outgoing")
                for item in self._outgoing.get(source_object_id, [])
                if not allowed or item.get("relation_type") in allowed
            )
        if mode in {"incoming", "both"}:
            values.extend(
                _neighbor_view(item, source_object_id, "incoming")
                for item in self._incoming.get(source_object_id, [])
                if not allowed or item.get("relation_type") in allowed
            )
        values.sort(
            key=lambda item: (
                item["direction"],
                str(item.get("relation_type") or ""),
                str(item.get("adjacent_source_object_id") or ""),
            )
        )
        size = max(int(limit), 0)
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "SourceNeighborList",
            "source_object_id": source_object_id,
            "handle": record.get("canonical_handle"),
            "direction": mode,
            "relation_types": sorted(allowed),
            "total": len(values),
            "limit": size,
            "items": values[:size],
        }

    def _resolve(
        self,
        *,
        handle: str | None,
        source_object_id: str | None,
    ) -> Dict[str, Any] | None:
        self._load_registry()
        if handle:
            return self._objects_by_handle.get(_normalise_handle(handle))
        value = str(source_object_id or "")
        if not value:
            raise ValueError("handle or source_object_id is required")
        direct = self._objects_by_id.get(value)
        if direct is not None:
            return direct
        registry_id = self._source_record_to_object.get(value)
        if registry_id:
            return self._objects_by_id.get(registry_id)
        if value.startswith("source-object:"):
            return self._objects_by_handle.get(_normalise_handle(value.rsplit(":", 1)[-1]))
        return None

    def _load_registry(self) -> None:
        if self._objects_by_id is not None:
            return
        by_id: Dict[str, Dict[str, Any]] = {}
        by_handle: Dict[str, Dict[str, Any]] = {}
        source_record_to_object: Dict[str, str] = {}
        for record in _read_jsonl(self._registry_path):
            registry_id = str(record["source_registry_object_id"])
            by_id[registry_id] = record
            for value in (record.get("handles") or {}).values():
                handle = _normalise_handle(value)
                if handle:
                    by_handle[handle] = record
            for reference in record.get("source_record_refs") or []:
                source_record_id = str(reference.get("source_record_id") or "")
                if source_record_id:
                    source_record_to_object[source_record_id] = registry_id
        self._objects_by_id = by_id
        self._objects_by_handle = by_handle
        self._source_record_to_object = source_record_to_object

    def _derived_view(self, name: str) -> list[Dict[str, Any]]:
        """Recompute one registry view from L1 when the file is not materialized."""

        if self._derived_views is None:
            from .registry import load_registry_views

            self._derived_views = load_registry_views(self.registry_dir)
        return list(self._derived_views.get(name) or [])

    def _load_fusion(self) -> None:
        if self._fusion_by_object is not None:
            return
        relations: Iterable[Dict[str, Any]]
        if self._fusion_path.is_file():
            relations = _read_jsonl(self._fusion_path)
        else:
            relations = self._derived_view("fusion_relations")
        values: Dict[str, list[Dict[str, Any]]] = defaultdict(list)
        for relation in relations:
            values[str(relation.get("source_registry_object_id") or "")].append(
                relation
            )
        self._fusion_by_object = values

    def _fusion_relations_for(
        self, record: Mapping[str, Any]
    ) -> list[Dict[str, Any]]:
        self._load_fusion()
        return list(
            self._fusion_by_object.get(str(record["source_registry_object_id"]), [])
        )

    def _load_graph(self) -> None:
        if self._outgoing is not None:
            return
        relations: Iterable[Dict[str, Any]]
        if self._graph_path.is_file():
            relations = _read_jsonl(self._graph_path)
        else:
            relations = self._derived_view("source_graph_relations")
        outgoing: Dict[str, list[Dict[str, Any]]] = defaultdict(list)
        incoming: Dict[str, list[Dict[str, Any]]] = defaultdict(list)
        for relation in relations:
            source_id = str(relation.get("source_registry_object_id") or "")
            target_id = str(relation.get("target_registry_object_id") or "")
            if source_id:
                outgoing[source_id].append(relation)
            if target_id:
                incoming[target_id].append(relation)
        self._outgoing = outgoing
        self._incoming = incoming

    def _load_readiness(self) -> None:
        if self._readiness_records is not None:
            return
        if self._readiness_path.is_file():
            records = list(_read_jsonl(self._readiness_path))
        else:
            records = self._derived_view("source_readiness")
        self._readiness_records = records
        self._readiness_by_object = {
            str(record.get("registry_ref") or ""): record for record in records
        }


def source_query_catalog() -> Dict[str, Any]:
    """Return the machine-readable compact source-query contract."""

    return {
        "schema_version": SCHEMA_VERSION,
        "catalog_kind": "cdm-ir-source-query-catalog",
        "access_class": "cdm_ir.source.SourceFactAccess",
        "cli": "tools/query_source.py",
        "return_policy": {
            "typed_payloads_expanded": False,
            "raw_records_expanded": False,
            "returns": [
                "registry identity",
                "source record references",
                "hash values and agreement",
                "difference flags",
                "fusion relation references",
                "source graph adjacency references",
                "source readiness and capability states",
            ],
        },
        "identifiers": {
            "handle": "persistent DWG handle, case-insensitive",
            "source_object_id": "source-registry ID; source-record ID and legacy source-object ID are accepted aliases",
        },
        "operations": {
            "get_identity": {
                "inputs": ["handle | source_object_id"],
                "returns": "SourceIdentityView",
            },
            "list_engine_records": {
                "inputs": ["handle | source_object_id"],
                "returns": "SourceEngineRecordList",
            },
            "compare_hashes": {
                "inputs": ["handle | source_object_id"],
                "hashes": ["content_hash", "semantic_content_hash", "geometry_hash"],
                "returns": "SourceHashComparison",
            },
            "get_fusion_relations": {
                "inputs": ["handle | source_object_id", "relation_types?"],
                "relation_types": list(FUSION_RELATION_TYPES),
                "returns": "SourceFusionRelationList",
            },
            "list_single_engine": {
                "inputs": ["engine", "dxf_type?", "offset?", "limit?"],
                "returns": "SingleEngineSourceObjectList",
            },
            "neighbors": {
                "inputs": [
                    "handle | source_object_id",
                    "relation_types?",
                    "relation_shortcuts?",
                    "direction?",
                    "limit?",
                ],
                "relation_shortcuts": {
                    key: list(value) for key, value in RELATION_SHORTCUTS.items()
                },
                "returns": "SourceNeighborList",
            },
            "get_readiness": {
                "inputs": ["handle | source_object_id"],
                "states": list(READINESS_STATES),
                "returns": "SourceReadiness",
            },
            "list_readiness": {
                "inputs": [
                    "states?",
                    "dxf_type?",
                    "unsupported_only?",
                    "primary_only?",
                    "offset?",
                    "limit?",
                ],
                "states": list(READINESS_STATES),
                "unsupported_states": list(UNSUPPORTED_READINESS_STATES),
                "storage_index": "source_readiness_chunks.jsonl",
                "returns": "SourceReadinessList",
            },
        },
    }


def _identity_view(record: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "SourceIdentityView",
        "source_object_id": record["source_registry_object_id"],
        "artifact_revision_id": record.get("artifact_revision_id"),
        "handle": record.get("canonical_handle"),
        "handles": dict(record.get("handles") or {}),
        "canonical_dxf_type": record.get("canonical_dxf_type"),
        "canonical_dxf_type_variants": list(
            record.get("canonical_dxf_type_variants") or []
        ),
        "presence_status": record.get("presence_status"),
        "missing_engines": list(record.get("missing_engines") or []),
        "match_kind": record.get("match_kind"),
        "match_confidence": record.get("match_confidence"),
        "match_basis": list(record.get("match_basis") or []),
        "agreement": dict(record.get("agreement") or {}),
        "engine_record_refs": [
            {
                "engine": value.get("engine"),
                "source_record_id": value.get("source_record_id"),
            }
            for value in record.get("source_record_refs") or []
        ],
        "unmatched_reason": record.get("unmatched_reason"),
    }


def _single_engine_view(record: Mapping[str, Any]) -> Dict[str, Any]:
    reference = (record.get("source_record_refs") or [{}])[0]
    return {
        "source_object_id": record["source_registry_object_id"],
        "handle": reference.get("handle"),
        "engine": reference.get("engine"),
        "dxf_type": reference.get("dxf_type"),
        "canonical_dxf_type": reference.get("canonical_dxf_type"),
        "payload_kind": reference.get("payload_kind"),
        "source_record_id": reference.get("source_record_id"),
        "unmatched_reason": record.get("unmatched_reason"),
    }


def _fusion_view(record: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "fusion_relation_id": record.get("fusion_relation_id"),
        "relation_type": record.get("relation_type"),
        "source_record_ref": dict(record.get("source_record_ref") or {}),
        "target_record_ref": dict(record.get("target_record_ref") or {}),
        "match_confidence": record.get("match_confidence"),
        "match_basis": list(record.get("match_basis") or []),
        "difference_flags": list(record.get("difference_flags") or []),
    }


def _neighbor_view(
    relation: Mapping[str, Any], source_object_id: str, direction: str
) -> Dict[str, Any]:
    adjacent = (
        relation.get("target_registry_object_id")
        if direction == "outgoing"
        else relation.get("source_registry_object_id")
    )
    return {
        "source_graph_relation_id": relation.get("source_graph_relation_id"),
        "direction": direction,
        "relation_type": relation.get("relation_type"),
        "source_object_id": source_object_id,
        "adjacent_source_object_id": adjacent,
        "target_handle": relation.get("target_handle"),
        "target_name": relation.get("target_name"),
        "engine_presence": list(relation.get("engine_presence") or []),
        "corroboration_status": relation.get("corroboration_status"),
        "source_relation_refs": [
            {
                "engine": value.get("engine"),
                "source_relation_id": value.get("source_relation_id"),
            }
            for value in relation.get("source_relation_refs") or []
        ],
    }


def _normalise_handle(value: Any) -> str:
    return str(value or "").strip().upper().removeprefix("0X")


def _read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


from cdm_ir.core.io import iter_jsonl_strict as _read_jsonl  # noqa: E402（IO 收敛到 core）
