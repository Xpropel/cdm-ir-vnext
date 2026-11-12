"""OpenAI-compatible chat/completions backend over stdlib urllib, with text and image input.

Request parameters follow the DeepSeek probes (docs/llm-assisted-tools-architecture.md
§3.3, §7): ``response_format={"type": "json_object"}`` needs the word "json" in the
messages. ``json_schema`` response formats are refused by the server (HTTP 400), so
output schemas are checked client-side by the provider. A ``finish_reason`` other than
``stop`` or a blank content is a failure.

Thinking ``off`` sends ``thinking={"type": "disabled"}`` and temperature 0. An effort
(``low``, ``high``, ``max``) sends ``thinking={"type": "enabled"}`` and
``reasoning_effort`` and no temperature: the server ignores it while thinking (temperature
0 gave three different answers to one prompt, 2026-11-10). A call's level and budgets are
resolved by ``settings.resolve_http_call``. Reasoning tokens are spent from ``max_tokens``,
so thinking that uses up the budget fails as ``truncated``. The reasoning text
(``reasoning_content``) can restate the prompt and is never read: callers, the cache and
logs only get its token count, ``usage["reasoning_tokens"]``, and no traceback frame or
exception chain keeps a body that holds it. Responses are not streamed. While a long
non-streaming call is still thinking, the server sends a keep-alive blank line every 60 s;
calls of 8.6 minutes arrived intact. A stream of a 128K budget is about 40 MB of events.
Thinking calls wait for slots of their own (``MAX_CONCURRENT_THINKING_CALLS``), so calls
that run for minutes cannot starve calls without thinking.

``timeout_s`` bounds the whole call in wall-clock time. No blocking step may wait past
the deadline: the DNS lookup runs on a daemon helper thread that is abandoned when its
wait runs out, and every socket operation (connect, TLS handshake, each send and each
receive) is given the time left as its timeout. A server that trickles bytes or sends
DeepSeek's keep-alive blank lines therefore cannot stretch a call. DNS, each connect, a
proxy CONNECT and the TLS handshake are also capped at ``HTTP_CONNECT_TIMEOUT_S``, so a
dead route leaves budget for the one retry.
"""

from __future__ import annotations

import base64
import email.utils
import functools
import hashlib
import http.client
import io
import json
import math
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

from ... import events as live_events
from ..errors import LLMProviderError
from ..runtime import _REAL_LLM_DISABLED_ENVIRONMENT_VARIABLE, _real_llm_disabled
from ..settings import (
    HTTP_CONNECT_TIMEOUT_S,
    MAX_CONCURRENT_INVOCATIONS,
    MAX_CONCURRENT_THINKING_CALLS,
    VISION_MODELS,
    resolve_http_call,
    resolve_http_thinking,
    resolve_http_transport,
)


WIRE_VERSION = "chat-completions/1"
JSON_RESPONSE_FORMAT = {"type": "json_object"}
THINKING_DISABLED = {"type": "disabled"}
THINKING_ENABLED = {"type": "enabled"}
JSON_INSTRUCTION = (
    "Reply with exactly one json object that validates against the JSON Schema "
    "below. No markdown fences, no commentary."
)
MAX_IMAGE_EDGE_PX = 1600
JPEG_QUALITY = 90
IMAGE_PREPARATION = {
    "version": 2,
    "background": "white",
    "max_edge_px": MAX_IMAGE_EDGE_PX,
    "resample": "lanczos",
    "jpeg_quality": JPEG_QUALITY,
    "high_bit_depth": "scaled-to-8-bit",
}
RETRY_BACKOFF_S = 1.0
RETRY_MIN_REMAINING_S = 2.0
# Quick thinking calls (closed choice, clause splitting) measured 8 to 40 s.
THINKING_RETRY_MIN_REMAINING_S = 30.0
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_ERROR_BODY_BYTES = 64 * 1024
ERROR_DETAIL_CHARS = 300

