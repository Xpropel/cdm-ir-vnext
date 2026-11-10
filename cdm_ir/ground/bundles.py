"""Closed, image-free Ground context bundles for deterministic and LLM tasks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.ground.index import GroundIndex
from cdm_ir.kernel.contracts import canonical_hash


IMAGE_KEY_TOKENS = (
    "image", "media", "thumbnail", "preview", "raster", "screenshot",
    "render_uri", "video", "audio", "underlay",
)


@dataclass(frozen=True, slots=True)
class FactSummary:
    fact_ref: str
    fact_kind: str
    source_namespace: str
    scope: Mapping[str, Any]
    producer: str
    title: str | None
    coordinate_system_ref: str | None = None
    unit: str | None = None
    availability: str = "available"
    engine: str = "unknown"
    geometry_fact_refs: tuple[str, ...] = ()
    related_refs: tuple[str, ...] = ()
    missing_evidence: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "fact_ref": self.fact_ref,
            "fact_kind": self.fact_kind,
            "source_namespace": self.source_namespace,
            "scope": dict(self.scope),
            "producer": self.producer,
            "title": self.title,
            "coordinate_system_ref": self.coordinate_system_ref,
            "unit": self.unit,
            "availability": self.availability,
            "engine": self.engine,
            "geometry_fact_refs": list(self.geometry_fact_refs),
            "related_refs": list(self.related_refs),
            "missing_evidence": list(self.missing_evidence),
        }


@dataclass(frozen=True, slots=True)
class RegionDataBundle:
    project_ref: str
    sheet_ref: str | None
    region_ref: str | None
    facts: tuple[FactSummary, ...]
    allowed_fact_refs: tuple[str, ...]
    missing_evidence: tuple[str, ...]
    coordinate_system_refs: tuple[str, ...]
    units: tuple[str, ...]
    availability: Mapping[str, int]
    engines: tuple[str, ...]
    bundle_hash: str

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0.0",
            "bundle_type": "RegionDataBundle",
            "project_ref": self.project_ref,
            "sheet_ref": self.sheet_ref,
            "region_ref": self.region_ref,
            "facts": [fact.to_record() for fact in self.facts],
            "allowed_fact_refs": list(self.allowed_fact_refs),
            "missing_evidence": list(self.missing_evidence),
            "coordinate_system_refs": list(self.coordinate_system_refs),
            "units": list(self.units),
            "availability": dict(sorted(self.availability.items())),
            "engines": list(self.engines),
            "bundle_hash": self.bundle_hash,
            "content_policy": "structured_ground_only",
        }


class FactBundleBuilder:
    def __init__(self, index: GroundIndex) -> None:
        self.index = index

    def build(
        self,
        *,
        project_ref: str,
        sheet_ref: str | None = None,
        region_ref: str | None = None,
        drawing_ref: str | None = None,
        discipline: str | None = None,
        fact_kinds: Sequence[str] = (),
        goal: str | None = None,
        required_evidence: Sequence[str] = (),
        skill_hints: Sequence[str] = (),
        limit: int = 500,
    ) -> RegionDataBundle:
        if goal or required_evidence or skill_hints:
            matches = self.index.retrieve_relevant(
                goal or "", project_ref=project_ref, drawing_ref=drawing_ref,
                sheet_ref=sheet_ref, region_ref=region_ref, discipline=discipline,
                required_evidence=required_evidence, skill_hints=skill_hints, limit=limit,
            )
        else:
            matches = self.index.query(
                project_ref=project_ref, drawing_ref=drawing_ref, sheet_ref=sheet_ref,
                region_ref=region_ref, discipline=discipline,
                fact_kinds=fact_kinds, limit=limit,
            )
        allowed = tuple(sorted(str(item["record_id"]) for item in matches))
        allowed_set = set(allowed)
        summaries: list[FactSummary] = []
        all_missing: set[str] = set()
        for item in matches:
            record = self.index.get(str(item["record_id"]))
            if record is None:
                continue
            related = tuple(
                sorted(
                    {
                        str(reference)
                        for key in ("input_refs", "evidence_refs")
                        for reference in record.get(key) or ()
                        if str(reference) in allowed_set
                    }
                )
            )
            missing = set(
                str(reference)
                for key in ("input_refs", "evidence_refs")
                for reference in record.get(key) or ()
                if str(reference) not in allowed_set
            )
            value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
            lineage = value.get("legacy_lineage") if isinstance(value.get("legacy_lineage"), Mapping) else {}
            missing.update(str(reference) for reference in lineage.get("missing_source_refs") or ())
            all_missing.update(missing)
            geometry_refs = tuple(
                sorted(
                    reference for reference in related
                    if _is_geometry_record(self.index.get(reference) or {})
                )
            )
            summaries.append(
                FactSummary(
                    fact_ref=str(record["record_id"]),
                    fact_kind=str(record.get("fact_kind") or item["fact_kind"]),
                    source_namespace=str(
                        value.get("namespace") or item["source_namespace"]
                    ),
                    scope=dict(record.get("scope") or {}),
                    producer=str(record.get("producer") or ""),
                    title=item.get("title"),
                    coordinate_system_ref=item.get("coordinate_system_ref"),
                    unit=item.get("unit"),
                    availability=str(item.get("availability") or "unknown"),
                    engine=str(item.get("engine") or "unknown"),
                    geometry_fact_refs=geometry_refs,
                    related_refs=related,
                    missing_evidence=tuple(sorted(missing)),
                )
            )
        summaries.sort(key=lambda fact: (fact.fact_kind, fact.fact_ref))
        coordinates = tuple(sorted({
            fact.coordinate_system_ref for fact in summaries if fact.coordinate_system_ref
        }))
        units = tuple(sorted({fact.unit for fact in summaries if fact.unit}))
        availability_counts: dict[str, int] = {}
        for fact in summaries:
            availability_counts[fact.availability] = availability_counts.get(fact.availability, 0) + 1
        engines = tuple(sorted({fact.engine for fact in summaries if fact.engine}))
        basis = {
            "project_ref": project_ref,
            "sheet_ref": sheet_ref,
            "region_ref": region_ref,
            "facts": [fact.to_record() for fact in summaries],
            "allowed_fact_refs": list(allowed),
            "missing_evidence": sorted(all_missing),
            "coordinate_system_refs": list(coordinates),
            "units": list(units),
            "availability": dict(sorted(availability_counts.items())),
            "engines": list(engines),
        }
        return RegionDataBundle(
            project_ref=project_ref,
            sheet_ref=sheet_ref,
            region_ref=region_ref,
            facts=tuple(summaries),
            allowed_fact_refs=allowed,
            missing_evidence=tuple(sorted(all_missing)),
            coordinate_system_refs=coordinates,
            units=units,
            availability=availability_counts,
            engines=engines,
            bundle_hash=canonical_hash(basis),
        )

    def expand(
        self, bundle: RegionDataBundle, fact_refs: Sequence[str]
    ) -> tuple[dict[str, Any], ...]:
        requested = tuple(sorted(set(map(str, fact_refs))))
        outside = sorted(set(requested).difference(bundle.allowed_fact_refs))
        if outside:
            raise ValueError(f"fact refs are outside allowed_fact_refs: {outside}")
        records = []
        for reference in requested:
            record = self.index.get(reference)
            if record is None:
                raise KeyError(reference)
            clean = _remove_image_fields(record)
            _assert_image_free(clean)
            records.append(clean)
        return tuple(records)


def _assert_image_free(value: Any, path: str = "$") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).lower()
            if any(token in normalized for token in IMAGE_KEY_TOKENS):
                raise ValueError(f"image-bearing field is forbidden in FactBundle: {path}.{key}")
            _assert_image_free(item, f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, item in enumerate(value):
            _assert_image_free(item, f"{path}[{index}]")


def _remove_image_fields(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: _remove_image_fields(item)
            for key, item in value.items()
            if not any(token in str(key).lower() for token in IMAGE_KEY_TOKENS)
        }
    if isinstance(value, list):
        return [_remove_image_fields(item) for item in value]
    return value


def _is_geometry_record(record: Mapping[str, Any]) -> bool:
    kind = str(record.get("fact_kind") or "").lower()
    if any(token in kind for token in ("geometry", "spatialobject", "gridaxis")):
        return True
    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    payload = value.get("payload") if isinstance(value.get("payload"), Mapping) else {}
    nested = payload.get("payload") if isinstance(payload.get("payload"), Mapping) else payload
    payload_kind = str(nested.get("kind") or "").lower()
    return payload_kind in {
        "linepayload", "arcpayload", "circlepayload", "polylinepayload",
        "hatchpayload", "insertpayload", "viewportpayload",
    }


__all__ = ["FactBundleBuilder", "FactSummary", "RegionDataBundle"]
