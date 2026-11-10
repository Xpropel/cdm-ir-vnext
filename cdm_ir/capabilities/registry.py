"""Explicit capability registry; discovery by arbitrary imports is intentionally absent."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from jsonschema import Draft202012Validator

from .models import CapabilitySpec


FORBIDDEN_ID_SEGMENTS = frozenset(("commit", "shell", "python"))


class CapabilityRegistry:
    def __init__(self, allowed_ids: Iterable[str] = ()) -> None:
        self._specs: dict[str, CapabilitySpec] = {}
        self._executors: dict[str, Callable[..., Any]] = {}
        self._dispositions: dict[str, str] = {}
        self._enabled: dict[str, bool] = {}
        self._allowed = frozenset(str(item) for item in allowed_ids)

    def register(
        self,
        spec: CapabilitySpec,
        executor: Callable[..., Any],
        *,
        disposition: str = "llm",
        enabled: bool | None = None,
    ) -> None:
        self._reject_forbidden_id(spec.capability_id)
        if spec.capability_id in self._specs:
            raise ValueError(f"duplicate capability id: {spec.capability_id}")
        if not callable(executor):
            raise TypeError("capability executor must be a registered callable")
        Draft202012Validator.check_schema(spec.input_schema)
        Draft202012Validator.check_schema(spec.output_schema)
        self._specs[spec.capability_id] = spec
        self._executors[spec.capability_id] = executor
        self._dispositions[spec.capability_id] = disposition
        self._enabled[spec.capability_id] = (
            bool(getattr(executor, "enabled", True)) if enabled is None else bool(enabled)
        )

    def resolve(self, capability_id: str, version: str) -> tuple[CapabilitySpec, Callable]:
        if self._allowed and capability_id not in self._allowed:
            raise PermissionError(f"capability is not allowlisted: {capability_id}")
        spec = self._specs.get(capability_id)
        if spec is None:
            raise KeyError(f"unknown capability: {capability_id}")
        if spec.version != version:
            raise ValueError(
                f"capability version mismatch: requested {version}, registered {spec.version}"
            )
        return spec, self._executors[capability_id]

    def specs(self) -> tuple[CapabilitySpec, ...]:
        return self.catalog()

    def is_enabled(self, capability_id: str) -> bool:
        return bool(self._enabled.get(capability_id, False))

    def disposition(self, capability_id: str) -> str:
        return self._dispositions.get(capability_id, "llm")

    def catalog(
        self,
        *,
        category: str | None = None,
        discipline: str | None = None,
        scope: str | None = None,
        read_only: bool | None = None,
        deterministic: bool | None = None,
        risk: str | None = None,
        disposition: str | None = None,
    ) -> tuple[CapabilitySpec, ...]:
        """Return stable metadata only; executors never cross the catalog boundary."""

        values = tuple(self._specs[key] for key in sorted(self._specs))
        return tuple(
            spec for spec in values
            if (category is None or spec.category == category)
            and (discipline is None or spec.discipline == discipline)
            and (scope is None or scope in spec.scopes)
            and (read_only is None or spec.read_only is read_only)
            and (deterministic is None or spec.deterministic is deterministic)
            and (risk is None or spec.risk == risk)
            and (disposition is None or self._dispositions.get(spec.capability_id) == disposition)
        )

    @staticmethod
    def _reject_forbidden_id(capability_id: str) -> None:
        for segment in capability_id.split("."):
            if segment.casefold() in FORBIDDEN_ID_SEGMENTS:
                raise ValueError(
                    f"capability id must not contain forbidden segment {segment!r}"
                )
