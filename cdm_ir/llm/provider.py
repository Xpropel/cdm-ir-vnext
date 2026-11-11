"""LLMProvider facade: one complete() interface over swappable CLI and HTTP backends."""

from __future__ import annotations

import functools
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .backends.codex import codex_command, invoke_codex
from .backends.cursor import (
    cursor_command,
    cursor_prompt,
    extract_structured_text,
    invoke_cursor,
    parse_cursor_envelope,
)
from .backends.openai_http import (
    HttpBackendError,
    HttpCompletion,
    ImageInput,
    as_image_inputs,
    build_messages,
    credential_key_resolver,
    ensure_enabled,
    invoke_openai_http,
    redact_secrets,
    request_identity,
    validate_base_url,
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
    HTTP_BACKENDS,
    MAX_CONCURRENT_INVOCATIONS,
    MODEL,
    MODEL_ENVIRONMENT_VARIABLE,
    PROJECT_ROOT,
    REASONING_EFFORT,
    REFACTOR_ROOT,
    VISION_MODELS,
    LLMSettings,
    http_reasoning_effort,
    resolve_http_base_url,
    resolve_http_call,
    resolve_http_key_ref,
    resolve_llm_settings,
)
from .. import events as live_events


SCHEMA_ERROR_CHARS = 200
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """Final text and optional structured value returned by the provider.

    ``usage``, ``finish_reason`` and ``latency_ms`` come from HTTP backends; CLI
    backends report ``{}`` and ``""``, and cache hits report ``{}`` and 0 ms.
    """

    text: str
    data: Any | None
    model: str = MODEL
    reasoning_effort: str = REASONING_EFFORT
    cache_hit: bool = False
    sample_index: int = 0
    cache_key: str | None = None
    backend: str = BACKEND
    usage: Mapping[str, int] = field(default_factory=dict)
    finish_reason: str = ""
    latency_ms: int = 0


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """One item for ``LLMProvider.complete_many`` (order-preserving).

    ``timeout_s``, ``thinking`` and ``max_tokens`` as in ``LLMProvider.complete``. An
    explicit ``timeout_s`` counts from the ``complete_many`` call, so it includes time
    queued behind other items; without one, each item gets its default budget from the
    moment it starts running.
    """

    prompt: str
    output_schema: str | Path | Mapping[str, Any] | None = None
    sample_index: int | None = None
    tag: Any = None
    images: tuple[ImageInput, ...] = ()
    timeout_s: float | None = None
    thinking: str | None = None
    max_tokens: int | None = None


