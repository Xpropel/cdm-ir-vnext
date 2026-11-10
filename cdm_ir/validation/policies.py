"""Versioned, code-owned positive property policies for canonical object types."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from cdm_ir.capabilities.models import PropertySpec
from cdm_ir.kernel.contracts import canonical_hash


@dataclass(frozen=True, slots=True)
class ObjectTypePolicy:
    object_type: str
    version: str
    properties: tuple[PropertySpec, ...]

    def __post_init__(self) -> None:
        if not self.object_type or not self.version:
            raise ValueError("ObjectTypePolicy identity and version are required")
        if self.object_type != self.object_type.strip():
            raise ValueError("ObjectTypePolicy object_type must be canonical")
        names = [item.name for item in self.properties]
        if len(names) != len(set(names)):
            raise ValueError("ObjectTypePolicy property names must be unique")

    @property
    def content_hash(self) -> str:
        return canonical_hash(self.to_dict())

    def to_dict(self) -> dict[str, object]:
        return {
            "object_type": self.object_type,
            "version": self.version,
            "properties": [item.to_dict() for item in self.properties],
        }


class ObjectTypePolicyRegistry:
    def __init__(self, policies: Iterable[ObjectTypePolicy]) -> None:
        values = tuple(policies)
        self._policies = {item.object_type: item for item in values}
        if len(self._policies) != len(values):
            raise ValueError("object type policies must be unique")

    def resolve(self, object_type: str) -> ObjectTypePolicy:
        try:
            return self._policies[object_type]
        except KeyError as exc:
            raise KeyError(f"unknown canonical object type policy: {object_type!r}") from exc

    @property
    def content_hash(self) -> str:
        return canonical_hash({
            key: self._policies[key].to_dict() for key in sorted(self._policies)
        })

    @classmethod
    def builtin(cls) -> "ObjectTypePolicyRegistry":
        evidence_id = lambda name: PropertySpec(name, "string", "identity", "evidence")
        evidence_text = lambda name: PropertySpec(name, "string", "text", "evidence")
        numeric = lambda name: PropertySpec(name, "number", "numeric", "either", unit="mm")
        compiler_id = evidence_text("compiler_object_id")
        return cls((
            ObjectTypePolicy("column", "1.0.0", (
                evidence_id("component_key"), evidence_id("mark"), numeric("width_mm"),
                numeric("depth_mm"), evidence_text("concrete_grade"), compiler_id,
                PropertySpec(
                    "semantic_type", "enumeration", "enumeration", "evidence",
                    allowed_values=("column",),
                ),
            )),
            ObjectTypePolicy("beam", "1.0.0", (
                evidence_id("mark"), numeric("width_mm"), numeric("depth_mm"), compiler_id,
            )),
            ObjectTypePolicy("slab", "1.0.0", (
                evidence_id("mark"), numeric("width_mm"), numeric("depth_mm"), compiler_id,
            )),
            ObjectTypePolicy("wall", "1.0.0", (
                evidence_id("mark"), numeric("width_mm"), numeric("height_mm"), compiler_id,
            )),
            ObjectTypePolicy("axis", "1.0.0", (
                evidence_id("axis_label"),
                PropertySpec("length_mm", "number", "numeric", "derivation", unit="mm"),
            )),
            ObjectTypePolicy("detail_association", "1.0.0", (
                evidence_id("detail_reference"), evidence_text("semantic_role"),
            )),
            ObjectTypePolicy("Opening", "1.0.0", (
                evidence_id("mark"), numeric("width_mm"), numeric("height_mm"), compiler_id,
            )),
            ObjectTypePolicy("Door", "1.0.0", (
                evidence_id("mark"), numeric("width_mm"), numeric("height_mm"), compiler_id,
            )),
            ObjectTypePolicy("Window", "1.0.0", (
                evidence_id("mark"), numeric("width_mm"), numeric("height_mm"), compiler_id,
            )),
            ObjectTypePolicy("Space", "1.0.0", (
                evidence_id("mark"), compiler_id,
            )),
            ObjectTypePolicy("drawing_label", "1.0.0", (evidence_id("mark"),)),
            ObjectTypePolicy("geometry_preview", "1.0.0", ()),
        ))
