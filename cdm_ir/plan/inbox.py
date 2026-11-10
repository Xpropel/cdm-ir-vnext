"""Read inbox reference documents for plan.intake. No path leaks in results."""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.vnext.inbox import read_inbox_manifest, read_plan_intake_statuses

from .normalize import looks_like_plan_name
from .parse_docx import parse_docx_bytes
from .parse_pdf import parse_pdf_bytes
from .parse_txt import parse_txt_bytes


PLAN_SUFFIXES = frozenset({".txt", ".md", ".docx", ".pdf"})
PARSE_CACHE_LIMIT = 8
_PARSE_CACHE: OrderedDict[tuple[str, str, str], Any] = OrderedDict()
_PARSE_CACHE_LOCK = threading.Lock()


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
    received_at: str = ""


class PlanInboxPort:
    def list_documents(self) -> list[InboxDocument]:
        return []

    def get_document(self, entry_id: str) -> InboxDocument | None:
        for item in self.list_documents():
            if item.entry_id == entry_id:
                return item
        return None

    def intake_statuses(self) -> dict[str, dict[str, Any]]:
        """Latest background plan-intake outcome per entry id (running/completed/failed)."""

        return {}


class LayoutPlanInbox(PlanInboxPort):
    def __init__(self, layout: Any) -> None:
        self.layout = layout

    def intake_statuses(self) -> dict[str, dict[str, Any]]:
        return read_plan_intake_statuses(self.layout)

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
                received_at=str(item.get("received_at") or ""),
            ))
        return rows


class MemoryPlanInbox(PlanInboxPort):
    def __init__(
        self,
        documents: list[InboxDocument],
        *,
        intake_statuses: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self._documents = list(documents)
        self._intake_statuses = {
            str(key): dict(value) for key, value in (intake_statuses or {}).items()
        }

    def list_documents(self) -> list[InboxDocument]:
        return list(self._documents)

    def intake_statuses(self) -> dict[str, dict[str, Any]]:
        return {key: dict(value) for key, value in self._intake_statuses.items()}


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


def parse_inbox_document_cached(document: InboxDocument):
    """Parse once per (entry, content); callers must treat the result as read-only."""

    digest = document.sha256 or hashlib.sha256(document.data).hexdigest()
    key = (document.entry_id, digest, document.suffix)
    with _PARSE_CACHE_LOCK:
        cached = _PARSE_CACHE.get(key)
        if cached is not None:
            _PARSE_CACHE.move_to_end(key)
            return cached
    parsed = parse_inbox_document(document)
    with _PARSE_CACHE_LOCK:
        _PARSE_CACHE[key] = parsed
        _PARSE_CACHE.move_to_end(key)
        while len(_PARSE_CACHE) > PARSE_CACHE_LIMIT:
            _PARSE_CACHE.popitem(last=False)
    return parsed


def public_entry(document: InboxDocument) -> dict[str, Any]:
    return {
        "inbox_entry_id": document.entry_id,
        "stored_name": document.stored_name,
        "title": document.title,
        "media_type": document.media_type,
    }


_SAFE = re.compile(r"[^A-Za-z0-9._:-]+")