_READ_CHUNK_BYTES = 64 * 1024
_RETRYABLE_KINDS = frozenset({"rate_limited", "server_error", "timeout"})
# DeepSeek ends a completion this way when it runs out of capacity mid-answer.
_OVERLOADED_FINISH_REASONS = frozenset({"insufficient_system_resource"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_HIGH_BIT_DEPTH_MODES = frozenset({"I", "I;16", "I;16B", "I;16L", "I;16N"})
_BEARER_RE = re.compile(r"(?i)\bBearer\s+\S+")
_NOT_JSON = object()
_HTTP_GATE = threading.BoundedSemaphore(MAX_CONCURRENT_INVOCATIONS)
_THINKING_GATE = threading.BoundedSemaphore(MAX_CONCURRENT_THINKING_CALLS)
_LOOKUPS: dict[tuple[str, int], _Lookup] = {}
_LOOKUPS_LOCK = threading.Lock()


class HttpBackendError(LLMProviderError):
    """An HTTP-backend call that produced no usable completion.

    ``kind`` is closed: ``disabled`` (kill switch), ``credentials``, ``bad_request``
    (400/404/422), ``auth`` (401/403), ``payment`` (402), ``rate_limited`` (429),
    ``server_error`` (5xx, or ``finish_reason=insufficient_system_resource``),
    ``http_error`` (any other status, redirects included), ``timeout`` (budget spent,
    or 408), ``network`` (DNS, connection, TLS or mid-body failure), ``malformed``
    (unusable response envelope), ``truncated`` (``finish_reason=length``),
    ``incomplete`` (any other non-``stop`` finish reason), ``empty`` (blank content)
    and ``unsupported_image``. The provider adds ``invalid_json`` and
    ``schema_mismatch`` for outputs. Messages are redacted.
    """

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        status: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retry_after_s = retry_after_s

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.kind, str(self)), dict(self.__dict__))


@dataclass(frozen=True, slots=True)
class HttpCompletion:
    text: str
    finish_reason: str
    usage: Mapping[str, int]
    latency_ms: int


@dataclass(frozen=True, slots=True)
class ImageInput:
    """Encoded image bytes (PNG, JPEG, GIF, BMP, WebP, TIFF, ...) attached to one request."""

    data: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.data, bytes) or not self.data:
            raise ValueError("ImageInput.data must be non-empty bytes")

    def __repr__(self) -> str:
        return f"ImageInput(<{len(self.data)} bytes, sha256 {self.sha256[:12]}>)"

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def as_image_inputs(images: Sequence[ImageInput | bytes] | None) -> tuple[ImageInput, ...]:
    if images is None:
        return ()
    if isinstance(images, (bytes, bytearray, memoryview, ImageInput)):
        raise TypeError("images must be a sequence of ImageInput or bytes")
    inputs: list[ImageInput] = []
    for item in images:
        if isinstance(item, ImageInput):
            inputs.append(item)
        elif isinstance(item, (bytes, bytearray, memoryview)):
            inputs.append(ImageInput(bytes(item)))
        else:
            raise TypeError(
                f"image must be ImageInput or bytes, not {type(item).__name__}"
            )
    return tuple(inputs)


def prepare_image(data: bytes) -> tuple[str, bytes]:
    """Flatten onto white and cap the long edge; JPEG stays JPEG, everything else is PNG.

    16- and 32-bit greyscale is scaled to 8 bits first (a plain conversion clips it to
    white). Floating-point images have no defined grey scale and are refused.
    """

    from PIL import Image, ImageOps

    mode = ""
    try:
        with Image.open(io.BytesIO(data)) as source:
            mode = source.mode
            photo = source.format in {"JPEG", "MPO"}
            if mode != "F":
                if photo:
                    source.draft("RGB", (MAX_IMAGE_EDGE_PX, MAX_IMAGE_EDGE_PX))
                rgba = _eight_bit(ImageOps.exif_transpose(source)).convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
                flat.thumbnail(
                    (MAX_IMAGE_EDGE_PX, MAX_IMAGE_EDGE_PX), Image.Resampling.LANCZOS
                )
                buffer = io.BytesIO()
                if photo:
                    flat.save(buffer, format="JPEG", quality=JPEG_QUALITY)
                else:
                    flat.save(buffer, format="PNG")
    except Exception as error:  # noqa: BLE001 - any undecodable input is unsupported
        raise HttpBackendError(
            "unsupported_image",
            f"image could not be decoded ({type(error).__name__})",
        ) from None
    if mode == "F":
        raise HttpBackendError(
            "unsupported_image", "floating-point images (mode F) are not supported"
        )
    return ("image/jpeg" if photo else "image/png"), buffer.getvalue()


