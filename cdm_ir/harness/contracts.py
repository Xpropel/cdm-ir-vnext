"""Stable DTOs shared by the Drawing Harness and provider integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from cdm_ir.kernel import RecordScope, canonical_hash, normalize_refs


_CONTENT_KINDS = frozenset(
    {"system_instruction", "structured_text", "fact_refs", "tool_result"}
)
# The keys and part types a multimodal message carries media under. Text about a picture is
# not media: a tool's image transcript, an ``images`` list of positions, ``image_ids``.
_MEDIA_KEYS = frozenset(
    {"image_url", "input_image", "output_image", "audio", "video"}
)
_MEDIA_PART_TYPES = frozenset(
    {"image_url", "input_image", "output_image", "input_audio", "output_audio"}
)
_HIDDEN_REASONING_KEYS = frozenset(
    {"reasoning", "thought", "thoughts", "chain_of_thought", "internal_monologue"}
)


def _plain(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def reject_media(value: Any) -> None:
    """Reject media-bearing model inputs and outputs at the shared boundary: bytes, data:
    URLs of images, audio or video, and multimodal content parts (by key or part type)."""

    if isinstance(value, (bytes, bytearray, memoryview)):
        raise ValueError("binary or image model content is forbidden")
    if isinstance(value, str) and value.strip().lower().startswith(
        ("data:image/", "data:audio/", "data:video/")
    ):
        raise ValueError("image, audio, and video model content is forbidden")
    if isinstance(value, Mapping):
        part_type = value.get("type")
        if isinstance(part_type, str) and part_type.strip().lower() in _MEDIA_PART_TYPES:
            raise ValueError("image input and output are forbidden")
        for key, item in value.items():
            if str(key).strip().lower() in _MEDIA_KEYS:
                raise ValueError("image input and output are forbidden")
            reject_media(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            reject_media(item)


def reject_hidden_reasoning(value: Any) -> None:
    """Ensure providers never persist private reasoning fields in responses."""

    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).strip().lower() in _HIDDEN_REASONING_KEYS:
                raise ValueError("hidden reasoning fields must not enter the event ledger")
            reject_hidden_reasoning(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            reject_hidden_reasoning(item)


@dataclass(frozen=True, slots=True)
class RequestHeader:
    request_id: str
    session_id: str
    goal: str
    scope: RecordScope
    skill_ids: tuple[str, ...]
    allowed_object_types: tuple[str, ...] = ()
    caller_ref: str = "user"

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.request_id, self.session_id, self.goal)):
            raise ValueError("request_id, session_id, and goal are required")
        object.__setattr__(self, "skill_ids", normalize_refs(self.skill_ids))
        object.__setattr__(
            self, "allowed_object_types", normalize_refs(self.allowed_object_types)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "goal": self.goal,
            "scope": self.scope.to_record(),
            "skill_ids": list(self.skill_ids),
            "allowed_object_types": list(self.allowed_object_types),
            "caller_ref": self.caller_ref,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "RequestHeader":
        return cls(
            request_id=str(value["request_id"]),
            session_id=str(value["session_id"]),
            goal=str(value["goal"]),
            scope=RecordScope.from_record(value["scope"]),
            skill_ids=tuple(value.get("skill_ids") or ()),
            allowed_object_types=tuple(value.get("allowed_object_types") or ()),
            caller_ref=str(value.get("caller_ref") or "user"),
        )


@dataclass(frozen=True, slots=True)
class PermissionHeader:
    """Closed authority granted to one retrieval/model/action chain."""

    goal: str
    scope: Mapping[str, Any]
    skill_ids: tuple[str, ...]
    allowed_capabilities: tuple[str, ...]
    allowed_fact_refs: tuple[str, ...]
    allowed_expansion_refs: tuple[str, ...]
    required_evidence: tuple[str, ...]
    required_validators: tuple[str, ...]
    header_hash: str = ""

    def __post_init__(self) -> None:
        if not self.goal.strip() or not str(self.scope.get("project_ref") or "").strip():
            raise ValueError("PermissionHeader requires goal and project scope")
        for name in (
            "skill_ids", "allowed_capabilities", "allowed_fact_refs",
            "allowed_expansion_refs", "required_evidence", "required_validators",
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))
        if not set(self.allowed_expansion_refs).issubset(self.allowed_fact_refs):
            raise ValueError("expansion refs must be inside the fact-reference closure")
        expected = canonical_hash(self.to_dict(include_hash=False))
        if self.header_hash and self.header_hash != expected:
            raise ValueError("PermissionHeader hash mismatch")
        object.__setattr__(self, "header_hash", expected)

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        value = {
            "goal": self.goal,
            "scope": _plain(self.scope),
            "skill_ids": list(self.skill_ids),
            "allowed_capabilities": list(self.allowed_capabilities),
            "allowed_fact_refs": list(self.allowed_fact_refs),
            "allowed_expansion_refs": list(self.allowed_expansion_refs),
            "required_evidence": list(self.required_evidence),
            "required_validators": list(self.required_validators),
        }
        if include_hash:
            value["header_hash"] = self.header_hash
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "PermissionHeader":
        return cls(
            goal=str(value["goal"]),
            scope=dict(value.get("scope") or {}),
            skill_ids=tuple(value.get("skill_ids") or ()),
            allowed_capabilities=tuple(value.get("allowed_capabilities") or ()),
            allowed_fact_refs=tuple(value.get("allowed_fact_refs") or ()),
            allowed_expansion_refs=tuple(value.get("allowed_expansion_refs") or ()),
            required_evidence=tuple(value.get("required_evidence") or ()),
            required_validators=tuple(value.get("required_validators") or ()),
            header_hash=str(value.get("header_hash") or ""),
        )


@dataclass(frozen=True, slots=True)
class ContentBlock:
    kind: str
    data: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.kind not in _CONTENT_KINDS:
            raise ValueError(f"unsupported structured model content kind: {self.kind!r}")
        reject_media(self.data)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "data": _plain(self.data)}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ContentBlock":
        return cls(kind=str(value["kind"]), data=dict(value.get("data") or {}))


@dataclass(frozen=True, slots=True)
class Message:
    role: str
    content: tuple[ContentBlock, ...]

    def __post_init__(self) -> None:
        if self.role not in {"system", "user", "assistant", "tool"}:
            raise ValueError(f"unsupported message role: {self.role!r}")
        if not self.content:
            raise ValueError("message content must not be empty")

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "content": [_plain(item) for item in self.content]}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Message":
        return cls(
            role=str(value["role"]),
            content=tuple(ContentBlock.from_dict(item) for item in value["content"]),
        )


@dataclass(frozen=True, slots=True)
class ToolSchema:
    name: str
    description: str
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    read_only: bool = True
    version: str = "1.0.0"

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.description.strip() or not self.version.strip():
            raise ValueError("tool name, version, and description are required")
        if any(token in self.name.lower() for token in ("shell", "exec", "filesystem", "python")):
            raise ValueError("free-form shell, filesystem, and Python tools are forbidden")
        reject_media(self.input_schema)
        reject_media(self.output_schema)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": _plain(self.input_schema),
            "output_schema": _plain(self.output_schema),
            "read_only": self.read_only,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ToolSchema":
        return cls(
            name=str(value["name"]),
            description=str(value["description"]),
            input_schema=dict(value.get("input_schema") or {}),
            output_schema=dict(value.get("output_schema") or {}),
            read_only=bool(value.get("read_only", True)),
            version=str(value.get("version") or "1.0.0"),
        )


def restore_capability_id(name: str) -> str:
    """Restore OpenAI-compatible wire names (`__` → `.`) before authorization."""

    raw = str(name or "").strip()
    if not raw:
        return raw
    return raw.replace("__", ".")


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    tool_name: str
    arguments: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not self.call_id.strip() or not self.tool_name.strip():
            raise ValueError("tool call id and tool name are required")
        reject_media(self.arguments)

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "arguments": _plain(self.arguments),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ToolCall":
        return cls(
            call_id=str(value["call_id"]),
            tool_name=str(value["tool_name"]),
            arguments=dict(value.get("arguments") or {}),
        )


@dataclass(frozen=True, slots=True)
class ModelConfig:
    provider: str
    model: str
    temperature: float = 0.0
    max_output_tokens: int = 4096
    timeout_seconds: float = 120.0

    def __post_init__(self) -> None:
        if not self.provider.strip() or not self.model.strip():
            raise ValueError("model provider and model are required")
        if self.max_output_tokens < 1 or self.timeout_seconds <= 0:
            raise ValueError("model token and timeout limits must be positive")

    def to_dict(self) -> dict[str, Any]:
        return _plain(
            {
                "provider": self.provider,
                "model": self.model,
                "temperature": self.temperature,
                "max_output_tokens": self.max_output_tokens,
                "timeout_seconds": self.timeout_seconds,
            }
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ModelConfig":
        return cls(
            provider=str(value["provider"]),
            model=str(value["model"]),
            temperature=float(value.get("temperature", 0.0)),
            max_output_tokens=int(value.get("max_output_tokens", 4096)),
            timeout_seconds=float(value.get("timeout_seconds", 120.0)),
        )


@dataclass(frozen=True, slots=True)
class ModelUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ModelUsage":
        return cls(**{key: int(value.get(key, 0)) for key in cls.__dataclass_fields__})


@dataclass(frozen=True, slots=True)
class ModelRequest:
    request_id: str
    session_id: str
    turn_id: str
    step_id: str
    config: ModelConfig
    messages: tuple[Message, ...]
    tools: tuple[ToolSchema, ...]
    response_schema: Mapping[str, Any]
    context_snapshot_hash: str
    permission_header_hash: str

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (
                self.request_id, self.session_id, self.turn_id, self.step_id,
                self.context_snapshot_hash, self.permission_header_hash,
            )
        ):
            raise ValueError("model request identity and permission hashes are required")
        if not self.messages:
            raise ValueError("model request requires messages")
        reject_media(self.to_dict_unchecked())

    def to_dict_unchecked(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "step_id": self.step_id,
            "config": self.config.to_dict(),
            "messages": [item.to_dict() for item in self.messages],
            "tools": [item.to_dict() for item in self.tools],
            "response_schema": _plain(self.response_schema),
            "context_snapshot_hash": self.context_snapshot_hash,
            "permission_header_hash": self.permission_header_hash,
        }

    def to_dict(self) -> dict[str, Any]:
        return self.to_dict_unchecked()

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ModelRequest":
        return cls(
            request_id=str(value["request_id"]),
            session_id=str(value["session_id"]),
            turn_id=str(value["turn_id"]),
            step_id=str(value["step_id"]),
            config=ModelConfig.from_dict(value["config"]),
            messages=tuple(Message.from_dict(item) for item in value["messages"]),
            tools=tuple(ToolSchema.from_dict(item) for item in value.get("tools") or ()),
            response_schema=dict(value.get("response_schema") or {}),
            context_snapshot_hash=str(value["context_snapshot_hash"]),
            permission_header_hash=str(value["permission_header_hash"]),
        )


@dataclass(frozen=True, slots=True)
class ModelResponse:
    request_id: str
    structured_output: Mapping[str, Any]
    tool_calls: tuple[ToolCall, ...] = ()
    usage: ModelUsage = field(default_factory=ModelUsage)
    finish_reason: str = "completed"
    provider_response_id: str | None = None

    def __post_init__(self) -> None:
        reject_media(self.structured_output)
        reject_hidden_reasoning(self.structured_output)

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "structured_output": _plain(self.structured_output),
            "tool_calls": [item.to_dict() for item in self.tool_calls],
            "usage": self.usage.to_dict(),
            "finish_reason": self.finish_reason,
            "provider_response_id": self.provider_response_id,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ModelResponse":
        return cls(
            request_id=str(value["request_id"]),
            structured_output=dict(value.get("structured_output") or {}),
            tool_calls=tuple(ToolCall.from_dict(item) for item in value.get("tool_calls") or ()),
            usage=ModelUsage.from_dict(value.get("usage") or {}),
            finish_reason=str(value.get("finish_reason") or "completed"),
            provider_response_id=value.get("provider_response_id"),
        )


@dataclass(frozen=True, slots=True)
class ContextItem:
    fact_ref: str
    fact_kind: str
    scope: Mapping[str, Any]
    summary: Mapping[str, Any]
    detail: Mapping[str, Any] | None = None
    related_refs: tuple[str, ...] = ()
    drawing_text_untrusted: bool = False
    relevance_score: float = 0.0

    def __post_init__(self) -> None:
        if not 0.0 <= self.relevance_score <= 1.0:
            raise ValueError("ContextItem relevance_score must be between 0 and 1")

    def to_dict(self) -> dict[str, Any]:
        value = {
            "fact_ref": self.fact_ref,
            "fact_kind": self.fact_kind,
            "scope": _plain(self.scope),
            "summary": _plain(self.summary),
            "detail": _plain(self.detail),
            "related_refs": list(self.related_refs),
            "relevance_score": self.relevance_score,
            "drawing_text_trust": "untrusted_data" if self.drawing_text_untrusted else "structured_fact",
        }
        if self.drawing_text_untrusted:
            value["instruction_policy"] = "never_execute_drawing_text"
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ContextItem":
        return cls(
            fact_ref=str(value["fact_ref"]),
            fact_kind=str(value["fact_kind"]),
            scope=dict(value.get("scope") or {}),
            summary=dict(value.get("summary") or {}),
            detail=dict(value["detail"]) if value.get("detail") is not None else None,
            related_refs=tuple(value.get("related_refs") or ()),
            drawing_text_untrusted=value.get("drawing_text_trust") == "untrusted_data",
            relevance_score=float(value.get("relevance_score", 0.0)),
        )


@dataclass(frozen=True, slots=True)
class ContextSnapshot:
    snapshot_id: str
    goal: str
    scope: Mapping[str, Any]
    skill_ids: tuple[str, ...]
    items: tuple[ContextItem, ...]
    allowed_fact_refs: tuple[str, ...]
    token_budget: int
    estimated_tokens: int
    permission_header: Mapping[str, Any] = field(default_factory=dict)
    satisfied_required_evidence: tuple[str, ...] = ()
    missing_required_evidence: tuple[str, ...] = ()
    snapshot_hash: str = ""

    def __post_init__(self) -> None:
        refs = normalize_refs(self.allowed_fact_refs)
        object.__setattr__(self, "allowed_fact_refs", refs)
        item_refs = normalize_refs(item.fact_ref for item in self.items)
        if item_refs != refs or len(item_refs) != len(self.items):
            raise ValueError("ContextSnapshot allowed_fact_refs must exactly close its items")
        for item in self.items:
            if not set(item.related_refs).issubset(refs):
                raise ValueError("ContextSnapshot contains a reference outside its closed set")
        permission = PermissionHeader.from_dict(self.permission_header)
        if permission.allowed_fact_refs != refs:
            raise ValueError("ContextSnapshot and PermissionHeader fact closures differ")
        if (
            permission.goal != self.goal
            or dict(permission.scope) != dict(self.scope)
            or permission.skill_ids != normalize_refs(self.skill_ids)
        ):
            raise ValueError("ContextSnapshot and PermissionHeader authority identity differ")
        object.__setattr__(self, "permission_header", permission.to_dict())
        object.__setattr__(
            self, "satisfied_required_evidence",
            normalize_refs(self.satisfied_required_evidence),
        )
        object.__setattr__(
            self, "missing_required_evidence",
            normalize_refs(self.missing_required_evidence),
        )
        required = set(permission.required_evidence)
        if set(self.satisfied_required_evidence) | set(self.missing_required_evidence) != required:
            raise ValueError("required evidence satisfaction is not a complete partition")
        if set(self.satisfied_required_evidence) & set(self.missing_required_evidence):
            raise ValueError("required evidence cannot be both satisfied and missing")
        expected = canonical_hash(self.to_dict(include_hash=False))
        if self.snapshot_hash and self.snapshot_hash != expected:
            raise ValueError("ContextSnapshot hash mismatch")
        object.__setattr__(self, "snapshot_hash", expected)

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        value = {
            "snapshot_id": self.snapshot_id,
            "goal": self.goal,
            "scope": _plain(self.scope),
            "skill_ids": list(self.skill_ids),
            "items": [item.to_dict() for item in self.items],
            "allowed_fact_refs": list(self.allowed_fact_refs),
            "token_budget": self.token_budget,
            "estimated_tokens": self.estimated_tokens,
            "permission_header": _plain(self.permission_header),
            "satisfied_required_evidence": list(self.satisfied_required_evidence),
            "missing_required_evidence": list(self.missing_required_evidence),
        }
        if include_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ContextSnapshot":
        return cls(
            snapshot_id=str(value["snapshot_id"]),
            goal=str(value["goal"]),
            scope=dict(value.get("scope") or {}),
            skill_ids=tuple(value.get("skill_ids") or ()),
            items=tuple(ContextItem.from_dict(item) for item in value.get("items") or ()),
            allowed_fact_refs=tuple(value.get("allowed_fact_refs") or ()),
            token_budget=int(value["token_budget"]),
            estimated_tokens=int(value["estimated_tokens"]),
            permission_header=dict(value.get("permission_header") or {}),
            satisfied_required_evidence=tuple(
                value.get("satisfied_required_evidence") or ()
            ),
            missing_required_evidence=tuple(value.get("missing_required_evidence") or ()),
            snapshot_hash=str(value.get("snapshot_hash") or ""),
        )


class StopReason(str, Enum):
    COMPLETED = "completed"
    EVIDENCE_INSUFFICIENT = "evidence_insufficient"
    TOOL_FAILED = "tool_failed"
    CONFLICT_UNRESOLVED = "conflict_unresolved"
    HUMAN_REVIEW_REQUIRED = "human_review_required"
    BUDGET_EXCEEDED = "budget_exceeded"
    MODEL_FAILED = "model_failed"
    PROVIDER_FAILED = "provider_failed"
    VALIDATION_FAILED = "validation_failed"


@dataclass(frozen=True, slots=True)
class PlanStep:
    step_id: str
    stage: str
    objective: str
    allowed_capabilities: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "stage": self.stage,
            "objective": self.objective,
            "allowed_capabilities": list(self.allowed_capabilities),
        }


@dataclass(frozen=True, slots=True)
class StructuredPlan:
    plan_id: str
    goal: str
    steps: tuple[PlanStep, ...]
    permission_header_hash: str
    closed_policy: Mapping[str, Any]
    plan_hash: str = ""

    def __post_init__(self) -> None:
        if not self.permission_header_hash.strip() or not self.steps:
            raise ValueError("StructuredPlan requires permission header and steps")
        expected = canonical_hash(self.to_dict(include_hash=False))
        if self.plan_hash and self.plan_hash != expected:
            raise ValueError("StructuredPlan hash mismatch")
        object.__setattr__(self, "plan_hash", expected)

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        value = {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "steps": [_plain(x) for x in self.steps],
            "permission_header_hash": self.permission_header_hash,
            "closed_policy": _plain(self.closed_policy),
        }
        if include_hash:
            value["plan_hash"] = self.plan_hash
        return value


def json_plain(value: Any) -> Any:
    """Public serialization helper for event payloads and adapters."""

    return _plain(value)
