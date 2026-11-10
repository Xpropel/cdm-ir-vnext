"""Narrow ToolRuntime protocol: registered calls only, never shell or arbitrary files."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from cdm_ir.kernel import RecordScope, canonical_hash, normalize_refs

from .contracts import PermissionHeader, ToolCall, ToolSchema, reject_media


@dataclass(frozen=True, slots=True)
class ToolExecutionRequest:
    call: ToolCall
    session_id: str
    turn_id: str
    step_id: str
    allowed_fact_refs: tuple[str, ...]
    goal: str
    scope: RecordScope
    allowed_object_types: tuple[str, ...]
    skill_ref: str
    context_snapshot_hash: str
    permission_header_hash: str
    allowed_capabilities: tuple[str, ...]
    permission_header: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_fact_refs", normalize_refs(self.allowed_fact_refs))
        object.__setattr__(
            self, "allowed_object_types", normalize_refs(self.allowed_object_types)
        )
        object.__setattr__(
            self, "allowed_capabilities", normalize_refs(self.allowed_capabilities)
        )
        if not all(
            value.strip()
            for value in (
                self.goal, self.skill_ref, self.context_snapshot_hash,
                self.permission_header_hash,
            )
        ):
            raise ValueError("grounded tool execution requires goal, skill, and context hash")
        permission = PermissionHeader.from_dict(self.permission_header)
        if permission.header_hash != self.permission_header_hash:
            raise ValueError("tool action PermissionHeader hash mismatch")
        if (
            permission.goal != self.goal
            or permission.scope != self.scope.to_record()
            or permission.allowed_fact_refs != self.allowed_fact_refs
            or permission.allowed_capabilities != self.allowed_capabilities
        ):
            raise ValueError("tool action differs from its signed PermissionHeader")
        skill_id = self.skill_ref.rsplit("@", 1)[0]
        if skill_id not in permission.skill_ids:
            raise ValueError("tool action skill is outside PermissionHeader")

    @property
    def action_hash(self) -> str:
        return canonical_hash(self.to_dict(include_hash=False))

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        value = {
            "call": self.call.to_dict(),
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "step_id": self.step_id,
            "allowed_fact_refs": list(self.allowed_fact_refs),
            "goal": self.goal,
            "scope": self.scope.to_record(),
            "allowed_object_types": list(self.allowed_object_types),
            "skill_ref": self.skill_ref,
            "context_snapshot_hash": self.context_snapshot_hash,
            "permission_header_hash": self.permission_header_hash,
            "allowed_capabilities": list(self.allowed_capabilities),
            "permission_header": dict(self.permission_header),
        }
        if include_hash:
            value["action_hash"] = self.action_hash
        return value


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    call_id: str
    tool_name: str
    ok: bool
    output: Mapping[str, Any]
    error_code: str | None = None
    retryable: bool = False

    def __post_init__(self) -> None:
        reject_media(self.output)

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "ok": self.ok,
            "output": dict(self.output),
            "error_code": self.error_code,
            "retryable": self.retryable,
        }


class ToolRuntime(Protocol):
    def schemas(self) -> tuple[ToolSchema, ...]: ...

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionResult: ...


class FakeToolRuntime:
    """Explicit name-to-callable registry used until the Capability Runtime is wired."""

    def __init__(
        self,
        schemas: tuple[ToolSchema, ...] = (),
        handlers: Mapping[str, Callable[[Mapping[str, Any]], Mapping[str, Any]]] | None = None,
    ) -> None:
        self._schemas = {item.name: item for item in schemas}
        self._handlers = dict(handlers or {})

    def schemas(self) -> tuple[ToolSchema, ...]:
        return tuple(self._schemas[key] for key in sorted(self._schemas))

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionResult:
        name = request.call.tool_name
        if name not in self._schemas or name not in self._handlers:
            return ToolExecutionResult(
                call_id=request.call.call_id,
                tool_name=name,
                ok=False,
                output={},
                error_code="tool_not_registered",
            )
        leaked = extract_fact_refs(request.call.arguments) - set(request.allowed_fact_refs)
        if leaked:
            return ToolExecutionResult(
                call_id=request.call.call_id,
                tool_name=name,
                ok=False,
                output={"rejected_refs": sorted(leaked)},
                error_code="fact_ref_outside_closed_context",
            )
        try:
            output = self._handlers[name](request.call.arguments)
            return ToolExecutionResult(
                call_id=request.call.call_id,
                tool_name=name,
                ok=True,
                output=dict(output),
            )
        except Exception as error:
            return ToolExecutionResult(
                call_id=request.call.call_id,
                tool_name=name,
                ok=False,
                output={"message": str(error)},
                error_code="tool_execution_failed",
                retryable=False,
            )


def is_fact_ref(value: str) -> bool:
    """Match the live Ground naming scheme, not only the legacy prefixes.

    Real record ids look like ``ground.parser-pack:<hash>@1`` /
    ``ground.derivation.distance:<hash>@2`` (``stable_id`` namespace + ``:`` +
    hash). The legacy ``ground:`` / ``derivation:`` prefixes stay accepted.
    Capability ids such as ``ground.search_text`` carry no ``:`` and do not
    match.
    """

    if value.startswith(("ground:", "derivation:")):
        return True
    return value.startswith("ground.") and ":" in value


def extract_fact_refs(value: Any) -> set[str]:
    refs: set[str] = set()
    if isinstance(value, str) and is_fact_ref(value):
        refs.add(value)
    elif isinstance(value, Mapping):
        for item in value.values():
            refs.update(extract_fact_refs(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            refs.update(extract_fact_refs(item))
    return refs
