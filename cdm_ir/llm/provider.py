"""LLMProvider facade: one complete() interface over swappable CLI backends."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .backends.codex import codex_command, invoke_codex
from .backends.cursor import (
    cursor_command,
    cursor_prompt,
    extract_structured_text,
    invoke_cursor,
    parse_cursor_envelope,
)
from .cache import (
    LLMCache,
    cache_enabled_by_default,
    cache_key,
    canonical_schema,
    request_key,
)
from .errors import LLMProviderError
from .settings import (
    BACKEND,
    BACKEND_ENVIRONMENT_VARIABLE,
    CODEX_BINARY,
    CODEX_MODEL,
    CONCURRENCY_ENVIRONMENT_VARIABLE,
    CURSOR_BINARY,
    CURSOR_MODEL,
    DEFAULT_BACKEND,
    MAX_CONCURRENT_INVOCATIONS,
    MODEL,
    MODEL_ENVIRONMENT_VARIABLE,
    PROJECT_ROOT,
    REASONING_EFFORT,
    REFACTOR_ROOT,
    LLMSettings,
    resolve_llm_settings,
)
from .. import events as live_events


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """Final text and optional structured value returned by the provider."""

    text: str
    data: Any | None
    model: str = MODEL
    reasoning_effort: str = REASONING_EFFORT
    cache_hit: bool = False
    sample_index: int = 0
    cache_key: str | None = None
    backend: str = BACKEND


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """One item for ``LLMProvider.complete_many`` (order-preserving)."""

    prompt: str
    output_schema: str | Path | Mapping[str, Any] | None = None
    sample_index: int | None = None
    tag: Any = None


class LLMProvider:
    """Run bounded semantic tasks through a local CLI backend.

    Business modules call ``complete`` only. Cursor and Codex are child
    modules under ``cdm_ir.llm.backends`` and can be switched per instance.
    """

    def __init__(
        self,
        workspace: str | Path = PROJECT_ROOT,
        *,
        use_cache: bool | None = None,
        cache_dir: str | Path | None = None,
        backend: str | None = None,
        model: str | None = None,
    ) -> None:
        self.workspace = _inside_refactor_root(workspace)
        settings = resolve_llm_settings(backend=backend, model=model)
        self.backend = settings.backend
        self.model = settings.model
        self.reasoning_effort = settings.reasoning_effort
        self.settings = settings
        self.use_cache = (
            cache_enabled_by_default() if use_cache is None else bool(use_cache)
        )
        self._cache = LLMCache(cache_dir) if self.use_cache else None
        self._sample_counters: dict[str, int] = {}
        self._sample_lock = threading.Lock()

    @classmethod
    def cursor(
        cls,
        workspace: str | Path = PROJECT_ROOT,
        **kwargs: Any,
    ) -> "LLMProvider":
        kwargs.pop("backend", None)
        return cls(workspace, backend="cursor", **kwargs)

    @classmethod
    def codex(
        cls,
        workspace: str | Path = PROJECT_ROOT,
        **kwargs: Any,
    ) -> "LLMProvider":
        kwargs.pop("backend", None)
        return cls(workspace, backend="codex", **kwargs)

    def complete(
        self,
        prompt: str,
        *,
        output_schema: str | Path | Mapping[str, Any] | None = None,
        sample_index: int | None = None,
    ) -> LLMResponse:
        if not prompt.strip():
            raise ValueError("prompt must not be empty")

        schema_text = self._schema_text(output_schema)
        schema_canonical = canonical_schema(schema_text)
        base_key = request_key(
            prompt=prompt,
            schema_canonical=schema_canonical,
            model=self.model,
            reasoning_effort=self.reasoning_effort,
        )
        if sample_index is None:
            with self._sample_lock:
                sample_index = self._sample_counters.get(base_key, 0)
                self._sample_counters[base_key] = int(sample_index) + 1
        else:
            with self._sample_lock:
                current = self._sample_counters.get(base_key, 0)
                self._sample_counters[base_key] = max(current, int(sample_index) + 1)

        if self._cache is not None:
            cached = self._cache.get(
                base_key=base_key, sample_index=sample_index
            )
            if cached is not None:
                text = str(cached["response_text"])
                try:
                    data = json.loads(text) if schema_text is not None else None
                except json.JSONDecodeError:
                    cached = None
                if cached is not None:
                    live_events.emit(
                        "llm_cache_hit",
                        base_key=base_key,
                        sample_index=int(sample_index),
                        backend=self.backend,
                        model=self.model,
                    )
                    return LLMResponse(
                        text=text,
                        data=data,
                        model=str(cached.get("model") or self.model),
                        reasoning_effort=str(
                            cached.get("reasoning_effort") or self.reasoning_effort
                        ),
                        cache_hit=True,
                        sample_index=int(sample_index),
                        cache_key=cache_key(base_key, sample_index),
                        backend=self.backend,
                    )

        text = self._invoke_codex(prompt, schema_text)
        if schema_text is not None:
            text = extract_structured_text(text)
        data = json.loads(text) if schema_text is not None else None
        stored_key: str | None = None
        if self._cache is not None:
            stored_key = self._cache.put(
                base_key=base_key,
                sample_index=sample_index,
                prompt=prompt,
                schema_canonical=schema_canonical,
                model=self.model,
                reasoning_effort=self.reasoning_effort,
                response_text=text,
            )
        return LLMResponse(
            text=text,
            data=data,
            model=self.model,
            reasoning_effort=self.reasoning_effort,
            cache_hit=False,
            sample_index=int(sample_index),
            cache_key=stored_key,
            backend=self.backend,
        )

    def _invoke_codex(self, prompt: str, schema_text: str | None) -> str:
        """Dispatch to the selected backend. Tests patch this hook."""

        if self.backend == "cursor":
            return invoke_cursor(prompt, schema_text, model=self.model)
        return invoke_codex(
            prompt,
            schema_text,
            model=self.model,
            reasoning_effort=self.reasoning_effort,
            workspace=self.workspace,
        )

    def _schema_text(
        self,
        output_schema: str | Path | Mapping[str, Any] | None,
    ) -> str | None:
        if output_schema is None:
            return None
        if isinstance(output_schema, Mapping):
            return json.dumps(output_schema, ensure_ascii=False, indent=2)
        schema_path = _inside_refactor_root(output_schema)
        return schema_path.read_text(encoding="utf-8")

    def complete_json(
        self,
        prompt: str,
        *,
        output_schema: str | Path | Mapping[str, Any],
    ) -> Any:
        return self.complete(prompt, output_schema=output_schema).data

    def complete_many(
        self,
        requests: Sequence[LLMRequest],
        *,
        max_workers: int = MAX_CONCURRENT_INVOCATIONS,
    ) -> list[LLMResponse | BaseException]:
        if max_workers < 1:
            raise ValueError("max_workers must be >= 1")
        if not requests:
            return []
        if len(requests) == 1:
            try:
                return [self.complete(
                    requests[0].prompt,
                    output_schema=requests[0].output_schema,
                    sample_index=requests[0].sample_index,
                )]
            except BaseException as error:  # noqa: BLE001 - per-item capture
                return [error]

        results: list[LLMResponse | BaseException | None] = [None] * len(requests)

        def _run(index: int, request: LLMRequest) -> None:
            try:
                results[index] = self.complete(
                    request.prompt,
                    output_schema=request.output_schema,
                    sample_index=request.sample_index,
                )
            except BaseException as error:  # noqa: BLE001 - per-item capture
                results[index] = error

        workers = min(max_workers, len(requests), MAX_CONCURRENT_INVOCATIONS)
        print(
            f"[llm] complete_many backend={self.backend} model={self.model} "
            f"n={len(requests)} workers={workers}",
            flush=True,
        )
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_run, index, request)
                for index, request in enumerate(requests)
            ]
            for future in as_completed(futures):
                future.result()
        return [item if item is not None else RuntimeError("missing result") for item in results]


def ask_llm(
    prompt: str,
    *,
    output_schema: str | Path | Mapping[str, Any] | None = None,
    workspace: str | Path = PROJECT_ROOT,
) -> LLMResponse:
    return LLMProvider(workspace=workspace).complete(
        prompt,
        output_schema=output_schema,
    )


def _inside_refactor_root(path: str | Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(REFACTOR_ROOT.resolve())
    except ValueError as error:
        raise ValueError(
            f"path must remain inside {REFACTOR_ROOT}: {resolved}"
        ) from error
    return resolved


__all__ = [
    "BACKEND",
    "BACKEND_ENVIRONMENT_VARIABLE",
    "CODEX_BINARY",
    "CODEX_MODEL",
    "CONCURRENCY_ENVIRONMENT_VARIABLE",
    "CURSOR_BINARY",
    "CURSOR_MODEL",
    "DEFAULT_BACKEND",
    "LLMProvider",
    "LLMProviderError",
    "LLMRequest",
    "LLMResponse",
    "LLMSettings",
    "MAX_CONCURRENT_INVOCATIONS",
    "MODEL",
    "MODEL_ENVIRONMENT_VARIABLE",
    "PROJECT_ROOT",
    "REASONING_EFFORT",
    "ask_llm",
    "codex_command",
    "cursor_command",
    "cursor_prompt",
    "extract_structured_text",
    "parse_cursor_envelope",
    "resolve_llm_settings",
]