def _eight_bit(image: Any) -> Any:
    """8-bit values stay, 16-bit ranges are divided by 257, wider ones by their maximum."""

    if image.mode not in _HIGH_BIT_DEPTH_MODES:
        return image
    wide = image if image.mode == "I" else image.convert("I")
    high = wide.getextrema()[1]
    if high <= 255:
        scale = 1.0
    elif high <= 65535:
        scale = 1 / 257
    else:
        scale = 255 / high
    return wide.point(lambda value: value * scale).convert("L")


def image_part(image: ImageInput) -> dict[str, Any]:
    media_type, encoded = prepare_image(image.data)
    url = f"data:{media_type};base64,{base64.b64encode(encoded).decode('ascii')}"
    return {"type": "image_url", "image_url": {"url": url}}


def build_messages(
    prompt: str,
    *,
    schema_text: str | None = None,
    images: Sequence[ImageInput] = (),
) -> list[dict[str, Any]]:
    """Schema instruction as system turn (JSON mode only), then the prompt and its images."""

    messages: list[dict[str, Any]] = []
    if schema_text is not None:
        messages.append(
            {"role": "system", "content": f"{JSON_INSTRUCTION}\n\n{schema_text}"}
        )
    content: str | list[dict[str, Any]] = prompt
    if images:
        content = [{"type": "text", "text": prompt}, *(image_part(item) for item in images)]
    messages.append({"role": "user", "content": content})
    return messages


def wire_parameters(*, json_mode: bool, thinking: str | None = None) -> dict[str, Any]:
    """Body parameters besides model, messages and ``max_tokens``.

    ``thinking`` as the call passes it; ``settings.resolve_http_thinking`` resolves it.
    """

    level = resolve_http_thinking(thinking)
    if level == "off":
        params: dict[str, Any] = {
            "temperature": 0,
            "thinking": dict(THINKING_DISABLED),
            "stream": False,
        }
    else:
        params = {
            "thinking": dict(THINKING_ENABLED),
            "reasoning_effort": level,
            "stream": False,
        }
    if json_mode:
        params["response_format"] = dict(JSON_RESPONSE_FORMAT)
    return params


def request_identity(
    *,
    base_url: str,
    json_mode: bool,
    thinking: str | None = None,
    max_tokens: int | None = None,
    images: bool = False,
) -> dict[str, Any]:
    """Everything besides model and messages that decides an answer of this backend.

    ``thinking`` and ``max_tokens`` as the call passes them (``None``: it passes none). The
    provider keys its cache on this; records of HTTP answers kept elsewhere should key on it
    too, so that they go stale together when the wire or a setting changes.
    """

    call = resolve_http_call(thinking=thinking, max_tokens=max_tokens)
    identity: dict[str, Any] = {
        "wire": WIRE_VERSION,
        "base_url": validate_base_url(base_url),
        "params": wire_parameters(json_mode=json_mode, thinking=call.thinking),
        "max_tokens": call.max_tokens,
    }
    if json_mode:
        digest = hashlib.sha256(JSON_INSTRUCTION.encode("utf-8")).hexdigest()
        identity["json_instruction"] = f"sha256:{digest}"
    if images:
        identity["image_preparation"] = dict(IMAGE_PREPARATION)
    return identity


def validate_base_url(base_url: str) -> str:
    """``https://`` only (plain ``http://`` for loopback test servers).

    No credentials, query string or fragment: the URL is stored in the cache key.
    """

    raw = str(base_url or "").strip().rstrip("/")
    parts = urlsplit(raw)
    if parts.username or parts.password:
        raise ValueError("base_url must not embed credentials")
    if "?" in raw or "#" in raw:
        raise ValueError("base_url must not carry a query string or fragment")
    host = (parts.hostname or "").casefold()
    if parts.scheme == "https" and host:
        return raw
    if parts.scheme == "http" and host in _LOOPBACK_HOSTS:
        return raw
    raise ValueError(
        f"base_url must be https:// (http only for loopback hosts): {raw!r}"
    )


