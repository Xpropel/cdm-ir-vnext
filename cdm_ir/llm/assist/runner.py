"""AssistRunner (§3.4–3.13): one request contract in, verified items out.

``run`` validates the task and the candidates first (caller bugs raise
``AssistRequestError`` before anything is sent), then applies the switches
(§3.14) and, per batch, reads the cache (§3.10) or sends one model request
within the budget (§3.11), checks the raw response (V1, V7), lets the task
verify it (V2–V9) and writes the audit (§3.13). Every runtime failure —
provider errors, malformed or hostile replies, a task's ``verify`` or
``halve`` raising (``AssertionError`` included), audit or cache trouble —
becomes an outcome status (§3.7, §3.12); only ``AssistHarnessError`` (a
missing replay sample, an exhausted script) propagates.

A task runs at its ``thinking`` level: each request carries the level, the
level's output budget (``AssistRequest.max_tokens``) and the admitted timeout,
and its hash covers the provider's identity of exactly that request
(``request_identity``). A run whose window is shorter than the level's floor
sends nothing (``budget_too_small_for_level``); a reply cut off while
reasoning took the output budget is not split (``reasoning_truncated``).

Nothing on the coordinating thread can outlast the run: cache reads and
writes get ``cache_timeout_s`` (a slow read is a miss), ``verify`` gets the
time left before the run is abandoned (at least 0.25 s), and every wait is
also bounded on the real monotonic clock, so an injected clock that
freezes, runs backwards or raises cannot stretch a run.
"""

from __future__ import annotations

import dataclasses
import functools
import io
import json
import math
import random
import re
import threading
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

from jsonschema.exceptions import best_match
from jsonschema.validators import Draft202012Validator, validator_for

from ..cache import LLMCache, request_key
from ..task_runner import build_prompt_envelope
from .audit import (
    RECORD_CALL,
    RECORD_RUN,
    RECORD_VISION_CHECK,
    AssistAuditLog,
    AssistCallContext,
    scrub_secrets,
    utc_now,
)
from .budget import DEFAULT_ABANDON_GRACE_S, STOP_POLL_S, AssistBudget, BudgetTracker, level_budget
from .config import DEFAULT_TEXT_MODEL, AssistConfig
from .contract import (
    AssistAnswerRejected,
    AssistCandidates,
    AssistHarnessError,
    AssistImage,
    AssistItemResult,
    AssistOutcome,
    AssistProvider,
    AssistProviderError,
    AssistRequest,
    AssistRequestError,
    AssistStatus,
    AssistTask,
    ExpectedItem,
    ItemState,
    OutcomeReason,
    ProviderErrorKind,
    ProviderReply,
    ReasonCode,
    canonical_json,
    plain,
    safe_name,
    sha256_ref,
)
from .registry import AssistRegistry, validate_task
from .verify import STRAY_PREFIX, find_duplicates, find_forbidden_content, find_prompt_leak


MAX_IMAGES_PER_CALL = 8
MAX_ANSWER_DEPTH = 64  # deeper replies are malformed_response
CALL_REF_PREFIX = "assist-call:"
ENVELOPE_VERSION = "assist-request/3"
ABANDON_GRACE_S = DEFAULT_ABANDON_GRACE_S
CACHE_TIMEOUT_S = 0.5  # a cache read or write still running after this is given up (a read is a miss)
MAX_CACHE_CALLS = 2  # cache calls still running per runner; beyond that the cache is skipped
VERIFY_MIN_S = 0.25  # verify always gets at least this long, also after the deadline
NEGATIVE_CACHE_TTL_S = 6 * 3600.0  # cached content failures (thinking off); 0 = never reuse
VISION_RETRY_AFTER_S = 24 * 3600.0
VISION_PROBE_CALL_S = level_budget("off").call_timeout_s  # the self-check is an "off" request at every level
DEFAULT_THINKING_SLOTS = 6  # cdm_ir.llm.settings.DEFAULT_HTTP_THINKING_CONCURRENCY
VISION_PROBE_TASK_ID = "assist.vision_self_check"
VISION_PROBE_VERSION = "vsc-1"
VISION_PROBE_PROMPT = (
    "请执行下面的受控读图自检任务，并严格按输出Schema返回JSON：\n"
    '附图里只有一个四位数字。读出这个数字，返回 {"digits": "<四位数字>"}；'
    '看不到图片或读不出时返回 {"digits": ""}。'
)
VISION_PROBE_SCHEMA: Mapping[str, Any] = MappingProxyType(
    {
        "type": "object",
        "additionalProperties": False,
        "required": ["digits"],
        "properties": {"digits": {"type": "string", "maxLength": 16}},
    }
)

# provider failure kind → (outcome status, default reason, item state, item reason)
_ERROR_OUTCOMES: Mapping[ProviderErrorKind, tuple[AssistStatus, OutcomeReason, ItemState, ReasonCode]] = {
    ProviderErrorKind.TIMEOUT: (
        AssistStatus.TIMEOUT, OutcomeReason.CALL_TIMEOUT, ItemState.NOT_ATTEMPTED, ReasonCode.TIMEOUT
    ),
    ProviderErrorKind.RATE_LIMITED: (
        AssistStatus.UNAVAILABLE, OutcomeReason.RATE_LIMITED, ItemState.NOT_ATTEMPTED, ReasonCode.UNAVAILABLE
    ),
    ProviderErrorKind.SERVER_ERROR: (
        AssistStatus.UNAVAILABLE, OutcomeReason.SERVER_ERROR, ItemState.NOT_ATTEMPTED, ReasonCode.UNAVAILABLE
    ),
    ProviderErrorKind.UNAVAILABLE: (
        AssistStatus.UNAVAILABLE, OutcomeReason.PROVIDER_ERROR, ItemState.NOT_ATTEMPTED, ReasonCode.UNAVAILABLE
    ),
    ProviderErrorKind.DISABLED: (
        AssistStatus.DISABLED, OutcomeReason.REAL_LLM_DISABLED, ItemState.NOT_ATTEMPTED, ReasonCode.DISABLED
    ),
    ProviderErrorKind.INVALID_OUTPUT: (
        AssistStatus.INVALID_OUTPUT, OutcomeReason.MALFORMED_RESPONSE, ItemState.DROPPED, ReasonCode.INVALID_OUTPUT
    ),
    ProviderErrorKind.TRUNCATED: (
        AssistStatus.INVALID_OUTPUT, OutcomeReason.TRUNCATED, ItemState.DROPPED, ReasonCode.INVALID_OUTPUT
    ),
    ProviderErrorKind.UNSUPPORTED_IMAGE: (
        AssistStatus.UNAVAILABLE, OutcomeReason.UNSUPPORTED_IMAGE, ItemState.NOT_ATTEMPTED, ReasonCode.UNAVAILABLE
    ),
}
# HttpBackendError.kind of cdm_ir.llm.backends.openai_http → (kind, reason); others → unavailable.
_BACKEND_KINDS: Mapping[str, tuple[ProviderErrorKind, OutcomeReason]] = {
    "timeout": (ProviderErrorKind.TIMEOUT, OutcomeReason.CALL_TIMEOUT),
    "rate_limited": (ProviderErrorKind.RATE_LIMITED, OutcomeReason.RATE_LIMITED),
    "server_error": (ProviderErrorKind.SERVER_ERROR, OutcomeReason.SERVER_ERROR),
    "truncated": (ProviderErrorKind.TRUNCATED, OutcomeReason.TRUNCATED),
    "unsupported_image": (ProviderErrorKind.UNSUPPORTED_IMAGE, OutcomeReason.UNSUPPORTED_IMAGE),
    "disabled": (ProviderErrorKind.DISABLED, OutcomeReason.REAL_LLM_DISABLED),
    "invalid_json": (ProviderErrorKind.INVALID_OUTPUT, OutcomeReason.INVALID_JSON),
    "schema_mismatch": (ProviderErrorKind.INVALID_OUTPUT, OutcomeReason.SCHEMA_MISMATCH),
    "empty": (ProviderErrorKind.INVALID_OUTPUT, OutcomeReason.EMPTY_RESPONSE),
    "incomplete": (ProviderErrorKind.INVALID_OUTPUT, OutcomeReason.INCOMPLETE_RESPONSE),
    "malformed": (ProviderErrorKind.INVALID_OUTPUT, OutcomeReason.MALFORMED_RESPONSE),
}
# Content failures decided from the reply text alone; cached as negative entries (thinking off only).
_PROVIDER_NEGATIVE_REASONS = frozenset({OutcomeReason.INVALID_JSON, OutcomeReason.SCHEMA_MISMATCH})
_NEGATIVE_REASONS = _PROVIDER_NEGATIVE_REASONS | {OutcomeReason.MALFORMED_RESPONSE, OutcomeReason.FORBIDDEN_CONTENT}
_REASONING_SHARE_RE = re.compile(r"(\d+) of (\d+|\?) output tokens were reasoning")
_NEGATIVE_PREFIX = "\x00assist-negative:"
_CONTENT_KINDS = frozenset({ProviderErrorKind.INVALID_OUTPUT, ProviderErrorKind.TRUNCATED})
# Probe failures the vision self-check remembers for retry_after_s.
_VISION_FAILURE_KINDS = _CONTENT_KINDS | {ProviderErrorKind.UNSUPPORTED_IMAGE}
_ERROR_TEXT_LIMIT = 400
_WITHHELD = "<withheld: redaction failed>"


# ---------------------------------------------------------------------------
# Prompt and request identity
# ---------------------------------------------------------------------------


def build_assist_prompt(
    task: AssistTask, view: Mapping[str, Any], images: Sequence[AssistImage] = ()
) -> str:
    """Fixed instructions + candidates + output example (§3.4), via ``build_prompt_envelope``."""

    prompt_input: dict[str, Any] = {
        "task": task.task_id,
        "prompt_version": task.prompt_version,
        "instructions": task.instructions,
    }
    rules = [str(rule) for rule in (getattr(task, "rules", None) or ())]
    if rules:
        prompt_input["rules"] = rules
    prompt_input["candidates"] = plain(view)
    if images:
        prompt_input["images"] = [
            {"image_id": image.image_id, "media_type": image.media_type} for image in images
        ]
    example = getattr(task, "answer_example", None)
    if example is not None:
        prompt_input["output_example"] = plain(example)
    label = str(getattr(task, "task_label", None) or task.task_id)
    try:
        return build_prompt_envelope(label, prompt_input)
    except (TypeError, ValueError) as error:
        raise AssistRequestError(
            f"{task.task_id}: candidates are not JSON-serialisable ({error})"
        ) from error


