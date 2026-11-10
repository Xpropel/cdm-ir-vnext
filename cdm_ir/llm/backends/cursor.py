"""Cursor CLI backend: ``agent -p --mode ask``."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from ..errors import LLMProviderError
from ..runtime import run_gated_cli
from ..settings import CURSOR_WORKSPACE, resolve_cursor_binary


_CURSOR_PREAMBLE = (
    "You are a structured-output worker. Do not use tools, do not read files, "
    "do not search the workspace, and do not explain. "
)
_FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*)\n```\s*$", re.DOTALL | re.IGNORECASE)


def cursor_command(
    *,
    binary: Path,
    model: str,
    workspace: Path,
) -> list[str]:
    """Non-interactive ask-mode Cursor CLI; prompt is passed on stdin."""

    return [
        str(binary),
        "-p",
        "--mode",
        "ask",
        "--model",
        model,
        "--output-format",
        "json",
        "--trust",
        "--sandbox",
        "enabled",
        "--workspace",
        str(workspace),
    ]


def cursor_prompt(prompt: str, schema_text: str | None) -> str:
    """Wrap a semantic task so Cursor answers without touching the workspace."""

    if schema_text is None:
        return (
            f"{_CURSOR_PREAMBLE}Reply with only the requested output.\n\n{prompt}"
        )
    return (
        f"{_CURSOR_PREAMBLE}Return one JSON value that validates against this "
        "schema. No markdown fences, no commentary.\n\n"
        f"{schema_text}\n\nTask:\n{prompt}"
    )


def parse_cursor_envelope(stdout: str) -> str:
    """Pull the assistant text out of ``agent --output-format json``."""

    payload = _first_result_object(stdout)
    if payload.get("is_error"):
        raise LLMProviderError(
            f"Cursor reported an error: {payload.get('result') or stdout.strip()}"
        )
    result = payload.get("result")
    if not isinstance(result, str) or not result.strip():
        raise LLMProviderError("Cursor returned an empty final response")
    return result


def extract_structured_text(text: str) -> str:
    """Accept raw JSON, fenced JSON, or JSON buried in a short prose reply."""

    stripped = str(text or "").strip()
    fenced = _FENCE_RE.match(stripped)
    if fenced:
        stripped = fenced.group(1).strip()
    if not stripped:
        raise LLMProviderError("backend returned an empty structured response")
    try:
        json.loads(stripped)
        return stripped
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start >= 0 and end > start:
            candidate = stripped[start : end + 1]
            try:
                json.loads(candidate)
                return candidate
            except json.JSONDecodeError:
                pass
        raise LLMProviderError(
            "backend did not return valid JSON for the output schema"
        ) from None


def invoke_cursor(
    prompt: str,
    schema_text: str | None,
    *,
    model: str,
) -> str:
    workspace = _ensure_cursor_workspace()
    command = cursor_command(
        binary=resolve_cursor_binary(),
        model=model,
        workspace=workspace,
    )
    completed = run_gated_cli(
        command,
        cursor_prompt(prompt, schema_text),
        cwd=workspace,
        label="Cursor",
        backend="cursor",
        model=model,
        has_schema=schema_text is not None,
    )
    return parse_cursor_envelope(completed.stdout)


def _first_result_object(stdout: str) -> dict[str, Any]:
    text = str(stdout or "").strip()
    if not text:
        raise LLMProviderError("Cursor wrote no output")
    try:
        payload = json.loads(text)
        if isinstance(payload, Mapping):
            return dict(payload)
    except json.JSONDecodeError:
        payload = None
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, Mapping) and candidate.get("type") == "result":
            return dict(candidate)
        if payload is None and isinstance(candidate, Mapping):
            payload = dict(candidate)
    if isinstance(payload, Mapping):
        return dict(payload)
    raise LLMProviderError("Cursor did not emit a JSON result envelope")


def _ensure_cursor_workspace() -> Path:
    CURSOR_WORKSPACE.mkdir(parents=True, exist_ok=True)
    note = CURSOR_WORKSPACE / "README.txt"
    if not note.is_file():
        note.write_text(
            "Empty workspace for CDM-IR Cursor LLM calls. Do not search elsewhere.\n",
            encoding="utf-8",
        )
    return CURSOR_WORKSPACE
