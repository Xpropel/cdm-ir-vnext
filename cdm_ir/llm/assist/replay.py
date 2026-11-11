"""Replay, recording and scripted providers (§3.17). Tests never touch the network.

Samples live at ``<fixture_dir>/<task_id>/<request hash>.json``; the fixture
directory is always a parameter (core: ``tests/fixtures/assist_replay/core/``,
column/slab: ``tests/fixtures/assist_replay/column_slab/``). A missing sample
raises ``ReplayMiss``, which ``AssistRunner.run`` lets through so the test fails.

The request hash covers the provider identity: backend, model, and either the
backend's identity of the request (``request_identity``: wire, base URL, level,
output budget, image preparation, ...) or, for providers without one, reasoning
effort, request params, base URL and image preparation. A sample stores the
request identity it was recorded with, and ``ReplayProvider`` answers
``request_identity`` from the samples of the task recorded at the same level,
output budget and image use, so neither the backend code nor environment
variables of the replaying process change the hash. Samples of one task and
call that disagree on it are a harness error: re-record them together.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .audit import utc_now
from .config import DEFAULT_TEXT_MODEL, RECORD_ENV, switch_on
from .contract import AssistHarnessError, AssistProvider, AssistRequest, ProviderReply, canonical_json, plain
from .runner import backend_image_preparation, backend_request_identity


SAMPLE_RECORD_TYPE = "AssistReplaySample"
SAMPLE_SCHEMA_VERSION = "1.2.0"
DEFAULT_REPLAY_BACKEND = "deepseek"


class ReplayMiss(AssistHarnessError):
    """No recorded sample for a request."""


class ScriptExhausted(AssistHarnessError):
    """A ``ScriptedProvider`` was called more often than it has scripted responses."""


def sample_path(fixture_dir: str | Path, task_id: str, request_hash: str) -> Path:
    return Path(fixture_dir) / task_id / f"{request_hash.split(':', 1)[-1]}.json"


def _optional_mapping(value: Any) -> dict[str, Any] | None:
    return dict(plain(value)) if isinstance(value, Mapping) and value else None


def _call(thinking: str, max_tokens: int | None) -> dict[str, Any]:
    return {"thinking": thinking, "max_tokens": max_tokens}


class ReplayProvider:
    """Answers from recorded samples, keyed by request hash.

    Model and backend must be those of the provider that recorded the samples
    (defaults: the DeepSeek text model); the request identity comes from the
    samples (see the module docstring). Without a recorded sample for a call,
    the identity is what the backend gives now, so the request misses with the
    path to record. ``ReplayProvider.like(provider)`` copies a live provider's
    identity, for providers without per-request identities.
    """

    def __init__(
        self,
        fixture_dir: str | Path,
        *,
        model: str = DEFAULT_TEXT_MODEL,
        backend: str = DEFAULT_REPLAY_BACKEND,
        reasoning_effort: str = "none",
        request_params: Mapping[str, Any] | None = None,
        base_url: str | None = None,
        image_preparation: Mapping[str, Any] | None = None,
    ) -> None:
        self.fixture_dir = Path(fixture_dir)
        self.model = model
        self.backend = backend
        self.reasoning_effort = reasoning_effort
        self.request_params = dict(request_params or {})
        self.base_url = base_url
        self.image_preparation = (
            backend_image_preparation(backend) if image_preparation is None else dict(image_preparation)
        )
        self.calls: list[AssistRequest] = []
        self._recorded: dict[str, list[Mapping[str, Any]]] = {}
        self._lock = threading.Lock()

    def request_identity(
        self, *, task_id: str, thinking: str, max_tokens: int, images: bool, prompt_version: str | None = None
    ) -> dict[str, Any] | None:
        """The identity recorded in the task's samples for this call (same backend, model and,
        when given, prompt version), else the backend's."""

        wanted = _call(thinking, max_tokens)
        found = {
            canonical_json(sample.get("request_identity")): sample.get("request_identity")
            for sample in self._samples(task_id)
            if sample.get("call") == wanted
            and bool(sample.get("image_sha256")) == bool(images)
            and sample.get("backend") == self.backend
            and sample.get("model") == self.model
            and (prompt_version is None or sample.get("prompt_version") == prompt_version)
        }
        if len(found) > 1:
            raise AssistHarnessError(
                f"replay samples of {task_id} at thinking={thinking}, max_tokens={max_tokens} "
                f"disagree on the request identity ({len(found)} versions); re-record them together"
            )
        if found:
            (identity,) = found.values()
            return dict(identity) if isinstance(identity, Mapping) else None
        return backend_request_identity(
            self.backend, thinking=thinking, max_tokens=max_tokens, images=images, base_url=self.base_url
        )

    def _samples(self, task_id: str) -> list[Mapping[str, Any]]:
        with self._lock:
            cached = self._recorded.get(task_id)
            if cached is not None:
                return cached
            samples = []
            folder = self.fixture_dir / task_id
            for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
                try:
                    sample = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(sample, Mapping) and sample.get("record_type") == SAMPLE_RECORD_TYPE:
                    samples.append(sample)
            self._recorded[task_id] = samples
            return samples

    @classmethod
    def like(cls, provider: AssistProvider, fixture_dir: str | Path) -> "ReplayProvider":
        """Replay provider with the identity of ``provider`` (which is not called)."""

        return cls(
            fixture_dir,
            model=str(provider.model),
            backend=str(provider.backend),
            reasoning_effort=str(getattr(provider, "reasoning_effort", None) or "none"),
            request_params=dict(getattr(provider, "request_params", None) or {}),
            base_url=getattr(provider, "base_url", None) or None,
            image_preparation=_optional_mapping(getattr(provider, "image_preparation", None)) or {},
        )

    def complete(self, request: AssistRequest) -> ProviderReply:
        self.calls.append(request)
        path = sample_path(self.fixture_dir, request.task_id, request.request_hash)
        if not path.is_file():
            raise ReplayMiss(
                f"no replay sample for {request.task_id} (prompt version "
                f"{request.prompt_version}), request {request.request_hash}; expected {path}. "
                f"Re-record with {RECORD_ENV}=1 and a live provider after any prompt, "
                "schema, rules or provider identity change."
            )
        sample = json.loads(path.read_text(encoding="utf-8"))
        if sample.get("request_hash") != request.request_hash or sample.get("task") != request.task_id:
            raise ReplayMiss(f"replay sample {path} does not belong to {request.request_hash}")
        response = sample.get("response") or {}
        return ProviderReply(
            text=str(response.get("text") or ""),
            model=str(sample.get("model") or self.model),
            finish_reason=str(response.get("finish_reason") or "stop"),
            usage=response.get("usage") or {},
            latency_ms=response.get("latency_ms"),
        )


