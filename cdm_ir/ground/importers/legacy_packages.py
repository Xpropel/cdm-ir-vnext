"""Manifest-driven, read-only import of pre-vNext parser and derived packages.

The adapter deliberately treats legacy directory names as transport details.  They
are mapped to semantic namespaces and never copied into the Ground record contract.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from cdm_ir.ground.models import GroundFact
from cdm_ir.ground.store import GroundStore
from cdm_ir.kernel.contracts import RecordOrigin, RecordScope, canonical_hash, stable_id


PACKAGE_NAMESPACES: Mapping[str, str] = {
    "artifacts": "drawing-artifact",
    "source": "cad-source.libredwg",
    "source-objectarx": "cad-source.objectarx",
    "source-registry": "cad-source.registry",
    "documents": "drawing-document",
    "evidence": "drawing-evidence",
    "spatial-observations": "spatial-observation",
    "components": "deterministic-component",
}
PARSER_NAMESPACES = frozenset(
    {"drawing-artifact", "cad-source.libredwg", "cad-source.objectarx"}
)
IDENTITY_KEYS = (
    "object_id", "artifact_id", "artifact_revision_id", "raw_export_id",
    "source_record_id", "source_object_id", "source_registry_object_id",
    "source_membership_id", "sheet_id", "view_id", "region_id", "table_id",
    "table_cell_id", "annotation_id", "observation_id", "spatial_object_id",
    "grid_system_id", "grid_axis_id", "grid_intersection_id", "evidence_id",
    "component_id", "relation_id", "record_id",
)
SCOPE_KEYS: Mapping[str, tuple[str, ...]] = {
    "drawing_ref": ("drawing_ref", "drawing_id", "artifact_ref"),
    "sheet_ref": ("sheet_ref", "sheet_id"),
    "region_ref": ("region_ref", "region_id"),
    "building_ref": ("building_ref", "building_id"),
    "storey_ref": ("storey_ref", "storey_id", "level_ref"),
    "discipline": ("discipline",),
}
AVAILABILITY_TOKENS = frozenset(
    {"unavailable", "stub", "missing", "not_available", "not_ready", "not_run"}
)


@dataclass(frozen=True, slots=True)
class ImportReport:
    project_ref: str
    imported: int
    mappable: int
    lost: int
    parser_facts: int
    deterministic_facts: int
    unavailable: int
    unknown_references: int
    conflicts: int
    skipped: int
    namespaces: Mapping[str, int]
    fact_kinds: Mapping[str, int]
    source_files: tuple[str, ...]
    warnings: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0.0",
            "report_type": "GroundImportReport",
            "project_ref": self.project_ref,
            "imported": self.imported,
            "mappable": self.mappable,
            "lost": self.lost,
            "parser_facts": self.parser_facts,
            "deterministic_facts": self.deterministic_facts,
            "unavailable": self.unavailable,
            "unknown_references": self.unknown_references,
            "conflicts": self.conflicts,
            "skipped": self.skipped,
            "namespaces": dict(sorted(self.namespaces.items())),
            "fact_kinds": dict(sorted(self.fact_kinds.items())),
            "source_files": list(self.source_files),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True)
class _LocatedRecord:
    package_name: str
    namespace: str
    dataset: str
    relative_path: str
    line_number: int
    value: Mapping[str, Any]


@dataclass(slots=True)
class LegacyGroundImporter:
    """Import canonical legacy JSON/JSONL products without mutating them."""

    legacy_root: Path
    project_ref: str
    default_source_revision_hash: str = "unknown:legacy-source-revision"
    producer_version: str = "legacy-package/1"
    _revision_hashes: dict[str, str] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.legacy_root = Path(self.legacy_root).expanduser().resolve()
        if not self.project_ref.strip():
            raise ValueError("project_ref is required")

    def import_to(
        self,
        output_jsonl: str | Path,
        *,
        report_path: str | Path | None = None,
    ) -> ImportReport:
        destination = Path(output_jsonl).expanduser().resolve()
        if destination.exists() and destination.stat().st_size:
            raise FileExistsError(
                f"Ground import destination must be new or empty: {destination}"
            )
        located, source_files, warnings = self._discover()
        legacy_ids = self._identity_map(located)
        store = GroundStore(destination)
        namespace_counts: Counter[str] = Counter()
        kind_counts: Counter[str] = Counter()
        parser_facts = deterministic_facts = unavailable = unknown = conflicts = 0
        imported = skipped = 0
        seen_keys: set[str] = set()

        for item in located:
            fact, missing_refs = self._to_ground_fact(item, legacy_ids)
            record_id = fact.to_record()["record_id"]
            if fact.stable_key in seen_keys:
                skipped += 1
                warnings.append(f"duplicate legacy identity skipped: {record_id}")
                continue
            store.append(fact)
            seen_keys.add(fact.stable_key)
            imported += 1
            namespace_counts[item.namespace] += 1
            kind_counts[fact.fact_kind] += 1
            unknown += len(missing_refs)
            if fact.origin is RecordOrigin.PARSER:
                parser_facts += 1
            else:
                deterministic_facts += 1
            availability = str(fact.value.get("availability") or "available")
            unavailable += int(availability in AVAILABILITY_TOKENS)
            conflicts += int("conflict" in fact.fact_kind.lower())

        report = ImportReport(
            project_ref=self.project_ref,
            imported=imported,
            mappable=imported,
            lost=skipped,
            parser_facts=parser_facts,
            deterministic_facts=deterministic_facts,
            unavailable=unavailable,
            unknown_references=unknown,
            conflicts=conflicts,
            skipped=skipped,
            namespaces=dict(namespace_counts),
            fact_kinds=dict(kind_counts),
            source_files=tuple(sorted(source_files)),
            warnings=tuple(sorted(set(warnings))),
        )
        if report_path is not None:
            _write_json(Path(report_path), report.to_record())
        return report

    def _discover(self) -> tuple[list[_LocatedRecord], set[str], list[str]]:
        records: list[_LocatedRecord] = []
        source_files: set[str] = set()
        warnings: list[str] = []
        for package_name, namespace in PACKAGE_NAMESPACES.items():
            package = self.legacy_root / package_name
            manifest_path = package / "manifest.json"
            if not manifest_path.is_file():
                continue
            package_record_start = len(records)
            manifest = _read_json(manifest_path)
            output_paths = list(_manifest_outputs(manifest))
            manifest_availability = _availability(manifest, package_name)
            if not output_paths:
                warnings.append(f"manifest has no readable outputs: {package_name}/manifest.json")
            for dataset, relative in output_paths:
                path = (package / relative).resolve()
                if package not in path.parents or not path.is_file():
                    warnings.append(f"missing or unsafe output: {package_name}/{relative}")
                    continue
                rel = path.relative_to(self.legacy_root).as_posix()
                source_files.add(rel)
                for line_number, value in _read_records(path):
                    if not isinstance(value, Mapping):
                        warnings.append(f"non-object skipped: {rel}:{line_number}")
                        continue
                    records.append(
                        _LocatedRecord(
                            package_name=package_name,
                            namespace=namespace,
                            dataset=dataset,
                            relative_path=rel,
                            line_number=line_number,
                            value=dict(value),
                        )
                    )
            if (
                manifest_availability in AVAILABILITY_TOKENS
                and len(records) == package_record_start
            ):
                records.append(
                    _LocatedRecord(
                        package_name=package_name,
                        namespace=namespace,
                        dataset="package_availability",
                        relative_path=manifest_path.relative_to(self.legacy_root).as_posix(),
                        line_number=1,
                        value={
                            "object_type": "SourcePackageAvailability",
                            "engine": manifest.get("engine") or _engine(package_name),
                            "status": manifest_availability,
                            "reason_code": manifest.get("reason_code"),
                            "package_kind": manifest.get("package_kind"),
                        },
                    )
                )
                source_files.add(manifest_path.relative_to(self.legacy_root).as_posix())
        records.sort(key=lambda item: (item.namespace, item.relative_path, item.line_number))
        self._collect_revision_hashes(records)
        return records, source_files, warnings

    def _collect_revision_hashes(self, records: Sequence[_LocatedRecord]) -> None:
        for item in records:
            record = item.value
            sha = _first_string(record, ("sha256", "source_revision_hash", "dwg_revision_hash"))
            identity = _legacy_identity(record, item)
            if sha:
                self._revision_hashes[identity] = sha
            artifact_ref = _first_string(record, ("artifact_ref", "artifact_revision_ref"))
            if artifact_ref and sha:
                self._revision_hashes[artifact_ref] = sha

    def _identity_map(self, records: Sequence[_LocatedRecord]) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for item in records:
            legacy_id = _legacy_identity(item.value, item)
            key = stable_id(f"ground.{item.namespace}", self.project_ref, legacy_id)
            mapping.setdefault(legacy_id, f"{key}@1")
        return mapping

    def _to_ground_fact(
        self, item: _LocatedRecord, identity_map: Mapping[str, str]
    ) -> tuple[GroundFact, tuple[str, ...]]:
        legacy_id = _legacy_identity(item.value, item)
        fact_kind = str(
            item.value.get("object_type")
            or item.value.get("relation_type")
            or item.value.get("record_kind")
            or item.dataset
        )
        refs = _legacy_refs(item.value)
        mapped_refs = tuple(sorted({identity_map[ref] for ref in refs if ref in identity_map}))
        missing_refs = tuple(sorted(ref for ref in refs if ref not in identity_map))
        evidence_legacy = _strings(item.value.get("evidence_refs"))
        evidence_refs = tuple(
            sorted({identity_map[ref] for ref in evidence_legacy if ref in identity_map})
        )
        origin = (
            RecordOrigin.PARSER
            if item.namespace in PARSER_NAMESPACES
            else RecordOrigin.DETERMINISTIC
        )
        availability = _availability(item.value, item.package_name)
        engine = _first_string(item.value, ("engine", "parser_engine")) or _engine(item.package_name)
        derivation = _derivation(item.value, origin, engine)
        source_revision = _source_revision_hash(
            item.value, self._revision_hashes, self.default_source_revision_hash
        )
        value = {
            "namespace": item.namespace,
            "payload": dict(item.value),
            "legacy_lineage": {
                "legacy_id": legacy_id,
                "source_dataset": item.dataset,
                "source_record_hash": canonical_hash(item.value),
                "source_refs": list(refs),
                "missing_source_refs": list(missing_refs),
                "derivation": derivation,
            },
            "availability": availability,
            "engine": engine,
        }
        scope = _scope(item.value, self.project_ref)
        producer = derivation.get("producer") or engine or f"legacy-{item.namespace}"
        producer_version = str(
            derivation.get("producer_version")
            or item.value.get("producer_version")
            or self.producer_version
        )
        coordinate_ref = _first_string(
            item.value,
            ("coordinate_system_ref", "coordinate_frame_ref", "frame_ref"),
        )
        unit = _unit(item.value)
        return (
            GroundFact(
                stable_key=stable_id(
                    f"ground.{item.namespace}", self.project_ref, legacy_id
                ),
                scope=scope,
                fact_kind=fact_kind,
                value=value,
                producer=str(producer),
                producer_version=producer_version,
                source_revision_hash=source_revision,
                origin=origin,
                input_refs=mapped_refs,
                evidence_refs=evidence_refs,
                coordinate_system_ref=coordinate_ref,
                unit=unit,
            ),
            missing_refs,
        )


def _manifest_outputs(manifest: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    seen: set[str] = set()
    for container_name in ("outputs", "datasets"):
        container = manifest.get(container_name)
        if not isinstance(container, Mapping):
            continue
        for name, path in _nested_output_paths(container):
            if path not in seen:
                seen.add(path)
                yield name, path


def _nested_output_paths(
    value: Mapping[str, Any], prefix: str = ""
) -> Iterator[tuple[str, str]]:
    for name, item in sorted(value.items()):
        qualified = f"{prefix}.{name}" if prefix else str(name)
        if isinstance(item, str) and item.lower().endswith((".json", ".jsonl")):
            yield qualified, item
        elif isinstance(item, Mapping):
            path = item.get("path")
            if isinstance(path, str) and path.lower().endswith((".json", ".jsonl")):
                yield qualified, path
            else:
                yield from _nested_output_paths(item, qualified)


def _read_records(path: Path) -> Iterator[tuple[int, Any]]:
    if path.suffix.lower() == ".jsonl":
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                if line.strip():
                    yield number, json.loads(line)
        return
    value = _read_json(path)
    if isinstance(value, list):
        for number, item in enumerate(value, 1):
            yield number, item
    else:
        yield 1, value


def _legacy_identity(record: Mapping[str, Any], item: _LocatedRecord) -> str:
    identity = _first_string(record, IDENTITY_KEYS)
    if identity:
        return identity
    return f"{item.dataset}:{canonical_hash(record)}"


def _legacy_refs(record: Mapping[str, Any]) -> tuple[str, ...]:
    refs: set[str] = set()
    non_lineage_keys = {
        candidate
        for candidates in SCOPE_KEYS.values()
        for candidate in candidates
    }.union(
        {
            "coordinate_system_ref", "coordinate_frame_ref", "frame_ref",
            "unit", "units", "drawing_units", "insunits",
        }
    )
    for key, value in record.items():
        if key in IDENTITY_KEYS or key in non_lineage_keys:
            continue
        if key.endswith("_ref") or key.endswith("_refs") or key in {
            "inputs", "source", "target", "members", "related_refs"
        }:
            refs.update(_strings(value))
    return tuple(sorted(refs))


def _scope(record: Mapping[str, Any], project_ref: str) -> RecordScope:
    values: dict[str, str] = {"project_ref": project_ref}
    for target, candidates in SCOPE_KEYS.items():
        found = _first_string(record, candidates)
        if found:
            values[target] = found
    return RecordScope(**values)


def _availability(record: Mapping[str, Any], package_name: str) -> str:
    values = (
        record.get("availability"), record.get("status"), record.get("engine_status"),
        record.get("readiness"), record.get("source_status"),
    )
    for value in values:
        normalized = str(value or "").strip().lower().replace("-", "_")
        if normalized in AVAILABILITY_TOKENS:
            return normalized
    if package_name == "source-objectarx" and not record:
        return "unavailable"
    return "available"


def _derivation(
    record: Mapping[str, Any], origin: RecordOrigin, engine: str | None
) -> dict[str, Any]:
    raw = record.get("derivation")
    derivation = dict(raw) if isinstance(raw, Mapping) else {}
    producer = (
        derivation.get("producer") or derivation.get("origin")
        or record.get("producer") or engine
        or ("legacy-parser" if origin is RecordOrigin.PARSER else "legacy-deterministic")
    )
    return {
        "kind": "parser" if origin is RecordOrigin.PARSER else "deterministic",
        "producer": str(producer),
        "producer_version": str(
            derivation.get("producer_version") or record.get("producer_version") or "unknown"
        ),
        "legacy_inputs": list(_strings(derivation.get("inputs"))),
    }


def _source_revision_hash(
    record: Mapping[str, Any], revisions: Mapping[str, str], fallback: str
) -> str:
    direct = _first_string(record, ("source_revision_hash", "dwg_revision_hash", "sha256"))
    if direct:
        return direct
    for key in ("artifact_revision_ref", "artifact_ref", "drawing_ref"):
        reference = record.get(key)
        if isinstance(reference, str) and reference in revisions:
            return revisions[reference]
    return fallback


def _unit(record: Mapping[str, Any]) -> str | None:
    direct = _first_string(record, ("unit", "units", "drawing_units", "insunits"))
    if direct:
        return direct
    payload = record.get("payload")
    if isinstance(payload, Mapping):
        return _first_string(payload, ("unit", "units", "drawing_units", "insunits"))
    return None


def _engine(package_name: str) -> str | None:
    return {
        "source": "libredwg", "source-objectarx": "objectarx",
        "source-registry": "source-registry",
    }.get(package_name)


def _strings(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return tuple(str(item) for item in value if isinstance(item, (str, int)) and str(item).strip())
    return ()


def _first_string(record: Mapping[str, Any], keys: Iterable[str]) -> str | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value)
    return None


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import legacy CDM-IR packages into Ground")
    parser.add_argument("legacy_root", type=Path)
    parser.add_argument("output_jsonl", type=Path)
    parser.add_argument("--project-ref", required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--source-revision-hash", default="unknown:legacy-source-revision")
    args = parser.parse_args(argv)
    report = LegacyGroundImporter(
        args.legacy_root, args.project_ref, args.source_revision_hash
    ).import_to(args.output_jsonl, report_path=args.report)
    print(json.dumps(report.to_record(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
