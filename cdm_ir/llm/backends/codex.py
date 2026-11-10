"""Codex CLI backend: ``codex exec`` with optional ``--output-schema``."""

from __future__ import annotations

import tempfile
from pathlib import Path

from ..errors import LLMProviderError
from ..runtime import run_gated_cli
from ..settings import RUNTIME_ROOT, resolve_codex_binary


def codex_command(
    *,
    binary: Path,
    model: str,
    reasoning_effort: str,
    workspace: Path,
    final_message_path: Path,
    schema_path: Path | None,
) -> list[str]:
    """Ephemeral read-only ``codex exec``; prompt is passed on stdin."""

    command = [
        str(binary),
        "exec",
        "--model",
        model,
        "-c",
        f'model_reasoning_effort="{reasoning_effort}"',
        "--sandbox",
        "read-only",
        "--ephemeral",
        "--skip-git-repo-check",
        "--color",
        "never",
        "--json",
        "--output-last-message",
        str(final_message_path),
        "--cd",
        str(workspace),
    ]
    if schema_path is not None:
        command.extend(["--output-schema", str(schema_path)])
    command.append("-")
    return command


def invoke_codex(
    prompt: str,
    schema_text: str | None,
    *,
    model: str,
    reasoning_effort: str,
    workspace: Path,
) -> str:
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="call-",
        dir=RUNTIME_ROOT,
    ) as temporary_directory:
        call_directory = Path(temporary_directory)
        final_message_path = call_directory / "final-message.txt"
        schema_path: Path | None = None
        if schema_text is not None:
            schema_path = call_directory / "output-schema.json"
            schema_path.write_text(schema_text, encoding="utf-8")
        command = codex_command(
            binary=resolve_codex_binary(),
            model=model,
            reasoning_effort=reasoning_effort,
            workspace=workspace,
            final_message_path=final_message_path,
            schema_path=schema_path,
        )
        run_gated_cli(
            command,
            prompt,
            cwd=workspace,
            label="Codex",
            backend="codex",
            model=model,
            has_schema=schema_text is not None,
        )
        if not final_message_path.is_file():
            raise LLMProviderError("Codex did not write a final response")
        text = final_message_path.read_text(encoding="utf-8").strip()
        if not text:
            raise LLMProviderError("Codex returned an empty final response")
        return text
