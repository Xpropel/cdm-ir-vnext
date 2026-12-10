"""Live LLM backend settings. New provider instances re-read the environment.

An HTTP (DeepSeek) call runs with a thinking level, an output budget and a time budget. A
call may pass all three (``LLMProvider.complete(thinking=..., max_tokens=..., timeout_s=...)``
or the ``LLMRequest`` fields); ``resolve_http_call`` fills in the rest on every call:

Level
    ``off``, ``low``, ``high`` or ``max`` as passed; a call that passes none runs ``off``.
    ``configured`` runs at ``CDM_IR_LLM_HTTP_THINKING``, else ``DEFAULT_HTTP_THINKING``; no
    other call reads that variable. Other values, and an invalid variable under
    ``configured``, raise ``ValueError`` when the call is made.
Budgets of a call that runs at ``low``, ``high`` or ``max``, passed or configured
    ``HTTP_THINKING_MAX_TOKENS[level]`` and ``HTTP_THINKING_TIMEOUT_S[level]``, overridden per
    level by ``CDM_IR_LLM_HTTP_MAX_TOKENS_<LEVEL>`` and ``CDM_IR_LLM_HTTP_TIMEOUT_S_<LEVEL>``
    (e.g. ``CDM_IR_LLM_HTTP_TIMEOUT_S_MAX=600``).
Budgets of a call that runs ``off``
    ``CDM_IR_LLM_HTTP_MAX_TOKENS`` and ``CDM_IR_LLM_HTTP_TIMEOUT_S``, else
    ``DEFAULT_HTTP_MAX_TOKENS`` and ``DEFAULT_HTTP_TIMEOUT_S``.

Output budgets are capped at ``HTTP_MAX_TOKENS_LIMIT``, timeouts from the environment at
``HTTP_TIMEOUT_LIMIT_S``. Reasoning tokens are spent from the output budget, and a call that
thinks it away fails as ``truncated``. Thinking calls share
``CDM_IR_LLM_HTTP_THINKING_CONCURRENCY`` request slots (default 6: the review sent its 120
calls, 83 of them thinking, six at a time without a failure); calls without thinking keep
``CDM_IR_LLM_MAX_CONCURRENCY`` slots of their own.

Basis of the level defaults: 157 measured tool calls (2026-11-10, and the review on 2026-11-11:
closed choice over 24 or 48 candidates, clause splitting, table images). The largest outputs were
18,820 tokens at ``high`` and 35,256 at ``max``; ``low`` was only measured on a puzzle prompt
(4.7K to 7.5K). Each budget is at least three times the largest output measured at its level.
``max`` is also the owner's 128K, 2.4 times the 54,760 tokens of the planner's long-context
reading at ``max``. Each timeout lets the whole budget arrive at 150 tokens/s, below the slowest
rate measured (159 tokens/s), so a runaway call fails on its budget, with its reasoning count,
rather than on the clock. Measured calls took at most 93 s at ``high`` and 314 s at ``max``.

Direction (2026-11-11): tool-internal calls pick a level per task and the global default stays
off. The owner's settings (2026-11-10: thinking ``max``, a 128K output budget; 900 s) are the
``OWNER_HTTP_*`` constants and the ``max`` level's defaults, so ``thinking="max"`` gets them
whole. Switching the global default is the owner's decision and the single line
``DEFAULT_HTTP_THINKING = OWNER_HTTP_THINKING``. Only calls that pass ``configured`` inherit it,
so the review's checklist for the switch stands as:

1. That line. ``DEFAULT_HTTP_MAX_TOKENS`` and ``DEFAULT_HTTP_TIMEOUT_S`` are the budgets of off
   calls and stay. ``WIRE_VERSION`` stays too: no call that passes no level changes.
2. Hashes of ``wire_parameters(json_mode=True)`` or ``resolve_http_max_tokens()`` (assist replay
   fixtures, ``test_http_identity_reads_the_wp01_wire``) describe calls that pass no level and
   stay valid.
3. A ``timeout_s`` passed with a call wins at every level, so callers with budgets of their own
   (``assist/budget.py``) pass one that fits the level they ask for.
4. Records of HTTP answers kept outside the provider cache (assist replay records) key on
   ``request_identity`` with the ``thinking`` and ``max_tokens`` each call passes, or they go stale
   apart from the cache.
5. Callers that pass neither ``thinking`` nor ``timeout_s`` (eight in the compile pipeline,
   ``context/query.py`` among them) stay off with 4096 tokens and 20 s. Only
   ``CDM_IR_LLM_HTTP_MAX_TOKENS`` and ``CDM_IR_LLM_HTTP_TIMEOUT_S`` change their budgets.
6. Thinking calls have their own request slots and retry floor (``backends/openai_http.py``).
7. This note.
"""

