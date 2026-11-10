"""2D/3D readiness descriptors; rendering remains a deterministic adapter concern."""

from __future__ import annotations

import math
from dataclasses import dataclass
from numbers import Real
from typing import Any, Mapping, Protocol

from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel.contracts import RecordStatus
from cdm_ir.ledger.models import GeometryBinding

from .models import ViewDescriptor
from .service import ViewService


SUPPORTED_GEOMETRY_UNITS = frozenset(
    ("mm", "cm", "m", "in", "inch", "inches", "ft", "feet")
)


class DeterministicPreviewAdapter(Protocol):
    def render(self, descriptor: ViewDescriptor) -> object:
        """Render references already approved by the View layer; never infer geometry."""


@dataclass(frozen=True, slots=True)
class _GeometryAssessment:
    fact_ref: str
    binding_ref: str
    role: str
    usable: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_ref": self.fact_ref,
            "binding_ref": self.binding_ref,
            "role": self.role,
            "usable": self.usable,
            "reasons": list(self.reasons),
        }


class DescriptorService:
    def __init__(self, view_service: ViewService) -> None:
        self.view_service = view_service

    def describe_2d(self, stable_key: str) -> ViewDescriptor:
        obj, bindings, assessments = self._sources(stable_key)
        usable = tuple(item for item in assessments if item.usable)
        reasons = () if usable else self._failure_reasons(
            assessments, default="missing_ground_geometry"
        )
        return ViewDescriptor(
            dimension="2d", readiness="ready" if usable else "blocked",
            object_revision_ref=obj.object_revision_ref,
            geometry_binding_refs=tuple(self._ref(item) for item in bindings),
            ground_geometry_refs=tuple(item.fact_ref for item in assessments),
            reason_codes=reasons,
            readiness_evidence=tuple(item.to_dict() for item in assessments),
            metadata={"inference_used": False},
        )

    def describe_3d(self, stable_key: str) -> ViewDescriptor:
        obj, bindings, assessments = self._sources(stable_key)
        outline = tuple(
            item for item in assessments if item.role == "outline" and item.usable
        )
        vertical = tuple(
            item for item in assessments if item.role == "vertical" and item.usable
        )
        binding_refs = tuple(self._ref(item) for item in bindings)
        common = {
            "object_revision_ref": obj.object_revision_ref,
            "geometry_binding_refs": binding_refs,
            "ground_geometry_refs": tuple(item.fact_ref for item in assessments),
            "readiness_evidence": tuple(item.to_dict() for item in assessments),
        }
        if not outline:
            reasons = self._failure_reasons(
                tuple(item for item in assessments if item.role == "outline"),
                default="missing_outline_geometry",
            )
            return ViewDescriptor(
                dimension="3d", readiness="blocked", reason_codes=reasons,
                metadata={"inference_used": False}, **common,
            )
        if not vertical:
            reasons = self._failure_reasons(
                tuple(item for item in assessments if item.role == "vertical"),
                default="missing_vertical_geometry",
            )
            return ViewDescriptor(
                dimension="3d", readiness="ghost", reason_codes=reasons,
                metadata={"render_mode": "footprint_only", "inference_used": False},
                **common,
            )
        return ViewDescriptor(
            dimension="3d", readiness="ready", reason_codes=(),
            metadata={"inference_used": False}, **common,
        )

    def _sources(self, stable_key: str):
        obj = self.view_service.get_object(stable_key)
        canonical = self.view_service.canonical_record(obj.object_revision_ref)
        all_bindings = tuple(
            item for item in self.view_service.ledger_store.iter_records()
            if isinstance(item, GeometryBinding)
        )
        latest_bindings = self._latest_by_key(tuple(
            item for item in all_bindings if item.status is RecordStatus.COMMITTED
        ))
        referenced = set(obj.geometry_binding_refs)
        bindings = tuple(
            item for item in all_bindings if self._ref(item) in referenced
        )
        ground_records = tuple(
            self.view_service.ground_store.iter_records()
        ) if self.view_service.ground_store is not None else ()
        latest_ground = self._latest_by_key(
            tuple(item for item in ground_records if isinstance(item, GroundFact))
        )
        ground_by_ref = {
            self._ref(item): item for item in ground_records if isinstance(item, GroundFact)
        }
        assessments: list[_GeometryAssessment] = []
        found_binding_refs = {self._ref(item) for item in bindings}
        for missing in sorted(referenced - found_binding_refs):
            assessments.append(_GeometryAssessment(
                fact_ref="", binding_ref=missing, role="unknown", usable=False,
                reasons=("missing_geometry_binding",),
            ))
        for binding in bindings:
            binding_ref = self._ref(binding)
            binding_reasons = []
            if binding.subject_ref != obj.stable_key:
                binding_reasons.append("binding_subject_mismatch")
            if binding.commit_receipt_ref != canonical.commit_receipt_ref:
                binding_reasons.append("binding_receipt_mismatch")
            if binding.status is not RecordStatus.COMMITTED:
                binding_reasons.append("binding_not_committed")
            if latest_bindings[binding.stable_key].revision != binding.revision:
                binding_reasons.append("stale_geometry_binding_revision")
            for fact_ref in binding.geometry_fact_refs:
                fact = ground_by_ref.get(fact_ref)
                if fact is None:
                    assessments.append(_GeometryAssessment(
                        fact_ref=fact_ref, binding_ref=binding_ref, role="unknown",
                        usable=False,
                        reasons=tuple(binding_reasons + ["missing_ground_geometry"]),
                    ))
                    continue
                reasons = list(binding_reasons)
                reasons.extend(self._fact_failures(
                    fact, binding, latest_ground[fact.stable_key]
                ))
                assessments.append(_GeometryAssessment(
                    fact_ref=fact_ref, binding_ref=binding_ref,
                    role=self._role(fact), usable=not reasons,
                    reasons=tuple(sorted(set(reasons))),
                ))
        return obj, bindings, tuple(assessments)

    @classmethod
    def _fact_failures(
        cls, fact: GroundFact, binding: GeometryBinding, latest: GroundFact
    ) -> tuple[str, ...]:
        failures = []
        if fact.status is not RecordStatus.OBSERVED:
            failures.append("ground_geometry_not_observed")
        if latest.revision != fact.revision:
            failures.append("stale_ground_geometry_revision")
        if not fact.coordinate_system_ref or fact.coordinate_system_ref.casefold() in {
            "unknown", "unresolved", "none",
        }:
            failures.append("missing_coordinate_system")
        elif binding.coordinate_system_ref != fact.coordinate_system_ref:
            failures.append("coordinate_system_mismatch")
        if not fact.unit or fact.unit.casefold() in {
            "unknown", "unresolved", "unitless", "none",
        }:
            failures.append("missing_or_unresolved_unit")
        elif fact.unit.casefold() not in SUPPORTED_GEOMETRY_UNITS:
            failures.append("unsupported_geometry_unit")
        value = fact.value
        if not isinstance(value, Mapping) or not value:
            failures.append("invalid_geometry_content")
            return tuple(failures)
        availability = str(
            value.get("availability", value.get("status", "available"))
        ).casefold()
        if value.get("available") is False or availability in {
            "unavailable", "invalid", "rejected", "missing", "stub", "unknown",
        }:
            failures.append("ground_geometry_unavailable")
        role = cls._role(fact)
        if role == "outline" and not cls._valid_outline(value):
            failures.append("invalid_outline_content")
        elif role == "vertical" and not cls._valid_vertical(value):
            failures.append("invalid_vertical_content")
        elif role == "planar" and not cls._valid_planar(value):
            failures.append("invalid_planar_content")
        elif role == "unknown":
            failures.append("unsupported_geometry_role")
        return tuple(failures)

    @staticmethod
    def _valid_outline(value: Mapping[str, Any]) -> bool:
        vertices = value.get("vertices")
        handles = value.get("entity_handles")
        has_shape = (
            isinstance(vertices, (list, tuple)) and len(vertices) >= 3
        ) or (
            isinstance(handles, (list, tuple)) and len(handles) >= 3
        )
        if bool(value.get("closed")) and has_shape:
            return True
        # bbox=[min_x, min_y, max_x, max_y] from the compiler's measured CAD
        # extents is a deterministic closed rectangle outline — surveyed
        # geometry, not inference. building-model import facts carry only
        # this form (no closed/vertices keys), so accept it as an outline.
        return _valid_bbox_outline(value.get("bbox"))

    @staticmethod
    def _valid_vertical(value: Mapping[str, Any]) -> bool:
        lower, upper = value.get("z_min"), value.get("z_max")
        return (
            _is_real_number(lower)
            and _is_real_number(upper)
            and upper > lower
        )

    @staticmethod
    def _valid_planar(value: Mapping[str, Any]) -> bool:
        start, end = value.get("start"), value.get("end")
        if start is not None or end is not None:
            return (
                isinstance(start, (list, tuple))
                and isinstance(end, (list, tuple))
                and len(start) in {2, 3} and len(end) == len(start)
                and all(_is_real_number(item) for item in (*start, *end))
                and tuple(start) != tuple(end)
            )
        handles = value.get("entity_handles")
        return isinstance(handles, (list, tuple)) and bool(handles)

    @staticmethod
    def _role(fact: GroundFact) -> str:
        kind = fact.fact_kind.casefold()
        if any(token in kind for token in ("profile", "polygon", "outline", "footprint")):
            return "outline"
        if any(token in kind for token in (
            "solid_3d", "vertical_extent", "height_geometry", "extrusion",
        )):
            return "vertical"
        if any(token in kind for token in ("geometry", "entity", "line", "poly", "bbox")):
            return "planar"
        return "unknown"

    @staticmethod
    def _latest_by_key(records: tuple[Any, ...]) -> dict[str, Any]:
        latest = {}
        for item in records:
            if item.stable_key not in latest or item.revision > latest[item.stable_key].revision:
                latest[item.stable_key] = item
        return latest

    @staticmethod
    def _failure_reasons(
        assessments: tuple[_GeometryAssessment, ...], *, default: str
    ) -> tuple[str, ...]:
        reasons = {reason for item in assessments for reason in item.reasons}
        return tuple(sorted(reasons)) or (default,)

    @staticmethod
    def _ref(value: object) -> str:
        return str(value.to_record()["record_id"])


def _is_real_number(value: Any) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool)


def _valid_bbox_outline(bbox: Any) -> bool:
    """Four finite reals [min_x, min_y, max_x, max_y] with positive area."""
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return False
    if not all(_is_real_number(item) and math.isfinite(item) for item in bbox):
        return False
    min_x, min_y, max_x, max_y = (float(item) for item in bbox)
    return max_x > min_x and max_y > min_y
