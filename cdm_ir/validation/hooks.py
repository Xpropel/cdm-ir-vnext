"""Registered deterministic domain validators; LLM opinions are never proofs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol


@dataclass(frozen=True, slots=True)
class HookOutcome:
    passed: bool
    reason_code: str
    message: str
    details: Mapping[str, Any]


class ValidatorHook(Protocol):
    validator_id: str
    version: str

    def validate(self, context: Any) -> HookOutcome: ...


def _identity_properties(context: Any) -> list[str]:
    policies = {item.name: item for item in context.action.allowed_properties}
    return [
        item.property_name for item in context.assembly.properties
        if item.property_name in policies
        and policies[item.property_name].semantic_role == "identity"
    ]


class OpeningIdentityValidator:
    validator_id = "opening_identity"
    version = "1.0.0"

    def validate(self, context: Any) -> HookOutcome:
        object_type = context.assembly.object_type.casefold()
        if not any(token in object_type for token in ("opening", "door", "window")):
            return HookOutcome(True, "not_applicable", "object is not an opening", {})
        identities = _identity_properties(context)
        failures = []
        if not identities:
            failures.append("identity_property_absent")
        if not context.assembly.geometry_fact_refs:
            failures.append("opening_geometry_absent")
        return HookOutcome(
            not failures,
            "opening_identity_valid" if not failures else "opening_identity_invalid",
            "opening identity and geometry are closed" if not failures
            else "opening lacks identity or geometry evidence",
            {"identity_properties": identities, "failures": failures},
        )


class MemberIdentityValidator:
    validator_id = "member_identity"
    version = "1.0.0"

    def validate(self, context: Any) -> HookOutcome:
        object_type = context.assembly.object_type.casefold()
        if not any(
            token in object_type for token in ("column", "beam", "member", "wall", "slab")
        ):
            return HookOutcome(True, "not_applicable", "object is not a building member", {})
        identities = _identity_properties(context)
        failures = []
        if not identities:
            failures.append("identity_property_absent")
        if not context.assembly.geometry_fact_refs:
            failures.append("member_geometry_absent")
        return HookOutcome(
            not failures,
            "member_identity_valid" if not failures else "member_identity_invalid",
            "member identity and geometry are closed" if not failures
            else "member lacks identity or geometry evidence",
            {"identity_properties": identities, "failures": failures},
        )


class GeometryValidator:
    validator_id = "geometry"
    version = "1.0.0"

    def validate(self, context: Any) -> HookOutcome:
        ground = {item.to_record()["record_id"]: item for item in context.ground_records}
        invalid = []
        for reference in context.assembly.geometry_fact_refs:
            item = ground.get(reference)
            if item is None or not getattr(item, "coordinate_system_ref", None):
                invalid.append(reference)
        return HookOutcome(
            not invalid,
            "geometry_valid" if not invalid else "geometry_invalid",
            "all geometry references are coordinate-bound Ground facts" if not invalid
            else "geometry references are missing or lack a coordinate system",
            {"invalid_refs": invalid},
        )


BUILTIN_VALIDATOR_HOOKS: tuple[ValidatorHook, ...] = (
    OpeningIdentityValidator(),
    MemberIdentityValidator(),
    GeometryValidator(),
)
