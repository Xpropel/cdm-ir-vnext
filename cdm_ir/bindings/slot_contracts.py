"""Per-class slot contracts for the binding kernel.

Contracts follow the advisor lists for beam, column, pile, and pile_cap.
This module does not invent slab or other member types.
"""

from __future__ import annotations

from .models import SlotResolution


SLOT_CONTRACTS: dict[str, tuple[str, ...]] = {
    "beam": (
        "identity.member_mark",
        "geometry.axis",
        "geometry.axis_length",
        "profile.width",
        "profile.height",
        "vertical.top_elevation",
        "vertical.bottom_elevation",
        "scope.level_range",
        "material.concrete_grade",
        "reinforcement.longitudinal",
        "reinforcement.stirrup",
    ),
    "column": (
        "identity.member_mark",
        "location.grid_u",
        "location.grid_v",
        "location.offset",
        "profile.width",
        "profile.depth",
        "vertical.bottom_level",
        "vertical.top_level",
        "material.concrete_grade",
        "reinforcement.longitudinal",
        "reinforcement.stirrup",
    ),
    "pile": (
        "identity.pile_mark",
        "location.plan_center",
        "profile.section",
        "vertical.head_elevation",
        "vertical.length",
        "vertical.toe_elevation",
        "material.concrete_grade",
    ),
    "pile_cap": (
        "identity.pile_cap_mark",
        "geometry.boundary",
        "geometry.shape_kind",
        "vertical.top_elevation",
        "vertical.thickness",
        "vertical.bottom_elevation",
        "material.concrete_grade",
    ),
}


def required_slots(element_class: str) -> tuple[str, ...]:
    """Return the advisor slot contract for one element class."""

    try:
        return SLOT_CONTRACTS[element_class]
    except KeyError as exc:
        raise KeyError(f"no slot contract for element_class={element_class!r}") from exc


def empty_slots(
    element_class: str,
    *,
    reason_code: str | None = "NO_OBJECT_IDENTITY",
) -> dict[str, SlotResolution]:
    """Return every contract slot in the missing state."""

    return {
        slot: SlotResolution(slot=slot, status="missing", reason_code=reason_code)
        for slot in required_slots(element_class)
    }