def prompt_frame_hash(task: AssistTask) -> str:
    """``meta["prompt_hash"]``: everything of the prompt except the candidates.

    A task test can pin it per ``prompt_version`` so that changing the
    instructions, rules, rules version, schema or example without a version
    bump fails (§3.16).
    """

    return sha256_ref(
        canonical_json(
            {
                "task": task.task_id,
                "prompt_version": task.prompt_version,
                "task_label": getattr(task, "task_label", None),
                "instructions": task.instructions,
                "rules": [str(rule) for rule in (getattr(task, "rules", None) or ())],
                "rules_version": getattr(task, "rules_version", None),
                "answer_schema": plain(task.answer_schema),
                "answer_example": plain(getattr(task, "answer_example", None)),
            }
        )
    )


def backend_request_identity(
    backend: str,
    *,
    thinking: str,
    max_tokens: int,
    images: bool = False,
    base_url: str | None = None,
) -> dict[str, Any] | None:
    """``openai_http.request_identity`` of one request of an HTTP backend (§3.10):
    wire, base URL, wire parameters of the level, output budget, JSON instruction
    hash and, with images, the image preparation. Level and budget are passed as
    the request sends them, so no environment variable changes the identity.
    None for other backends; ``base_url`` None is the backend's default URL."""

    from .. import settings
    from ..backends import openai_http

    if backend not in settings.HTTP_BACKENDS:
        return None
    return plain(
        openai_http.request_identity(
            base_url=base_url or settings.resolve_http_base_url(backend),
            json_mode=True,
            thinking=thinking,
            max_tokens=max_tokens,
            images=images,
        )
    )


def backend_image_preparation(backend: str) -> dict[str, Any] | None:
    """Image preparation of an HTTP backend (resize, format), part of the hash of image requests."""

    from .. import settings
    from ..backends import openai_http

    if backend not in settings.HTTP_BACKENDS:
        return None
    preparation = getattr(openai_http, "IMAGE_PREPARATION", None)
    return dict(preparation) if isinstance(preparation, Mapping) else None


@dataclass(frozen=True, slots=True)
class _Identity:
    backend: str
    model: str
    reasoning_effort: str
    params: Mapping[str, Any]
    offline: bool
    base_url: str | None = None
    image_preparation: Mapping[str, Any] | None = None
    per_request: Callable[..., Any] | None = None  # the provider's request_identity


def task_thinking(task: AssistTask) -> str:
    """The thinking level a task's requests run at (``thinking``, default ``max``)."""

    return str(getattr(task, "thinking", "max"))


def _key_effort(identity: _Identity, level: str, sent: Mapping[str, Any] | None) -> str:
    """The reasoning effort in the request key: the level's when the provider
    identifies each request (``none`` when off), else the provider's own."""

    if sent is None:
        return identity.reasoning_effort
    return "none" if level == "off" else level


def _identity(provider: AssistProvider | None) -> _Identity:
    """What the request hash, metadata and audit say about the provider; names
    that do not look like names read "unrecognised:<hash>"."""

    from .replay import is_offline_provider

    if provider is None:
        return _Identity("none", "none", "none", {}, False)
    base_url = getattr(provider, "base_url", None)
    preparation = getattr(provider, "image_preparation", None)
    per_request = getattr(provider, "request_identity", None)
    return _Identity(
        backend=safe_name(getattr(provider, "backend", None)) or "unknown",
        model=safe_name(getattr(provider, "model", None)) or "unknown",
        reasoning_effort=safe_name(getattr(provider, "reasoning_effort", None)) or "none",
        params=plain(dict(getattr(provider, "request_params", None) or {})),
        offline=is_offline_provider(provider),
        base_url=str(base_url) if base_url else None,
        image_preparation=plain(dict(preparation)) if isinstance(preparation, Mapping) and preparation else None,
        per_request=per_request if callable(per_request) else None,
    )


def _request_identity(
    identity: _Identity, task_id: str, prompt_version: str, level: str, max_tokens: int, images: bool
) -> dict[str, Any] | None:
    """The provider's identity of one request; a provider that cannot give it is a caller error."""

    if identity.per_request is None:
        return None
    try:
        found = identity.per_request(
            task_id=task_id, prompt_version=prompt_version, thinking=level, max_tokens=max_tokens, images=images
        )
    except (AssistHarnessError, AssistRequestError):
        raise
    except Exception as error:
        raise AssistRequestError(
            f"{task_id}: the provider gives no request identity"
            f" ({type(error).__name__}: {scrub_secrets(_safe_str(error))[:200]})"
        ) from error
    if found is None:
        return None
    if not isinstance(found, Mapping):
        raise AssistRequestError(f"{task_id}: the provider's request identity is not a mapping")
    return plain(dict(found))


def _sent_settings(request: AssistRequest) -> tuple[str | None, int | None]:
    """The thinking level and output budget a request runs at: the level it carries and
    the budget in its provider identity, after the backend's cap. (None, None) when the
    provider identifies no request, as it then runs at its own settings and sends neither."""

    identity = request.identity
    if not isinstance(identity, Mapping):
        return None, None
    budget = identity.get("max_tokens")
    return request.thinking, budget if isinstance(budget, int) and not isinstance(budget, bool) else None


@functools.lru_cache(maxsize=64)
def _validator(schema_canonical: str) -> Any:
    schema = json.loads(schema_canonical)
    return validator_for(schema, default=Draft202012Validator)(schema)


# ---------------------------------------------------------------------------
# Process-wide concurrency gate
# ---------------------------------------------------------------------------


class _Slot:
    """One request's place in the process gate."""

    __slots__ = ("abandoned",)

    def __init__(self) -> None:
        self.abandoned = False


class _ProcessGate:
    """The assist requests in flight in this process.

    The limit is given per acquire (``AssistConfig.max_concurrency``), so
    runners with different configs share the count. A slot is held until the
    provider call returns, also when the run has abandoned the request; when
    every slot in use is held by an abandoned request (a hung call), acquire
    fails at once instead of waiting.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._slots: set[_Slot] = set()

    def acquire(
        self, limit: int, timeout: float, cancelled: Callable[[], bool] | None = None
    ) -> _Slot | None:
        """A slot, or None when none frees within ``timeout`` or ``cancelled()`` turns True."""

        end = time.monotonic() + max(0.0, timeout)
        with self._condition:
            while len(self._slots) >= limit:
                left = end - time.monotonic()
                if left <= 0 or all(slot.abandoned for slot in self._slots):
                    return None
                if cancelled is not None:
                    if cancelled():
                        return None
                    left = min(left, STOP_POLL_S)
                self._condition.wait(left)
            slot = _Slot()
            self._slots.add(slot)
            return slot

    def abandon(self, slot: _Slot) -> None:
        with self._condition:
            slot.abandoned = True
            self._condition.notify_all()

    def release(self, slot: _Slot) -> None:
        with self._condition:
            self._slots.discard(slot)
            self._condition.notify_all()

    @property
    def in_use(self) -> int:
        with self._condition:
            return len(self._slots)

    @property
    def abandoned(self) -> int:
        with self._condition:
            return sum(1 for slot in self._slots if slot.abandoned)


_PROCESS_GATE = _ProcessGate()


def thinking_slots() -> int:
    """Request slots the HTTP backend gives thinking calls (``CDM_IR_LLM_HTTP_THINKING_CONCURRENCY``,
    read once by the backend at import). A thinking run never holds more process slots,
    so its requests do not queue inside the backend and burn their timeout there."""

    try:
        from cdm_ir.llm import settings as llm_settings

        return max(1, int(getattr(llm_settings, "MAX_CONCURRENT_THINKING_CALLS", DEFAULT_THINKING_SLOTS)))
    except Exception:  # noqa: BLE001 - a broken settings module must not block assist
        return DEFAULT_THINKING_SLOTS


def _spawn(name: str, work: Callable[[], Any], slot: _Slot | None = None) -> Future:
    """Runs ``work`` on its own daemon thread, so an abandoned call never delays
    another request or interpreter exit. ``work`` releases ``slot``; if the
    thread cannot start, the slot is released here."""

    future: Future = Future()

    def target() -> None:
        try:
            future.set_result(work())
        except BaseException as error:  # noqa: BLE001 - surfaced by future.result()
            future.set_exception(error)

    try:
        threading.Thread(target=target, name=name, daemon=True).start()
    except BaseException:
        if slot is not None:
            _PROCESS_GATE.release(slot)
        raise
    return future


def _bounded(name: str, work: Callable[[], Any], timeout: float) -> tuple[bool, Any]:
    """``(True, result)`` if ``work`` finished within ``timeout`` (its exception is
    raised here), else ``(False, None)``; the unfinished thread is never waited for."""

    future = _spawn(name, work)
    done, _ = wait((future,), timeout=max(0.0, timeout))
    if not done:
        return False, None
    return True, future.result()


def requests_in_flight() -> int:
    """Assist model requests currently running in this process (abandoned ones included)."""

    return _PROCESS_GATE.in_use


def requests_abandoned() -> int:
    """Requests in flight that their run has given up on (hung provider calls)."""

    return _PROCESS_GATE.abandoned


class _SafeClock:
    """The injected clock, never raising and never going backwards: a failed or
    non-finite reading repeats the last one. A clock that stops is caught by the
    real-time bound on every wait (``BudgetTracker.real_deadline``)."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self._last: float | None = None
        self._lock = threading.Lock()

    def __call__(self) -> float:
        try:
            value = float(self.clock())
        except Exception:  # noqa: BLE001 - a broken clock must not break the run
            value = math.nan
        with self._lock:
            if math.isfinite(value) and (self._last is None or value >= self._last):
                self._last = value
            elif self._last is None:
                self._last = time.monotonic()
            return self._last


# ---------------------------------------------------------------------------
# Provider errors and the LLMProvider adapter
# ---------------------------------------------------------------------------


def _safe_str(error: BaseException) -> str:
    try:
        return str(error)
    except Exception:  # noqa: BLE001 - a broken __str__ must not break classification
        return f"<unprintable {type(error).__name__}>"


def classify_provider_error(error: BaseException) -> AssistProviderError:
    """Map any provider exception onto ``AssistProviderError`` (WP0-1 ``HttpBackendError.kind``).

    The message is kept whole; the runner redacts it before truncating, and
    records only kind and reason for content failures.
    """

    if isinstance(error, AssistProviderError):
        return error
    source = getattr(error, "kind", None)
    mapped = _BACKEND_KINDS.get(source) if isinstance(source, str) else None
    if mapped is None and isinstance(error, TimeoutError):
        mapped = (ProviderErrorKind.TIMEOUT, OutcomeReason.CALL_TIMEOUT)
    if mapped is None and isinstance(error, RecursionError):
        mapped = (ProviderErrorKind.INVALID_OUTPUT, OutcomeReason.MALFORMED_RESPONSE)
    kind, reason = mapped or (ProviderErrorKind.UNAVAILABLE, OutcomeReason.PROVIDER_ERROR)
    label = source if isinstance(source, str) else type(error).__name__
    return AssistProviderError(kind, f"{label}: {_safe_str(error)}", reason=reason)