from __future__ import annotations

import math
import operator
import os
import shutil
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REFACTOR_ROOT = PROJECT_ROOT.parent
RUNTIME_ROOT = PROJECT_ROOT / ".runtime" / "llm-provider"
CURSOR_WORKSPACE = RUNTIME_ROOT / "cursor-workspace"

BACKEND_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_BACKEND"
MODEL_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_MODEL"
CURSOR_BIN_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_CURSOR_BIN"
CODEX_BIN_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_CODEX_BIN"
CONCURRENCY_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_MAX_CONCURRENCY"
TIMEOUT_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_TIMEOUT_S"
HTTP_TIMEOUT_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_HTTP_TIMEOUT_S"
HTTP_MAX_TOKENS_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_HTTP_MAX_TOKENS"
HTTP_THINKING_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_HTTP_THINKING"
HTTP_THINKING_CONCURRENCY_ENVIRONMENT_VARIABLE = "CDM_IR_LLM_HTTP_THINKING_CONCURRENCY"
DEEPSEEK_BASE_URL_ENVIRONMENT_VARIABLE = "DEEPSEEK_BASE_URL"
DEEPSEEK_MODEL_MAP_ENVIRONMENT_VARIABLE = "DEEPSEEK_MODEL_MAP"

DEFAULT_BACKEND = "cursor"
DEEPSEEK_BACKEND = "deepseek"
HTTP_BACKENDS = frozenset({DEEPSEEK_BACKEND})
CURSOR_MODEL = "cursor-grok-4.6-xhigh-fast"
CODEX_MODEL = "gpt-5.6-sol"
DEEPSEEK_MODEL = "deepseek-flash"
# deepseek-v4-pro answers HTTP 200 but silently drops image parts.
VISION_MODELS = frozenset({DEEPSEEK_MODEL})
CURSOR_REASONING_EFFORT = "xhigh"
CODEX_REASONING_EFFORT = "high"
DEEPSEEK_REASONING_EFFORT = "none"
DEEPSEEK_KEY_REF = "file:deepseek"
DEFAULT_CODEX_BINARY = Path("/opt/homebrew/bin/codex")

DEFAULT_MAX_CONCURRENT_INVOCATIONS = 10
DEFAULT_INVOKE_TIMEOUT_S = 180
HTTP_CONNECT_TIMEOUT_S = 5.0
# What deepseek-flash advertises; "off" sends thinking disabled.
HTTP_THINKING_LEVELS = ("off", "low", "high", "max")
HTTP_THINKING_CONFIGURED = "configured"
# The API answers HTTP 400 above this.
HTTP_MAX_TOKENS_LIMIT = 393_216
# The whole HTTP_MAX_TOKENS_LIMIT at 150 tokens/s takes about 2,600 s.
HTTP_TIMEOUT_LIMIT_S = 3600.0
OWNER_HTTP_THINKING = "max"
OWNER_HTTP_MAX_TOKENS = 131_072
OWNER_HTTP_TIMEOUT_S = 900.0
HTTP_THINKING_MAX_TOKENS = {"low": 32_768, "high": 65_536, "max": OWNER_HTTP_MAX_TOKENS}
HTTP_THINKING_TIMEOUT_S = {"low": 240.0, "high": 480.0, "max": OWNER_HTTP_TIMEOUT_S}
DEFAULT_HTTP_THINKING = "off"
DEFAULT_HTTP_MAX_TOKENS = 4096
DEFAULT_HTTP_TIMEOUT_S = 20.0
DEFAULT_HTTP_THINKING_CONCURRENCY = 6
_CONCURRENCY_CEILING = 32


