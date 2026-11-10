"""Controlled provider adapters for the vNext ModelGateway."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from cdm_ir.harness import (
    CancellationToken, ModelErrorCategory, ModelGatewayError, ModelRequest,
    ModelResponse, ModelUsage, ToolCall,
)
from cdm_ir.vnext.http_provider import (
    BUILTIN_DEEPSEEK_IDS,
    DeepSeekProvider,
    OpenAICompatibleProvider,
)
from cdm_ir.vnext.provider_registry import (
    allowed_provider_ids,
    resolve as resolve_registered_provider,
)
from cdm_ir.vnext.transport import (
    FAMILY_DEEPSEEK,
    FAMILY_OPENAI,
    TRANSPORT_CHAT,
    TRANSPORT_RESPONSES,
    resolve_family,
    resolve_route,
    resolve_transport,
)


@dataclass(slots=True)
class ScriptedProvider:
    responses: list[Mapping[str, Any]]
    provider_id: str = "scripted"

    def invoke(self, request: ModelRequest, cancellation: CancellationToken) -> ModelResponse:
        cancellation.raise_if_cancelled()
        if not self.responses:
            raise ModelGatewayError(
                ModelErrorCategory.PROVIDER_UNAVAILABLE,
                "scripted provider has no queued response",
            )
        value = dict(self.responses.pop(0))
        structured_output = value.get("structured_output")
        if structured_output is None:
            structured_output = {k: v for k, v in value.items() if k != "tool_calls"}
        tool_calls = tuple(ToolCall.from_dict(x) for x in value.get("tool_calls") or ())
        return ModelResponse(
            request_id=request.request_id,
            structured_output=dict(structured_output),
            tool_calls=tool_calls,
            usage=ModelUsage(),
            finish_reason="completed",
            provider_response_id="scripted",
        )


__all__ = [
    "BUILTIN_DEEPSEEK_IDS",
    "FAMILY_DEEPSEEK",
    "FAMILY_OPENAI",
    "TRANSPORT_CHAT",
    "TRANSPORT_RESPONSES",
    "DeepSeekProvider",
    "OpenAICompatibleProvider",
    "ScriptedProvider",
    "allowed_provider_ids",
    "resolve_family",
    "resolve_registered_provider",
    "resolve_route",
    "resolve_transport",
]