class LLMProviderAdapter:
    """``AssistProvider`` over ``cdm_ir.llm.provider.LLMProvider`` (§3.3, WP0-1).

    Always calls ``complete(prompt, output_schema=…, sample_index=0,
    images=[bytes…], timeout_s=…)``, and for HTTP backends also with the task's
    ``thinking=`` level and ``max_tokens=`` budget, so nothing of a request is
    left to ``CDM_IR_LLM_HTTP_*`` variables; ``request_identity`` gives the
    backend's identity of exactly that request. The DeepSeek backend retries once inside
    ``timeout_s``; the runner never retries. Exceptions are classified with
    ``classify_provider_error``; only ``AssistHarnessError`` passes through.
    Wrap providers built with ``use_cache=False``: the runner keeps its own
    cache and re-verifies every read.
    """

    def __init__(
        self,
        provider: Any,
        *,
        request_params: Mapping[str, Any] | None = None,
        available: Callable[[], bool] | None = None,
    ) -> None:
        from .. import settings

        self.provider = provider
        self.backend = str(getattr(provider, "backend", "") or "unknown")
        self.model = str(getattr(provider, "model", "") or "unknown")
        self.http = self.backend in settings.HTTP_BACKENDS
        # HTTP: the key carries each request's own effort (see request_identity).
        self.reasoning_effort = "none" if self.http else str(getattr(provider, "reasoning_effort", None) or "none")
        self.request_params = dict(request_params or {})
        base_url = getattr(provider, "base_url", None)
        self.base_url = str(base_url) if base_url else None
        self.image_preparation = backend_image_preparation(self.backend)
        self._available = available

    def request_identity(
        self, *, task_id: str, thinking: str, max_tokens: int, images: bool, prompt_version: str | None = None
    ) -> dict[str, Any] | None:
        if not self.http:
            return None
        return backend_request_identity(
            self.backend, thinking=thinking, max_tokens=max_tokens, images=images, base_url=self.base_url
        )

    @classmethod
    def deepseek(
        cls,
        *,
        model: str = DEFAULT_TEXT_MODEL,
        cache_dir: Any = None,
        use_cache: bool = False,
        base_url: str | None = None,
        key_resolver: Callable[[], str] | None = None,
        available: Callable[[], bool] | None = None,
    ) -> "LLMProviderAdapter":
        """DeepSeek provider with an explicit model (``CDM_IR_LLM_MODEL`` must not leak in)."""

        from ..provider import LLMProvider

        provider = LLMProvider.deepseek(
            model=model,
            use_cache=use_cache,
            cache_dir=cache_dir,
            base_url=base_url,
            key_resolver=key_resolver,
        )
        if provider.model != model:
            raise ValueError(f"deepseek provider resolved model {provider.model!r}, expected {model!r}")
        return cls(provider, available=available)

    def available(self) -> bool:
        return True if self._available is None else bool(self._available())

    def complete(self, request: AssistRequest) -> ProviderReply:
        call: dict[str, Any] = {}
        if self.http:
            budget = request.max_tokens
            call = {
                "thinking": request.thinking,
                "max_tokens": level_budget(request.thinking).max_tokens if budget is None else budget,
            }
        try:
            response = self.provider.complete(
                request.prompt,
                output_schema=plain(request.output_schema),
                sample_index=0,
                images=[image.data for image in request.images],
                timeout_s=request.timeout_s,
                **call,
            )
            return ProviderReply(
                text=getattr(response, "text", None),
                model=getattr(response, "model", None) or self.model,
                finish_reason=getattr(response, "finish_reason", None) or "stop",
                usage=getattr(response, "usage", None),
                latency_ms=getattr(response, "latency_ms", None),
                cache_hit=bool(getattr(response, "cache_hit", False)),
            )
        except AssistHarnessError:
            raise
        except Exception as error:
            raise classify_provider_error(error) from error


# ---------------------------------------------------------------------------
# Vision self-check (§3.12)
# ---------------------------------------------------------------------------


