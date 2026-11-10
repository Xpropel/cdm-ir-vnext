"""Fail-closed placeholders for catalog ids that are not enabled in this wave."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from cdm_ir.capabilities.envelope import wrap_error


def not_enabled_executor(capability_id: str) -> Callable[..., Any]:
    def execute(parameters: Mapping[str, Any], context: Any) -> Mapping[str, Any]:
        del parameters, context
        return wrap_error(
            capability_id,
            "not_enabled",
            f"本波未启用 {capability_id}。",
        )

    execute.capability_id = capability_id
    execute.enabled = False
    return execute


__all__ = ["not_enabled_executor"]
