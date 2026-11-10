"""Task-level readiness over resolved binding slots.

A KZ1 reinforcement conflict must not block preview_3d. A pile with only an
invariant length is not ready for 3D: profile.section, vertical.length, and
vertical.head_elevation must all be resolved_*.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .models import SlotResolution, is_resolved_status
from .slot_contracts import SLOT_CONTRACTS, required_slots


TASKS = ("preview_3d", "concrete_qto", "ifc_export", "rebar_qto")

# Family names consumed by evaluate_readiness. Concrete slot names are
# expanded per element class; pile 3D drops the derived toe elevation.
TASK_REQUIRED_SLOTS: dict[str, tuple[str, ...]] = {
    "preview_3d": ("geometry", "profile", "vertical"),
    "concrete_qto": ("geometry", "profile", "vertical"),
    "ifc_export": ("placement", "geometry", "profile"),
    "rebar_qto": ("reinforcement",),
}

_FAMILY_PREFIXES: dict[str, tuple[str, ...]] = {
    "geometry": ("geometry.",),
    "profile": ("profile.",),
    "vertical": ("vertical.",),
    "reinforcement": ("reinforcement.",),
    "identity": ("identity.",),
    "placement": ("placement.", "location."),
    "material": ("material.",),
    "scope": ("scope.",),
}

# L7 may derive toe = head - length; invariant length alone is not 3D-ready.
_TASK_EXCLUDED_SLOTS: dict[tuple[str, str], frozenset[str]] = {
    ("preview_3d", "pile"): frozenset({"vertical.toe_elevation"}),
    ("concrete_qto", "pile"): frozenset({"vertical.toe_elevation"}),
}


def _prefixes_for(families: Iterable[str]) -> tuple[str, ...]:
    prefixes: list[str] = []
    for family in families:
        prefixes.extend(_FAMILY_PREFIXES[family])
    return tuple(prefixes)


def task_slots(element_class: str, task: str) -> tuple[str, ...]:
    """Expand TASK_REQUIRED_SLOTS families into contract slot names."""

    if task not in TASK_REQUIRED_SLOTS:
        raise KeyError(f"unknown readiness task: {task!r}")
    prefixes = _prefixes_for(TASK_REQUIRED_SLOTS[task])
    excluded = _TASK_EXCLUDED_SLOTS.get((task, element_class), frozenset())
    return tuple(
        slot
        for slot in required_slots(element_class)
        if slot.startswith(prefixes) and slot not in excluded
    )


def _resolution_for(
    slots: Mapping[str, SlotResolution],
    slot: str,
) -> SlotResolution:
    current = slots.get(slot)
    if current is not None:
        return current
    return SlotResolution(slot=slot, status="missing", reason_code="NO_OBJECT_IDENTITY")


def evaluate_readiness(
    element_class: str,
    slots: Mapping[str, SlotResolution],
) -> dict[str, Any]:
    """Report ready/missing slots for preview, QTO, and IFC tasks."""

    if element_class not in SLOT_CONTRACTS:
        raise KeyError(f"no slot contract for element_class={element_class!r}")

    report: dict[str, Any] = {}
    for task in TASKS:
        required = task_slots(element_class, task)
        missing: list[str] = []
        conflict: list[str] = []
        ambiguous: list[str] = []
        for slot in required:
            resolution = _resolution_for(slots, slot)
            if resolution.is_resolved():
                continue
            missing.append(slot)
            if resolution.status == "conflict":
                conflict.append(slot)
            elif resolution.status == "ambiguous":
                ambiguous.append(slot)
        # No matching contract slots means the task cannot be satisfied.
        ready = bool(required) and not missing
        report[task] = {
            "ready": ready,
            "required_slots": list(required),
            "missing_slots": missing,
            "conflict_slots": conflict,
            "ambiguous_slots": ambiguous,
        }
    return report