def render_digits_png(digits: str) -> bytes:
    """A small white PNG with ``digits`` in black, for the vision self-check."""

    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (260, 110), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((24, 12), digits, fill=(0, 0, 0), font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _random_digits() -> str:
    return str(random.SystemRandom().randrange(1000, 10000))


@dataclass(frozen=True, slots=True)
class VisionProbeResult:
    ok: bool
    digits: str
    answer: str | None = None
    error: AssistProviderError | None = None  # transport failure: nothing is remembered
    model: str | None = None
    latency_ms: int | None = None
    failure: str | None = None  # remembered provider failure: invalid_output, truncated, unsupported_image


class VisionSelfCheck:
    """Reads a generated 4-digit image back once per process and (backend, model).

    A wrong, empty or schema-invalid reading (also when the provider rejects
    the reply as invalid output or the image as unsupported) marks image
    input unavailable for ``retry_after_s`` (24 h); a transport failure
    (timeout, 429, 5xx, network) is not remembered. Replay and scripted
    providers are not probed. Thread-safe; one run at a time probes a
    (backend, model): it ``claim``s before probing and ``release``s after,
    and runs that find it probing wait for its result instead of sending
    (and paying for) a probe of their own.
    """

    def __init__(
        self,
        *,
        retry_after_s: float = VISION_RETRY_AFTER_S,
        clock: Callable[[], float] = time.monotonic,
        digits: Callable[[], str] | None = None,
    ) -> None:
        self.retry_after_s = float(retry_after_s)
        self._clock = _SafeClock(clock)
        self._digits = digits or _random_digits
        self._results: dict[tuple[str, str], tuple[bool, float]] = {}
        self._probing: dict[tuple[str, str], threading.Event] = {}
        self._lock = threading.Lock()

    def state(self, backend: str, model: str) -> bool | None:
        """True (passed), False (failed less than ``retry_after_s`` ago) or None (probe needed)."""

        with self._lock:
            entry = self._results.get((backend, model))
        return self._known(entry)

    def _known(self, entry: tuple[bool, float] | None) -> bool | None:
        if entry is None:
            return None
        passed, at = entry
        if passed:
            return True
        return False if self._clock() - at < self.retry_after_s else None

    def claim(self, backend: str, model: str) -> bool | threading.Event | None:
        """None when the caller is to probe (and ``release`` after), the result when one is
        known by now (as ``state``), else the event set when the run probing ends."""

        key = (backend, model)
        with self._lock:
            known = self._known(self._results.get(key))
            if known is not None:
                return known
            probing = self._probing.get(key)
            if probing is None:
                self._probing[key] = threading.Event()
            return probing

    def release(self, backend: str, model: str) -> None:
        """Ends a ``claim`` that returned None, whatever became of the probe."""

        with self._lock:
            probing = self._probing.pop((backend, model), None)
        if probing is not None:
            probing.set()

    def _remember(self, provider: AssistProvider, passed: bool) -> None:
        identity = _identity(provider)
        with self._lock:
            self._results[(identity.backend, identity.model)] = (passed, self._clock())

    def probe(self, provider: AssistProvider, *, timeout_s: float) -> VisionProbeResult:
        digits = self._digits()
        image = AssistImage("i1", render_digits_png(digits))
        request = AssistRequest(
            prompt=VISION_PROBE_PROMPT,
            output_schema=plain(VISION_PROBE_SCHEMA),
            task_id=VISION_PROBE_TASK_ID,
            prompt_version=VISION_PROBE_VERSION,
            request_hash=sha256_ref(f"{VISION_PROBE_PROMPT}|{image.sha256}"),
            timeout_s=timeout_s,
            images=(image,),
            max_tokens=level_budget("off").max_tokens,
        )
        try:
            reply = provider.complete(request)
            if not isinstance(reply, ProviderReply):
                raise TypeError(f"provider returned {type(reply).__name__}, not ProviderReply")
        except AssistHarnessError:
            raise
        except Exception as error:
            classified = classify_provider_error(error)
            if classified.kind in _VISION_FAILURE_KINDS:
                self._remember(provider, False)
                return VisionProbeResult(False, digits, failure=str(classified.kind))
            return VisionProbeResult(False, digits, error=classified)
        try:
            data = json.loads(reply.text)
        except (TypeError, ValueError, RecursionError):
            data = None
        answer = data.get("digits") if isinstance(data, Mapping) else None
        answer = answer.strip() if isinstance(answer, str) else None
        passed = answer == digits
        self._remember(provider, passed)
        return VisionProbeResult(passed, digits, answer, None, reply.model, reply.latency_ms)


_DEFAULT_VISION_CHECK = VisionSelfCheck()


def default_vision_check() -> VisionSelfCheck:
    """The process-wide self-check shared by runners that are not given one."""

    return _DEFAULT_VISION_CHECK


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Batch:
    label: str  # "1", "2", … ; halves of a truncated batch "1a", "1b"
    candidates: Any
    expected: tuple[ExpectedItem, ...]
    allowed_refs: frozenset[str]
    request: AssistRequest
    keyed_prompt: str
    schema_canonical: str
    base_key: str
    depth: int = 0
    effort: str = "none"  # reasoning effort in the request key

    @property
    def call_ref(self) -> str:
        return CALL_REF_PREFIX + self.base_key[:32]


class _Stopwatch:
    """One request's time on the runner clock and on the real clock. It runs out
    ``abandon_grace_s`` after the request's timeout or when the run is
    abandoned, whichever comes first on either clock."""

    __slots__ = ("_clock", "started", "real_started", "abandon_at", "real_abandon_at")

    def __init__(self, clock: Callable[[], float], tracker: BudgetTracker, timeout_s: float) -> None:
        self._clock = clock
        self.started = clock()
        self.real_started = time.monotonic()
        grace = tracker.budget.abandon_grace_s
        self.abandon_at = min(tracker.abandon_at, self.started + timeout_s + grace)
        self.real_abandon_at = min(tracker.real_abandon_at, self.real_started + timeout_s + grace)

    def left(self) -> float:
        return max(0.0, min(self.abandon_at - self._clock(), self.real_abandon_at - time.monotonic()))

    def elapsed(self) -> float:
        return max(0.0, self._clock() - self.started, time.monotonic() - self.real_started)


@dataclass(slots=True)
class _Flight:
    batch: _Batch
    timeout_s: float
    granted_s: float | None  # session seconds reserved at admission
    watch: _Stopwatch
    slot: _Slot


@dataclass(slots=True)
class _Sent:
    elapsed: float
    reply: ProviderReply | None = None
    error: AssistProviderError | None = None
    harness: AssistHarnessError | None = None


@dataclass(slots=True)
class _BatchResult:
    batch: _Batch
    verified: bool
    status: AssistStatus
    reason: OutcomeReason | None
    items: list[AssistItemResult]


class _VerifyContractError(Exception):
    """``verify`` returned something other than a sequence of ``AssistItemResult``."""


class _VerifyTimeout(Exception):
    """``verify`` did not finish in the time left."""


_HALVE_FAILED = object()


@dataclass(slots=True)
class _RunState:
    task: AssistTask
    config: AssistConfig
    config_missing: bool
    context: AssistCallContext
    tracker: BudgetTracker
    images: tuple[AssistImage, ...]
    identity: _Identity
    prompt_hash: str
    rules_version: str | None
    calls: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    split: bool = False
    progress: Callable[[int, int], None] | None = None

    def report(self, done: int, total: int) -> None:
        if self.progress is None:
            return
        try:
            self.progress(done, total)
        except Exception as error:  # noqa: BLE001 - a broken listener never fails the run
            note = f"progress listener failed ({type(error).__name__})"
            if note not in self.errors:
                self.errors.append(note)


class AssistRunner:
    """Turns ``(task, candidates)`` into verified items. One runner per provider.

    ``config`` comes from ``resolve_assist_config(project_settings_path=…)``.
    Without one, replay and scripted (offline) providers run with
    ``AssistConfig.offline_default()`` and a real provider is ``disabled``
    (``config_missing``): it never runs on the environment switches alone.
    ``cache`` (an ``LLMCache``) and ``audit`` (an ``AssistAuditLog``) are
    optional and their locations belong to the caller. Only replies that
    decode are cached as text. A reply that fails on its text alone
    (``invalid_json``, ``schema_mismatch``, ``malformed_response``,
    ``forbidden_content``) is cached as a failure marker and reused for
    ``negative_cache_ttl_s`` (by ``wall_clock``); after that, or with 0, the
    request is sent again. Tasks at a thinking level cache no failures: their
    answers are sampled, so a failure need not repeat.
    """

    def __init__(
        self,
        provider: AssistProvider | None,
        *,
        config: AssistConfig | None = None,
        registry: AssistRegistry | None = None,
        cache: LLMCache | None = None,
        audit: AssistAuditLog | None = None,
        context: AssistCallContext | None = None,
        vision_check: VisionSelfCheck | None = None,
        clock: Callable[[], float] = time.monotonic,
        cache_timeout_s: float = CACHE_TIMEOUT_S,
        negative_cache_ttl_s: float = NEGATIVE_CACHE_TTL_S,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if not (isinstance(cache_timeout_s, (int, float)) and 0 < cache_timeout_s < math.inf):
            raise ValueError("cache_timeout_s must be a finite number > 0")
        if not (isinstance(negative_cache_ttl_s, (int, float)) and 0 <= negative_cache_ttl_s < math.inf):
            raise ValueError("negative_cache_ttl_s must be a finite number >= 0")
        self.provider = provider
        self.config = config
        self.registry = registry
        self.cache = cache
        self.audit = audit
        self.context = context or AssistCallContext()
        self.vision_check = vision_check if vision_check is not None else default_vision_check()
        self.cache_timeout_s = float(cache_timeout_s)
        self.negative_cache_ttl_s = float(negative_cache_ttl_s)
        self._clock = _SafeClock(clock)
        self._wall_clock = wall_clock
        self._cache_lock = threading.Lock()
        self._cache_running = 0

    # -- public -------------------------------------------------------------

    def run(
        self,
        task: AssistTask,
        candidates: Any,
        budget: AssistBudget | Mapping[str, Any] | None = None,
        images: Sequence[AssistImage] = (),
        *,
        context: AssistCallContext | None = None,
        config: AssistConfig | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> AssistOutcome:
        """One run. ``context`` and ``config`` (switches read for this run) override the
        runner's; ``progress(settled, planned)`` hears of every batch that settles."""

        validate_task(task)
        budget = _as_budget(budget)
        images = _as_images(images)
        if context is not None and not isinstance(context, AssistCallContext):
            raise AssistRequestError("context must be an AssistCallContext")
        if config is not None and not isinstance(config, AssistConfig):
            raise AssistRequestError("config must be an AssistConfig")
        batches = self._plan(task, candidates, images)
        identity = _identity(self.provider)
        config, config_missing = (config if config is not None else self.config), False
        if config is None:
            config_missing = not identity.offline
            config = AssistConfig() if config_missing else AssistConfig.offline_default()
        state = _RunState(
            task=task,
            config=config,
            config_missing=config_missing,
            context=self.context.merged(context),
            tracker=BudgetTracker(budget, clock=self._clock, level=task_thinking(task)),
            images=images,
            identity=identity,
            prompt_hash=prompt_frame_hash(task),
            rules_version=getattr(task, "rules_version", None),
            progress=progress,
        )
        if self.registry is not None:
            unknown = config.unknown_tasks(self.registry.task_ids())
            if unknown:
                state.warnings.append(
                    "project assist settings name unknown task ids: "
                    + ", ".join(repr(task_id[:64]) for task_id in unknown[:10])
                )
        try:
            blocked = self._gate(state)
            if blocked is None and state.tracker.too_small_for_level():
                blocked = AssistStatus.BUDGET_EXHAUSTED, OutcomeReason.BUDGET_TOO_SMALL_FOR_LEVEL
            if blocked is None and images:
                blocked = self._ensure_vision(state)
            if blocked is not None:
                return self._finish(state, batches, [], blocked)
            return self._finish(state, batches, self._execute(state, batches))
        except (AssistRequestError, AssistHarnessError):
            raise
        except Exception as error:  # noqa: BLE001 - run() never raises for runtime failures
            return self._internal_failure(state, batches, error)

    def preview(
        self, task: AssistTask, candidates: Any, images: Sequence[AssistImage] = ()
    ) -> tuple[AssistRequest, ...]:
        """The requests ``run`` would send (prompt, schema, request hash), without sending them."""

        validate_task(task)
        return tuple(batch.request for batch in self._plan(task, candidates, _as_images(images)))

    # -- planning -----------------------------------------------------------

    def _plan(
        self, task: AssistTask, candidates: Any, images: tuple[AssistImage, ...]
    ) -> list[_Batch]:
        splitter = getattr(task, "batches", None)
        parts = (
            _hook(task, "batches", lambda: list(splitter(candidates)))
            if callable(splitter)
            else [candidates]
        )
        return [
            self._make_batch(task, part, str(index), 0, images)
            for index, part in enumerate(parts, start=1)
        ]

    def _make_batch(
        self,
        task: AssistTask,
        candidates: Any,
        label: str,
        depth: int,
        images: tuple[AssistImage, ...],
    ) -> _Batch:
        view = _render(task, candidates)
        leak = find_prompt_leak(view)
        if leak is not None:
            raise AssistRequestError(
                f"{task.task_id}: candidates expose {leak}; only short ids and discrete text "
                "(no coordinates, handles or real references) may reach the model"
            )
        expected = _expected(task, candidates)
        allowed = _allowed_refs(task, candidates, images)
        prompt = build_assist_prompt(task, view, images)
        schema = plain(task.answer_schema)
        schema_canonical = canonical_json(schema)
        identity = _identity(self.provider)
        level = task_thinking(task)
        levels = level_budget(level)
        sent = _request_identity(identity, task.task_id, task.prompt_version, level, levels.max_tokens, bool(images))
        envelope: dict[str, Any] = {
            "envelope": ENVELOPE_VERSION,
            "backend": identity.backend,
            "params": identity.params,
            "call": {"thinking": level, "max_tokens": levels.max_tokens},
            "sample_index": 0,
        }
        if sent is not None:
            envelope["request"] = sent  # base URL and image preparation included
        elif identity.base_url:
            envelope["base_url"] = identity.base_url
        if images:
            envelope["images"] = {"sha256": [image.sha256 for image in images]}
            if sent is None:
                envelope["images"]["preparation"] = identity.image_preparation
        keyed_prompt = f"{prompt}\n\n[assist-request] " + canonical_json(envelope)
        base_key = request_key(
            prompt=keyed_prompt,
            schema_canonical=schema_canonical,
            model=identity.model,
            reasoning_effort=_key_effort(identity, level, sent),
        )
        request = AssistRequest(
            prompt=prompt,
            output_schema=schema,
            task_id=task.task_id,
            prompt_version=task.prompt_version,
            request_hash="sha256:" + base_key,
            timeout_s=levels.call_timeout_s,
            images=images,
            thinking=level,
            max_tokens=levels.max_tokens,
            identity=sent,
        )
        return _Batch(
            label,
            candidates,
            expected,
            allowed,
            request,
            keyed_prompt,
            schema_canonical,
            base_key,
            depth,
            _key_effort(identity, level, sent),
        )

    # -- switches and vision ------------------------------------------------

    def _gate(self, state: _RunState) -> tuple[AssistStatus, OutcomeReason] | None:
        if state.config_missing:
            return AssistStatus.DISABLED, OutcomeReason.CONFIG_MISSING
        task = state.task
        registered = True
        if self.registry is not None:
            entry = self.registry.entry_for(task)
            registered = entry is not None
            enabled_by_default = entry.enabled_by_default if entry is not None else False
        else:
            enabled_by_default = bool(getattr(task, "enabled_by_default", False))
        reason = state.config.disabled_reason(
            task.task_id,
            enabled_by_default=enabled_by_default,
            offline_provider=state.identity.offline,
            needs_vision=bool(state.images),
            registered=registered,
        )
        if reason is not None:
            return AssistStatus.DISABLED, reason
        if self.provider is None:
            return AssistStatus.UNAVAILABLE, OutcomeReason.NO_PROVIDER
        available = getattr(self.provider, "available", None)
        if callable(available):
            try:
                ready = bool(available())
            except AssistHarnessError:
                raise
            except Exception as error:
                state.errors.append(self._redact(f"available(): {type(error).__name__}: {_safe_str(error)}"))
                ready = False
            if not ready:
                return AssistStatus.UNAVAILABLE, OutcomeReason.PROVIDER_NOT_READY
        if state.images and not state.config.vision_model_allowed(state.identity.model):
            return AssistStatus.UNAVAILABLE, OutcomeReason.VISION_MODEL_NOT_ALLOWED
        return None

    def _gate_wait(self, tracker: BudgetTracker) -> float:
        """How long to wait for a process-wide slot before giving up (concurrency_limit)."""

        left = min(tracker.remaining(), tracker.real_remaining())
        return max(0.0, min(left - tracker.floor, tracker.abandon_left()))

    def _acquire(self, state: _RunState, timeout: float) -> _Slot | None:
        limit = max(1, int(state.config.max_concurrency))
        tracker = state.tracker
        if tracker.level != "off":
            limit = min(limit, thinking_slots())
        slot = _PROCESS_GATE.acquire(limit, timeout, tracker.stopped if tracker.stoppable else None)
        if slot is None:
            stuck = _PROCESS_GATE.abandoned
            if stuck:
                note = f"{stuck} process slot(s) held by abandoned requests"
                if note not in state.errors:
                    state.errors.append(note)
        return slot

    def _ensure_vision(self, state: _RunState) -> tuple[AssistStatus, OutcomeReason] | None:
        """None when the run may send its images. A run that finds another one probing the
        same model waits for that result, minding its own budget and stop signal, and sends
        and is charged nothing."""

        identity = state.identity
        if identity.offline:
            return None
        check = self.vision_check
        while True:
            known = check.state(identity.backend, identity.model)
            if known is None:
                blocked = state.tracker.blocked_reason(count_call=False)
                if blocked is not None:
                    return AssistStatus.BUDGET_EXHAUSTED, blocked
                claimed = check.claim(identity.backend, identity.model)
                if claimed is None:
                    break
                if isinstance(claimed, threading.Event):
                    claimed.wait(STOP_POLL_S)
                    continue
                known = claimed
            if known:
                return None
            return AssistStatus.UNAVAILABLE, OutcomeReason.VISION_SELF_CHECK_FAILED
        try:
            return self._self_check(state)
        finally:
            check.release(identity.backend, identity.model)

    def _self_check(self, state: _RunState) -> tuple[AssistStatus, OutcomeReason] | None:
        identity = state.identity
        tracker = state.tracker
        slot = self._acquire(state, self._gate_wait(tracker))
        if slot is None:
            return AssistStatus.BUDGET_EXHAUSTED, OutcomeReason.CONCURRENCY_LIMIT
        admitted = tracker.admit(count_call=False, call_cap=VISION_PROBE_CALL_S)
        if isinstance(admitted, OutcomeReason):
            _PROCESS_GATE.release(slot)
            return AssistStatus.BUDGET_EXHAUSTED, admitted
        timeout_s, granted = admitted
        clock = _Stopwatch(self._clock, tracker, timeout_s)
        try:
            result = self._probe_bounded(timeout_s, clock, slot)
        finally:
            tracker.settle(granted, clock.elapsed())
        if result is None:
            error = "vision self-check abandoned after its timeout"
        elif result.error is not None:
            error = self._provider_error_text(result.error)
        else:
            error = result.failure
        self._append(
            state,
            {
                "record_type": RECORD_VISION_CHECK,
                "at": utc_now(),
                **state.context.to_record(),
                "backend": identity.backend,
                "model": (result.model if result is not None else None) or identity.model,
                "passed": bool(result is not None and result.ok),
                "latency_ms": result.latency_ms if result is not None else None,
                "error": error,
            },
        )
        if result is None:
            state.errors.append(f"vision self-check: {error}")
            return AssistStatus.TIMEOUT, OutcomeReason.CALL_TIMEOUT
        if result.ok:
            return None
        if result.error is not None:
            status, default_reason, _, _ = _ERROR_OUTCOMES[result.error.kind]
            state.errors.append(f"vision self-check: {error}")
            return status, result.error.reason or default_reason
        return AssistStatus.UNAVAILABLE, OutcomeReason.VISION_SELF_CHECK_FAILED

    def _probe_bounded(
        self, timeout_s: float, clock: "_Stopwatch", slot: _Slot
    ) -> VisionProbeResult | None:
        """The self-check on its own thread, abandoned (None) when ``clock`` runs out."""

        def probe() -> VisionProbeResult:
            try:
                return self.vision_check.probe(self.provider, timeout_s=timeout_s)  # type: ignore[arg-type]
            except AssistHarnessError:
                raise
            except Exception as error:  # noqa: BLE001 - e.g. image rendering failed
                return VisionProbeResult(False, "", error=classify_provider_error(error))
            finally:
                _PROCESS_GATE.release(slot)

        future = _spawn("assist-vision", probe, slot)
        while True:
            done, _ = wait((future,), timeout=clock.left())
            if done:
                return future.result()
            if clock.left() <= 0:
                _PROCESS_GATE.abandon(slot)
                return None

    # -- scheduling ---------------------------------------------------------

    def _execute(self, state: _RunState, batches: list[_Batch]) -> list[_BatchResult]:
        tracker = state.tracker
        slots = max(1, min(int(tracker.budget.max_concurrency), int(state.config.max_concurrency)))
        order = [batch.label for batch in batches]
        results: dict[str, _BatchResult] = {}
        pending = deque(batches)
        inflight: dict[Future, _Flight] = {}
        starved = False

        def settle(batch: _Batch, outcome: "_BatchResult | tuple[_Batch, _Batch]") -> None:
            if isinstance(outcome, _BatchResult):
                results[batch.label] = outcome
            else:
                position = order.index(batch.label)
                order[position : position + 1] = [half.label for half in outcome]
                pending.extendleft(reversed(outcome))
            state.report(len(results), len(order))

        state.report(0, len(order))
        try:
            while pending or inflight:
                while pending and len(inflight) < slots:
                    batch = pending[0]
                    cached = self._cached(state, batch)
                    if cached is not None:
                        pending.popleft()
                        if isinstance(cached, AssistProviderError):
                            settle(batch, self._resolve(state, batch, error=cached, from_cache=True))
                        else:
                            settle(batch, self._resolve(state, batch, reply=cached, from_cache=True))
                        continue
                    split = batch.depth > 0
                    blocked = (
                        OutcomeReason.CONCURRENCY_LIMIT
                        if starved and not tracker.stopped()
                        else tracker.blocked_reason(split=split)
                    )
                    # Every request reserves its whole timeout in the session quota; one
                    # of this run's own requests settling may free enough for the next.
                    if blocked is OutcomeReason.SESSION_QUOTA and inflight:
                        break
                    if blocked is not None:
                        pending.popleft()
                        settle(batch, _skipped(batch, blocked))
                        continue
                    slot = self._acquire(state, 0.0 if inflight else self._gate_wait(tracker))
                    if slot is None:
                        if inflight:
                            break
                        starved = True
                        continue
                    admitted = tracker.admit(split=split)
                    if isinstance(admitted, OutcomeReason):
                        _PROCESS_GATE.release(slot)
                        if admitted is OutcomeReason.SESSION_QUOTA and inflight:
                            break
                        pending.popleft()
                        settle(batch, _skipped(batch, admitted))
                        continue
                    pending.popleft()
                    timeout_s, granted = admitted
                    flight = _Flight(batch, timeout_s, granted, _Stopwatch(self._clock, tracker, timeout_s), slot)
                    try:
                        future = _spawn("assist-call", functools.partial(self._send, flight), slot)
                    except BaseException:
                        tracker.settle(granted, 0.0)
                        raise
                    inflight[future] = flight
                if not inflight:
                    continue
                timeout = min(flight.watch.left() for flight in inflight.values())
                if tracker.stoppable:
                    timeout = min(timeout, STOP_POLL_S)
                done, _ = wait(tuple(inflight), timeout=timeout, return_when=FIRST_COMPLETED)
                harness: AssistHarnessError | None = None
                for future in done:
                    flight = inflight.pop(future)
                    failure = future.exception()
                    if failure is not None:
                        tracker.settle(flight.granted_s, flight.watch.elapsed())
                        raise failure
                    sent = future.result()
                    tracker.settle(flight.granted_s, sent.elapsed)
                    if sent.harness is not None:
                        harness = harness or sent.harness
                        continue
                    settle(
                        flight.batch,
                        self._resolve(
                            state, flight.batch, reply=sent.reply, error=sent.error, timeout_s=flight.timeout_s
                        ),
                    )
                if harness is not None:
                    raise harness
                stopping = bool(inflight) and tracker.stopped()
                for future, flight in list(inflight.items()):
                    overdue_s = flight.watch.left() <= 0
                    if not overdue_s and not stopping:
                        continue
                    del inflight[future]
                    _PROCESS_GATE.abandon(flight.slot)
                    tracker.settle(flight.granted_s, flight.watch.elapsed())
                    overdue = (
                        AssistProviderError(
                            ProviderErrorKind.TIMEOUT,
                            "request abandoned after its timeout",
                            reason=OutcomeReason.CALL_TIMEOUT,
                        )
                        if overdue_s
                        else AssistProviderError(
                            ProviderErrorKind.TIMEOUT,
                            "request abandoned: the run was stopped",
                            reason=OutcomeReason.STOPPED,
                        )
                    )
                    settle(
                        flight.batch,
                        self._resolve(state, flight.batch, error=overdue, timeout_s=flight.timeout_s),
                    )
        finally:
            for flight in inflight.values():
                _PROCESS_GATE.abandon(flight.slot)
                tracker.settle(flight.granted_s, flight.watch.elapsed())
            inflight.clear()
        return [results[label] for label in order]

    def _send(self, flight: _Flight) -> _Sent:
        """Worker thread: one provider call. Holds its process slot until it returns."""

        try:
            request = dataclasses.replace(flight.batch.request, timeout_s=flight.timeout_s)
            reply = self.provider.complete(request)  # type: ignore[union-attr]
            if not isinstance(reply, ProviderReply):
                raise TypeError(f"provider returned {type(reply).__name__}, not ProviderReply")
            return _Sent(flight.watch.elapsed(), reply=reply)
        except AssistHarnessError as harness:
            return _Sent(flight.watch.elapsed(), harness=harness)
        except Exception as error:  # noqa: BLE001 - every provider failure becomes a status
            return _Sent(flight.watch.elapsed(), error=classify_provider_error(error))
        finally:
            _PROCESS_GATE.release(flight.slot)

    # -- one response -------------------------------------------------------

    def _resolve(
        self,
        state: _RunState,
        batch: _Batch,
        *,
        reply: ProviderReply | None = None,
        error: AssistProviderError | None = None,
        from_cache: bool = False,
        timeout_s: float | None = None,
    ) -> "_BatchResult | tuple[_Batch, _Batch]":
        try:
            return self._resolve_reply(
                state, batch, reply=reply, error=error, from_cache=from_cache, timeout_s=timeout_s
            )
        except AssistHarnessError:
            raise
        except Exception as exc:  # noqa: BLE001 - last line of defence for one call
            state.errors.append(f"batch {batch.label}: internal error ({type(exc).__name__})")
            return _void(
                batch, AssistStatus.INVALID_OUTPUT, OutcomeReason.INTERNAL_ERROR, ItemState.DROPPED, ReasonCode.INVALID_OUTPUT
            )

    def _resolve_reply(
        self,
        state: _RunState,
        batch: _Batch,
        *,
        reply: ProviderReply | None,
        error: AssistProviderError | None,
        from_cache: bool,
        timeout_s: float | None,
    ) -> "_BatchResult | tuple[_Batch, _Batch]":
        call_ref = batch.call_ref
        cache_hit = from_cache or bool(reply is not None and reply.cache_hit)
        state.calls.append(
            {
                "call_ref": call_ref,
                "request_hash": batch.request.request_hash,
                "sent": not from_cache,
                "cache_hit": cache_hit,
                "model": (reply.model if reply is not None else None) or state.identity.model,
                "usage": dict(reply.usage) if reply is not None else {},
                "latency_ms": (reply.latency_ms or 0) if reply is not None else 0,
            }
        )
        error_text = self._provider_error_text(error) if error is not None else None
        if error_text:
            state.errors.append(f"batch {batch.label}: {error_text}" + (" (cached)" if from_cache else ""))
        truncated = (error is not None and error.kind is ProviderErrorKind.TRUNCATED) or (
            reply is not None and reply.finish_reason == "length"
        )
        if truncated and _reasoning_truncated(batch, reply, error):
            reason = OutcomeReason.REASONING_TRUNCATED
            result = _void(batch, AssistStatus.INVALID_OUTPUT, reason, ItemState.DROPPED, ReasonCode.INVALID_OUTPUT)
            self._audit_call(state, batch, reply, cache_hit, result.status, reason, result.items, error_text, timeout_s)
            return result
        if truncated:
            halves = self._split(state, batch)
            if isinstance(halves, tuple):
                self._audit_call(
                    state, batch, reply, cache_hit, AssistStatus.INVALID_OUTPUT, OutcomeReason.TRUNCATED,
                    [], error_text, timeout_s, split=True,
                )
                state.split = True
                return halves
            reason = OutcomeReason.VERIFY_ERROR if halves is _HALVE_FAILED else OutcomeReason.TRUNCATED
            result = _void(batch, AssistStatus.INVALID_OUTPUT, reason, ItemState.DROPPED, ReasonCode.INVALID_OUTPUT)
            self._audit_call(state, batch, reply, cache_hit, result.status, reason, result.items, error_text, timeout_s)
            return result
        if error is not None:
            status, default_reason, item_state, item_reason = _ERROR_OUTCOMES[error.kind]
            reason = error.reason or default_reason
            if reason is OutcomeReason.FORBIDDEN_CONTENT:
                item_reason = ReasonCode.FORBIDDEN_CONTENT
            if not from_cache and error.kind is ProviderErrorKind.INVALID_OUTPUT and reason in _PROVIDER_NEGATIVE_REASONS:
                self._put_negative(state, batch, reason)
            result = _void(batch, status, reason, item_state, item_reason)
            self._audit_call(
                state, batch, None, cache_hit, status, reason, result.items, error_text, timeout_s,
                cached_error=from_cache,
            )
            return result
        assert reply is not None
        if reply.finish_reason not in ("stop", ""):
            answer, reason, detail = (
                None,
                OutcomeReason.INCOMPLETE_RESPONSE,
                f"finish_reason={reply.finish_reason[:32]!r}",
            )
        else:
            answer, reason, detail = _decode(batch, reply.text)
        if not from_cache and reason is None and reply.text.strip():
            self._put(state, batch, reply.text)
        elif not from_cache and reason in _NEGATIVE_REASONS:
            self._put_negative(state, batch, reason)
        self._trace(state, batch, reply, detail)
        if reason is not None:
            item_reason = (
                ReasonCode.FORBIDDEN_CONTENT
                if reason is OutcomeReason.FORBIDDEN_CONTENT
                else ReasonCode.INVALID_OUTPUT
            )
            result = _void(batch, AssistStatus.INVALID_OUTPUT, reason, ItemState.DROPPED, item_reason)
            state.errors.append(f"batch {batch.label}: {detail or reason}")
            self._audit_call(state, batch, reply, cache_hit, result.status, reason, result.items, detail, timeout_s)
            return result
        try:
            items, notes = self._verify(state, batch, answer)
        except AssistHarnessError:
            raise
        except AssistAnswerRejected as rejected:
            detail = f"answer rejected: {rejected.reason}"
            state.errors.append(f"batch {batch.label}: {detail}")
            result = _void(batch, AssistStatus.INVALID_OUTPUT, rejected.reason, ItemState.DROPPED, ReasonCode.INVALID_OUTPUT)
            self._audit_call(state, batch, reply, cache_hit, result.status, rejected.reason, result.items, detail, timeout_s)
            return result
        except Exception as exc:  # noqa: BLE001 - AssertionError included: a task bug, not a crash
            detail = (
                "verify did not finish in the time left"
                if isinstance(exc, _VerifyTimeout)
                else f"verify raised {type(exc).__name__}"
            )
            state.errors.append(f"batch {batch.label}: {detail}")
            result = _void(batch, AssistStatus.INVALID_OUTPUT, OutcomeReason.VERIFY_ERROR, ItemState.DROPPED, ReasonCode.INVALID_OUTPUT)
            self._audit_call(state, batch, reply, cache_hit, result.status, OutcomeReason.VERIFY_ERROR, result.items, detail, timeout_s)
            return result
        state.errors.extend(f"batch {batch.label}: {note}" for note in notes)
        items = [dataclasses.replace(item, call_ref=call_ref) for item in items]
        result = _BatchResult(batch, True, AssistStatus.COMPLETED, None, items)
        self._audit_call(state, batch, reply, cache_hit, AssistStatus.COMPLETED, None, items, None, timeout_s)
        return result

    def _verify(
        self, state: _RunState, batch: _Batch, answer: Any
    ) -> tuple[list[AssistItemResult], list[str]]:
        """The task's ``verify`` plus the runner-side checks, within the time left
        before the run is abandoned (at least ``VERIFY_MIN_S``)."""

        def work() -> tuple[list[AssistItemResult], list[str]]:
            return _checked_items(state.task, batch, state.task.verify(answer, batch.candidates))

        finished, result = _bounded(
            "assist-verify", work, max(VERIFY_MIN_S, state.tracker.abandon_left())
        )
        if not finished:
            raise _VerifyTimeout()
        return result

    def _split(self, state: _RunState, batch: _Batch) -> "tuple[_Batch, _Batch] | object | None":
        """Two halves, None (cannot split) or ``_HALVE_FAILED`` (the task's ``halve`` broke)."""

        if batch.depth > 0 or not state.tracker.can_split():
            return None
        halve = getattr(state.task, "halve", None)
        if not callable(halve):
            return None
        try:
            parts = halve(batch.candidates)
            if not parts:
                return None
            first, second = parts
            return (
                self._make_batch(state.task, first, batch.label + "a", batch.depth + 1, state.images),
                self._make_batch(state.task, second, batch.label + "b", batch.depth + 1, state.images),
            )
        except AssistHarnessError:
            raise
        except Exception as exc:  # noqa: BLE001 - AssistRequestError included: the call is already spent
            state.errors.append(f"batch {batch.label}: halve failed ({type(exc).__name__})")
            return _HALVE_FAILED

    def _provider_error_text(self, error: AssistProviderError) -> str:
        """Content failures by kind and reason only (the message may quote model output)."""

        if error.kind in _CONTENT_KINDS:
            return f"{error.kind}: {error.reason or _ERROR_OUTCOMES[error.kind][1]}"
        return self._redact(_safe_str(error))

    # -- cache, trace, audit ------------------------------------------------

    def _cached(self, state: _RunState, batch: _Batch) -> "ProviderReply | AssistProviderError | None":
        """A cached reply, a cached deterministic failure, or None."""

        if self.cache is None:
            return None
        cache = self.cache
        finished, entry = self._cache_call(
            state, "read", lambda: cache.get(base_key=batch.base_key, sample_index=0)
        )
        if not finished or not isinstance(entry, Mapping):
            return None
        text = entry.get("response_text")
        text = text if isinstance(text, str) else ""
        if text.startswith(_NEGATIVE_PREFIX):
            if batch.request.thinking != "off":
                return None
            return self._negative_entry(text[len(_NEGATIVE_PREFIX):])
        if not text.strip():
            return None
        return ProviderReply(
            text=text,
            model=entry.get("model"),
            finish_reason="stop",
            latency_ms=0,
            cache_hit=True,
        )

    def _negative_entry(self, body: str) -> AssistProviderError | None:
        """A cached deterministic failure younger than ``negative_cache_ttl_s``, else None (a miss)."""

        if self.negative_cache_ttl_s <= 0:
            return None
        try:
            marker = json.loads(body)
            kind = ProviderErrorKind(marker["kind"])
            reason = OutcomeReason(marker["reason"])
            age = float(self._wall_clock()) - float(marker["at"])
        except Exception:  # noqa: BLE001 - an unreadable marker (or wall clock) is a miss
            return None
        if kind is not ProviderErrorKind.INVALID_OUTPUT or reason not in _NEGATIVE_REASONS:
            return None
        if not (0 <= age <= self.negative_cache_ttl_s):
            return None
        return AssistProviderError(kind, "cached failure", reason=reason)

    def _negative_marker(self, reason: OutcomeReason) -> str | None:
        if self.negative_cache_ttl_s <= 0:
            return None
        try:
            at = float(self._wall_clock())
        except Exception:  # noqa: BLE001 - without a time the failure is not cached
            return None
        if not math.isfinite(at):
            return None
        kind = ProviderErrorKind.INVALID_OUTPUT
        return _NEGATIVE_PREFIX + canonical_json({"kind": str(kind), "reason": str(reason), "at": round(at, 3)})

    def _put_negative(self, state: _RunState, batch: _Batch, reason: OutcomeReason) -> None:
        """Caches a content failure for ``negative_cache_ttl_s``. Not at a thinking
        level: without temperature the answer is sampled, so the failure may not repeat."""

        if batch.request.thinking != "off":
            return
        marker = self._negative_marker(reason)
        if marker is not None:
            self._put(state, batch, marker)

    def _put(self, state: _RunState, batch: _Batch, text: str) -> None:
        if self.cache is None:
            return
        cache = self.cache
        self._cache_call(
            state,
            "write",
            lambda: cache.put(
                base_key=batch.base_key,
                sample_index=0,
                prompt=batch.keyed_prompt,
                schema_canonical=batch.schema_canonical,
                model=state.identity.model,
                reasoning_effort=batch.effort,
                response_text=text,
            ),
        )

    def _cache_call(self, state: _RunState, name: str, work: Callable[[], Any]) -> tuple[bool, Any]:
        """``(True, result)``, or ``(False, None)`` when the call failed, took longer
        than ``cache_timeout_s`` or was skipped because ``MAX_CACHE_CALLS`` earlier
        calls of this runner are still running."""

        with self._cache_lock:
            if self._cache_running >= MAX_CACHE_CALLS:
                state.errors.append(f"cache {name}: skipped (earlier cache calls still running)")
                return False, None
            self._cache_running += 1

        def call() -> Any:
            try:
                return work()
            finally:
                with self._cache_lock:
                    self._cache_running -= 1

        try:
            future = _spawn(f"assist-cache-{name}", call)
        except Exception as error:  # noqa: BLE001 - no thread: no cache
            with self._cache_lock:
                self._cache_running -= 1
            state.errors.append(f"cache {name}: {type(error).__name__}")
            return False, None
        done, _ = wait((future,), timeout=self.cache_timeout_s)
        if not done:
            state.errors.append(f"cache {name}: timed out after {self.cache_timeout_s:g} s")
            return False, None
        try:
            return True, future.result()
        except Exception as error:  # noqa: BLE001 - an unreadable cache is a miss; a failed write only costs money
            state.errors.append(f"cache {name}: {type(error).__name__}")
            return False, None

    def _trace(self, state: _RunState, batch: _Batch, reply: ProviderReply, detail: str | None) -> None:
        if not state.config.trace or self.audit is None:
            return
        try:
            self.audit.write_trace(
                batch.request.request_hash,
                {
                    "request_hash": batch.request.request_hash,
                    "call_id": batch.call_ref,
                    "at": utc_now(),
                    "task": state.task.task_id,
                    "prompt_version": state.task.prompt_version,
                    "batch": batch.label,
                    "model": reply.model or state.identity.model,
                    "prompt": batch.request.prompt,
                    "output_schema": batch.request.output_schema,
                    "image_sha256": [image.sha256 for image in batch.request.images],
                    "response": reply.text,
                    "finish_reason": reply.finish_reason,
                    "check": detail,
                },
            )
        except Exception as error:  # noqa: BLE001 - tracing is best effort
            state.errors.append(f"trace write failed ({type(error).__name__})")

    def _audit_call(
        self,
        state: _RunState,
        batch: _Batch,
        reply: ProviderReply | None,
        cache_hit: bool,
        status: AssistStatus,
        reason: OutcomeReason | None,
        items: Sequence[AssistItemResult],
        error: str | None,
        timeout_s: float | None,
        *,
        split: bool = False,
        cached_error: bool = False,
    ) -> None:
        thinking, max_tokens = _sent_settings(batch.request)
        self._append(
            state,
            {
                "record_type": RECORD_CALL,
                "call_id": batch.call_ref,
                "at": utc_now(),
                **state.context.to_record(),
                "task": state.task.task_id,
                "prompt_version": state.task.prompt_version,
                "rules_version": state.rules_version,
                "prompt_hash": state.prompt_hash,
                "batch": batch.label,
                "backend": state.identity.backend,
                "model": (reply.model if reply is not None else None) or state.identity.model,
                "request_hash": batch.request.request_hash,
                "cache": "hit" if cache_hit else "miss",
                "cached_error": cached_error,
                "timeout_s": None if timeout_s is None else round(timeout_s, 3),
                "thinking": thinking,
                "max_tokens": max_tokens,
                "latency_ms": reply.latency_ms if reply is not None else None,
                "usage": dict(reply.usage) if reply is not None else {},
                "finish_reason": reply.finish_reason[:32] if reply is not None else None,
                "status": status,
                "reason": reason,
                "error": error,
                "split": split,
                "cases": len(batch.expected) if batch.expected else None,
                "accepted": sum(1 for item in items if item.state is ItemState.ACCEPTED),
                "abstained": sum(1 for item in items if item.state is ItemState.ABSTAINED),
                "unverifiable": sum(1 for item in items if item.state is ItemState.UNVERIFIABLE_TRANSCRIPTION),
                "accepted_items": [item.item_id for item in items if item.state is ItemState.ACCEPTED],
                "dropped": [
                    {"case_id": item.item_id, "reason": item.drop_reason}
                    for item in items
                    if item.state is ItemState.DROPPED
                ],
                "image_sha256": [image.sha256 for image in batch.request.images],
            },
        )

    def _append(self, state: _RunState, record: Mapping[str, Any]) -> None:
        if self.audit is None:
            return
        try:
            self.audit.append(record)
        except Exception as error:  # noqa: BLE001 - the message may hold unredacted text
            state.errors.append(f"audit write failed ({type(error).__name__})")

    def _redact(self, text: str) -> str:
        """Redact the whole text, then truncate; a failing redactor withholds it."""

        try:
            text = str(text)
            cleaned = self.audit.redact(text) if self.audit is not None else scrub_secrets(text)
        except Exception:  # noqa: BLE001 - never pass unredacted text on
            return _WITHHELD
        return cleaned[:_ERROR_TEXT_LIMIT]

    # -- outcome ------------------------------------------------------------

    def _finish(
        self,
        state: _RunState,
        batches: list[_Batch],
        results: list[_BatchResult],
        gated: tuple[AssistStatus, OutcomeReason] | None = None,
    ) -> AssistOutcome:
        for note in state.tracker.errors:
            if note not in state.errors:
                state.errors.append(note)
        if gated is not None:
            status, reason = gated
            item_reason = {
                AssistStatus.DISABLED: ReasonCode.DISABLED,
                AssistStatus.BUDGET_EXHAUSTED: ReasonCode.BUDGET_EXHAUSTED,
                AssistStatus.TIMEOUT: ReasonCode.TIMEOUT,
            }.get(status, ReasonCode.UNAVAILABLE)
            all_items = [
                item for batch in batches for item in _placeholders(batch, ItemState.NOT_ATTEMPTED, item_reason)
            ]
            voided: list[str] = []
        else:
            status, reason = _aggregate(results)
            all_items = _unique_items([item for result in results for item in result.items], state)
            # dropped with their whole batch (the reply was unusable): asked, not answered
            voided = sorted({
                item.fingerprint
                for result in results if not result.verified
                for item in result.items if item.fingerprint and item.state is ItemState.DROPPED
            })
        usable = status in (AssistStatus.COMPLETED, AssistStatus.PARTIAL)
        expected_total = sum(len(batch.expected) for batch in batches)
        sent = [call for call in state.calls if call["sent"]]
        hits = sum(1 for call in state.calls if call["cache_hit"])
        call_refs = list(dict.fromkeys(call["call_ref"] for call in state.calls))
        usage: dict[str, int] = {}
        for call in state.calls:
            for name, value in call["usage"].items():
                if isinstance(value, int) and not isinstance(value, bool):
                    usage[name] = usage.get(name, 0) + value
        models = [call["model"] for call in state.calls if call["model"]]
        model = models[-1] if models else (state.identity.model if self.provider is not None else None)
        backend = state.identity.backend if self.provider is not None else None
        audit_view = AssistOutcome(
            AssistStatus.PARTIAL, state.task.task_id, state.task.prompt_version, tuple(all_items),
            {"requested": expected_total or len(all_items)},
        )
        self._append(
            state,
            {
                "record_type": RECORD_RUN,
                "at": utc_now(),
                **state.context.to_record(),
                "task": state.task.task_id,
                "prompt_version": state.task.prompt_version,
                "rules_version": state.rules_version,
                "prompt_hash": state.prompt_hash,
                "status": status,
                "reason": reason,
                "backend": backend,
                "model": model,
                "calls": len(sent),
                "cache": {"hits": hits, "misses": len(state.calls) - hits},
                "call_refs": call_refs,
                "counts": audit_view.counts(),
                "dropped_reasons": audit_view.dropped_reasons(),
                "items": [
                    {
                        "item_id": item.item_id,
                        "state": item.state,
                        "reason": item.drop_reason,
                        "subject_ref": item.subject_ref,
                        "fingerprint": item.fingerprint,
                        "call_ref": item.call_ref,
                        "checks": list(item.checks),
                        "flags": list(item.flags),
                    }
                    for item in all_items
                ],
                "elapsed_ms": int(round(state.tracker.elapsed() * 1000)),
                "errors": list(state.errors),
                "warnings": list(state.warnings),
                "image_sha256": [image.sha256 for image in state.images],
            },
        )
        meta = {
            "model": model,
            "backend": backend,
            "reasoning_effort": (
                (batches[0].effort if batches else state.identity.reasoning_effort)
                if self.provider is not None
                else None
            ),
            "thinking": state.tracker.level,
            "rules_version": state.rules_version,
            "cache_hit": bool(state.calls) and hits == len(state.calls),
            "call_ref": call_refs[0] if call_refs else None,
            "call_refs": call_refs,
            "prompt_hash": state.prompt_hash,
            "request_hashes": list(dict.fromkeys(call["request_hash"] for call in state.calls)),
            "usage": usage,
            "latency_ms": sum(int(call["latency_ms"] or 0) for call in state.calls),
            "cache": {"hits": hits, "misses": len(state.calls) - hits},
            "calls": len(sent),
            "requested": expected_total or (len(all_items) if usable else 0),
            "voided": voided,
            "reason": None if reason is None else str(reason),
            "errors": list(state.errors),
            "warnings": list(state.warnings),
            "split": state.split,
        }
        return AssistOutcome(
            status=status,
            task_id=state.task.task_id,
            prompt_version=state.task.prompt_version,
            items=tuple(all_items) if usable else (),
            meta=meta,
        )

    def _internal_failure(
        self, state: _RunState, batches: list[_Batch], error: Exception
    ) -> AssistOutcome:
        state.errors.append(self._redact(f"internal error: {type(error).__name__}: {_safe_str(error)}"))
        try:
            return self._finish(state, batches, [], (AssistStatus.UNAVAILABLE, OutcomeReason.INTERNAL_ERROR))
        except Exception:  # noqa: BLE001 - the outcome must still be returned
            return AssistOutcome(
                AssistStatus.UNAVAILABLE,
                state.task.task_id,
                state.task.prompt_version,
                (),
                {
                    "reason": str(OutcomeReason.INTERNAL_ERROR),
                    "errors": list(state.errors),
                    "warnings": list(state.warnings),
                    "calls": 0,
                },
            )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _hook(task: AssistTask, name: str, call: Callable[[], Any]) -> Any:
    """A planning hook of the task; its exceptions are caller bugs (``AssistRequestError``)."""

    try:
        return call()
    except (AssistRequestError, AssistHarnessError):
        raise
    except Exception as error:
        raise AssistRequestError(
            f"{task.task_id}.{name} raised {type(error).__name__}: {_safe_str(error)}"
        ) from error


def _as_budget(budget: AssistBudget | Mapping[str, Any] | None) -> AssistBudget:
    if budget is None:
        return AssistBudget()
    if isinstance(budget, AssistBudget):
        return budget
    if isinstance(budget, Mapping):
        try:
            return AssistBudget(**dict(budget))
        except (TypeError, ValueError) as error:
            raise AssistRequestError(f"invalid budget: {error}") from error
    raise AssistRequestError("budget must be an AssistBudget or a mapping")


def _as_images(images: Sequence[AssistImage] | None) -> tuple[AssistImage, ...]:
    if images is None:
        return ()
    if isinstance(images, (bytes, bytearray, AssistImage)):
        raise AssistRequestError("images must be a sequence of AssistImage")
    items = tuple(images)
    if not all(isinstance(image, AssistImage) for image in items):
        raise AssistRequestError("images must be AssistImage instances")
    if find_duplicates(image.image_id for image in items):
        raise AssistRequestError("image ids must be unique")
    if len(items) > MAX_IMAGES_PER_CALL:
        raise AssistRequestError(f"at most {MAX_IMAGES_PER_CALL} images per call")
    return items


def _render(task: AssistTask, candidates: Any) -> Mapping[str, Any]:
    render = getattr(task, "render_candidates", None)
    if callable(render):
        view = _hook(task, "render_candidates", lambda: render(candidates))
    elif isinstance(candidates, AssistCandidates):
        view = candidates.view
    else:
        view = candidates
    if not isinstance(view, Mapping):
        raise AssistRequestError(f"{task.task_id}: the candidate view must be a mapping")
    return plain(view)


def _expected(task: AssistTask, candidates: Any) -> tuple[ExpectedItem, ...]:
    hook = getattr(task, "expected_items", None)
    entries = _hook(task, "expected_items", lambda: list(hook(candidates) or ())) if callable(hook) else []
    expected: list[ExpectedItem] = []
    for entry in entries:
        if isinstance(entry, str):
            entry = ExpectedItem(entry)
        if not isinstance(entry, ExpectedItem):
            raise AssistRequestError(f"{task.task_id}: expected_items must yield ExpectedItem")
        if entry.item_id.startswith(STRAY_PREFIX):
            raise AssistRequestError(f"{task.task_id}: item ids starting with {STRAY_PREFIX!r} are reserved")
        expected.append(entry)
    duplicates = find_duplicates(entry.item_id for entry in expected)
    if duplicates:
        raise AssistRequestError(f"{task.task_id}: duplicate expected items {sorted(duplicates)}")
    return tuple(expected)


def _allowed_refs(task: AssistTask, candidates: Any, images: tuple[AssistImage, ...]) -> frozenset[str]:
    hook = getattr(task, "allowed_refs", None)
    if callable(hook):
        refs = _hook(task, "allowed_refs", lambda: frozenset(str(ref) for ref in hook(candidates)))
    elif isinstance(candidates, AssistCandidates):
        refs = frozenset(candidates.refs.values())
    else:
        refs = frozenset()
    return refs | {image.ref or f"plan-image:{image.sha256}" for image in images}


def _too_deep(value: Any, limit: int) -> bool:
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, (dict, list)):
            if depth > limit:
                return True
            children = node.values() if isinstance(node, dict) else node
            stack.extend((child, depth + 1) for child in children)
    return False


def _schema_path(parts: Sequence[Any]) -> str:
    rendered = []
    for part in parts:
        text = str(part)
        rendered.append(text if text.isidentifier() or text.isdigit() else "?")
    return "/".join(rendered) or "<root>"


def _reasoning_truncated(
    batch: _Batch, reply: ProviderReply | None, error: AssistProviderError | None
) -> bool:
    """A cut-off reply at a thinking level where reasoning took at least half of
    the output budget, or where the share is unknown: halving the batch would
    not shorten the reasoning, so the batch is not split."""

    if batch.request.thinking == "off":
        return False
    usage = reply.usage if reply is not None else {}
    reasoning, output = usage.get("reasoning_tokens"), usage.get("completion_tokens")
    if reasoning is None and error is not None:
        found = _REASONING_SHARE_RE.search(_safe_str(error))
        if found is not None:
            reasoning = int(found[1])
            output = int(found[2]) if found[2].isdigit() else None
    if reasoning is None or not output:
        return True
    return 2 * reasoning >= output


def _decode(batch: _Batch, text: str) -> tuple[Any, OutcomeReason | None, str | None]:
    """V1 (JSON + schema) and V7 (coordinate-like content) on the raw response.

    The schema is checked before V7, as the HTTP provider does before the
    runner sees the text, so a reply fails for the same reason on every
    provider. Details name the check, the schema keyword and a sanitised
    path, never the response content.
    """

    if not text.strip():
        return None, OutcomeReason.EMPTY_RESPONSE, "empty response"
    try:
        answer = json.loads(text)
    except (ValueError, RecursionError):
        return None, OutcomeReason.INVALID_JSON, "response is not JSON"
    try:
        problem = best_match(_validator(batch.schema_canonical).iter_errors(answer))
    except RecursionError:
        return None, OutcomeReason.SCHEMA_MISMATCH, "schema check exceeded the recursion limit"
    if problem is not None:
        return None, OutcomeReason.SCHEMA_MISMATCH, (
            f"schema mismatch: {problem.validator} at {_schema_path(list(problem.absolute_path))}"
        )
    if _too_deep(answer, MAX_ANSWER_DEPTH):
        return None, OutcomeReason.MALFORMED_RESPONSE, f"response nested deeper than {MAX_ANSWER_DEPTH} levels"
    found = find_forbidden_content(answer)
    if found is not None:
        return None, OutcomeReason.FORBIDDEN_CONTENT, f"coordinate-like content at {found}"
    return answer, None, None


def _checked_items(
    task: AssistTask, batch: _Batch, raw_items: Any
) -> tuple[list[AssistItemResult], list[str]]:
    """Runner-side checks of ``verify``'s result: accepted items cite at least one
    real ref from the batch's allowed refs, unverifiable transcriptions cite
    only allowed refs and at least one image of the batch (else dropped),
    stray ids are made unique per call, expected items without an answer
    become ``no_decision``."""

    if raw_items is None or isinstance(raw_items, (str, bytes, Mapping)):
        raise _VerifyContractError(f"{task.task_id}.verify must return a sequence of AssistItemResult")
    items = list(raw_items)
    if not all(isinstance(item, AssistItemResult) for item in items):
        raise _VerifyContractError(f"{task.task_id}.verify must return AssistItemResult items")
    image_refs = {image.ref or f"plan-image:{image.sha256}" for image in batch.request.images}
    checked: list[AssistItemResult] = []
    notes: list[str] = []
    strays = 0
    for item in items:
        if item.item_id.startswith(STRAY_PREFIX):
            strays += 1
            item = dataclasses.replace(item, item_id=f"{STRAY_PREFIX}{batch.label}:{strays}")
        cited = set(item.evidence_refs)
        if item.state is ItemState.ACCEPTED:
            problem = not cited or not cited <= batch.allowed_refs
        elif item.state is ItemState.UNVERIFIABLE_TRANSCRIPTION:
            problem = not cited <= batch.allowed_refs or not cited & image_refs
        else:
            problem = False
        if problem:
            notes.append(f"verify {item.state} {item.item_id} without evidence from the candidates (task bug)")
            item = AssistItemResult.dropped(
                item.item_id,
                ReasonCode.EVIDENCE_NOT_IN_CLOSED_SET,
                checks=item.checks,
                subject_ref=item.subject_ref,
                fingerprint=item.fingerprint,
            )
        checked.append(item)
    seen = {item.item_id for item in checked}
    checked.extend(
        AssistItemResult.abstained(
            entry.item_id,
            ReasonCode.NO_DECISION,
            subject_ref=entry.subject_ref,
            fingerprint=entry.fingerprint,
        )
        for entry in batch.expected
        if entry.item_id not in seen
    )
    return checked, notes


def _unique_items(items: list[AssistItemResult], state: _RunState) -> list[AssistItemResult]:
    """One item per id: the first copy of a repeated id is dropped as ``duplicate_id``."""

    counts = Counter(item.item_id for item in items)
    repeated = {item_id for item_id, count in counts.items() if count > 1}
    if not repeated:
        return items
    state.errors.append(f"task bug: duplicate item ids {sorted(repeated)[:5]}")
    unique: list[AssistItemResult] = []
    emitted: set[str] = set()
    for item in items:
        if item.item_id not in repeated:
            unique.append(item)
        elif item.item_id not in emitted:
            emitted.add(item.item_id)
            dropped = AssistItemResult.dropped(
                item.item_id,
                ReasonCode.DUPLICATE_ID,
                subject_ref=item.subject_ref,
                fingerprint=item.fingerprint,
            )
            unique.append(dataclasses.replace(dropped, call_ref=item.call_ref))
    return unique


def _placeholders(batch: _Batch, state: ItemState, reason: ReasonCode) -> list[AssistItemResult]:
    make = AssistItemResult.dropped if state is ItemState.DROPPED else AssistItemResult.not_attempted
    return [
        make(entry.item_id, reason, subject_ref=entry.subject_ref, fingerprint=entry.fingerprint)
        for entry in batch.expected
    ]


def _void(
    batch: _Batch,
    status: AssistStatus,
    reason: OutcomeReason,
    item_state: ItemState,
    item_reason: ReasonCode,
) -> _BatchResult:
    items = [
        dataclasses.replace(item, call_ref=batch.call_ref)
        for item in _placeholders(batch, item_state, item_reason)
    ]
    return _BatchResult(batch, False, status, reason, items)


def _skipped(batch: _Batch, reason: OutcomeReason) -> _BatchResult:
    return _BatchResult(
        batch,
        False,
        AssistStatus.BUDGET_EXHAUSTED,
        reason,
        _placeholders(batch, ItemState.NOT_ATTEMPTED, ReasonCode.BUDGET_EXHAUSTED),
    )


def _aggregate(results: Sequence[_BatchResult]) -> tuple[AssistStatus, OutcomeReason | None]:
    failures = [result for result in results if not result.verified]
    if not failures:
        return AssistStatus.COMPLETED, None
    if len(failures) < len(results):
        return AssistStatus.PARTIAL, failures[0].reason
    attempted = [result for result in failures if result.status is not AssistStatus.BUDGET_EXHAUSTED]
    chosen = attempted[0] if attempted else failures[0]
    return chosen.status, chosen.reason


__all__ = [
    "ABANDON_GRACE_S",
    "AssistRunner",
    "CACHE_TIMEOUT_S",
    "CALL_REF_PREFIX",
    "ENVELOPE_VERSION",
    "LLMProviderAdapter",
    "MAX_ANSWER_DEPTH",
    "MAX_CACHE_CALLS",
    "MAX_IMAGES_PER_CALL",
    "NEGATIVE_CACHE_TTL_S",
    "VERIFY_MIN_S",
    "VISION_PROBE_CALL_S",
    "VISION_PROBE_SCHEMA",
    "VISION_RETRY_AFTER_S",
    "VisionProbeResult",
    "VisionSelfCheck",
    "backend_image_preparation",
    "backend_request_identity",
    "build_assist_prompt",
    "classify_provider_error",
    "default_vision_check",
    "prompt_frame_hash",
    "render_digits_png",
    "requests_abandoned",
    "requests_in_flight",
    "task_thinking",
    "thinking_slots",
]