def normalize_backend(value: str) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"cursor", "cursor-cli", "agent", "cursor-agent"}:
        return "cursor"
    if raw in {"codex", "codex-cli"}:
        return "codex"
    if raw == DEEPSEEK_BACKEND:
        return DEEPSEEK_BACKEND
    raise ValueError(
        f"unknown LLM backend {value!r}; expected 'cursor', 'codex' or 'deepseek'"
    )


def resolve_backend() -> str:
    return normalize_backend(
        os.environ.get(BACKEND_ENVIRONMENT_VARIABLE, DEFAULT_BACKEND)
    )


def _environment_selects(backend: str) -> bool:
    try:
        return resolve_backend() == backend
    except ValueError:
        return False


def stock_model(backend: str) -> str:
    if backend == "cursor":
        return CURSOR_MODEL
    if backend == DEEPSEEK_BACKEND:
        return DEEPSEEK_MODEL
    return CODEX_MODEL


def default_reasoning(backend: str) -> str:
    if backend == "cursor":
        return CURSOR_REASONING_EFFORT
    if backend == DEEPSEEK_BACKEND:
        return DEEPSEEK_REASONING_EFFORT
    return CODEX_REASONING_EFFORT


def http_reasoning_effort(thinking: str) -> str:
    """The ``reasoning_effort`` recorded for an HTTP call: ``none`` when thinking is off."""

    level = normalize_http_thinking(thinking)
    return DEEPSEEK_REASONING_EFFORT if level == "off" else level


@dataclass(frozen=True, slots=True)
class LLMSettings:
    """Resolved backend + model for one provider instance."""

    backend: str
    model: str
    reasoning_effort: str


def resolve_llm_settings(
    *,
    backend: str | None = None,
    model: str | None = None,
) -> LLMSettings:
    """Read the live process configuration. Env changes take effect immediately.

    Precedence: constructor arguments, then ``CDM_IR_LLM_*`` environment
    variables, then the stock model for that backend. ``CDM_IR_LLM_MODEL`` applies
    to the CLI backends as it always has; an HTTP backend honours it only when
    ``CDM_IR_LLM_BACKEND`` selects that same backend, so a model picked for the
    agent session never reaches internal HTTP calls (§3.15).
    """

    resolved_backend = (
        normalize_backend(backend) if backend is not None else resolve_backend()
    )
    if model is not None:
        resolved_model = model
    else:
        env_model = os.environ.get(MODEL_ENVIRONMENT_VARIABLE, "").strip()
        if resolved_backend in HTTP_BACKENDS and not _environment_selects(resolved_backend):
            env_model = ""
        resolved_model = env_model or stock_model(resolved_backend)
    return LLMSettings(
        backend=resolved_backend,
        model=resolved_model,
        reasoning_effort=default_reasoning(resolved_backend),
    )


def resolve_cursor_binary() -> Path:
    raw = os.environ.get(CURSOR_BIN_ENVIRONMENT_VARIABLE, "").strip()
    if raw:
        return Path(raw).expanduser()
    for name in ("agent", "cursor-agent"):
        found = shutil.which(name)
        if found:
            return Path(found)
    for candidate in (
        Path.home() / ".local/bin/agent",
        Path.home() / ".local/bin/cursor-agent",
    ):
        if candidate.is_file():
            return candidate
    return Path.home() / ".local/bin/agent"


def resolve_codex_binary() -> Path:
    raw = os.environ.get(CODEX_BIN_ENVIRONMENT_VARIABLE, "").strip()
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_CODEX_BINARY


