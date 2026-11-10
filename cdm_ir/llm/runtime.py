"""Shared process gate for all LLM CLI backends."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Sequence

from .. import events as live_events
from .errors import LLMProviderError
from .settings import (
    MAX_CONCURRENT_INVOCATIONS,
    resolve_invoke_timeout,
)

_INVOKE_GATE = threading.BoundedSemaphore(MAX_CONCURRENT_INVOCATIONS)
_REAL_LLM_DISABLED_ENVIRONMENT_VARIABLE = "CDM_IR_REAL_LLM_DISABLED"


def _real_llm_disabled() -> bool:
    value = os.environ.get(_REAL_LLM_DISABLED_ENVIRONMENT_VARIABLE, "")
    return value.strip().lower() not in {"", "0", "false", "off", "no"}


def run_gated_cli(
    command: Sequence[str],
    prompt: str,
    *,
    cwd: Path,
    label: str,
    backend: str,
    model: str,
    has_schema: bool,
) -> subprocess.CompletedProcess[str]:
    if _real_llm_disabled():
        raise LLMProviderError(
            "real LLM CLI execution is disabled by "
            f"{_REAL_LLM_DISABLED_ENVIRONMENT_VARIABLE}"
        )
    with _INVOKE_GATE:
        live_events.emit(
            "llm_call_started",
            prompt_chars=len(prompt),
            has_schema=has_schema,
            backend=backend,
            model=model,
        )
        started_at = time.monotonic()
        try:
            completed = subprocess.run(
                list(command),
                input=prompt,
                cwd=cwd,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=resolve_invoke_timeout(),
            )
        except subprocess.TimeoutExpired as error:
            raise LLMProviderError(
                f"{label} timed out after {error.timeout}s"
            ) from error
        live_events.emit(
            "llm_call_finished",
            duration_s=round(time.monotonic() - started_at, 2),
            ok=completed.returncode == 0,
            backend=backend,
            model=model,
        )

    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout).strip()
        raise LLMProviderError(
            f"{label} exited with status {completed.returncode}: {details}"
        )
    return completed
