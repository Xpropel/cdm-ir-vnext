"""Project vNext streams into explicitly non-authoritative legacy shapes."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.ground.bundles import RegionDataBundle
from cdm_ir.kernel.contracts import canonical_hash, verify_content_hash


LEGACY_MARKER = {
    "legacy_compatibility": True,
    "authority": "non-authoritative-read-only-projection",
    "write_back_allowed": False,
}


@dataclass(frozen=True, slots=True)
class LegacyExportReport:
    projected: int
    unknown: int
    conflicts: int
    unavailable: int
    lost: int
    by_legacy_area: Mapping[str, int]
    unsupported_record_types: Mapping[str, int]

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0.0",
            "report_type": "LegacyCompatibilityMigrationReport",
            "projected": self.projected,
            "unknown": self.unknown,
            "conflicts": self.conflicts,
            "unavailable": self.unavailable,
            "lost": self.lost,
            "by_legacy_area": dict(sorted(self.by_legacy_area.items())),
            "unsupported_record_types": dict(sorted(self.unsupported_record_types.items())),
            **LEGACY_MARKER,
        }


class LegacyCompatibilityExporter:
    """One-way projection. It never opens vNext streams for writing."""

    def export(
        self,
        destination: str | Path,
        *,
        ground_streams: Sequence[str | Path] = (),
        workspace_streams: Sequence[str | Path] = (),
        ledger_streams: Sequence[str | Path] = (),
        governance_streams: Sequence[str | Path] = (),
        context_bundles: Sequence[RegionDataBundle | Mapping[str, Any]] = (),
    ) -> LegacyExportReport:
        root = Path(destination).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        outputs: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        unsupported: Counter[str] = Counter()
        unknown = conflicts = unavailable = lost = 0

        for stream in ground_streams:
            for record in _read_stream(stream):
                target, projected = _project_ground(record)
                if target is None:
                    unsupported[str(record.get("record_type") or "unknown")] += 1
                    lost += 1
                    continue
                outputs[target].append(projected)
                value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
                unavailable += int(str(value.get("availability")) in {"unavailable", "stub"})
                lineage = value.get("legacy_lineage") if isinstance(value.get("legacy_lineage"), Mapping) else {}
                unknown += len(lineage.get("missing_source_refs") or ())
        for stream in workspace_streams:
            for record in _read_stream(stream):
                projected = _project_workspace(record)
                if projected is None:
                    unsupported[str(record.get("record_type") or "unknown")] += 1
                    lost += 1
                else:
                    outputs[projected[0]].append(projected[1])
                    unknown += int(record.get("status") == "unresolved")
        for stream in governance_streams:
            for record in _read_stream(stream):
                projected = _project_governance(record)
                if projected is None:
                    unsupported[str(record.get("record_type") or "unknown")] += 1
                    lost += 1
                else:
                    outputs[projected[0]].append(projected[1])
                    conflicts += int(record.get("issue_kind") == "conflict")
                    unknown += int(record.get("status") == "unresolved")
        for stream in ledger_streams:
            for record in _read_stream(stream):
                projected = _project_ledger(record)
                if projected is None:
                    unsupported[str(record.get("record_type") or "unknown")] += 1
                    lost += 1
                else:
                    outputs[projected[0]].append(projected[1])
        for bundle in context_bundles:
            value = bundle.to_record() if hasattr(bundle, "to_record") else dict(bundle)
            outputs[("context", "context_packs.jsonl")].append(_project_context(value))
            unknown += len(value.get("missing_evidence") or ())

        by_area: Counter[str] = Counter()
        package_manifests: dict[str, dict[str, Any]] = {}
        for (directory, filename), records in sorted(outputs.items()):
            records.sort(key=lambda item: _projection_sort_key(item))
            package = root / directory
            package.mkdir(parents=True, exist_ok=True)
            _write_jsonl(package / filename, records)
            by_area[directory] += len(records)
            manifest = package_manifests.setdefault(
                directory,
                {
                    "schema_version": "legacy-compat-v1",
                    "package_kind": f"cdm-ir-legacy-compat-{directory}",
                    "outputs": {},
                    **LEGACY_MARKER,
                },
            )
            manifest["outputs"][Path(filename).stem] = filename
        for directory, manifest in package_manifests.items():
            manifest["record_count"] = by_area[directory]
            _write_json(root / directory / "manifest.json", manifest)

        report = LegacyExportReport(
            projected=sum(by_area.values()), unknown=unknown, conflicts=conflicts,
            unavailable=unavailable, lost=lost, by_legacy_area=dict(by_area),
            unsupported_record_types=dict(unsupported),
        )
        _write_json(root / "migration-report.json", report.to_record())
        _write_json(
            root / "manifest.json",
            {
                "schema_version": "legacy-compat-v1",
                "package_kind": "cdm-ir-l0-l8-compatibility-export",
                "packages": sorted(package_manifests),
                "migration_report": "migration-report.json",
                "projection_hash": canonical_hash(
                    {"areas": dict(by_area), "report": report.to_record()}
                ),
                **LEGACY_MARKER,
            },
        )
        return report


def _project_ground(record: Mapping[str, Any]) -> tuple[tuple[str, str] | None, dict[str, Any]]:
    if record.get("record_type") != "GroundFact":
        return None, {}
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    namespace = str(value.get("namespace") or "")
    payload = dict(value.get("payload") or {}) if isinstance(value.get("payload"), Mapping) else {"value": value.get("payload")}
    target = {
        "drawing-artifact": ("artifacts", "ground_facts.jsonl"),
        "cad-source.libredwg": ("source", "ground_facts.jsonl"),
        "cad-source.objectarx": ("source-objectarx", "ground_facts.jsonl"),
        "cad-source.registry": ("source-registry", "ground_facts.jsonl"),
        "drawing-document": ("documents", "ground_facts.jsonl"),
        "drawing-evidence": ("evidence", "ground_facts.jsonl"),
        "spatial-observation": ("spatial-observations", "ground_facts.jsonl"),
        "deterministic-component": ("components", "ground_facts.jsonl"),
    }.get(namespace, ("evidence", "ground_facts.jsonl"))
    return target, {
        **payload,
        "object_type": payload.get("object_type") or record.get("fact_kind"),
        "vnext_ground_ref": record.get("record_id"),
        "availability": value.get("availability", "available"),
        **LEGACY_MARKER,
    }


def _project_workspace(record: Mapping[str, Any]) -> tuple[tuple[str, str], dict[str, Any]] | None:
    record_type = record.get("record_type")
    if record_type == "Claim":
        return ("assertions", "assertions.jsonl"), {
            "object_type": "Assertion", "assertion_id": record["record_id"],
            "subject_ref": record["subject_ref"], "predicate": record["predicate"],
            "value": record.get("value"), "basis": record.get("basis"),
            "evidence_refs": record.get("evidence_refs", []),
            "derivation_run_ref": record.get("derivation_ref"),
            "confidence": record.get("confidence"), "status": record.get("status"),
            **LEGACY_MARKER,
        }
    if record_type == "UnresolvedSlot":
        return ("assertions", "conflicts.jsonl"), {
            "object_type": "Conflict", "conflict_id": record["record_id"],
            "subject_ref": record["subject_ref"], "assertion_refs": [],
            "evidence_refs": record.get("evidence_refs", []),
            "reason_code": record.get("reason_code"), "status": "unresolved",
            **LEGACY_MARKER,
        }
    if record_type in {"ObjectDraft", "PropertyHypothesis", "RelationDraft"}:
        return ("assertions", "drafts.jsonl"), {
            "object_type": f"Legacy{record_type}", "draft_id": record["record_id"],
            "vnext_record": dict(record), **LEGACY_MARKER,
        }
    return None


def _project_governance(record: Mapping[str, Any]) -> tuple[tuple[str, str], dict[str, Any]] | None:
    if record.get("record_type") == "Issue":
        return ("assertions", "conflicts.jsonl"), {
            "object_type": "Conflict", "conflict_id": record["record_id"],
            "subject_ref": (record.get("subject_refs") or [None])[0],
            "assertion_refs": record.get("competing_refs", []),
            "evidence_refs": record.get("evidence_refs", []),
            "reason_code": record.get("reason_code"), "status": record.get("status"),
            "description": record.get("description"), **LEGACY_MARKER,
        }
    if record.get("record_type") == "Decision":
        return ("assertion-resolution", "resolutions.jsonl"), {
            "object_type": "ResolutionCandidate", "resolution_candidate_id": record["record_id"],
            "candidate_assertion_refs": record.get("target_refs", []),
            "decision_action": record.get("action"), "status": record.get("outcome"),
            "rationale": record.get("rationale"), "actor": record.get("actor_ref"),
            "evidence_refs": record.get("evidence_refs", []), **LEGACY_MARKER,
        }
    return None


def _project_ledger(record: Mapping[str, Any]) -> tuple[tuple[str, str], dict[str, Any]] | None:
    if record.get("record_type") == "CanonicalObjectRevision":
        properties = {
            item.get("property_name"): item.get("value")
            for item in record.get("properties") or () if isinstance(item, Mapping)
        }
        property_lineage = {
            item.get("property_name"): {
                "evidence_refs": item.get("evidence_refs", []),
                "derivation_ref": item.get("derivation_ref"),
                "value_state": item.get("value_state"),
            }
            for item in record.get("properties") or () if isinstance(item, Mapping)
        }
        return ("building-model", "objects.jsonl"), {
            "object_type": record.get("canonical_object_type"),
            "object_id": record["record_id"], "revision": record.get("revision"),
            "properties": properties, "property_lineage": property_lineage,
            "geometry_binding_refs": record.get("geometry_binding_refs", []),
            "document_binding_refs": record.get("document_binding_refs", []),
            "conflict_refs": record.get("issue_refs", []), **LEGACY_MARKER,
        }
    if record.get("record_type") == "CanonicalRelationRevision":
        return ("building-model", "relations.jsonl"), {
            "object_type": "BuildingRelation", "relation_id": record["record_id"],
            "relation_type": record.get("relation_type"),
            "source_ref": record.get("source_ref"), "target_ref": record.get("target_ref"),
            "evidence_refs": record.get("evidence_refs", []), **LEGACY_MARKER,
        }
    if record.get("record_type") in {"GeometryBinding", "DocumentBinding", "PropertyRevision"}:
        return ("building-model", "bindings.jsonl"), {
            "object_type": f"Legacy{record['record_type']}",
            "binding_id": record["record_id"], "vnext_record": dict(record), **LEGACY_MARKER,
        }
    return None


def _project_context(bundle: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "object_type": "ContextPack",
        "context_pack_id": f"legacy-context:{bundle.get('bundle_hash')}",
        "query": {
            "project_ref": bundle.get("project_ref"), "sheet_ref": bundle.get("sheet_ref"),
            "region_ref": bundle.get("region_ref"),
        },
        "cards": bundle.get("facts", []),
        "evidence_refs": bundle.get("allowed_fact_refs", []),
        "missing_evidence": bundle.get("missing_evidence", []),
        "source_bundle_hash": bundle.get("bundle_hash"), **LEGACY_MARKER,
    }


def _read_stream(path: str | Path) -> Iterable[dict[str, Any]]:
    source = Path(path).expanduser().resolve()
    with source.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                record = json.loads(line)
                verify_content_hash(record)
                yield record


def _projection_sort_key(record: Mapping[str, Any]) -> tuple[str, str]:
    identity = next(
        (str(value) for key, value in record.items() if key.endswith("_id") and value), ""
    )
    return str(record.get("object_type") or ""), identity


def _write_jsonl(path: Path, records: Iterable[Mapping[str, Any]]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    temporary.replace(path)


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export a non-authoritative L0-L8 compatibility view")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--ground", action="append", default=[])
    parser.add_argument("--workspace", action="append", default=[])
    parser.add_argument("--ledger", action="append", default=[])
    parser.add_argument("--governance", action="append", default=[])
    args = parser.parse_args(argv)
    report = LegacyCompatibilityExporter().export(
        args.destination, ground_streams=args.ground, workspace_streams=args.workspace,
        ledger_streams=args.ledger, governance_streams=args.governance,
    )
    print(json.dumps(report.to_record(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