def credential_key_resolver(api_key_ref: str) -> Callable[[], str]:
    """Resolve ``api_key_ref`` through ``cdm_ir.vnext.credentials`` only when called."""

    def resolve() -> str:
        from cdm_ir.vnext.credentials import resolve_api_key

        return resolve_api_key(api_key_ref)

    return resolve


def redact_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    try:
        from cdm_ir.vnext.credentials import redact
    except ImportError:
        # A broken import must not turn into an unredacted message.
        cleaned = str(text or "")
        for secret in sorted((item for item in secrets if item), key=len, reverse=True):
            cleaned = cleaned.replace(secret, "***")
        return _BEARER_RE.sub("Bearer ***", cleaned)
    return redact(text, secrets)


def ensure_enabled() -> None:
    """Raise ``HttpBackendError("disabled")`` while ``CDM_IR_REAL_LLM_DISABLED`` is set."""

    if _real_llm_disabled():
        raise HttpBackendError(
            "disabled",
            "real LLM HTTP execution is disabled by "
            f"{_REAL_LLM_DISABLED_ENVIRONMENT_VARIABLE}",
        )


def invoke_openai_http(
    *,
    base_url: str,
    model: str,
    messages: Sequence[Mapping[str, Any]],
    key_resolver: Callable[[], str],
    timeout_s: float,
    max_tokens: int | None = None,
    json_mode: bool = True,
    backend: str = "openai-http",
    thinking: str | None = None,
) -> HttpCompletion:
    """POST one chat completion; ``timeout_s`` bounds the whole call, retry included.

    429, 5xx and timeouts are retried once, and only when ``RETRY_MIN_REMAINING_S`` of
    the budget (``THINKING_RETRY_MIN_REMAINING_S`` while thinking) is left after the
    back-off. The key is resolved per call, after the kill switch. ``thinking``,
    ``max_tokens`` and ``timeout_s`` as in ``settings.resolve_http_call``, which caps
    ``max_tokens``.
    """

    ensure_enabled()
    call = resolve_http_call(thinking=thinking, max_tokens=max_tokens, timeout_s=timeout_s)
    deadline = _Deadline(call.timeout_s)
    thinks = call.thinking != "off"
    params = wire_parameters(json_mode=json_mode, thinking=call.thinking)
    texts = _message_texts(messages)
    if json_mode and not any("json" in text.casefold() for text in texts):
        raise ValueError('json mode needs the word "json" in the messages')
    images = _image_count(messages)
    if images and model not in VISION_MODELS:
        raise LLMProviderError(
            f"model {model!r} cannot read images; vision models: "
            f"{', '.join(sorted(VISION_MODELS))}"
        )
    endpoint, wire_model = resolve_http_transport(base_url, model)
    url = f"{validate_base_url(endpoint)}/chat/completions"
    if deadline.remaining() <= 0:
        raise HttpBackendError("timeout", f"{backend} request has no time budget left")
    key = _resolve_key(key_resolver, backend)
    body = json.dumps(
        {
            "model": wire_model,
            "messages": list(messages),
            "max_tokens": call.max_tokens,
            **params,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": _Secret(f"Bearer {key}"),
    }
    gate = _THINKING_GATE if thinks else _HTTP_GATE
    if not gate.acquire(timeout=max(0.0, deadline.remaining())):
        raise HttpBackendError(
            "timeout",
            f"{backend} ran out of time waiting for a request slot"
            + (" for thinking calls" if thinks else ""),
        )
    try:
        live_events.emit(
            "llm_call_started",
            prompt_chars=sum(len(text) for text in texts),
            has_schema=json_mode,
            backend=backend,
            model=model,
            images=images,
        )
        return _send(
            url,
            body,
            headers,
            deadline,
            backend=backend,
            model=model,
            key=key,
            retry_floor_s=THINKING_RETRY_MIN_REMAINING_S if thinks else RETRY_MIN_REMAINING_S,
        )
    finally:
        gate.release()


def _send(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    deadline: "_Deadline",
    *,
    backend: str,
    model: str,
    key: str,
    retry_floor_s: float,
) -> HttpCompletion:
    started = time.monotonic()
    attempts = 0
    try:
        while True:
            attempts += 1
            try:
                text, finish_reason, usage = _try_once(
                    url, body, headers, deadline, backend=backend, secrets=(key,)
                )
                break
            except HttpBackendError as error:
                delay = _retry_delay(error)
                if (
                    attempts > 1
                    or delay is None
                    or deadline.remaining() - delay < retry_floor_s
                ):
                    raise
                time.sleep(delay)
    except HttpBackendError as error:
        live_events.emit(
            "llm_call_finished",
            duration_s=round(time.monotonic() - started, 2),
            ok=False,
            backend=backend,
            model=model,
            attempts=attempts,
            error_kind=error.kind,
            status=error.status,
        )
        raise
    latency_ms = int(round((time.monotonic() - started) * 1000))
    live_events.emit(
        "llm_call_finished",
        duration_s=round(latency_ms / 1000, 2),
        ok=True,
        backend=backend,
        model=model,
        attempts=attempts,
    )
    return HttpCompletion(
        text=text, finish_reason=finish_reason, usage=usage, latency_ms=latency_ms
    )


def _try_once(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    deadline: "_Deadline",
    *,
    backend: str,
    secrets: Sequence[str],
) -> tuple[str, str, dict[str, int]]:
    attempt = _Attempt(deadline)
    try:
        status, raw, response_headers = _exchange(url, body, headers, attempt)
    except urllib.error.URLError as error:
        # urllib wraps failures to connect or send; failures while reading are not wrapped.
        failure = _transport_error(error.reason, attempt, backend, secrets)
    except (OSError, http.client.HTTPException) as error:
        failure = _transport_error(error, attempt, backend, secrets)
    else:
        failure = None
    if failure is not None:
        raise failure
    if not 200 <= status < 300:
        kind = _status_kind(status)
        detail = (
            _error_detail(raw, secrets)
            if raw is not None
            else f"error body over {MAX_ERROR_BODY_BYTES} bytes not shown"
        )
        raise HttpBackendError(
            kind,
            f"{backend} HTTP {status} {kind}" + (f": {detail}" if detail else ""),
            status=status,
            retry_after_s=_retry_after(response_headers),
        )
    parsed = _parse_completion(raw or b"", backend=backend, secrets=secrets)
    del raw
    if isinstance(parsed, HttpBackendError):
        raise parsed
    return parsed


def _transport_error(
    reason: Any, attempt: "_Attempt", backend: str, secrets: Sequence[str]
) -> HttpBackendError:
    if isinstance(reason, TimeoutError):
        return HttpBackendError(
            "timeout",
            f"{backend} timed out {attempt.phase} "
            f"(budget {attempt.deadline.timeout_s:g}s)",
        )
    if isinstance(reason, ssl.SSLCertVerificationError):
        detail = f"TLS certificate verification failed ({reason.verify_message})"
    else:
        detail = _describe(reason)
    return HttpBackendError(
        "network", redact_secrets(f"{backend} failed {attempt.phase}: {detail}", secrets)
    )


def _parse_completion(
    raw: bytes, *, backend: str, secrets: Sequence[str] = ()
) -> tuple[str, str, dict[str, int]] | HttpBackendError:
    """The answer, its finish reason and usage, or the failure for the caller to raise.

    Raising here would leave this frame, which holds the body, on the traceback.
    """

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        payload = _NOT_JSON
    if payload is _NOT_JSON:
        return HttpBackendError("malformed", f"{backend} response body is not JSON")
    choices = payload.get("choices") if isinstance(payload, Mapping) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        return HttpBackendError("malformed", f"{backend} response has no choices")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, Mapping):
        return HttpBackendError("malformed", f"{backend} response choice has no message")
    usage = _usage(payload.get("usage"))
    finish_reason = choice.get("finish_reason")
    if finish_reason == "length":
        spent = ""
        if "reasoning_tokens" in usage:
            spent = (
                f", {usage['reasoning_tokens']} of {usage.get('completion_tokens', '?')} "
                "output tokens were reasoning"
            )
        return HttpBackendError(
            "truncated",
            f"{backend} output was cut off at max_tokens (finish_reason=length{spent})",
        )
    if isinstance(finish_reason, str) and finish_reason in _OVERLOADED_FINISH_REASONS:
        return HttpBackendError(
            "server_error", f"{backend} ran out of capacity (finish_reason={finish_reason})"
        )
    if finish_reason != "stop":
        reason = redact_secrets(repr(finish_reason), secrets)[:ERROR_DETAIL_CHARS]
        return HttpBackendError(
            "incomplete", f"{backend} finished with finish_reason={reason}"
        )
    # message["reasoning_content"] must stay unread: it can restate the prompt.
    content = message.get("content")
    if content is None or (isinstance(content, str) and not content.strip()):
        return HttpBackendError("empty", f"{backend} returned empty content")
    if not isinstance(content, str):
        return HttpBackendError("malformed", f"{backend} message content is not a string")
    return content, finish_reason, usage


