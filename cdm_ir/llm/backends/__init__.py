"""Swappable LLM backends (CLI and HTTP). The provider never hard-codes a single vendor."""

from .codex import codex_command, invoke_codex
from .cursor import (
    cursor_command,
    cursor_prompt,
    invoke_cursor,
    parse_cursor_envelope,
)
from .openai_http import (
    HttpBackendError,
    HttpCompletion,
    ImageInput,
    invoke_openai_http,
    request_identity,
)

__all__ = [
    "HttpBackendError",
    "HttpCompletion",
    "ImageInput",
    "codex_command",
    "cursor_command",
    "cursor_prompt",
    "invoke_codex",
    "invoke_cursor",
    "invoke_openai_http",
    "parse_cursor_envelope",
    "request_identity",
]
