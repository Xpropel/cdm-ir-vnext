"""Runtime-injected capability execution context. Not a model-supplied parameter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from cdm_ir.kernel.contracts import RecordScope

from .models import (
    CapabilitySpec,
    GroundedAction,
    ResultSizePolicy,
    ToolCallRequest,
)

if TYPE_CHECKING:
    from cdm_ir.ground.index import GroundIndex

    from .ground_writer import CapabilityGroundWriter


@dataclass(frozen=True, slots=True)
class CapabilityContext:
    spec: CapabilitySpec
    action: GroundedAction
    request: ToolCallRequest
    scope: RecordScope
    allowed_fact_refs: tuple[str, ...]
    session_ref: str
    writer: Any = None
    index: Any = None


__all__ = ["CapabilityContext", "ResultSizePolicy"]
