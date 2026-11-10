"""Versioned four-layer Skill contracts and trusted package registry."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from importlib.resources import files
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.kernel import canonical_hash, normalize_refs
from cdm_ir.kernel import RecordScope


class SkillLayer(str, Enum):
    CONSTITUTION = "constitution"
    DISCIPLINE = "discipline"
    DRAWING_KIND = "drawing_kind"
    TASK = "task"


_LAYER_ORDER = {
    SkillLayer.CONSTITUTION: 0,
    SkillLayer.DISCIPLINE: 1,
    SkillLayer.DRAWING_KIND: 2,
    SkillLayer.TASK: 3,
}


@dataclass(frozen=True, slots=True)
class SkillSpec:
    skill_id: str
    version: str
    layer: SkillLayer
    title: str
    applies_to: Mapping[str, Any]
    instructions: tuple[str, ...]
    required_evidence: tuple[str, ...]
    allowed_capabilities: tuple[str, ...]
    forbidden_inferences: tuple[str, ...]
    output_schema: Mapping[str, Any]
    validators: tuple[str, ...]
    stop_conditions: tuple[str, ...]

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.skill_id, self.version, self.title)):
            raise ValueError("skill id, version, and title are required")
        for name in (
            "instructions",
            "required_evidence",
            "allowed_capabilities",
            "forbidden_inferences",
            "validators",
            "stop_conditions",
        ):
            values = normalize_refs(getattr(self, name))
            object.__setattr__(self, name, values)
        if not self.stop_conditions:
            raise ValueError("a SkillSpec must define stop conditions")

    @property
    def content_hash(self) -> str:
        return canonical_hash(self.to_dict(include_hash=False))

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        value = {
            "skill_id": self.skill_id,
            "version": self.version,
            "layer": self.layer.value,
            "title": self.title,
            "applies_to": dict(self.applies_to),
            "instructions": list(self.instructions),
            "required_evidence": list(self.required_evidence),
            "allowed_capabilities": list(self.allowed_capabilities),
            "forbidden_inferences": list(self.forbidden_inferences),
            "output_schema": dict(self.output_schema),
            "validators": list(self.validators),
            "stop_conditions": list(self.stop_conditions),
        }
        if include_hash:
            value["content_hash"] = self.content_hash
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SkillSpec":
        skill = cls(
            skill_id=str(value["skill_id"]),
            version=str(value["version"]),
            layer=SkillLayer(str(value["layer"])),
            title=str(value["title"]),
            applies_to=dict(value.get("applies_to") or {}),
            instructions=tuple(value.get("instructions") or ()),
            required_evidence=tuple(value.get("required_evidence") or ()),
            allowed_capabilities=tuple(value.get("allowed_capabilities") or ()),
            forbidden_inferences=tuple(value.get("forbidden_inferences") or ()),
            output_schema=dict(value.get("output_schema") or {}),
            validators=tuple(value.get("validators") or ()),
            stop_conditions=tuple(value.get("stop_conditions") or ()),
        )
        supplied_hash = value.get("content_hash")
        if supplied_hash and supplied_hash != skill.content_hash:
            raise ValueError(f"SkillSpec hash mismatch for {skill.skill_id}")
        return skill


@dataclass(frozen=True, slots=True)
class SkillStack:
    specs: tuple[SkillSpec, ...]

    def __post_init__(self) -> None:
        if not self.specs or self.specs[0].layer is not SkillLayer.CONSTITUTION:
            raise ValueError("every SkillStack begins with the system constitution")
        ranks = [_LAYER_ORDER[item.layer] for item in self.specs]
        if ranks != sorted(ranks) or len(ranks) != len(set(ranks)):
            raise ValueError("SkillStack layers must be unique and ordered")

    @property
    def skill_ids(self) -> tuple[str, ...]:
        return tuple(item.skill_id for item in self.specs)

    @property
    def allowed_capabilities(self) -> tuple[str, ...]:
        allowed: set[str] | None = None
        for spec in self.specs:
            current = set(spec.allowed_capabilities)
            allowed = current if allowed is None else allowed.intersection(current)
        return tuple(sorted(allowed or ()))

    @property
    def output_schema(self) -> Mapping[str, Any]:
        schema = dict(self.specs[-1].output_schema)
        properties = schema.get("properties")
        if isinstance(properties, Mapping) and "answer_kind" not in properties:
            schema["properties"] = {
                **dict(properties),
                "answer_kind": {"type": "string", "enum": ["chat", "grounded"]},
            }
        return schema

    def prompt_contract(self) -> dict[str, Any]:
        granted = list(self.allowed_capabilities)
        skills = []
        for spec in self.specs:
            payload = spec.to_dict()
            payload["allowed_capabilities"] = granted
            skills.append(payload)
        return {
            "skills": skills,
            "allowed_capabilities": granted,
            "instructions": [text for spec in self.specs for text in spec.instructions],
            "required_evidence": sorted(
                {text for spec in self.specs for text in spec.required_evidence}
            ),
            "forbidden_inferences": sorted(
                {text for spec in self.specs for text in spec.forbidden_inferences}
            ),
            "stop_conditions": sorted(
                {text for spec in self.specs for text in spec.stop_conditions}
            ),
        }

    def assert_applicable(
        self, scope: RecordScope, allowed_object_types: tuple[str, ...]
    ) -> None:
        allowed_objects = set(allowed_object_types)
        for spec in self.specs:
            disciplines = set(spec.applies_to.get("disciplines") or ())
            if disciplines and scope.discipline not in disciplines:
                raise ValueError(
                    f"skill {spec.skill_id} does not apply to discipline {scope.discipline!r}"
                )
            object_types = set(spec.applies_to.get("object_types") or ())
            if object_types and not object_types.intersection(allowed_objects):
                raise ValueError(
                    f"skill {spec.skill_id} requires an allowlisted applicable object type"
                )


class SkillRegistry:
    def __init__(self, trusted_root: str | Path) -> None:
        self.trusted_root = Path(trusted_root).resolve()
        self._skills: dict[str, SkillSpec] = {}

    @classmethod
    def builtin(cls) -> "SkillRegistry":
        root = Path(str(files("cdm_ir.skills").joinpath("specs")))
        registry = cls(root)
        registry.load()
        return registry

    def load(self) -> None:
        if not self.trusted_root.is_dir():
            raise FileNotFoundError(self.trusted_root)
        loaded: dict[str, SkillSpec] = {}
        for path in sorted(self.trusted_root.glob("*.json")):
            if path.resolve().parent != self.trusted_root:
                raise ValueError("SkillRegistry refuses paths outside its trusted root")
            spec = SkillSpec.from_dict(json.loads(path.read_text(encoding="utf-8")))
            if spec.skill_id in loaded:
                raise ValueError(f"duplicate skill id: {spec.skill_id}")
            loaded[spec.skill_id] = spec
        self._skills = loaded

    def get(self, skill_id: str) -> SkillSpec:
        try:
            return self._skills[skill_id]
        except KeyError as error:
            raise KeyError(f"unknown skill: {skill_id}") from error

    def compose(self, skill_ids: tuple[str, ...]) -> SkillStack:
        specs = [self.get(skill_id) for skill_id in skill_ids]
        specs.sort(key=lambda item: _LAYER_ORDER[item.layer])
        return SkillStack(tuple(specs))

    def list(self) -> tuple[SkillSpec, ...]:
        return tuple(self._skills[key] for key in sorted(self._skills))
