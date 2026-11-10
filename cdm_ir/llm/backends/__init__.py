"""Swappable LLM CLI backends. The provider never hard-codes a single vendor."""

from .codex import codex_command, invoke_codex
from .cursor import (
    cursor_command,
    cursor_prompt,
    invoke_cursor,
    parse_cursor_envelope,
)

__all__ = [
    "codex_command",
    "cursor_command",
    "cursor_prompt",
    "invoke_codex",
    "invoke_cursor",
    "parse_cursor_envelope",
]
