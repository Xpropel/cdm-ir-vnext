"""v1 PDF parse: pypdf text only. Tables are skipped (pdf_table_skipped)."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from .chapter_tree import ParsedPlan, build_chapter_tree


def parse_pdf_bytes(data: bytes, *, entry_id: str) -> ParsedPlan:
    warnings = ["pdf_table_skipped"]
    try:
        from pypdf import PdfReader
    except ImportError:
        plan = build_chapter_tree("", entry_id=entry_id, parse_status="failed", extra_warnings=warnings)
        plan.warnings.append("pdf_library_missing")
        return plan
    try:
        reader = PdfReader(BytesIO(data))
    except Exception:
        plan = build_chapter_tree("", entry_id=entry_id, parse_status="failed", extra_warnings=warnings)
        plan.warnings.append("pdf_parse_failed")
        return plan
    pages: list[str] = []
    for index, page in enumerate(reader.pages, start=1):
        extracted = page.extract_text() or ""
        pages.append(f"{index} {extracted.strip() or '（本页无文本）'}")
    body = "\n".join(pages)
    status = "partial" if body.strip() else "failed"
    return build_chapter_tree(
        body,
        entry_id=entry_id,
        extra_warnings=warnings,
        parse_status=status if body.strip() else "failed",
    )


def parse_pdf_path(path: str | Path, *, entry_id: str) -> ParsedPlan:
    return parse_pdf_bytes(Path(path).read_bytes(), entry_id=entry_id)
