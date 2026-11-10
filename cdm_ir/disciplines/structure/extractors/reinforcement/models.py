"""Typed contracts for deterministic structural reinforcement extraction.

The contracts deliberately separate three states which older notation readers often
mixed together:

* :class:`RebarSpec` is a parsed notation value;
* :class:`RebarBindingInput` states which already identified building object owns it;
* :class:`BoundRebarExtraction` says whether the value is safe to project.

An unbound, but otherwise valid, notation remains an explicit candidate.  It is never
silently attached to the nearest member.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal, Mapping, Sequence


SCHEMA_VERSION = "0.1.0"

MemberKind = Literal["beam", "column", "slab", "wall", "foundation", "stair"]
RebarRole = Literal[
    "longitudinal",
    "stirrup",
    "construction_side",
    "torsion_side",
    "erection",
    "distribution",
    "negative",
    "additional",
    "tie",
    "unknown",
]
RebarPosition = Literal[
    "top",
    "bottom",
    "side",
    "support",
    "left_support",
    "right_support",
    "midspan",
    "inner",
    "outer",
    "unknown",
]
RebarDirection = Literal["x", "y", "horizontal", "vertical", "both", "unknown"]

MEMBER_KINDS = frozenset({"beam", "column", "slab", "wall", "foundation", "stair"})
REBAR_ROLES = frozenset(
    {
        "longitudinal",
        "stirrup",
        "construction_side",
        "torsion_side",
        "erection",
        "distribution",
        "negative",
        "additional",
        "tie",
        "unknown",
    }
)
REBAR_POSITIONS = frozenset(
    {
        "top",
        "bottom",
        "side",
        "support",
        "left_support",
        "right_support",
        "midspan",
        "inner",
        "outer",
        "unknown",
    }
)
REBAR_DIRECTIONS = frozenset({"x", "y", "horizontal", "vertical", "both", "unknown"})


@dataclass(frozen=True)
class RebarSpec:
    """One fully consumed reinforcement notation group.

    ``count`` is the total declared number for the group.  ``layers`` preserves the
    explicit rank distribution, e.g. ``6C20 4/2`` becomes ``count=6`` and
    ``layers=(4, 2)``.  In a mixed-diameter expression each component is one spec and
    shares a deterministic ``group_id``.
    """

    raw_text: str
    normalized_text: str
    diameter_mm: int
    grade: str | None = None
    count: int | None = None
    spacing_mm: int | None = None
    spacing_dense_mm: int | None = None
    spacing_normal_mm: int | None = None
    legs: int | None = None
    layers: tuple[int, ...] = ()
    rank: int | None = None
    role: RebarRole = "unknown"
    position: RebarPosition = "unknown"
    direction: RebarDirection = "unknown"
    group_id: str | None = None
    member_kind: MemberKind | None = None
    object_ref: str | None = None
    member_mark: str | None = None
    scope: Mapping[str, Any] = field(default_factory=dict)
    evidence_refs: tuple[str, ...] = ()
    basis: str = "deterministic_rebar_grammar"
    schema_version: str = SCHEMA_VERSION

    @property
    def is_stirrup(self) -> bool:
        return self.role == "stirrup"

    @property
    def is_projectable(self) -> bool:
        return not projection_issues(self)

    def bound_to(self, binding: "RebarBindingInput") -> "RebarSpec":
        return replace(
            self,
            member_kind=binding.member_kind,
            object_ref=binding.object_ref,
            member_mark=binding.member_mark,
            scope=dict(binding.scope),
            evidence_refs=_unique((*self.evidence_refs, *binding.evidence_refs)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RebarParseResult:
    """Lossless result of parsing one text value."""

    raw_text: str
    normalized_text: str
    specs: tuple[RebarSpec, ...] = ()
    unparsed_segments: tuple[str, ...] = ()

    @property
    def state(self) -> str:
        if self.specs and not self.unparsed_segments:
            return "parsed"
        if self.specs:
            return "partial"
        return "unparsed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "normalized_text": self.normalized_text,
            "state": self.state,
            "specs": [item.to_dict() for item in self.specs],
            "unparsed_segments": list(self.unparsed_segments),
        }


@dataclass(frozen=True)
class RebarBindingInput:
    """Object-first input contract for reinforcement projection.

    ``object_ref`` may be absent while geometry binding is pending.  Such an input is
    accepted for diagnostics, but :func:`bind_rebar_specs` will return zero projected
    specs and place valid grammar results in ``unbound_specs``.
    """

    member_kind: MemberKind
    raw_texts: tuple[str, ...]
    object_ref: str | None = None
    member_mark: str | None = None
    role_hint: RebarRole = "unknown"
    position_hint: RebarPosition = "unknown"
    direction_hint: RebarDirection = "unknown"
    annotation_ref: str | None = None
    scope: Mapping[str, Any] = field(default_factory=dict)
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.member_kind not in MEMBER_KINDS:
            raise ValueError(f"unsupported structural member kind: {self.member_kind!r}")
        if self.role_hint not in REBAR_ROLES:
            raise ValueError(f"unsupported reinforcement role hint: {self.role_hint!r}")
        if self.position_hint not in REBAR_POSITIONS:
            raise ValueError(
                f"unsupported reinforcement position hint: {self.position_hint!r}"
            )
        if self.direction_hint not in REBAR_DIRECTIONS:
            raise ValueError(
                f"unsupported reinforcement direction hint: {self.direction_hint!r}"
            )
        if not self.raw_texts:
            raise ValueError("raw_texts must contain at least one source value")
        if not all(str(value).strip() for value in self.raw_texts):
            raise ValueError("raw_texts cannot contain blank source values")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "RebarBindingInput":
        texts = value.get("raw_texts")
        if texts is None:
            single = value.get("raw_text")
            texts = (single,) if single is not None else ()
        if isinstance(texts, str):
            texts = (texts,)
        return cls(
            member_kind=str(value.get("member_kind") or ""),  # type: ignore[arg-type]
            raw_texts=tuple(str(item) for item in (texts or ())),
            object_ref=_optional_text(value.get("object_ref")),
            member_mark=_optional_text(value.get("member_mark")),
            role_hint=str(value.get("role_hint") or "unknown"),  # type: ignore[arg-type]
            position_hint=str(value.get("position_hint") or "unknown"),  # type: ignore[arg-type]
            direction_hint=str(value.get("direction_hint") or "unknown"),  # type: ignore[arg-type]
            annotation_ref=_optional_text(value.get("annotation_ref")),
            scope=dict(value.get("scope") or {}),
            evidence_refs=tuple(str(item) for item in (value.get("evidence_refs") or ())),
        )


@dataclass(frozen=True)
class BoundRebarExtraction:
    """Projection decision for one object-binding input."""

    status: Literal["bound", "partial", "unbound", "unparsed"]
    specs: tuple[RebarSpec, ...] = ()
    unbound_specs: tuple[RebarSpec, ...] = ()
    unparsed_segments: tuple[str, ...] = ()
    binding_issues: tuple[str, ...] = ()

    @property
    def projectable_count(self) -> int:
        return len(self.specs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "projectable_count": self.projectable_count,
            "specs": [item.to_dict() for item in self.specs],
            "unbound_specs": [item.to_dict() for item in self.unbound_specs],
            "unparsed_segments": list(self.unparsed_segments),
            "binding_issues": list(self.binding_issues),
        }


@dataclass(frozen=True)
class RuleCondition:
    field: str
    operator: str
    value: int | float | str
    unit: str | None = None
    raw_text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RebarRule:
    """A deterministic construction-rule fact, never an adopted design value."""

    rule_type: Literal[
        "connection_method",
        "anchorage_length",
        "lap_length",
        "joint_ratio",
        "cover_thickness",
        "seismic_rebar_e",
        "confinement_zone",
    ]
    raw_text: str
    normalized_text: str
    subjects: tuple[str, ...]
    operator: str
    value: Any
    unit: str | None = None
    conditions: tuple[RuleCondition, ...] = ()
    modality: Literal[
        "must", "must_not", "should", "recommended", "allowed", "stated"
    ] = "stated"
    scope_text: str | None = None
    evidence_refs: tuple[str, ...] = ()
    basis: str = "deterministic_rebar_rule_grammar"
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RebarRuleParseResult:
    raw_text: str
    rules: tuple[RebarRule, ...] = ()
    unparsed_segments: tuple[str, ...] = ()

    @property
    def state(self) -> str:
        if self.rules and not self.unparsed_segments:
            return "parsed"
        if self.rules:
            return "partial"
        return "unparsed"


def _optional_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _unique(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(item) for item in values if str(item)))


def projection_issues(spec: RebarSpec) -> tuple[str, ...]:
    """Return every reason why a parsed spec is not yet a drawing fact.

    Position and direction are member-sensitive.  A column-wide longitudinal-bar
    schedule value does not need a top/bottom position, while the same omission on a
    beam, slab, wall, foundation or stair would erase design meaning.
    """

    issues: list[str] = []
    if not spec.object_ref:
        issues.append("missing_object_ref")
    if spec.member_kind not in MEMBER_KINDS:
        issues.append("missing_member_kind")
    if not spec.evidence_refs:
        issues.append("missing_evidence_ref")
    if spec.grade is None:
        issues.append("unknown_grade")
    if spec.role == "unknown":
        issues.append("unknown_role")

    position_sensitive_roles = {
        "longitudinal",
        "erection",
        "distribution",
        "negative",
        "additional",
        "tie",
    }
    if (
        spec.role in position_sensitive_roles
        and spec.member_kind in {"beam", "slab", "wall", "foundation", "stair"}
        and spec.position == "unknown"
    ):
        issues.append("unknown_position")
    if (
        spec.role in position_sensitive_roles
        and spec.member_kind in {"slab", "wall", "foundation"}
        and spec.direction == "unknown"
    ):
        issues.append("unknown_direction")
    return tuple(issues)


__all__ = [
    "BoundRebarExtraction",
    "MEMBER_KINDS",
    "REBAR_DIRECTIONS",
    "REBAR_POSITIONS",
    "REBAR_ROLES",
    "MemberKind",
    "RebarBindingInput",
    "RebarDirection",
    "RebarParseResult",
    "RebarPosition",
    "RebarRole",
    "RebarRule",
    "RebarRuleParseResult",
    "RebarSpec",
    "RuleCondition",
    "SCHEMA_VERSION",
    "projection_issues",
]
