"""Cache observation contracts; cache hits are never correctness evidence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol


class ReadThroughCache(Protocol):
    def get(self, namespace: str, content_key: str) -> Mapping[str, Any] | None: ...

    def put(self, namespace: str, content_key: str, value: Mapping[str, Any]) -> None: ...


class ArtifactCache(ReadThroughCache, Protocol): ...


class ToolResultCache(ReadThroughCache, Protocol): ...


class ContextCache(ReadThroughCache, Protocol): ...


class SemanticTaskCache(ReadThroughCache, Protocol): ...


@dataclass(frozen=True, slots=True)
class PrefixCacheObservation:
    provider: str
    model: str
    request_id: str
    read_tokens: int
    write_tokens: int
    reported_by_provider: bool


class PrefixCacheObserver(Protocol):
    def record(self, observation: PrefixCacheObservation) -> None: ...


# A process-external KV cache is intentionally absent. Provider prefix-cache usage is
# observed through ModelUsage; a real KV implementation belongs only to self-hosted inference.
