"""Unique root-cause and task-readiness reports for one bound object."""

from __future__ import annotations

from typing import Any

from .models import ObjectBindingState
from .readiness import evaluate_readiness, task_slots
from .slot_contracts import SLOT_CONTRACTS


_IDENTITY_PREFIX = "identity."


def _slot_reason(state: ObjectBindingState, slot: str, fallback: str) -> str:
    resolution = state.slots.get(slot)
    if resolution is not None and resolution.reason_code:
        return resolution.reason_code
    return fallback


def root_cause(state: ObjectBindingState) -> str | None:
    """Return one reason_code explaining why the object is not parameterizable.

    Priority: reject_reason, then conflict on preview_3d slots, then ambiguous
    identity, then missing slots required for preview_3d. A reinforcement
    conflict alone does not produce a root cause when 3D slots are resolved.
    """

    if state.reject_reason:
        return state.reject_reason
    if state.element_class not in SLOT_CONTRACTS:
        return state.reject_reason or "NO_OBJECT_IDENTITY"

    preview_required = task_slots(state.element_class, "preview_3d")
    preview_unresolved = [
        slot
        for slot in preview_required
        if slot not in state.slots or not state.slots[slot].is_resolved()
    ]
    if not preview_unresolved:
        return None

    conflict_slots = sorted(
        slot
        for slot in preview_unresolved
        if state.slots.get(slot) is not None and state.slots[slot].status == "conflict"
    )
    if conflict_slots:
        return _slot_reason(state, conflict_slots[0], "SEMANTIC_EVIDENCE_CONFLICT")

    identity_ambiguous = sorted(
        slot
        for slot, resolution in state.slots.items()
        if slot.startswith(_IDENTITY_PREFIX) and resolution.status == "ambiguous"
    )
    if identity_ambiguous:
        return _slot_reason(
            state, identity_ambiguous[0], "INSTANCE_TYPE_NOT_IDENTIFIED"
        )

    missing_slots = sorted(preview_unresolved)
    if missing_slots:
        return _slot_reason(state, missing_slots[0], "NO_OBJECT_IDENTITY")
    return None


def readiness_report(state: ObjectBindingState) -> dict[str, Any]:
    """Combine object identity, unique root cause, and per-task readiness."""

    readiness = (
        evaluate_readiness(state.element_class, state.slots)
        if state.element_class in SLOT_CONTRACTS
        else {}
    )
    return {
        "object_ref": state.object_ref,
        "element_class": state.element_class,
        "lifecycle": state.lifecycle,
        "type_candidates": list(state.type_candidates),
        "reject_reason": state.reject_reason,
        "root_cause": root_cause(state),
        "readiness": readiness,
        "parameterizable": readiness.get("preview_3d", {}).get("ready", False)
        and state.reject_reason is None,
    }
