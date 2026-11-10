"""Code-owned playbook dataclasses for the deterministic scheduler."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from cdm_ir.capabilities.models import ObjectAssemblySpec
from cdm_ir.harness.contracts import (
    ContextSnapshot,
    PermissionHeader,
    RequestHeader,
    StopReason,
)


OnError = Literal["stop", "continue"]
StepKind = Literal["capability"]
ON_ERROR_VALUES = frozenset({"stop", "continue"})


class PlaybookStop(Exception):
    """Control-flow stop raised by assemble() or the runner gate."""

    def __init__(self, reason: StopReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True, slots=True)
class PlaybookStep:
    step_id: str
    kind: StepKind
    capability_id: str
    arguments: Mapping[str, Any] | str
    bind: Mapping[str, str] = field(default_factory=dict)
    when: str | None = None
    on_error: OnError = "stop"
    admit_emitted: bool = True
    paginate: bool = False

    def __post_init__(self) -> None:
        if not self.step_id.strip() or not self.capability_id.strip():
            raise ValueError("playbook step_id and capability_id are required")
        if self.kind != "capability":
            raise ValueError("this wave only allows capability playbook steps")
        if self.on_error not in ON_ERROR_VALUES:
            raise ValueError(f"unsupported on_error: {self.on_error!r}")
        if isinstance(self.arguments, Mapping):
            object.__setattr__(self, "arguments", dict(self.arguments))
        elif self.arguments != "$assemble":
            raise ValueError("arguments must be a mapping or '$assemble'")
        object.__setattr__(self, "bind", dict(self.bind))


@dataclass
class StepRecord:
    step_id: str
    ok: bool
    skipped: bool = False
    result: Mapping[str, Any] = field(default_factory=dict)
    emitted_fact_refs: tuple[str, ...] = ()
    error_code: str | None = None
    output: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class PlaybookState:
    playbook: "Playbook"
    header: RequestHeader
    snapshot: ContextSnapshot
    permission: PermissionHeader
    search_text: str
    steps: dict[str, StepRecord] = field(default_factory=dict)
    bindings: dict[str, Any] = field(default_factory=dict)
    commit_canonical_ref: str | None = None
    commit_outcome: str | None = None
    assembly: ObjectAssemblySpec | None = None
    draft: Mapping[str, Any] | None = None
    card: Mapping[str, Any] | None = None
    resolve_record: Callable[[str], Mapping[str, Any] | None] = field(
        default=lambda _ref: None
    )


@dataclass(frozen=True, slots=True)
class Playbook:
    playbook_id: str
    version: str
    title: str
    default_skill_ids: tuple[str, ...]
    allowed_object_types: tuple[str, ...]
    steps: tuple[PlaybookStep, ...]
    commit_after: str = ""
    assemble: Callable[[PlaybookState], ObjectAssemblySpec] | None = None
    default_search_text: str = "1"
    on_empty_extract: Literal["stop", "continue"] = "stop"

    def __post_init__(self) -> None:
        if not self.playbook_id.strip() or not self.version.strip() or not self.title.strip():
            raise ValueError("playbook id, version, and title are required")
        if not self.steps:
            raise ValueError("a playbook requires at least one step")
        ids = [item.step_id for item in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("playbook step_id values must be unique")
        if self.commit_after and self.commit_after not in set(ids):
            raise ValueError("commit_after must name a playbook step")
        if self.on_empty_extract not in {"stop", "continue"}:
            raise ValueError(f"unsupported on_empty_extract: {self.on_empty_extract!r}")
        object.__setattr__(self, "default_skill_ids", tuple(self.default_skill_ids))
        object.__setattr__(self, "allowed_object_types", tuple(self.allowed_object_types))