def _usage(raw: Any) -> dict[str, int]:
    """Top-level token counts, plus ``reasoning_tokens`` from ``completion_tokens_details``."""

    if not isinstance(raw, Mapping):
        return {}
    usage = {str(name): value for name, value in raw.items() if _is_count(value)}
    details = raw.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, Mapping) else None
    if _is_count(reasoning):
        usage["reasoning_tokens"] = reasoning
    return usage


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _status_kind(status: int) -> str:
    if status in {400, 404, 422}:
        return "bad_request"
    if status in {401, 403}:
        return "auth"
    if status == 402:
        return "payment"
    if status == 408:
        return "timeout"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "server_error"
    return "http_error"


def _retry_delay(error: HttpBackendError) -> float | None:
    if error.kind not in _RETRYABLE_KINDS:
        return None
    if error.kind == "timeout":
        return 0.0
    if error.retry_after_s is not None:
        return error.retry_after_s
    return RETRY_BACKOFF_S


def _retry_after(headers: Any) -> float | None:
    """``Retry-After`` in seconds, given either as a number or as an HTTP date."""

    raw = str(headers.get("Retry-After") or "").strip() if headers is not None else ""
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        value = max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _error_detail(raw: bytes, secrets: Sequence[str]) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        payload = None
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping) and error.get("message"):
            text = str(error["message"])
        elif isinstance(error, str) and error:
            text = error
        elif payload.get("message"):
            text = str(payload["message"])
    # Redact before truncating so no key prefix survives the cut.
    return " ".join(redact_secrets(text, secrets).split())[:ERROR_DETAIL_CHARS]


