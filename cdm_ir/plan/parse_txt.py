"""Parse .txt / .md plan documents with the standard library."""

from __future__ import annotations

from pathlib import Path

from .chapter_tree import ParsedPlan, build_chapter_tree


def parse_txt_bytes(data: bytes, *, entry_id: str, encoding: str = "utf-8") -> ParsedPlan:
    text = data.decode(encoding, errors="replace")
    return build_chapter_tree(text, entry_id=entry_id)


def parse_txt_path(path: str | Path, *, entry_id: str) -> ParsedPlan:
    return parse_txt_bytes(Path(path).read_bytes(), entry_id=entry_id)