class LLMProvider:
    """Run bounded semantic tasks through a CLI (cursor, codex) or HTTP (deepseek) backend.

    Business modules call ``complete`` only. Backends are child modules under
    ``cdm_ir.llm.backends`` and can be switched per instance. ``base_url`` and
    ``key_resolver`` apply to HTTP backends; by default the key is resolved per
    call through ``cdm_ir.vnext.credentials.resolve_api_key``.
    """

    def __init__(
        self,
        workspace: str | Path = PROJECT_ROOT,
        *,
        use_cache: bool | None = None,
        cache_dir: str | Path | None = None,
        backend: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        key_resolver: Callable[[], str] | None = None,
    ) -> None:
        settings = resolve_llm_settings(backend=backend, model=model)
        http = settings.backend in HTTP_BACKENDS
        # HTTP backends never run in a working directory; only CLI ones need the root check.
        self.workspace = (
            _resolve_project_path(workspace) if http else _inside_refactor_root(workspace)
        )
        self.backend = settings.backend
        self.model = settings.model
        self.reasoning_effort = settings.reasoning_effort
        self.settings = settings
        self.base_url: str | None = None
        self._key_resolver: Callable[[], str] | None = None
        if http:
            self.base_url = validate_base_url(
                base_url or resolve_http_base_url(self.backend)
            )
            self._key_resolver = key_resolver or credential_key_resolver(
                resolve_http_key_ref(self.backend)
            )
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

    @classmethod
    def deepseek(
        cls,
        workspace: str | Path = PROJECT_ROOT,
        **kwargs: Any,
    ) -> "LLMProvider":
        kwargs.pop("backend", None)
        return cls(workspace, backend="deepseek", **kwargs)

    def complete(
        self,
        prompt: str,
        *,
        output_schema: str | Path | Mapping[str, Any] | None = None,
        sample_index: int | None = None,
        images: Sequence[ImageInput | bytes] = (),
        timeout_s: float | None = None,
        thinking: str | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Answer one prompt, from the cache when possible.

        ``sample_index=None`` takes the next unused sample number for this request
        in this process, so a repeated request is a cache miss and a new model
        call. Pass ``sample_index=0`` for one stable, cacheable answer per request.

        HTTP backends only: ``images`` (vision models only); the call's thinking level,
        output budget and wall-clock budget: ``thinking`` (``off``, ``low``, ``high``,
        ``max``, or ``configured``), ``max_tokens`` and ``timeout_s`` (the whole call,
        counted from here; cache hits are served even when it is spent). What is not
        passed comes from ``settings.resolve_http_call``: a call that passes only a level
        gets that level's budgets, and a call that passes no level runs off; only
        ``configured`` reads ``CDM_IR_LLM_HTTP_THINKING``. The level is reported as
        ``reasoning_effort`` (``none`` when off). Strict output checks: the whole text
        must be JSON matching ``output_schema``, else ``HttpBackendError``. Image sha256s
        and ``request_identity`` (wire, level, output budget, ...) are folded into the
        keyed prompt, so ``request_key`` is unchanged. Cached HTTP answers are re-checked
        on every read; a failing entry counts as a miss. CLI backends ignore ``thinking``
        and ``max_tokens`` with a logged warning.
        """

        return self._complete(
            prompt,
            output_schema,
            sample_index,
            images,
            timeout_s,
            time.monotonic(),
            thinking,
            max_tokens,
        )

    def _complete(
        self,
        prompt: str,
        output_schema: str | Path | Mapping[str, Any] | None,
        sample_index: int | None,
        images: Sequence[ImageInput | bytes],
        timeout_s: float | None,
        started: float,
        thinking: str | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        if not prompt.strip():
            raise ValueError("prompt must not be empty")
        image_inputs = as_image_inputs(images)
        http = self.backend in HTTP_BACKENDS
        budget_s = 0.0
        reasoning_effort = self.reasoning_effort
        level = "off"
        if http:
            call = resolve_http_call(thinking=thinking, max_tokens=max_tokens, timeout_s=timeout_s)
            level, max_tokens, budget_s = call.thinking, call.max_tokens, call.timeout_s
            reasoning_effort = http_reasoning_effort(level)
        elif thinking is not None or max_tokens is not None:
            _warn_ignored(self.backend)
        if image_inputs and not http:
            raise LLMProviderError(f"backend {self.backend!r} does not accept image input")
        if image_inputs and self.model not in VISION_MODELS:
            raise LLMProviderError(
                f"model {self.model!r} cannot read images; vision models: "
                f"{', '.join(sorted(VISION_MODELS))}"
            )

        schema_text = self._schema_text(output_schema)
        schema_canonical = canonical_schema(schema_text)
        if http and schema_canonical is not None:
            _schema_validator(schema_canonical)
        keyed_prompt = (
            self._keyed_prompt(
                prompt, schema_text, image_inputs, thinking=level, max_tokens=max_tokens
            )
            if http
            else prompt
        )
        base_key = request_key(
            prompt=keyed_prompt,
            schema_canonical=schema_canonical,
            model=self.model,
            reasoning_effort=reasoning_effort,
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
                    data = self._decode(text, schema_canonical)
                except (json.JSONDecodeError, HttpBackendError):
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
                        reasoning_effort=str(cached.get("reasoning_effort") or reasoning_effort),
                        cache_hit=True,
                        sample_index=int(sample_index),
                        cache_key=cache_key(base_key, sample_index),
                        backend=self.backend,
                        finish_reason="stop" if http else "",
                    )

        usage: Mapping[str, int] = {}
        finish_reason = ""
        if http:
            completion = self._invoke_http(
                prompt,
                schema_text,
                image_inputs,
                budget_s - (time.monotonic() - started),
                thinking=level,
                max_tokens=max_tokens,
            )
            text = completion.text
            usage = dict(completion.usage)
            finish_reason = completion.finish_reason
            latency_ms = completion.latency_ms
        else:
            invoked = time.monotonic()
            text = self._invoke_codex(prompt, schema_text)
            latency_ms = int(round((time.monotonic() - invoked) * 1000))
            if schema_text is not None:
                text = extract_structured_text(text)
        data = self._decode(text, schema_canonical)
        stored_key: str | None = None
        if self._cache is not None:
            stored_key = self._cache.put(
                base_key=base_key,
                sample_index=sample_index,
                prompt=keyed_prompt,
                schema_canonical=schema_canonical,
                model=self.model,
                reasoning_effort=reasoning_effort,
                response_text=text,
            )
        return LLMResponse(
            text=text,
            data=data,
            model=self.model,
            reasoning_effort=reasoning_effort,
            cache_hit=False,
            sample_index=int(sample_index),
            cache_key=stored_key,
            backend=self.backend,
            usage=usage,
            finish_reason=finish_reason,
            latency_ms=latency_ms,
        )

    def _invoke_codex(self, prompt: str, schema_text: str | None) -> str:
        """Dispatch to the selected CLI backend. Tests patch this hook."""

        if self.backend == "cursor":
            return invoke_cursor(prompt, schema_text, model=self.model)
        return invoke_codex(
            prompt,
            schema_text,
            model=self.model,
            reasoning_effort=self.reasoning_effort,
            workspace=self.workspace,
        )

    def _invoke_http(
        self,
        prompt: str,
        schema_text: str | None,
        images: Sequence[ImageInput],
        timeout_s: float,
        *,
        thinking: str,
        max_tokens: int,
    ) -> HttpCompletion:
        """Dispatch to the HTTP backend; ``timeout_s`` is what is left of the call budget."""

        ensure_enabled()
        if timeout_s <= 0:
            raise HttpBackendError(
                "timeout", f"{self.backend} call budget was spent before the request was sent"
            )
        preparing = time.monotonic()
        messages = build_messages(prompt, schema_text=schema_text, images=images)
        return invoke_openai_http(
            base_url=str(self.base_url),
            model=self.model,
            messages=messages,
            key_resolver=self._key_resolver,
            timeout_s=timeout_s - (time.monotonic() - preparing),
            max_tokens=max_tokens,
            json_mode=schema_text is not None,
            backend=self.backend,
            thinking=thinking,
        )

    def _keyed_prompt(
        self,
        prompt: str,
        schema_text: str | None,
        images: Sequence[ImageInput],
        *,
        thinking: str,
        max_tokens: int,
    ) -> str:
        envelope: dict[str, Any] = {
            "backend": self.backend,
            "request": request_identity(
                base_url=str(self.base_url),
                json_mode=schema_text is not None,
                thinking=thinking,
                max_tokens=max_tokens,
                images=bool(images),
            ),
        }
        if images:
            envelope["images"] = [image.sha256 for image in images]
        encoded = json.dumps(
            envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return f"{prompt}\n\n[request-envelope] {encoded}"

    def _decode(self, text: str, schema_canonical: str | None) -> Any:
        if schema_canonical is None:
            return None
        if self.backend not in HTTP_BACKENDS:
            return json.loads(text)
        return _validated_json(text, schema_canonical)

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
        started = time.monotonic()
        if len(requests) == 1:
            try:
                return [self._complete_request(requests[0], started)]
            except BaseException as error:  # noqa: BLE001 - per-item capture
                return [error]

        results: list[LLMResponse | BaseException | None] = [None] * len(requests)

        def _run(index: int, request: LLMRequest) -> None:
            try:
                results[index] = self._complete_request(request, started)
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

    def _complete_request(self, request: LLMRequest, submitted: float) -> LLMResponse:
        started = submitted if request.timeout_s is not None else time.monotonic()
        return self._complete(
            request.prompt,
            request.output_schema,
            request.sample_index,
            request.images,
            request.timeout_s,
            started,
            request.thinking,
            request.max_tokens,
        )


@functools.cache
def _warn_ignored(backend: str) -> None:
    _LOGGER.warning(
        "backend %r ignores thinking and max_tokens; they apply to HTTP backends only", backend
    )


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


@functools.lru_cache(maxsize=64)
def _schema_validator(schema_canonical: str) -> Any:
    """Checked validator for one output schema (draft 2020-12 unless ``$schema`` says otherwise)."""

    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    from jsonschema.validators import validator_for

    try:
        schema = json.loads(schema_canonical)
    except json.JSONDecodeError as error:
        raise ValueError(f"output_schema is not valid JSON: {error.msg}") from None
    validator_class = validator_for(schema, default=Draft202012Validator)
    try:
        validator_class.check_schema(schema)
    except SchemaError as error:
        raise ValueError(f"output_schema is not a valid JSON Schema: {error.message}") from None
    return validator_class(schema)


def _validated_json(text: str, schema_canonical: str) -> Any:
    from jsonschema.exceptions import best_match

    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except json.JSONDecodeError as error:
        raise HttpBackendError(
            "invalid_json", f"response is not valid JSON ({error.msg} at char {error.pos})"
        ) from None
    except RecursionError:
        raise HttpBackendError("invalid_json", "response JSON is nested too deeply") from None
    except ValueError as error:
        # NaN/Infinity, or an integer longer than sys.get_int_max_str_digits().
        raise HttpBackendError(
            "invalid_json", f"response JSON is not usable: {str(error)[:SCHEMA_ERROR_CHARS]}"
        ) from None
    try:
        problem = best_match(_schema_validator(schema_canonical).iter_errors(data))
    except RecursionError:
        raise HttpBackendError(
            "schema_mismatch", "response is nested too deeply to check against output_schema"
        ) from None
    if problem is not None:
        location = "/".join(str(part) for part in problem.absolute_path) or "<root>"
        raise HttpBackendError(
            "schema_mismatch",
            redact_secrets(
                f"response does not match output_schema at {location}: "
                f"{problem.message[:SCHEMA_ERROR_CHARS]}"
            ),
        )
    return data


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON number")


def _resolve_project_path(path: str | Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    return candidate.resolve()


def _inside_refactor_root(path: str | Path) -> Path:
    resolved = _resolve_project_path(path)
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
    "HTTP_BACKENDS",
    "HttpBackendError",
    "HttpCompletion",
    "ImageInput",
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
    "VISION_MODELS",
    "ask_llm",
    "codex_command",
    "cursor_command",
    "cursor_prompt",
    "extract_structured_text",
    "parse_cursor_envelope",
    "resolve_llm_settings",
]