def _describe(error: Any) -> str:
    if isinstance(error, BaseException):
        return f"{type(error).__name__}: {error}"
    return str(error)


def _message_texts(messages: Sequence[Mapping[str, Any]]) -> list[str]:
    texts: list[str] = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            texts.append(content)
        else:
            texts.extend(
                str(part.get("text") or "")
                for part in _content_parts(content)
                if isinstance(part, Mapping) and part.get("type") == "text"
            )
    return texts


def _image_count(messages: Sequence[Mapping[str, Any]]) -> int:
    return sum(
        1
        for message in messages
        for part in _content_parts(message.get("content"))
        if isinstance(part, Mapping) and part.get("type") == "image_url"
    )


def _content_parts(content: Any) -> Sequence[Any]:
    if isinstance(content, Sequence) and not isinstance(content, (str, bytes, bytearray)):
        return content
    return ()


def _resolve_key(key_resolver: Callable[[], str], backend: str) -> str:
    try:
        key = key_resolver()
    except Exception as error:  # noqa: BLE001 - every resolver failure is a credentials failure
        from cdm_ir.harness import ModelGatewayError

        # Only the credential store's own messages are known to be key-free.
        reason = f": {error}" if isinstance(error, ModelGatewayError) else ""
        failure = f"{backend} API key unavailable ({type(error).__name__}){reason}"
    else:
        failure = None
    if failure is not None:
        # Raised outside the except block: the resolver's exception may quote the key
        # and must not ride along as __context__.
        raise HttpBackendError("credentials", redact_secrets(failure))
    key = _Secret(str(key or "").strip())
    if not key:
        raise HttpBackendError("credentials", f"{backend} API key is empty")
    if not key.isascii() or not key.isprintable() or any(char.isspace() for char in key):
        # http.client would echo an invalid header value, key included, in its ValueError.
        raise HttpBackendError("credentials", f"{backend} API key has invalid characters")
    return key


