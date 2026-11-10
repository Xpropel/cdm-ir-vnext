"""Read-only import of an engine-neutral parser pack into Ground Fabric."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from cdm_ir.ground.models import GroundFact
from cdm_ir.ground.store import GroundStore
from cdm_ir.kernel import RecordOrigin, RecordScope, canonical_hash, stable_id


_DETERMINISTIC_DATASETS = frozenset(
    {"derivation_runs", "object_summaries", "region_summaries", "layer_summaries", "block_summaries"}
)
_SKIP_DATASETS = frozenset({"index", "state"})
_IDENTITY_KEYS = (
    "record_id", "id", "source_id", "object_id", "occurrence_id", "occurrence_path",
    "geometry_id", "relation_id", "drawing_revision_id", "coordinate_frame_id",
    "transform_id", "property_set_id", "derivation_run_id", "tolerance_profile_id",
)
_SCOPE_FIELDS = (
    "drawing_ref", "sheet_ref", "region_ref", "building_ref", "storey_ref", "discipline"
)
_SHEET_PROPAGATION_KEYS = frozenset({"object", "geometry_ref"})


@dataclass(frozen=True, slots=True)
class ParserPackImportReport:
    source_root: str
    project_ref: str
    imported: int
    parser_facts: int
    deterministic_facts: int
    datasets: Mapping[str, int]
    source_manifest_sha256: str
    source_manifest_sha256_after: str | None
    source_files: tuple[str, ...]
    source_file_hashes: Mapping[str, Mapping[str, Any]]
    source_inventory_hash_before: str
    source_inventory_hash_after: str
    source_mutated: bool
    source_drift: tuple[str, ...]
    unreadable_files: tuple[str, ...]
    scope_mapping_sha256: str | None
    scope_counts: Mapping[str, int]
    skipped_datasets: tuple[str, ...]
    warnings: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        body = {
            "schema_version": "1.1.0",
            "report_type": "ParserPackImportReport",
            "source_root": self.source_root,
            "project_ref": self.project_ref,
            "imported": self.imported,
            "parser_facts": self.parser_facts,
            "deterministic_facts": self.deterministic_facts,
            "datasets": dict(sorted(self.datasets.items())),
            "source_manifest_sha256": self.source_manifest_sha256,
            "source_manifest_sha256_after": self.source_manifest_sha256_after,
            "source_files": list(self.source_files),
            "source_file_hashes": {
                key: dict(value) for key, value in sorted(self.source_file_hashes.items())
            },
            "source_inventory_hash_before": self.source_inventory_hash_before,
            "source_inventory_hash_after": self.source_inventory_hash_after,
            "source_mutated": self.source_mutated,
            "source_drift": list(self.source_drift),
            "unreadable_files": list(self.unreadable_files),
            "scope_mapping_sha256": self.scope_mapping_sha256,
            "scope_counts": dict(sorted(self.scope_counts.items())),
            "skipped_datasets": list(self.skipped_datasets),
            "warnings": list(self.warnings),
        }
        body["content_hash"] = canonical_hash(body)
        return body


class ParserPackGroundImporter:
    """Import manifest-bound parser facts without writing to the source package."""

    def __init__(
        self,
        source_root: str | Path,
        project_ref: str,
        *,
        scope_mapping: str | Path | Mapping[str, Any] | None = None,
    ) -> None:
        self.source_root = Path(source_root).expanduser().resolve()
        self.project_ref = project_ref
        if not self.project_ref.strip():
            raise ValueError("project_ref is required")
        self.scope_mapping, self.scope_mapping_sha256 = _load_scope_mapping(scope_mapping)

    def import_to(
        self, output_jsonl: str | Path, *, report_path: str | Path | None = None
    ) -> ParserPackImportReport:
        destination = Path(output_jsonl).expanduser().resolve()
        if destination == self.source_root or self.source_root in destination.parents:
            raise ValueError("Ground output must be outside the read-only parser-pack source")
        if report_path is not None:
            resolved_report = Path(report_path).expanduser().resolve()
            if resolved_report == self.source_root or self.source_root in resolved_report.parents:
                raise ValueError("import report must be outside the read-only parser-pack source")
        if destination.exists() and destination.stat().st_size:
            raise FileExistsError(f"Ground import destination must be new or empty: {destination}")
        manifest_path = self.source_root / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = manifest.get("files")
        if not isinstance(files, Mapping):
            raise ValueError("parser-pack manifest requires a files mapping")
        selected, skipped, warnings = self._selected_files(files)
        consumed = (manifest_path, *(path for _, path in selected))
        inventory_before = _source_inventory(self.source_root)
        hashes_before, unreadable_before = _hash_files(consumed, self.source_root)
        manifest_hash = hashes_before.get("manifest.json")
        if not manifest_hash:
            raise OSError("parser-pack manifest became unreadable before import")

        identity = manifest.get("identity") if isinstance(manifest.get("identity"), Mapping) else {}
        manifest_defaults = _manifest_scope_defaults(manifest, identity, self.scope_mapping)
        builder = manifest.get("builder") if isinstance(manifest.get("builder"), Mapping) else {}
        producer = str(builder.get("parser") or "engine-neutral-parser-pack")
        producer_version = str(builder.get("parser_version") or "unknown")
        engine = _engine(manifest, builder)

        identities: dict[str, str] = {}
        scope_seeds: dict[str, dict[str, str]] = {}
        sheet_adjacency: dict[str, set[str]] = defaultdict(set)
        package_metadata: dict[str, str] = {
            "availability": _availability(manifest, "available")
        }
        identity_revision = _first(
            identity, ("source_sha256", "drawing_revision_id", "source_revision_hash")
        )
        if identity_revision:
            package_metadata["source_revision_hash"] = identity_revision
        for dataset, path in selected:
            for ordinal, record in _read_records(path):
                if not isinstance(record, Mapping):
                    continue
                record_identity = _identity(record, dataset, ordinal)
                identities.setdefault(
                    record_identity,
                    f"{stable_id('ground.parser-pack', self.project_ref, dataset, record_identity)}@1",
                )
                scope_seeds[record_identity] = _scope_values(
                    record, manifest_defaults,
                    _record_scope_override(record, record_identity, self.scope_mapping),
                )
                _add_sheet_edges(record_identity, record, sheet_adjacency)
                _collect_package_metadata(record, dataset, package_metadata)
        propagated_sheets = _propagated_sheet_scopes(scope_seeds, sheet_adjacency)
        defaults = _completed_defaults(manifest_defaults, package_metadata)
        source_revision = defaults["source_revision_hash"]
        coordinate_system_ref = defaults.get("coordinate_system_ref")
        unit = defaults.get("unit")
        availability = defaults.get("availability", "available")

        facts: list[GroundFact] = []
        counts: Counter[str] = Counter()
        scope_counts: Counter[str] = Counter()
        parser_count = deterministic_count = 0
        for dataset, path in selected:
            for ordinal, record in _read_records(path):
                if not isinstance(record, Mapping):
                    warnings.append(f"non-object skipped: {path.name}:{ordinal}")
                    continue
                record_identity = _identity(record, dataset, ordinal)
                origin = (
                    RecordOrigin.DETERMINISTIC
                    if dataset in _DETERMINISTIC_DATASETS
                    else RecordOrigin.PARSER
                )
                legacy_refs = tuple(sorted(set(_refs(record))))
                refs = tuple(sorted({identities[ref] for ref in legacy_refs if ref in identities}))
                scope_values = dict(scope_seeds.get(record_identity) or defaults)
                if not scope_values.get("sheet_ref") and propagated_sheets.get(record_identity):
                    scope_values["sheet_ref"] = propagated_sheets[record_identity]
                scope = _record_scope(scope_values, self.project_ref)
                record_coordinate = _first(
                    record,
                    ("coordinate_system_ref", "coordinate_frame_ref", "coordinate_frame_id", "frame_ref"),
                ) or coordinate_system_ref
                record_unit = _first(
                    record, ("unit", "unit_name", "units", "drawing_units", "insunits")
                ) or unit
                record_engine = _first(record, ("engine", "parser_engine")) or engine
                record_availability = _availability(record, availability)
                fact = GroundFact(
                    stable_key=stable_id(
                        "ground.parser-pack", self.project_ref, dataset, record_identity
                    ),
                    scope=scope,
                    fact_kind=str(
                        record.get("object_type") or record.get("record_type")
                        or record.get("kind") or record.get("record_kind")
                        or record.get("relation_type") or dataset
                    ),
                    value={
                        "namespace": "parser_pack", "dataset": dataset,
                        "payload": dict(record), "source_record_hash": canonical_hash(record),
                        "source_identity": record_identity,
                        "legacy_source_refs": list(legacy_refs),
                        "engine": record_engine, "availability": record_availability,
                    },
                    producer=producer if origin is RecordOrigin.PARSER else "parser-pack-derivation",
                    producer_version=producer_version,
                    source_revision_hash=source_revision,
                    origin=origin, input_refs=refs,
                    coordinate_system_ref=record_coordinate, unit=record_unit,
                )
                facts.append(fact)
                counts[dataset] += 1
                for name, value in (
                    ("drawing", scope.drawing_ref), ("sheet", scope.sheet_ref),
                    ("discipline", scope.discipline), ("coordinate", record_coordinate),
                    ("unit", record_unit), ("availability", record_availability),
                    ("engine", record_engine),
                ):
                    scope_counts[f"{name}:{value or 'missing'}"] += 1
                parser_count += int(origin is RecordOrigin.PARSER)
                deterministic_count += int(origin is RecordOrigin.DETERMINISTIC)

        GroundStore(destination).append_many(facts)
        hashes_after, unreadable_after = _hash_files(consumed, self.source_root)
        inventory_after = _source_inventory(self.source_root)
        all_paths = sorted(set(hashes_before).union(hashes_after))
        source_hashes = {
            path: {
                "sha256_before": hashes_before.get(path),
                "sha256_after": hashes_after.get(path),
                "unchanged": hashes_before.get(path) == hashes_after.get(path)
                and hashes_before.get(path) is not None,
            }
            for path in all_paths
        }
        drift = tuple(
            path for path in all_paths if hashes_before.get(path) != hashes_after.get(path)
        )
        unreadable = tuple(sorted(set(unreadable_before).union(unreadable_after)))
        source_mutated = bool(drift or unreadable or inventory_before != inventory_after)
        if source_mutated:
            warnings.append("source package changed or became unreadable during import")
        report = ParserPackImportReport(
            source_root=str(self.source_root), project_ref=self.project_ref,
            imported=len(facts), parser_facts=parser_count,
            deterministic_facts=deterministic_count, datasets=dict(counts),
            source_manifest_sha256=manifest_hash,
            source_manifest_sha256_after=hashes_after.get("manifest.json"),
            source_files=tuple(path.relative_to(self.source_root).as_posix() for _, path in selected),
            source_file_hashes=source_hashes,
            source_inventory_hash_before=inventory_before,
            source_inventory_hash_after=inventory_after,
            source_mutated=source_mutated, source_drift=drift,
            unreadable_files=unreadable,
            scope_mapping_sha256=self.scope_mapping_sha256,
            scope_counts=dict(scope_counts),
            skipped_datasets=tuple(sorted(skipped)), warnings=tuple(sorted(set(warnings))),
        )
        if report_path is not None:
            path = Path(report_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_text(
                json.dumps(report.to_record(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary.replace(path)
        return report

    def _selected_files(
        self, files: Mapping[str, Any]
    ) -> tuple[list[tuple[str, Path]], list[str], list[str]]:
        selected: list[tuple[str, Path]] = []
        skipped: list[str] = []
        warnings: list[str] = []
        seen_paths: set[Path] = set()
        for dataset, relative in sorted(files.items()):
            if dataset in _SKIP_DATASETS:
                skipped.append(str(dataset))
                continue
            if not isinstance(relative, str) or not relative.lower().endswith((".json", ".jsonl")):
                skipped.append(str(dataset))
                continue
            path = (self.source_root / relative).resolve()
            if self.source_root not in path.parents or not path.is_file():
                warnings.append(f"missing or unsafe parser-pack file: {relative}")
                continue
            if path in seen_paths:
                skipped.append(str(dataset))
                warnings.append(f"duplicate parser-pack file mapping skipped: {relative}")
                continue
            seen_paths.add(path)
            selected.append((str(dataset), path))
        return selected, skipped, warnings


def _read_records(path: Path) -> Iterator[tuple[int, Any]]:
    if path.suffix.lower() == ".jsonl":
        with path.open(encoding="utf-8") as stream:
            for ordinal, line in enumerate(stream, 1):
                if line.strip():
                    yield ordinal, json.loads(line)
        return
    value = json.loads(path.read_text(encoding="utf-8"))
    yield from enumerate(value, 1) if isinstance(value, list) else ((1, value),)


def _identity(record: Mapping[str, Any], dataset: str, ordinal: int) -> str:
    return _first(record, _IDENTITY_KEYS) or f"{dataset}:{ordinal}:{canonical_hash(record)}"


def _refs(record: Mapping[str, Any]) -> Iterable[str]:
    for key, value in record.items():
        if key.endswith("_ref") or key.endswith("_refs") or key in {
            "source", "target", "members", "inputs", "object"
        }:
            if isinstance(value, str):
                yield value
            elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
                yield from (str(item) for item in value if isinstance(item, (str, int)))


def _manifest_scope_defaults(
    manifest: Mapping[str, Any], identity: Mapping[str, Any], scope_mapping: Mapping[str, Any]
) -> dict[str, str]:
    values: dict[str, str] = {}
    for container in (
        manifest.get("project_scope"), manifest.get("scope"), scope_mapping.get("defaults")
    ):
        if isinstance(container, Mapping):
            for field in _SCOPE_FIELDS:
                value = container.get(field)
                if isinstance(value, (str, int, float)) and str(value).strip():
                    values[field] = str(value)
    drawing = identity.get("drawing_revision_id")
    if not values.get("drawing_ref") and isinstance(drawing, str) and drawing.strip():
        values["drawing_ref"] = drawing
    values["discipline"] = _normalize_discipline(values.get("discipline")) or "unknown"
    return values


def _record_scope_override(
    record: Mapping[str, Any], record_identity: str, scope_mapping: Mapping[str, Any]
) -> Mapping[str, Any]:
    records = scope_mapping.get("records")
    if not isinstance(records, Mapping):
        return {}
    aliases = (
        record_identity, record.get("source_id"), record.get("occurrence_path"),
        record.get("handle"), record.get("object"),
    )
    for alias in aliases:
        if alias is not None and isinstance(records.get(str(alias)), Mapping):
            return records[str(alias)]
    return {}


def _scope_values(
    record: Mapping[str, Any], defaults: Mapping[str, str], override: Mapping[str, Any]
) -> dict[str, str]:
    values = dict(defaults)
    candidates = {
        "drawing_ref": ("drawing_ref", "drawing_id", "drawing_revision_ref", "drawing_revision_id"),
        "sheet_ref": ("sheet_ref", "sheet_id", "layout_ref"),
        "region_ref": ("region_ref", "region_id"),
        "building_ref": ("building_ref",), "storey_ref": ("storey_ref", "level_ref"),
        "discipline": ("discipline",),
    }
    for field, keys in candidates.items():
        value = _first(record, keys)
        if value:
            values[field] = value
    for field in _SCOPE_FIELDS:
        value = override.get(field)
        if isinstance(value, (str, int, float)) and str(value).strip():
            values[field] = str(value)
    values["discipline"] = _normalize_discipline(values.get("discipline")) or "unknown"
    return values


def _record_scope(values: Mapping[str, str], project_ref: str) -> RecordScope:
    return RecordScope(
        project_ref=project_ref,
        **{field: values[field] for field in _SCOPE_FIELDS if values.get(field)},
    )


def _add_sheet_edges(
    identity: str, record: Mapping[str, Any], adjacency: dict[str, set[str]]
) -> None:
    for key in _SHEET_PROPAGATION_KEYS:
        value = record.get(key)
        refs: Any = (value,) if isinstance(value, str) else value
        if not isinstance(refs, Sequence) or isinstance(refs, (str, bytes, bytearray)):
            continue
        for reference in refs:
            if isinstance(reference, (str, int)) and str(reference).strip():
                ref = str(reference)
                adjacency[identity].add(ref)
                adjacency[ref].add(identity)


def _propagated_sheet_scopes(
    scopes: Mapping[str, Mapping[str, str]], adjacency: Mapping[str, set[str]]
) -> dict[str, str]:
    result: dict[str, str] = {}
    visited: set[str] = set()
    for start in sorted(adjacency):
        if start in visited:
            continue
        component: list[str] = []
        sheets: set[str] = set()
        pending = [start]
        visited.add(start)
        while pending:
            identity = pending.pop()
            component.append(identity)
            sheet = (scopes.get(identity) or {}).get("sheet_ref")
            if sheet:
                sheets.add(sheet)
            for neighbor in adjacency.get(identity, set()):
                if neighbor not in visited:
                    visited.add(neighbor)
                    pending.append(neighbor)
        if len(sheets) == 1:
            sheet = next(iter(sheets))
            result.update((identity, sheet) for identity in component)
    return result


def _collect_package_metadata(
    record: Mapping[str, Any], dataset: str, metadata: dict[str, str]
) -> None:
    if dataset == "drawing_revisions":
        source = record.get("source_dwg") if isinstance(record.get("source_dwg"), Mapping) else {}
        sha = _first(source, ("sha256",)) or _first(record, ("source_revision_hash",))
        if sha:
            metadata["source_revision_hash"] = sha
        coordinate = _first(record, ("world_coordinate_frame_ref", "coordinate_frame_ref"))
        if coordinate:
            metadata["coordinate_system_ref"] = coordinate
    if dataset == "tolerance_profiles":
        unit = _first(record, ("unit_name", "unit"))
        status = _first(record, ("unit_status",))
        metadata["unit"] = unit or status or metadata.get("unit", "unknown")


def _completed_defaults(
    scope_defaults: Mapping[str, str], metadata: Mapping[str, str]
) -> dict[str, str]:
    values = dict(scope_defaults)
    values.update(metadata)
    values.setdefault("source_revision_hash", "unknown:parser-pack-source-revision")
    values.setdefault("unit", "unknown")
    values.setdefault("availability", "available")
    return values


def _engine(manifest: Mapping[str, Any], builder: Mapping[str, Any]) -> str:
    raw = str(
        manifest.get("engine") or builder.get("engine") or builder.get("parser")
        or "engine-neutral-parser-pack"
    ).strip()
    lowered = raw.lower()
    if "libredwg" in lowered:
        return "libredwg"
    if "objectarx" in lowered:
        return "objectarx"
    return raw


def _availability(record: Mapping[str, Any], default: str) -> str:
    value = _first(record, ("availability", "status", "engine_status"))
    if not value:
        return default
    normalized = value.lower().replace("-", "_")
    return normalized if normalized in {
        "available", "unavailable", "stub", "missing", "unknown"
    } else default


def _normalize_discipline(value: str | None) -> str | None:
    normalized = str(value or "").strip().lower()
    aliases = {
        "结施": "structure", "结构": "structure", "structural": "structure",
        "建施": "architecture", "建筑": "architecture",
        "电气": "electrical", "给排水": "plumbing", "暖通": "hvac",
    }
    return aliases.get(normalized, normalized or None)


def _load_scope_mapping(
    value: str | Path | Mapping[str, Any] | None,
) -> tuple[dict[str, Any], str | None]:
    if value is None:
        return {}, None
    raw: bytes | None = None
    if isinstance(value, Mapping):
        mapping = dict(value)
    else:
        path = Path(value).expanduser().resolve()
        raw = path.read_bytes()
        loaded = json.loads(raw)
        if not isinstance(loaded, Mapping):
            raise ValueError("parser-pack scope mapping must be an object")
        mapping = dict(loaded)
    if not mapping.get("evidence_refs"):
        raise ValueError("parser-pack scope mapping requires evidence_refs")
    return mapping, hashlib.sha256(raw).hexdigest() if raw is not None else canonical_hash(mapping)


def _hash_files(
    paths: Sequence[Path], root: Path
) -> tuple[dict[str, str], tuple[str, ...]]:
    hashes: dict[str, str] = {}
    unreadable: list[str] = []
    for path in paths:
        relative = path.relative_to(root).as_posix()
        try:
            hashes[relative] = _sha256_file(path)
        except OSError:
            unreadable.append(relative)
    return hashes, tuple(sorted(unreadable))


def _source_inventory(root: Path) -> str:
    entries: list[tuple[str, int, int]] = []
    try:
        paths = sorted(path for path in root.rglob("*") if path.is_file())
        for path in paths:
            stat = path.stat()
            entries.append((path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns))
    except OSError as exc:
        entries.append((f"unreadable:{type(exc).__name__}", -1, -1))
    return canonical_hash(entries)


def _first(record: Mapping[str, Any], keys: Iterable[str]) -> str | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value)
    return None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = ["ParserPackGroundImporter", "ParserPackImportReport"]