class RecordingProvider:
    """Wraps a live provider and writes one replay sample per answered request."""

    def __init__(
        self,
        inner: AssistProvider,
        fixture_dir: str | Path,
        *,
        note: str | None = None,
    ) -> None:
        self.inner = inner
        self.fixture_dir = Path(fixture_dir)
        self.note = note

    @property
    def model(self) -> str:
        return self.inner.model

    @property
    def backend(self) -> str:
        return self.inner.backend

    @property
    def reasoning_effort(self) -> str:
        return str(getattr(self.inner, "reasoning_effort", None) or "none")

    @property
    def request_params(self) -> Mapping[str, Any]:
        return dict(getattr(self.inner, "request_params", None) or {})

    @property
    def base_url(self) -> str | None:
        return getattr(self.inner, "base_url", None) or None

    @property
    def image_preparation(self) -> Mapping[str, Any] | None:
        return _optional_mapping(getattr(self.inner, "image_preparation", None))

    def request_identity(self, **call: Any) -> Mapping[str, Any] | None:
        identity = getattr(self.inner, "request_identity", None)
        return identity(**call) if callable(identity) else None

    def available(self) -> bool:
        check = getattr(self.inner, "available", None)
        return bool(check()) if callable(check) else True

    def complete(self, request: AssistRequest) -> ProviderReply:
        reply = self.inner.complete(request)
        sample = {
            "schema_version": SAMPLE_SCHEMA_VERSION,
            "record_type": SAMPLE_RECORD_TYPE,
            "task": request.task_id,
            "prompt_version": request.prompt_version,
            "request_hash": request.request_hash,
            "model": reply.model or self.model,
            "backend": self.backend,
            "reasoning_effort": (
                self.reasoning_effort
                if request.identity is None
                else "none" if request.thinking == "off" else request.thinking
            ),
            "request_params": dict(self.request_params),
            "base_url": self.base_url,
            "image_preparation": self.image_preparation,
            "image_sha256": [image.sha256 for image in request.images],
            "call": _call(request.thinking, request.max_tokens),
            "request_identity": None if request.identity is None else plain(dict(request.identity)),
            "recorded_at": utc_now(),
            "note": self.note,
            "prompt": request.prompt,
            "response": {
                "text": reply.text,
                "finish_reason": reply.finish_reason,
                "usage": dict(reply.usage),
                "latency_ms": reply.latency_ms,
            },
        }
        target = sample_path(self.fixture_dir, request.task_id, request.request_hash)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(sample, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return reply


class ScriptedProvider:
    """Unit-test provider fed with adversarial or failing answers.

    ``script`` is either a callable ``(AssistRequest) -> answer`` or a sequence
    of answers consumed one per call. An answer is a mapping or list (sent as
    JSON), a string (sent as is), a ``ProviderReply``, or an exception (raised).
    ``on_call`` runs before each answer, e.g. to advance a fake clock;
    ``identity`` (called with ``task_id``, ``prompt_version``, ``thinking``,
    ``max_tokens``, ``images``) stands in for a backend's per-request identity.
    """

    def __init__(
        self,
        script: Callable[[AssistRequest], Any] | Sequence[Any],
        *,
        model: str = "scripted-model",
        backend: str = "scripted",
        reasoning_effort: str = "none",
        request_params: Mapping[str, Any] | None = None,
        base_url: str | None = None,
        image_preparation: Mapping[str, Any] | None = None,
        on_call: Callable[[AssistRequest], None] | None = None,
        identity: Callable[..., Mapping[str, Any] | None] | None = None,
    ) -> None:
        self.model = model
        self.backend = backend
        self.reasoning_effort = reasoning_effort
        self.request_params = dict(request_params or {})
        self.base_url = base_url
        self.image_preparation = dict(image_preparation) if image_preparation else None
        self.calls: list[AssistRequest] = []
        self._on_call = on_call
        self._identity = identity
        self._lock = threading.Lock()
        if callable(script):
            self._fn: Callable[[AssistRequest], Any] | None = script
            self._queue: list[Any] = []
        else:
            self._fn = None
            self._queue = list(script)

    def complete(self, request: AssistRequest) -> ProviderReply:
        with self._lock:
            self.calls.append(request)
            if self._fn is None:
                if not self._queue:
                    raise ScriptExhausted(
                        f"no scripted answer left for call {len(self.calls)} ({request.task_id})"
                    )
                answer = self._queue.pop(0)
        if self._on_call is not None:
            self._on_call(request)
        if self._fn is not None:
            answer = self._fn(request)
        return as_reply(answer, model=self.model)

    def request_identity(self, **call: Any) -> Mapping[str, Any] | None:
        return None if self._identity is None else self._identity(**call)


def is_offline_provider(provider: Any) -> bool:
    """True only for the shipped ``ReplayProvider`` and ``ScriptedProvider`` (and a
    ``RecordingProvider`` around one) running their own ``complete``. Only these
    may run past ``CDM_IR_REAL_LLM_DISABLED`` and without an explicit
    ``AssistConfig``; a provider cannot declare itself offline."""

    for _ in range(8):
        try:
            if "complete" in vars(provider):
                return False
        except TypeError:
            pass
        method = getattr(type(provider), "complete", None)
        if isinstance(provider, RecordingProvider) and method is RecordingProvider.complete:
            provider = provider.inner
            continue
        return (isinstance(provider, ReplayProvider) and method is ReplayProvider.complete) or (
            isinstance(provider, ScriptedProvider) and method is ScriptedProvider.complete
        )
    return False


def as_reply(answer: Any, *, model: str | None = None) -> ProviderReply:
    if isinstance(answer, BaseException):
        raise answer
    if isinstance(answer, ProviderReply):
        return answer
    if isinstance(answer, str):
        return ProviderReply(text=answer, model=model)
    if isinstance(answer, (Mapping, list)):
        return ProviderReply(text=json.dumps(answer, ensure_ascii=False), model=model)
    raise TypeError(f"unsupported scripted answer {type(answer).__name__}")


def replay_provider(
    fixture_dir: str | Path,
    *,
    live: Callable[[], AssistProvider] | None = None,
    environ: Mapping[str, str] | None = None,
    note: str | None = None,
    **identity: Any,
) -> AssistProvider:
    """``RecordingProvider(live())`` under ``CDM_IR_ASSIST_RECORD=1``; otherwise a
    ``ReplayProvider`` — with ``live()``'s identity when ``live`` is given and no
    identity keywords are (``live()`` is constructed but never called), else
    with ``identity``."""

    env = os.environ if environ is None else environ
    if switch_on(env.get(RECORD_ENV)):
        if live is None:
            raise RuntimeError(f"{RECORD_ENV}=1 needs a live provider factory")
        return RecordingProvider(live(), fixture_dir, note=note)
    if live is not None and not identity:
        return ReplayProvider.like(live(), fixture_dir)
    return ReplayProvider(fixture_dir, **identity)


__all__ = [
    "DEFAULT_REPLAY_BACKEND",
    "RecordingProvider",
    "ReplayMiss",
    "ReplayProvider",
    "SAMPLE_RECORD_TYPE",
    "ScriptExhausted",
    "ScriptedProvider",
    "as_reply",
    "is_offline_provider",
    "replay_provider",
    "sample_path",
]