class _Secret(str):
    """A credential whose repr, which debuggers and traceback locals show, hides it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "'***'"


class _Deadline:
    """Wall-clock budget of one call, shared by its attempts."""

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s
        self._end = time.monotonic() + timeout_s

    def remaining(self) -> float:
        return self._end - time.monotonic()

    def wait_limit(self) -> float:
        """How long one blocking step may wait; ``TimeoutError`` once the budget is spent."""

        left = self.remaining()
        if left <= 0:
            raise TimeoutError("request budget exhausted")
        return left

    def connect_limit(self) -> float:
        return min(HTTP_CONNECT_TIMEOUT_S, self.wait_limit())


class _Attempt:
    """One HTTP attempt: the call deadline and the phase named in failure messages."""

    def __init__(self, deadline: _Deadline) -> None:
        self.deadline = deadline
        self.phase = "while connecting"

    def open_socket(
        self,
        address: tuple[str, int],
        timeout: Any = None,
        source_address: Any = None,
    ) -> socket.socket:
        """Stand-in for ``socket.create_connection`` that stays inside the deadline."""

        del timeout
        host, port = address
        self.phase = "in the DNS lookup"
        addresses = _resolve(host, port, self.deadline)
        self.phase = "while connecting"
        failure: OSError | None = None
        for family, kind, proto, _, sockaddr in addresses:
            limit = self.deadline.connect_limit()
            sock = _DeadlineSocket(family, kind, proto)
            try:
                sock.settimeout(limit)
                if source_address:
                    sock.bind(source_address)
                sock.connect(sockaddr)
            except OSError as error:
                sock.close()
                failure = error
                continue
            sock.deadline = self.deadline
            self.phase = "while sending the request"
            return sock
        raise failure or OSError(f"no address found for {host!r}")


def _resolve(host: str, port: int, deadline: _Deadline) -> list[Any]:
    """``getaddrinfo`` within the connect limit; a stuck lookup finishes on its own thread.

    Calls for a host and port whose lookup is still running wait on that lookup, so a
    stuck resolver costs one thread per host and port, not one per call.
    """

    with _LOOKUPS_LOCK:
        lookup = _LOOKUPS.get((host, port))
        if lookup is None:
            lookup = _LOOKUPS[(host, port)] = _Lookup(host, port)
    if not lookup.done.wait(deadline.connect_limit()):
        raise TimeoutError(f"DNS lookup of {host!r} did not finish in time")
    if isinstance(lookup.outcome, BaseException):
        raise lookup.outcome.with_traceback(None)
    return lookup.outcome


class _Lookup:
    def __init__(self, host: str, port: int) -> None:
        self.done = threading.Event()
        self.outcome: Any = None
        threading.Thread(
            target=self._run, args=(host, port), name="cdm-llm-dns", daemon=True
        ).start()

    def _run(self, host: str, port: int) -> None:
        try:
            self.outcome = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        except BaseException as error:  # noqa: BLE001 - handed to the waiting threads
            self.outcome = error
        finally:
            with _LOOKUPS_LOCK:
                if _LOOKUPS.get((host, port)) is self:
                    del _LOOKUPS[(host, port)]
            self.done.set()


def _arm(sock: Any) -> None:
    if sock.deadline is not None:
        sock.settimeout(sock.deadline.wait_limit())


class _DeadlineSocket(socket.socket):
    """TCP socket that gives every blocking call the time left before the deadline."""

    deadline: _Deadline | None = None

    def recv(self, *args: Any) -> bytes:
        _arm(self)
        return super().recv(*args)

    def recv_into(self, *args: Any) -> int:
        _arm(self)
        return super().recv_into(*args)

    def send(self, *args: Any) -> int:
        _arm(self)
        return super().send(*args)

    def sendall(self, *args: Any) -> None:
        _arm(self)
        super().sendall(*args)


class _DeadlineSSLSocket(ssl.SSLSocket):
    """TLS counterpart of ``_DeadlineSocket``: ``recv*`` call ``read``, ``sendall`` calls ``send``."""

    deadline: _Deadline | None = None

    def read(self, *args: Any) -> Any:
        _arm(self)
        return super().read(*args)

    def send(self, *args: Any) -> int:
        _arm(self)
        return super().send(*args)


class _DeadlineConnectionMixin:
    # Never inherit a global http.client debug level: it prints the Authorization header.
    debuglevel = 0

    def __init__(self, host: str, *, attempt: _Attempt, timeout: Any = None, **kwargs: Any) -> None:
        del timeout
        super().__init__(host, **kwargs)
        self._attempt = attempt
        self._create_connection = attempt.open_socket

    def set_debuglevel(self, level: int) -> None:
        del level

    def _tunnel(self) -> None:
        # A proxy CONNECT is part of connecting, so it gets the connect cap.
        self._attempt.phase = "while opening the proxy tunnel"
        self.sock.deadline = _Deadline(self._attempt.deadline.connect_limit())
        super()._tunnel()
        self.sock.deadline = self._attempt.deadline

    def getresponse(self) -> http.client.HTTPResponse:
        self._attempt.phase = "while waiting for the response"
        return super().getresponse()


class _DeadlineHTTPConnection(_DeadlineConnectionMixin, http.client.HTTPConnection):
    pass


class _DeadlineHTTPSConnection(_DeadlineConnectionMixin, http.client.HTTPSConnection):
    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)
        self._attempt.phase = "in the TLS handshake"
        self.sock.settimeout(self._attempt.deadline.connect_limit())
        server_hostname = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=server_hostname)
        self.sock.deadline = self._attempt.deadline
        self._attempt.phase = "while sending the request"


class _DeadlineHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, attempt: _Attempt) -> None:
        super().__init__(debuglevel=0)
        self._attempt = attempt

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        factory = functools.partial(_DeadlineHTTPConnection, attempt=self._attempt)
        return self.do_open(factory, req)


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, attempt: _Attempt) -> None:
        context = _tls_context()
        context.sslsocket_class = _DeadlineSSLSocket
        super().__init__(debuglevel=0, context=context)
        self._attempt = attempt

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        factory = functools.partial(_DeadlineHTTPSConnection, attempt=self._attempt)
        return self.do_open(factory, req, context=self._context)


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """urllib would replay the Authorization header to the redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_tls_context(cafile: str | None = None) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=cafile)
    context.set_alpn_protocols(["http/1.1"])
    return context


