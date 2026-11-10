"""Deterministic scene contract for global and exact-object 3D_Shower views.

This module is a presentation-only compiler.  It never re-runs extractors,
guesses storeys from drawing titles, performs nearest-object binding, or fills
missing units/dimensions with display defaults.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.preview.shower3d import shower_3d_dir
from cdm_ir.preview.shower3d_scope import (
    DISCIPLINE_IDS,
    SCOPE_KINDS,
    compose_object_scope,
    is_storey_ref,
    parse_scene_scope,
)


SCENE_SCHEMA_ID = "cdm.shower3d_scene/1.1.0"
SCENE_SCHEMA_VERSION = "1.1.0"
MANIFEST_SCHEMA_ID = "cdm.shower3d_manifest/1.1.0"
SCOPES = frozenset({"project", "global", "objects", *SCOPE_KINDS})
DISCIPLINES = frozenset(DISCIPLINE_IDS)
KNOWN_SOLID_TYPES = (
    "beam",
    "column",
    "slab",
    "wall_leaf",
    "door_void",
    "window_void",
)
SCOPE_KIND_ORDER = SCOPE_KINDS
DIMENSION_STATUSES = frozenset(
    {
        "evidenced",
        "derived_from_geometry",
        "derived_from_storey_map",
        "adopted",
        "conflict",
        "degraded",
        "unresolved",
    }
)
OBJECT_STATUSES = DIMENSION_STATUSES
RENDER_MODES = frozenset({"solid", "void", "outline", "ghost", "skip"})
OBJECT_NAMESPACES = (
    "solid_id",
    "candidate_group_id",
    "building_object_id",
)
ELEVATION_DIMENSION_KINDS = frozenset(
    {"elevation", "level_elevation", "bottom_elevation", "top_elevation"}
)
EVIDENCE_PREFIXES = (
    "source-record:",
    "occurrence:",
    "assertion:",
    "observation:",
    "assembly-edge:",
    "storey:",
)


def _clean_tokens(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(item).strip() for item in values if str(item).strip()}))


def _clean_evidence_refs(values: Iterable[Any]) -> tuple[str, ...]:
    """Keep evidence locators; object identity belongs in traceability fields."""

    return tuple(
        sorted(
            {
                str(item).strip()
                for item in values
                if str(item).strip().startswith(EVIDENCE_PREFIXES)
            }
        )
    )


def _finite_number(value: Any, *, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number or null")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be finite")
    return number


@dataclass(frozen=True, slots=True)
class SceneRequest:
    project_refs: tuple[str, ...]
    scope: str = "project"
    scope_kind: str = "project"
    disciplines: tuple[str, ...] = ()
    extractor_ids: tuple[str, ...] = ()
    solid_ids: tuple[str, ...] = ()
    candidate_group_ids: tuple[str, ...] = ()
    building_object_ids: tuple[str, ...] = ()
    storey_from_ref: str | None = None
    storey_to_ref: str | None = None
    storey_match: str = "overlap"

    def __post_init__(self) -> None:
        object.__setattr__(self, "project_refs", _clean_tokens(self.project_refs))
        object.__setattr__(self, "disciplines", _clean_tokens(self.disciplines))
        object.__setattr__(self, "extractor_ids", _clean_tokens(self.extractor_ids))
        object.__setattr__(self, "solid_ids", _clean_tokens(self.solid_ids))
        object.__setattr__(
            self, "candidate_group_ids", _clean_tokens(self.candidate_group_ids)
        )
        object.__setattr__(
            self, "building_object_ids", _clean_tokens(self.building_object_ids)
        )
        if not self.project_refs:
            raise ValueError("project_refs must not be empty")
        unknown = set(self.disciplines) - DISCIPLINES
        if unknown:
            raise ValueError(f"unsupported disciplines: {sorted(unknown)}")
        for name in ("storey_from_ref", "storey_to_ref"):
            value = getattr(self, name)
            if value is not None:
                token = str(value).strip()
                object.__setattr__(self, name, token or None)
        if bool(self.storey_from_ref) != bool(self.storey_to_ref):
            raise ValueError("storey_from_ref and storey_to_ref must be supplied together")
        for name in ("storey_from_ref", "storey_to_ref"):
            value = getattr(self, name)
            if value is not None and not is_storey_ref(value):
                raise ValueError(
                    f"storey ref must match ^storey:[A-Za-z0-9._-]+$, not {value!r}"
                )
        if self.storey_match != "overlap":
            raise ValueError("only exact storey-ref overlap matching is supported")
        self._normalize_scope()

    def _normalize_scope(self) -> None:
        raw = str(self.scope or "").strip()
        refs = self.requested_object_refs()
        if raw in {"", "global", "project", "building"}:
            if refs:
                raise ValueError("project scope may not carry object ids; use object scope")
            object.__setattr__(self, "scope", "project")
            object.__setattr__(self, "scope_kind", "project")
            return
        if raw == "objects":
            if not refs:
                raise ValueError("objects scope requires at least one exact object id")
            namespace, value = refs[0]
            object.__setattr__(self, "scope", compose_object_scope(namespace, value))
            object.__setattr__(self, "scope_kind", "object")
            return
        parsed = parse_scene_scope(raw)
        if parsed.kind == "object":
            if parsed.object_namespace == "solid_id" and parsed.object_id not in self.solid_ids:
                object.__setattr__(
                    self, "solid_ids", _clean_tokens((*self.solid_ids, parsed.object_id))
                )
            elif (
                parsed.object_namespace == "candidate_group_id"
                and parsed.object_id not in self.candidate_group_ids
            ):
                object.__setattr__(
                    self,
                    "candidate_group_ids",
                    _clean_tokens((*self.candidate_group_ids, parsed.object_id)),
                )
            elif (
                parsed.object_namespace == "building_object_id"
                and parsed.object_id not in self.building_object_ids
            ):
                object.__setattr__(
                    self,
                    "building_object_ids",
                    _clean_tokens((*self.building_object_ids, parsed.object_id)),
                )
            if not self.requested_object_refs():
                raise ValueError("object scope requires at least one exact object id")
        elif refs:
            raise ValueError("non-object scope may not carry object ids; use object scope")
        if parsed.disciplines and not self.disciplines:
            object.__setattr__(self, "disciplines", parsed.disciplines)
        if parsed.storey_ref and not self.storey_from_ref and not self.storey_to_ref:
            object.__setattr__(self, "storey_from_ref", parsed.storey_ref)
            object.__setattr__(self, "storey_to_ref", parsed.storey_ref)
        object.__setattr__(self, "scope", parsed.token)
        object.__setattr__(self, "scope_kind", parsed.kind)

    def requested_object_refs(self) -> tuple[tuple[str, str], ...]:
        refs: list[tuple[str, str]] = []
        refs.extend(("solid_id", value) for value in self.solid_ids)
        refs.extend(
            ("candidate_group_id", value) for value in self.candidate_group_ids
        )
        refs.extend(
            ("building_object_id", value) for value in self.building_object_ids
        )
        return tuple(sorted(refs))

    def storey_refs(self) -> tuple[str, ...]:
        if not self.storey_from_ref or not self.storey_to_ref:
            return ()
        if self.storey_from_ref == self.storey_to_ref:
            return (self.storey_from_ref,)
        return tuple(sorted({self.storey_from_ref, self.storey_to_ref}))

    def is_object_scope(self) -> bool:
        return self.scope_kind == "object"

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "scope_kind": self.scope_kind,
            "project_refs": list(self.project_refs),
            "disciplines": list(self.disciplines),
            "extractor_ids": list(self.extractor_ids),
            "solid_ids": list(self.solid_ids),
            "candidate_group_ids": list(self.candidate_group_ids),
            "building_object_ids": list(self.building_object_ids),
            "storey_refs": list(self.storey_refs()),
            "storey_range": (
                {
                    "from_ref": self.storey_from_ref,
                    "to_ref": self.storey_to_ref,
                    "match": self.storey_match,
                }
                if self.storey_from_ref and self.storey_to_ref
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class DimensionRecord:
    kind: str
    symbol: str
    value: float | None
    unit: str
    status: str
    evidence_refs: tuple[str, ...] = ()
    anchors: tuple[tuple[float, ...], ...] = ()
    derivation: str = ""

    def __post_init__(self) -> None:
        kind = str(self.kind).strip()
        symbol = str(self.symbol).strip()
        unit = str(self.unit).strip()
        derivation = str(self.derivation).strip()
        if not kind or not symbol:
            raise ValueError("dimension kind and symbol are required")
        if not unit:
            raise ValueError("dimension unit must be explicit")
        if self.status not in DIMENSION_STATUSES:
            raise ValueError(f"unsupported dimension status: {self.status}")
        value = _finite_number(self.value, field_name="dimension value")
        if value is None and self.status != "unresolved":
            raise ValueError("missing dimension value must have unresolved status")
        if value is not None and self.status == "unresolved":
            raise ValueError("unresolved dimension value must be null")
        evidence = _clean_evidence_refs(self.evidence_refs)
        if self.status in {
            "evidenced",
            "derived_from_geometry",
            "derived_from_storey_map",
            "adopted",
            "conflict",
        } and not evidence:
            raise ValueError(f"{self.status} dimension requires evidence_refs")
        if not derivation:
            raise ValueError("dimension derivation must be explicit")
        cleaned_anchors: list[tuple[float, ...]] = []
        for anchor in self.anchors:
            if len(anchor) not in {2, 3}:
                raise ValueError("dimension anchors must contain two or three coordinates")
            cleaned = tuple(
                _finite_number(item, field_name="anchor coordinate") for item in anchor
            )
            cleaned_anchors.append(tuple(float(item) for item in cleaned if item is not None))
        if value is None and cleaned_anchors:
            raise ValueError("unresolved dimension must not carry display anchors")
        if value is not None:
            minimum = 1 if kind in ELEVATION_DIMENSION_KINDS else 2
            if len(cleaned_anchors) < minimum:
                raise ValueError(
                    f"dimension {kind} requires at least {minimum} finite anchor point(s)"
                )
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "unit", unit)
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "evidence_refs", evidence)
        object.__setattr__(self, "anchors", tuple(cleaned_anchors))
        object.__setattr__(self, "derivation", derivation)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "symbol": self.symbol,
            "value": self.value,
            "unit": self.unit,
            "status": self.status,
            "evidence_refs": list(self.evidence_refs),
            "anchors": [list(item) for item in self.anchors],
            "derivation": self.derivation,
        }


@dataclass(frozen=True, slots=True)
class SceneObject:
    scene_object_id: str
    project_ref: str
    discipline: str
    extractor_id: str
    solid_id: str
    solid_type: str
    candidate_group_ids: tuple[str, ...]
    building_object_ids: tuple[str, ...]
    storey_refs: tuple[str, ...]
    geometry: Mapping[str, Any]
    dimensions: tuple[DimensionRecord, ...]
    z_bottom_m: float | None
    z_top_m: float | None
    geometry_status: str
    z_status: str
    identity_status: str
    render_mode: str
    status: str
    evidence_refs: tuple[str, ...] = ()
    missing_fields: tuple[str, ...] = ()
    conflicts: tuple[Mapping[str, Any], ...] = ()
    display_clip: Mapping[str, Any] | None = None
    display: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        required = {
            "scene_object_id": self.scene_object_id,
            "project_ref": self.project_ref,
            "discipline": self.discipline,
            "extractor_id": self.extractor_id,
            "solid_id": self.solid_id,
            "solid_type": self.solid_type,
            "geometry_status": self.geometry_status,
            "z_status": self.z_status,
            "identity_status": self.identity_status,
        }
        missing = [name for name, value in required.items() if not str(value).strip()]
        if missing:
            raise ValueError(f"scene object missing required fields: {missing}")
        if self.discipline not in DISCIPLINES:
            raise ValueError(f"unsupported discipline: {self.discipline}")
        if self.render_mode not in RENDER_MODES:
            raise ValueError(f"unsupported render_mode: {self.render_mode}")
        if self.status not in OBJECT_STATUSES:
            raise ValueError(f"unsupported scene object status: {self.status}")
        if self.status == "conflict" and not self.conflicts:
            raise ValueError("conflict scene object requires conflict records")
        length_unit = str(self.geometry.get("length_unit") or "").strip()
        if not length_unit:
            raise ValueError("geometry.length_unit must be explicit")
        z_bottom = _finite_number(self.z_bottom_m, field_name="z_bottom_m")
        z_top = _finite_number(self.z_top_m, field_name="z_top_m")
        if z_bottom is not None and z_top is not None and z_top <= z_bottom:
            if self.render_mode not in {"outline", "ghost", "skip"}:
                raise ValueError("solid/void scene objects require z_top_m > z_bottom_m")
        if self.z_status == "unresolved" and (z_bottom is not None or z_top is not None):
            raise ValueError("unresolved z_status requires null z values")
        if self.display_clip is not None:
            clip_bottom = _finite_number(
                self.display_clip.get("z_bottom_m"), field_name="display_clip.z_bottom_m"
            )
            clip_top = _finite_number(
                self.display_clip.get("z_top_m"), field_name="display_clip.z_top_m"
            )
            if clip_bottom is None or clip_top is None or clip_top <= clip_bottom:
                raise ValueError("display_clip requires an increasing numeric z range")
            if not str(self.display_clip.get("basis") or "").strip():
                raise ValueError("display_clip.basis must be explicit")
            if z_bottom is not None and clip_bottom < z_bottom - 1e-9:
                raise ValueError("display_clip may not extend below source z_bottom_m")
            if z_top is not None and clip_top > z_top + 1e-9:
                raise ValueError("display_clip may not extend above source z_top_m")
        cleaned_conflicts: list[Mapping[str, Any]] = []
        for conflict in self.conflicts:
            if not isinstance(conflict, Mapping):
                raise ValueError("conflict records must be mappings")
            if not str(conflict.get("field") or "").strip():
                raise ValueError("conflict.field must be explicit")
            if conflict.get("status") != "conflict":
                raise ValueError("conflict.status must equal conflict")
            conflict_evidence = _clean_evidence_refs(conflict.get("evidence_refs") or ())
            if not conflict_evidence:
                raise ValueError("conflict.evidence_refs must not be empty")
            payload = dict(conflict)
            payload["evidence_refs"] = conflict_evidence
            cleaned_conflicts.append(payload)
        candidate_ids = _clean_tokens(self.candidate_group_ids)
        building_ids = _clean_tokens(self.building_object_ids)
        missing_fields = set(_clean_tokens(self.missing_fields))
        effective_status = self.status
        if self.render_mode in {"solid", "void"}:
            if not candidate_ids:
                missing_fields.add("candidate_group_ids")
            if not building_ids:
                missing_fields.add("building_object_ids")
            trace_missing = int(not candidate_ids) + int(not building_ids)
            if trace_missing:
                effective_status = "unresolved" if trace_missing == 2 else "degraded"
        object.__setattr__(self, "candidate_group_ids", candidate_ids)
        object.__setattr__(self, "building_object_ids", building_ids)
        object.__setattr__(self, "storey_refs", _clean_tokens(self.storey_refs))
        object.__setattr__(self, "evidence_refs", _clean_evidence_refs(self.evidence_refs))
        object.__setattr__(self, "missing_fields", tuple(sorted(missing_fields)))
        object.__setattr__(self, "status", effective_status)
        object.__setattr__(self, "geometry", _freeze_json(self.geometry))
        object.__setattr__(
            self, "conflicts", tuple(_freeze_json(item) for item in cleaned_conflicts)
        )
        object.__setattr__(self, "display_clip", _freeze_json(self.display_clip))
        object.__setattr__(self, "display", _freeze_json(self.display))
        object.__setattr__(
            self,
            "dimensions",
            tuple(sorted(self.dimensions, key=lambda item: (item.kind, item.symbol))),
        )
        object.__setattr__(self, "z_bottom_m", z_bottom)
        object.__setattr__(self, "z_top_m", z_top)

    def ids_for_namespace(self, namespace: str) -> tuple[str, ...]:
        if namespace == "solid_id":
            return (self.solid_id,)
        if namespace == "candidate_group_id":
            return self.candidate_group_ids
        if namespace == "building_object_id":
            return self.building_object_ids
        raise ValueError(f"unsupported object namespace: {namespace}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "scene_object_id": self.scene_object_id,
            "project_ref": self.project_ref,
            "discipline": self.discipline,
            "extractor_id": self.extractor_id,
            "solid_id": self.solid_id,
            "solid_type": self.solid_type,
            "candidate_group_ids": list(self.candidate_group_ids),
            "building_object_ids": list(self.building_object_ids),
            "traceability": self.traceability(),
            "storey_refs": list(self.storey_refs),
            "geometry": _json_value(self.geometry),
            "dimensions": [item.to_dict() for item in self.dimensions],
            "z_bottom_m": self.z_bottom_m,
            "z_top_m": self.z_top_m,
            "geometry_status": self.geometry_status,
            "z_status": self.z_status,
            "identity_status": self.identity_status,
            "render_mode": self.render_mode,
            "status": self.status,
            "evidence_refs": list(self.evidence_refs),
            "missing_fields": list(self.missing_fields),
            "conflicts": [_json_value(item) for item in self.conflicts],
            "display_clip": _json_value(self.display_clip),
            "display": _json_value(self.display),
        }

    def traceability(self) -> dict[str, Any]:
        solid_refs = [self.solid_id]
        candidate_refs = list(self.candidate_group_ids)
        building_refs = list(self.building_object_ids)
        return {
            "solid": {"status": "resolved", "refs": solid_refs},
            "candidate": {
                "status": "resolved" if candidate_refs else "missing",
                "refs": candidate_refs,
            },
            "building": {
                "status": "resolved" if building_refs else "missing",
                "refs": building_refs,
            },
            "complete": bool(candidate_refs and building_refs),
        }


@dataclass(frozen=True, slots=True)
class OmissionRecord:
    reason: str
    project_ref: str | None = None
    namespace: str | None = None
    object_ref: str | None = None
    scene_object_id: str | None = None
    detail: str = ""

    def __post_init__(self) -> None:
        if not str(self.reason).strip():
            raise ValueError("omission reason must not be empty")
        if self.namespace is not None and self.namespace not in OBJECT_NAMESPACES:
            raise ValueError(f"unsupported omission namespace: {self.namespace}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "project_ref": self.project_ref,
            "namespace": self.namespace,
            "object_ref": self.object_ref,
            "scene_object_id": self.scene_object_id,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class SceneBundle:
    request: SceneRequest
    scene_id: str
    content_hash: str
    objects: tuple[SceneObject, ...]
    context_objects: tuple[SceneObject, ...]
    omissions: tuple[OmissionRecord, ...]
    complete: bool

    def to_dict(self) -> dict[str, Any]:
        counts = _scene_counts(self.objects, self.context_objects, self.omissions)
        return {
            "schema_id": SCENE_SCHEMA_ID,
            "schema_version": SCENE_SCHEMA_VERSION,
            "scene_id": self.scene_id,
            "content_hash": self.content_hash,
            "complete": self.complete,
            "empty": len(self.objects) == 0,
            "request": self.request.to_dict(),
            "objects": [item.to_dict() for item in self.objects],
            "context_objects": [item.to_dict() for item in self.context_objects],
            "omissions": [item.to_dict() for item in self.omissions],
            "counts": counts,
        }


@dataclass(frozen=True, slots=True)
class ScenePackage:
    bundle: SceneBundle
    output_dir: Path
    scene_path: Path
    data_js_path: Path
    manifest_path: Path
    manifest: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "manifest", _freeze_json(self.manifest))


def build_scene(
    request: SceneRequest,
    objects: Iterable[SceneObject],
    *,
    context_objects: Iterable[SceneObject] = (),
    storey_orders: Mapping[str, Sequence[str]] | None = None,
    storey_z_ranges: Mapping[str, Mapping[str, tuple[float, float]]] | None = None,
    inherited_omissions: Iterable[OmissionRecord] = (),
) -> SceneBundle:
    """Filter already-adapted objects and freeze a deterministic scene."""

    all_objects = tuple(sorted(objects, key=_object_sort_key))
    omissions = list(inherited_omissions)
    eligible, filtered = _eligible_objects(
        all_objects,
        request,
        storey_orders or {},
        storey_z_ranges or {},
        omissions,
    )
    if request.is_object_scope():
        selected = _select_exact_objects(
            request=request,
            eligible=eligible,
            filtered=filtered,
            project_objects=tuple(
                item for item in all_objects if item.project_ref in request.project_refs
            ),
            omissions=omissions,
        )
    else:
        selected = eligible
        _record_empty_scope_omissions(
            request=request,
            all_objects=all_objects,
            selected=selected,
            omissions=omissions,
        )
    selected_ids = {item.scene_object_id for item in selected}
    context = tuple(
        sorted(
            (
                item
                for item in context_objects
                if item.project_ref in request.project_refs
                and item.scene_object_id not in selected_ids
            ),
            key=_object_sort_key,
        )
    )
    ordered_omissions = tuple(sorted(omissions, key=_omission_sort_key))
    payload = {
        "schema_id": SCENE_SCHEMA_ID,
        "schema_version": SCENE_SCHEMA_VERSION,
        "request": request.to_dict(),
        "objects": [item.to_dict() for item in selected],
        "context_objects": [item.to_dict() for item in context],
        "omissions": [item.to_dict() for item in ordered_omissions],
    }
    digest = hashlib.sha256(_canonical_bytes(payload)).hexdigest()
    return SceneBundle(
        request=request,
        scene_id=f"scene:{digest[:24]}",
        content_hash=digest,
        objects=tuple(selected),
        context_objects=context,
        omissions=ordered_omissions,
        complete=not ordered_omissions,
    )


def write_scene_package(
    bundle: SceneBundle,
    shower_root: str | Path,
    *,
    input_stamps: Mapping[str, Any] | None = None,
    generated_at: str | None = None,
) -> ScenePackage:
    """Write one immutable scene folder without deleting sibling scenes."""

    root = Path(shower_root)
    destination = root / "scenes" / bundle.scene_id.replace(":", "-")
    scene_path = destination / "scene.json"
    data_js_path = destination / "scene.data.js"
    manifest_path = destination / "manifest.json"
    scene_payload = bundle.to_dict()
    inputs_payload = _json_value(input_stamps or {})
    existing = _reuse_existing_scene(
        bundle=bundle,
        destination=destination,
        scene_path=scene_path,
        data_js_path=data_js_path,
        manifest_path=manifest_path,
        scene_payload=scene_payload,
        inputs_payload=inputs_payload,
    )
    if existing is not None:
        return existing
    destination.mkdir(parents=True, exist_ok=True)
    _write_text_atomic(
        scene_path,
        json.dumps(scene_payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    _write_text_atomic(
        data_js_path,
        "window.CDM_IR_3D_SCENE = "
        + json.dumps(scene_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + ";\n",
    )
    manifest = {
        "schema_id": MANIFEST_SCHEMA_ID,
        "schema_version": SCENE_SCHEMA_VERSION,
        "scene_id": bundle.scene_id,
        "content_hash": bundle.content_hash,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "complete": bundle.complete,
        "empty": bool(scene_payload.get("empty")),
        "scope": bundle.request.scope,
        "scope_kind": bundle.request.scope_kind,
        "disciplines": list(bundle.request.disciplines),
        "storey_refs": list(bundle.request.storey_refs()),
        "request": bundle.request.to_dict(),
        "counts": scene_payload["counts"],
        "inputs": inputs_payload,
        "files": {
            "scene": scene_path.name,
            "data_js": data_js_path.name,
            "manifest": manifest_path.name,
        },
        "omissions": [item.to_dict() for item in bundle.omissions],
    }
    _write_text_atomic(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    )
    return ScenePackage(
        bundle=bundle,
        output_dir=destination,
        scene_path=scene_path,
        data_js_path=data_js_path,
        manifest_path=manifest_path,
        manifest=manifest,
    )


def write_scene_to_outputs(
    bundle: SceneBundle,
    outputs_root: str | Path,
    **kwargs: Any,
) -> ScenePackage:
    """Compatibility helper: preserve the existing ``shower_3d_dir`` contract."""

    return write_scene_package(bundle, shower_3d_dir(outputs_root), **kwargs)


def _eligible_objects(
    objects: Sequence[SceneObject],
    request: SceneRequest,
    storey_orders: Mapping[str, Sequence[str]],
    storey_z_ranges: Mapping[str, Mapping[str, tuple[float, float]]],
    omissions: list[OmissionRecord],
) -> tuple[tuple[SceneObject, ...], tuple[SceneObject, ...]]:
    eligible: list[SceneObject] = []
    filtered: list[SceneObject] = []
    ranges = _resolve_storey_ranges(request, storey_orders, omissions)
    dropped_discipline = False
    dropped_storey = False
    for item in objects:
        keep = item.project_ref in request.project_refs
        if keep and request.disciplines and item.discipline not in request.disciplines:
            dropped_discipline = True
            keep = False
        keep = keep and (
            not request.extractor_ids or item.extractor_id in request.extractor_ids
        )
        if keep and ranges is not None:
            accepted = ranges.accepted.get(item.project_ref, set())
            keep = bool(set(item.storey_refs) & accepted)
            if not keep and _display_clip_overlaps_storeys(
                item, ranges.requested, storey_z_ranges
            ):
                keep = True
            if not keep:
                dropped_storey = True
                if item.project_ref in request.project_refs and not item.storey_refs:
                    clip = _finite_display_clip(item)
                    if clip is None:
                        omissions.append(
                            OmissionRecord(
                                reason="storey_unresolved",
                                project_ref=item.project_ref,
                                scene_object_id=item.scene_object_id,
                                detail="storey range requested but object has no exact storey_ref",
                            )
                        )
        (eligible if keep else filtered).append(item)
    if dropped_discipline:
        omissions.append(
            OmissionRecord(
                reason="filtered_by_discipline",
                detail="adapted objects excluded by discipline facet",
            )
        )
    if dropped_storey:
        omissions.append(
            OmissionRecord(
                reason="filtered_by_storey",
                detail="adapted objects excluded by storey or display_clip overlap",
            )
        )
    return tuple(eligible), tuple(filtered)


@dataclass(frozen=True, slots=True)
class _StoreyFilter:
    accepted: Mapping[str, set[str]]
    requested: frozenset[str]


def _resolve_storey_ranges(
    request: SceneRequest,
    storey_orders: Mapping[str, Sequence[str]],
    omissions: list[OmissionRecord],
) -> _StoreyFilter | None:
    if not request.storey_from_ref or not request.storey_to_ref:
        return None
    registered: list[str] = []
    seen: set[str] = set()
    for project_ref in request.project_refs:
        for item in storey_orders.get(project_ref, ()):
            token = str(item)
            if token and token not in seen:
                seen.add(token)
                registered.append(token)
        order = tuple(str(item) for item in storey_orders.get(project_ref, ()))
        if order and len(set(order)) != len(order):
            raise ValueError(f"duplicate storey refs in project {project_ref}")
    endpoints = (request.storey_from_ref, request.storey_to_ref)
    if any(item not in seen for item in endpoints):
        omissions.append(
            OmissionRecord(
                reason="storey_absent",
                detail=(
                    "requested storey is not in any project vertical_system: "
                    f"{request.storey_from_ref}..{request.storey_to_ref}"
                ),
            )
        )
    accepted: dict[str, set[str]] = {}
    requested: set[str] = set()
    single = request.storey_from_ref == request.storey_to_ref
    for project_ref in request.project_refs:
        order = tuple(str(item) for item in storey_orders.get(project_ref, ()))
        if single:
            accepted[project_ref] = {request.storey_from_ref}
            requested.add(request.storey_from_ref)
            continue
        if not order:
            accepted[project_ref] = set()
            continue
        try:
            start = order.index(request.storey_from_ref)
            end = order.index(request.storey_to_ref)
        except ValueError:
            accepted[project_ref] = set()
            continue
        if start > end:
            raise ValueError(f"reversed storey range for project {project_ref}")
        slice_refs = set(order[start : end + 1])
        accepted[project_ref] = slice_refs
        requested.update(slice_refs)
    if not requested:
        requested.update(endpoints)
    return _StoreyFilter(accepted=accepted, requested=frozenset(requested))


def _finite_display_clip(item: SceneObject) -> tuple[float, float] | None:
    clip = item.display_clip
    if not isinstance(clip, Mapping):
        return None
    try:
        low = _finite_number(clip.get("z_bottom_m"), field_name="display_clip.z_bottom_m")
        high = _finite_number(clip.get("z_top_m"), field_name="display_clip.z_top_m")
    except ValueError:
        return None
    if low is None or high is None or high <= low:
        return None
    return (low, high)


def _display_clip_overlaps_storeys(
    item: SceneObject,
    requested: frozenset[str],
    storey_z_ranges: Mapping[str, Mapping[str, tuple[float, float]]],
) -> bool:
    clip = _finite_display_clip(item)
    if clip is None or not requested:
        return False
    lo1, hi1 = clip
    ranges: list[tuple[float, float]] = []
    project_ranges = storey_z_ranges.get(item.project_ref, {})
    for storey_ref in requested:
        found = project_ranges.get(storey_ref)
        if found is None:
            for other in storey_z_ranges.values():
                if storey_ref in other:
                    found = other[storey_ref]
                    break
        if found is not None:
            ranges.append(found)
    if not ranges:
        return False
    lo2 = min(item[0] for item in ranges)
    hi2 = max(item[1] for item in ranges)
    return max(lo1, lo2) < min(hi1, hi2)


def _record_empty_scope_omissions(
    *,
    request: SceneRequest,
    all_objects: Sequence[SceneObject],
    selected: Sequence[SceneObject],
    omissions: list[OmissionRecord],
) -> None:
    in_projects = tuple(
        item for item in all_objects if item.project_ref in request.project_refs
    )
    present = {item.discipline for item in in_projects}
    for discipline in request.disciplines:
        if discipline not in present:
            omissions.append(
                OmissionRecord(
                    reason="discipline_empty",
                    detail=f"no adapted objects for discipline {discipline}",
                )
            )
    if selected:
        return
    omissions.append(
        OmissionRecord(
            reason="scope_empty",
            detail=f"scope {request.scope} resolved to zero objects",
        )
    )


def _scene_counts(
    objects: Sequence[SceneObject],
    context_objects: Sequence[SceneObject],
    omissions: Sequence[OmissionRecord],
) -> dict[str, Any]:
    by_type = {name: 0 for name in KNOWN_SOLID_TYPES}
    for item in objects:
        by_type[item.solid_type] = by_type.get(item.solid_type, 0) + 1
    return {
        "objects": len(objects),
        "context_objects": len(context_objects),
        "omissions": len(omissions),
        "by_solid_type": dict(sorted(by_type.items())),
    }


def _select_exact_objects(
    *,
    request: SceneRequest,
    eligible: Sequence[SceneObject],
    filtered: Sequence[SceneObject],
    project_objects: Sequence[SceneObject],
    omissions: list[OmissionRecord],
) -> tuple[SceneObject, ...]:
    selected: dict[str, SceneObject] = {}
    eligible_index = _object_index(eligible)
    project_index = _object_index(project_objects)
    for namespace, value in request.requested_object_refs():
        matches = eligible_index.get((namespace, value), ())
        if len(matches) == 1:
            selected[matches[0].scene_object_id] = matches[0]
            continue
        if len(matches) > 1:
            # Building-model bindings legitimately split one building object
            # (e.g. a column run) into one solid per storey; every segment
            # carries the same exact building_object_id, so selecting them all
            # is still exact-ID equality, not nearest-match guessing.  The same
            # id on objects from different projects/extractors/solid types is a
            # namespace collision and stays ambiguous, as do duplicate solid or
            # candidate ids, which must always be 1:1.
            if namespace == "building_object_id" and _segments_of_one_building_object(
                matches
            ):
                for item in matches:
                    selected[item.scene_object_id] = item
                continue
            omissions.append(
                OmissionRecord(
                    reason="object_ref_ambiguous",
                    namespace=namespace,
                    object_ref=value,
                    detail=f"exact ref matched {len(matches)} eligible objects",
                )
            )
            continue
        outside = project_index.get((namespace, value), ())
        reason = "object_filtered_out" if outside else "object_not_found"
        omissions.append(
            OmissionRecord(
                reason=reason,
                namespace=namespace,
                object_ref=value,
                detail=(
                    "exact object exists but is outside discipline/extractor/storey filters"
                    if outside
                    else "no exact object id match"
                ),
            )
        )
    return tuple(sorted(selected.values(), key=_object_sort_key))


def _segments_of_one_building_object(matches: Sequence[SceneObject]) -> bool:
    """True when every match is a per-storey segment of one bound object.

    Segments agree on project, discipline, extractor, and solid type; anything
    mixed signals colliding ids and must stay ambiguous.
    """

    keys = {
        (item.project_ref, item.discipline, item.extractor_id, item.solid_type)
        for item in matches
    }
    return len(keys) == 1


def _object_index(
    objects: Sequence[SceneObject],
) -> dict[tuple[str, str], tuple[SceneObject, ...]]:
    found: dict[tuple[str, str], list[SceneObject]] = {}
    for item in objects:
        for namespace in OBJECT_NAMESPACES:
            for value in item.ids_for_namespace(namespace):
                found.setdefault((namespace, value), []).append(item)
    return {key: tuple(value) for key, value in found.items()}


def _object_sort_key(item: SceneObject) -> tuple[str, ...]:
    return (
        item.project_ref,
        item.discipline,
        item.extractor_id,
        item.solid_type,
        item.solid_id,
        item.scene_object_id,
    )


def _omission_sort_key(item: OmissionRecord) -> tuple[str, ...]:
    return (
        item.project_ref or "",
        item.namespace or "",
        item.object_ref or "",
        item.scene_object_id or "",
        item.reason,
        item.detail,
    )


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        _json_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, (str, bool, int)) or value is None:
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("scene payload contains non-finite float")
        return value
    raise TypeError(f"scene payload is not JSON serializable: {type(value).__name__}")


def _freeze_json(value: Any) -> Any:
    """Deep-freeze JSON-shaped state so content hashes cannot drift later."""

    if isinstance(value, Mapping):
        return MappingProxyType(
            {
                str(key): _freeze_json(item)
                for key, item in sorted(value.items(), key=lambda kv: str(kv[0]))
            }
        )
    if isinstance(value, (tuple, list)):
        return tuple(_freeze_json(item) for item in value)
    if isinstance(value, (str, bool, int)) or value is None:
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("scene payload contains non-finite float")
        return value
    raise TypeError(f"scene payload is not JSON serializable: {type(value).__name__}")


def _reuse_existing_scene(
    *,
    bundle: SceneBundle,
    destination: Path,
    scene_path: Path,
    data_js_path: Path,
    manifest_path: Path,
    scene_payload: Mapping[str, Any],
    inputs_payload: Mapping[str, Any],
) -> ScenePackage | None:
    required = (scene_path, data_js_path, manifest_path)
    present = tuple(path.is_file() for path in required)
    if not any(present):
        return None
    if not all(present):
        raise ValueError(f"existing scene package is incomplete: {destination}")
    try:
        existing_scene = json.loads(scene_path.read_text(encoding="utf-8"))
        existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"existing scene package is unreadable: {destination}") from error
    if not isinstance(existing_scene, Mapping) or not isinstance(existing_manifest, Mapping):
        raise ValueError(f"existing scene package has invalid JSON roots: {destination}")
    if existing_scene.get("scene_id") != bundle.scene_id:
        raise ValueError(f"existing scene_id mismatch: {destination}")
    if existing_scene.get("content_hash") != bundle.content_hash:
        raise ValueError(f"existing scene content hash mismatch: {destination}")
    if _json_value(existing_scene) != _json_value(scene_payload):
        raise ValueError(f"existing scene payload differs for the same scene_id: {destination}")
    if _json_value(existing_manifest.get("inputs") or {}) != _json_value(inputs_payload):
        raise ValueError(f"existing scene input fingerprint mismatch: {destination}")
    expected_js = (
        "window.CDM_IR_3D_SCENE = "
        + json.dumps(
            scene_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + ";\n"
    )
    try:
        existing_js = data_js_path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"existing scene data JS is unreadable: {data_js_path}") from error
    if existing_js != expected_js:
        raise ValueError(f"existing scene data JS differs: {data_js_path}")
    return ScenePackage(
        bundle=bundle,
        output_dir=destination,
        scene_path=scene_path,
        data_js_path=data_js_path,
        manifest_path=manifest_path,
        manifest=existing_manifest,
    )


def _write_text_atomic(path: Path, content: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


__all__ = [
    "DIMENSION_STATUSES",
    "DISCIPLINES",
    "DimensionRecord",
    "KNOWN_SOLID_TYPES",
    "MANIFEST_SCHEMA_ID",
    "OBJECT_STATUSES",
    "OBJECT_NAMESPACES",
    "OmissionRecord",
    "RENDER_MODES",
    "SCENE_SCHEMA_ID",
    "SCENE_SCHEMA_VERSION",
    "SCOPE_KIND_ORDER",
    "SCOPES",
    "SceneBundle",
    "SceneObject",
    "ScenePackage",
    "SceneRequest",
    "build_scene",
    "write_scene_package",
    "write_scene_to_outputs",
]
