"""Binding-kernel value objects: slots, edges, and object state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


SLOT_STATUSES = (
    "resolved_direct",
    "resolved_derived",
    "resolved_invariant",
    "ambiguous",
    "conflict",
    "missing",
    "unsupported",
    "not_applicable",
)

RESOLVED_STATUSES = frozenset(
    {"resolved_direct", "resolved_derived", "resolved_invariant"}
)

REASON_CODES = (
    "INSTANCE_TYPE_NOT_IDENTIFIED",
    "UNLABELED_MEMBER_NO_PROFILE",
    "NEAREST_NEIGHBOR_AMBIGUOUS",
    "GROUP_ANNOTATION_UNBOUND",
    "DUPLICATE_REPRESENTATION",
    "DETAIL_ONLY",
    "FRAME_LIKE_GEOMETRY",
    "NO_OBJECT_IDENTITY",
    "OUTSIDE_PRIMARY_VIEW",
    "SEMANTIC_EVIDENCE_CONFLICT",
    "FALSE_POSITIVE_GEOMETRY",
    "INVARIANT_PROPAGATED",
    "HARD_CONSTRAINT_VIOLATION",
    "CLOSED_SET_UNKNOWN",
)

LIFECYCLE_STATES = (
    "detected_candidate",
    "grounded_candidate",
    "identified_instance",
    "resolved_instance",
    "parameterizable_instance",
    "verified_instance",
)

ELEMENT_CLASSES = ("beam", "column", "pile", "pile_cap", "slab")


def is_resolved_status(status: str) -> bool:
    """Return True when a slot status is one of the resolved_* values."""

    return status in RESOLVED_STATUSES


@dataclass(frozen=True, slots=True)
class SlotValue:
    """One candidate value that may occupy a slot."""

    value: Any
    type_ref: str | None = None
    evidence_refs: tuple[str, ...] = ()
    derivation: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_refs", tuple(self.evidence_refs))

    def to_record(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "type_ref": self.type_ref,
            "evidence_refs": list(self.evidence_refs),
            "derivation": self.derivation,
        }


@dataclass(frozen=True, slots=True)
class SlotResolution:
    """Resolution state for one contract slot on one object."""

    slot: str
    status: str
    value: Any = None
    alternatives: tuple[SlotValue, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    reason_code: str | None = None
    derivation: str | None = None

    def __post_init__(self) -> None:
        if self.status not in SLOT_STATUSES:
            raise ValueError(f"unknown slot status: {self.status!r}")
        object.__setattr__(self, "alternatives", tuple(self.alternatives))
        object.__setattr__(self, "evidence_refs", tuple(self.evidence_refs))

    def is_resolved(self) -> bool:
        return is_resolved_status(self.status)

    def to_record(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "status": self.status,
            "value": self.value,
            "alternatives": [item.to_record() for item in self.alternatives],
            "evidence_refs": list(self.evidence_refs),
            "reason_code": self.reason_code,
            "derivation": self.derivation,
        }


@dataclass(frozen=True, slots=True)
class BindingEdge:
    """A scored candidate edge from geometry to an annotation or table row."""

    edge_id: str
    left_ref: str
    right_ref: str
    slot: str
    cost: float
    features: Mapping[str, Any]
    hard_ok: bool
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_refs", tuple(self.evidence_refs))


@dataclass(frozen=True, slots=True)
class ObjectBindingState:
    """Per-object binding snapshot consumed by readiness and diagnostics."""

    object_ref: str
    element_class: str
    lifecycle: str
    slots: Mapping[str, SlotResolution]
    type_candidates: tuple[str, ...] = ()
    reject_reason: str | None = None

    def __post_init__(self) -> None:
        if self.element_class not in ELEMENT_CLASSES:
            raise ValueError(f"unknown element_class: {self.element_class!r}")
        if self.lifecycle not in LIFECYCLE_STATES:
            raise ValueError(f"unknown lifecycle: {self.lifecycle!r}")
        object.__setattr__(self, "type_candidates", tuple(self.type_candidates))
        object.__setattr__(self, "slots", dict(self.slots))