def resolve_max_concurrency() -> int:
    raw = os.environ.get(CONCURRENCY_ENVIRONMENT_VARIABLE, "")
    try:
        value = int(raw)
    except ValueError:
        value = DEFAULT_MAX_CONCURRENT_INVOCATIONS
    return max(1, min(value, _CONCURRENCY_CEILING))


def resolve_invoke_timeout() -> float | None:
    raw = os.environ.get(TIMEOUT_ENVIRONMENT_VARIABLE, str(DEFAULT_INVOKE_TIMEOUT_S))
    try:
        value = float(raw)
    except ValueError:
        value = float(DEFAULT_INVOKE_TIMEOUT_S)
    if value <= 0:
        return None
    return value


def resolve_http_base_url(backend: str) -> str:
    if backend == DEEPSEEK_BACKEND:
        # Imported on use: cdm_ir.vnext imports cdm_ir.llm.
        from cdm_ir.vnext.http_provider import DEEPSEEK_BASE_URL

        return DEEPSEEK_BASE_URL
    raise ValueError(f"backend {backend!r} is not an HTTP backend")


def resolve_http_key_ref(backend: str) -> str:
    if backend == DEEPSEEK_BACKEND:
        return DEEPSEEK_KEY_REF
    raise ValueError(f"backend {backend!r} is not an HTTP backend")


def deepseek_wire_model(model: str) -> str:
    """The id ``model`` is sent as. A gateway that names DeepSeek's models its own way is mapped
    in ``DEEPSEEK_MODEL_MAP`` (``"deepseek-flash=<gateway id>,..."``); everything on this side
    (cache keys, records, ``VISION_MODELS``) keeps the DeepSeek name.

    The mapping lives in ``cdm_ir.vnext.http_provider`` so the deterministic desktop bridge can
    map a wire model without importing the model side; this keeps the compiler's import point."""

    # Imported on use: cdm_ir.vnext imports cdm_ir.llm through cdm_ir.reading.
    from cdm_ir.vnext.http_provider import deepseek_wire_model as wire_model

    return wire_model(model)


def resolve_http_transport(base_url: str, model: str) -> tuple[str, str]:
    """Endpoint and model id a call to ``base_url`` goes out with. A call to the public
    DeepSeek endpoint goes to ``DEEPSEEK_BASE_URL`` when it is set (the variable the agent's own
    DeepSeek route reads) with its model id mapped by ``deepseek_wire_model``; a call to any
    other endpoint is sent as asked."""

    # Imported on use: cdm_ir.vnext imports cdm_ir.llm.
    from cdm_ir.vnext.http_provider import DEEPSEEK_BASE_URL

    if str(base_url or "").strip().rstrip("/") != DEEPSEEK_BASE_URL:
        return base_url, model
    gateway = os.environ.get(DEEPSEEK_BASE_URL_ENVIRONMENT_VARIABLE, "").strip().rstrip("/")
    return gateway or base_url, deepseek_wire_model(model)


@dataclass(frozen=True, slots=True)
class HttpCallSettings:
    """What one HTTP call runs with: its thinking level and its two budgets."""

    thinking: str
    max_tokens: int
    timeout_s: float


def resolve_http_call(
    *,
    thinking: str | None = None,
    max_tokens: int | None = None,
    timeout_s: float | None = None,
) -> HttpCallSettings:
    """Fill in what a call leaves out, as the module docstring describes."""

    level = resolve_http_thinking(thinking)
    return HttpCallSettings(
        thinking=level,
        max_tokens=(
            _default_max_tokens(level)
            if max_tokens is None
            else _checked_max_tokens(max_tokens)
        ),
        timeout_s=(
            _default_timeout(level)
            if timeout_s is None
            else _checked_timeout(timeout_s)
        ),
    )


def resolve_http_timeout() -> float:
    """Time budget of a call that passes no level and no ``timeout_s``."""

    return resolve_http_call().timeout_s


def resolve_http_max_tokens() -> int:
    """Output budget of a call that passes no level and no ``max_tokens``."""

    return resolve_http_call().max_tokens