@functools.cache
def _tls_context() -> ssl.SSLContext:
    return _build_tls_context()


def _exchange(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    attempt: _Attempt,
) -> tuple[int, bytes | None, Any]:
    """POST once; the body is ``None`` when an error body exceeds its size limit."""

    handlers: list[urllib.request.BaseHandler] = [
        _DeadlineHTTPHandler(attempt),
        _DeadlineHTTPSHandler(attempt),
        _RejectRedirects(),
    ]
    if (urlsplit(url).hostname or "").casefold() in _LOOPBACK_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        response = urllib.request.build_opener(*handlers).open(request)
    except urllib.error.HTTPError as error:
        attempt.phase = "while reading the error response"
        try:
            raw = _read_body(error, MAX_ERROR_BODY_BYTES)
        except (OSError, http.client.HTTPException):
            raw = b""
        finally:
            error.close()
        return int(error.code), raw, error.headers
    with response:
        attempt.phase = "while reading the response"
        raw = _read_body(response, MAX_RESPONSE_BYTES, complete=True)
        if raw is None:
            raise HttpBackendError(
                "malformed", f"response body exceeds {MAX_RESPONSE_BYTES} bytes"
            )
        return int(response.status), raw, response.headers


def _read_body(stream: Any, limit: int, *, complete: bool = False) -> bytes | None:
    """The body, or ``None`` past ``limit`` bytes; ``complete`` rejects a short body."""

    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    body = b"".join(chunks)
    missing = stream.length if complete else None
    if missing:
        # http.client returns b"" instead of raising when the peer closes early.
        raise http.client.IncompleteRead(body, missing)
    return body


__all__ = [
    "IMAGE_PREPARATION",
    "JSON_INSTRUCTION",
    "JSON_RESPONSE_FORMAT",
    "MAX_IMAGE_EDGE_PX",
    "THINKING_DISABLED",
    "THINKING_ENABLED",
    "WIRE_VERSION",
    "HttpBackendError",
    "HttpCompletion",
    "ImageInput",
    "as_image_inputs",
    "build_messages",
    "credential_key_resolver",
    "ensure_enabled",
    "image_part",
    "invoke_openai_http",
    "prepare_image",
    "redact_secrets",
    "request_identity",
    "validate_base_url",
    "wire_parameters",
]
