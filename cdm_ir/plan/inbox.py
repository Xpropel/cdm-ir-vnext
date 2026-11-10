"""Read inbox reference documents for plan.intake. No path leaks in results."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.vnext.inbox import read_inbox_manifest

from .normalize import looks_like_plan_name
from .parse_docx import parse_docx_bytes
from .parse_pdf import parse_pdf_bytes
from .parse_txt import parse_txt_bytes


PLAN_SUFFIXES = frozenset({".txt", ".md", ".docx", ".pdf"})


@dataclass(frozen=True)
class InboxDocument:
    entry_id: str
    stored_name: str
    title: str
    media_type: str
    sha256: str
    bytes: int
    original_name: str
    suffix: str
    data: bytes


class PlanInboxPort:
    def list_documents(self) -> list[InboxDocument]:
        return []

    def get_document(self, entry_id: str) -> InboxDocument | None:
        for item in self.list_documents():
            if item.entry_id == entry_id:
                return item
        return None


class LayoutPlanInbox(PlanInboxPort):
    def __init__(self, layout: Any) -> None:
        self.layout = layout

    def list_documents(self) -> list[InboxDocument]:
        folder = Path(self.layout.inbox) / "references"
        rows: list[InboxDocument] = []
        for item in read_inbox_manifest(self.layout):
            if str(item.get("kind") or "") != "reference":
                continue
            stored = Path(str(item.get("stored_name") or item.get("filename") or "")).name
            suffix = Path(stored).suffix.casefold()
            if suffix not in PLAN_SUFFIXES:
                continue
            path = folder / stored
            if not path.is_file():
                continue
            data = path.read_bytes()
            digest = str(item.get("sha256") or "") or hashlib.sha256(data).hexdigest()
            rows.append(InboxDocument(
                entry_id=str(item.get("entry_id") or ""),
                stored_name=stored,
                title=str(item.get("title") or Path(stored).stem),
                media_type=str(item.get("media_type") or ""),
                sha256=digest,
                bytes=int(item.get("bytes") or len(data)),
                original_name=str(item.get("original_name") or stored),
                suffix=suffix,
                data=data,
            ))
        return rows


class MemoryPlanInbox(PlanInboxPort):
    def __init__(self, documents: list[InboxDocument]) -> None:
        self._documents = list(documents)

    def list_documents(self) -> list[InboxDocument]:
        return list(self._documents)


def should_auto_plan_intake(record: Mapping[str, Any]) -> bool:
    stored = str(record.get("stored_name") or record.get("filename") or "")
    suffix = Path(stored).suffix.casefold()
    if suffix in {".docx", ".pdf"}:
        return True
    if suffix in {".txt", ".md"}:
        return looks_like_plan_name(
            stored,
            str(record.get("title") or ""),
            str(record.get("original_name") or ""),
        )
    return False


def parse_inbox_document(document: InboxDocument):
    if document.suffix in {".txt", ".md"}:
        return parse_txt_bytes(document.data, entry_id=document.entry_id)
    if document.suffix == ".docx":
        return parse_docx_bytes(document.data, entry_id=document.entry_id)
    if document.suffix == ".pdf":
        return parse_pdf_bytes(document.data, entry_id=document.entry_id)
    raise ValueError(f"unsupported plan suffix: {document.suffix}")


def public_entry(document: InboxDocument) -> dict[str, Any]:
    return {
        "inbox_entry_id": document.entry_id,
        "stored_name": document.stored_name,
        "title": document.title,
        "media_type": document.media_type,
    }


_SAFE = re.compile(r"[^A-Za-z0-9._:-]+")