def resolve_http_thinking_concurrency() -> int:
    raw = os.environ.get(HTTP_THINKING_CONCURRENCY_ENVIRONMENT_VARIABLE, "")
    try:
        value = int(raw)
    except ValueError:
        value = DEFAULT_HTTP_THINKING_CONCURRENCY
    return max(1, min(value, _CONCURRENCY_CEILING))


def normalize_http_thinking(value: str) -> str:
    level = str(value or "").strip().lower()
    if level not in HTTP_THINKING_LEVELS:
        raise ValueError(
            f"unknown HTTP thinking setting {value!r}; expected one of "
            + ", ".join(HTTP_THINKING_LEVELS)
        )
    return level


def resolve_http_thinking(thinking: str | None = None) -> str:
    """The level of a call that passes ``thinking`` (``None``: it passes none and runs off)."""

    if thinking is None:
        return "off"
    if not _asks_for_configured(thinking):
        return normalize_http_thinking(thinking)
    # Only "configured" reads the variable: the desktop app hands its whole environment to
    # the bridge, so a level set there for one caller would reach every call in the process.
    raw = os.environ.get(HTTP_THINKING_ENVIRONMENT_VARIABLE, "").strip()
    if not raw:
        return normalize_http_thinking(DEFAULT_HTTP_THINKING)
    if raw.lower() not in HTTP_THINKING_LEVELS:
        raise ValueError(
            f"{HTTP_THINKING_ENVIRONMENT_VARIABLE}={raw!r} is not one of "
            + ", ".join(HTTP_THINKING_LEVELS)
        )
    return raw.lower()


def _asks_for_configured(thinking: object) -> bool:
    return isinstance(thinking, str) and thinking.strip().lower() == HTTP_THINKING_CONFIGURED


def _default_max_tokens(level: str) -> int:
    if level == "off":
        value = _environment_max_tokens(HTTP_MAX_TOKENS_ENVIRONMENT_VARIABLE)
        return DEFAULT_HTTP_MAX_TOKENS if value is None else value
    value = _environment_max_tokens(_level_variable(HTTP_MAX_TOKENS_ENVIRONMENT_VARIABLE, level))
    return HTTP_THINKING_MAX_TOKENS[level] if value is None else value


def _default_timeout(level: str) -> float:
    if level == "off":
        value = _environment_seconds(HTTP_TIMEOUT_ENVIRONMENT_VARIABLE)
        return DEFAULT_HTTP_TIMEOUT_S if value is None else value
    value = _environment_seconds(_level_variable(HTTP_TIMEOUT_ENVIRONMENT_VARIABLE, level))
    return HTTP_THINKING_TIMEOUT_S[level] if value is None else value


def _level_variable(name: str, level: str) -> str:
    return f"{name}_{level.upper()}"


def _environment_max_tokens(name: str) -> int | None:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return None
    return min(value, HTTP_MAX_TOKENS_LIMIT) if value > 0 else None


def _environment_seconds(name: str) -> float | None:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return min(value, HTTP_TIMEOUT_LIMIT_S)


def _checked_max_tokens(value: int) -> int:
    if isinstance(value, bool):
        raise TypeError("max_tokens must be an integer")
    count = operator.index(value)
    if count < 1:
        raise ValueError("max_tokens must be >= 1")
    return min(count, HTTP_MAX_TOKENS_LIMIT)


def _checked_timeout(value: float) -> float:
    if isinstance(value, bool):
        raise TypeError("timeout_s must be a number")
    seconds = float(value)
    if not math.isfinite(seconds):
        raise ValueError("timeout_s must be finite")
    return seconds


_IMPORT_SETTINGS = resolve_llm_settings()
BACKEND = _IMPORT_SETTINGS.backend
MODEL = _IMPORT_SETTINGS.model
REASONING_EFFORT = _IMPORT_SETTINGS.reasoning_effort
CODEX_BINARY = resolve_codex_binary()
CURSOR_BINARY = resolve_cursor_binary()
MAX_CONCURRENT_INVOCATIONS = resolve_max_concurrency()
MAX_CONCURRENT_THINKING_CALLS = resolve_http_thinking_concurrency()
