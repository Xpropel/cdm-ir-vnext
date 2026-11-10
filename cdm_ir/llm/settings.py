"""Live LLM backend settings. New provider instances re-read the environment."""

from __future__ import annotations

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

DEFAULT_BACKEND = "cursor"
CURSOR_MODEL = "cursor-grok-4.6-xhigh-fast"
CODEX_MODEL = "gpt-5.6-sol"
CURSOR_REASONING_EFFORT = "xhigh"
CODEX_REASONING_EFFORT = "high"
DEFAULT_CODEX_BINARY = Path("/opt/homebrew/bin/codex")

DEFAULT_MAX_CONCURRENT_INVOCATIONS = 10
DEFAULT_INVOKE_TIMEOUT_S = 180
_CONCURRENCY_CEILING = 32


def normalize_backend(value: str) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"cursor", "cursor-cli", "agent", "cursor-agent"}:
        return "cursor"
    if raw in {"codex", "codex-cli"}:
        return "codex"
    raise ValueError(
        f"unknown LLM backend {value!r}; expected 'cursor' or 'codex'"
    )


def resolve_backend() -> str:
    return normalize_backend(
        os.environ.get(BACKEND_ENVIRONMENT_VARIABLE, DEFAULT_BACKEND)
    )


def stock_model(backend: str) -> str:
    return CURSOR_MODEL if backend == "cursor" else CODEX_MODEL


def default_reasoning(backend: str) -> str:
    return CURSOR_REASONING_EFFORT if backend == "cursor" else CODEX_REASONING_EFFORT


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
    variables, then the stock model for that backend.
    """

    resolved_backend = (
        normalize_backend(backend) if backend is not None else resolve_backend()
    )
    if model is not None:
        resolved_model = model
    else:
        env_model = os.environ.get(MODEL_ENVIRONMENT_VARIABLE, "").strip()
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


_IMPORT_SETTINGS = resolve_llm_settings()
BACKEND = _IMPORT_SETTINGS.backend
MODEL = _IMPORT_SETTINGS.model
REASONING_EFFORT = _IMPORT_SETTINGS.reasoning_effort
CODEX_BINARY = resolve_codex_binary()
CURSOR_BINARY = resolve_cursor_binary()
MAX_CONCURRENT_INVOCATIONS = resolve_max_concurrency()
