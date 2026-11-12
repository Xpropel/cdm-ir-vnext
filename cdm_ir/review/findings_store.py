"""Append-only store of model-recorded review findings.

Findings are model judgments, not Ground facts: they never enter Ground or the
Ledger. Every write appends one revision line; readers take the latest
revision per ``finding_id``. A withdrawal is a new revision with
``status = "withdrawn"``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]


FINDING_SCHEMA_VERSION = "1.0.0"
FINDING_RECORD_TYPE = "ReviewFinding"
FINDING_ORIGIN = "llm"
FINDING_SEVERITIES = ("critical", "high", "medium", "low")
FINDING_CATEGORIES = (
    "drawing_conflict",
    "missing_in_plan",
    "scope_mismatch",
    "plan_internal",
    "needs_confirmation",
)
FINDING_STATUSES = ("open", "withdrawn")
FINDING_PROVENANCES = ("model_review", "imported")
SEVERITY_RANK = {name: rank for rank, name in enumerate(FINDING_SEVERITIES)}
FINDING_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
_REVISION_SUFFIX = re.compile(r"@\d+$")
RECORD_FIELDS = (
    "schema_version",
    "record_type",
    "finding_id",
    "revision",
    "status",
    "origin",
    "provenance",
    "project_ref",
    "session_ref",
    "recorded_at",
    "inbox_entry_id",
    "plan_title",
    "severity",
    "category",
    "title",
    "label",
    "reason",
    "suggestion",
    "plan_anchor",
    "evidence",
    "source_finding_id",
)
EVIDENCE_FIELDS = (
    "drawing_id",
    "drawing_title",
    "handles",
    "fact_refs",
    "object_refs",
    "components",
    "note",
    "boxes",
    "auto_added",
)
ANCHOR_FIELDS = ("paragraph_id", "section", "quote")
COMPONENT_LABEL_MAX = 40

_PATH_LOCKS: dict[str, threading.RLock] = {}
_PATH_LOCKS_GUARD = threading.Lock()
_ROW_CACHE: dict[str, tuple[tuple[int, int], list[dict[str, Any]]]] = {}


def finding_id_for(
    project_ref: str,
    inbox_entry_id: str,
    title: str,
    evidence: Iterable[Mapping[str, Any]],
    quote: str,
) -> str:
    """``rf-`` + sha256(project|inbox_entry_id|title|sorted citation list|quote)[:12].

    Citations are ``drawing:handle`` for every handle; an evidence item without
    handles cites ``drawing:<stable key>`` of each fact_ref and object_ref, the
    ``@revision`` dropped so a re-extracted fact keeps the finding's id.
    Handle citations must hash exactly as before: stored revisions are keyed
    by these ids. Items the server added (``auto_added``) are not citations.
    """

    pairs = sorted({
        f"{item.get('drawing_id')}:{ref}"
        for item in evidence
        if str(item.get("drawing_id") or "").strip() and item.get("auto_added") is not True
        for ref in _citation_refs(item)
    })
    material = "|".join((
        str(project_ref or ""),
        str(inbox_entry_id or ""),
        str(title or ""),
        ",".join(pairs),
        str(quote or ""),
    ))
    return "rf-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def _citation_refs(item: Mapping[str, Any]) -> list[Any]:
    handles = [value for value in item.get("handles") or () if str(value or "").strip()]
    if handles:
        return handles
    return [
        _REVISION_SUFFIX.sub("", str(value))
        for value in (*(item.get("fact_refs") or ()), *(item.get("object_refs") or ()))
        if str(value or "").strip()
    ]


def evidence_components(values: Any) -> list[dict[str, str]]:
    """``[{ref, label}]`` rows with a non-empty ref and label (label cut to 40 chars)."""

    rows: list[dict[str, str]] = []
    for value in values if isinstance(values, (list, tuple)) else ():
        if not isinstance(value, Mapping):
            continue
        ref = str(value.get("ref") or "").strip()
        label = str(value.get("label") or "").strip()[:COMPONENT_LABEL_MAX]
        if ref and label:
            rows.append({"ref": ref, "label": label})
    return rows


def component_labels(item: Mapping[str, Any]) -> list[str]:
    """Component labels of one evidence item in cited order, repeats as a count ("梁段 ×12")."""

    counts: dict[str, int] = {}
    for row in evidence_components(item.get("components")):
        counts[row["label"]] = counts.get(row["label"], 0) + 1
    return [label if count == 1 else f"{label} ×{count}" for label, count in counts.items()]


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def finding_drawing_ids(record: Mapping[str, Any]) -> list[str]:
    seen: list[str] = []
    for item in record.get("evidence") or ():
        drawing = str(item.get("drawing_id") or "").strip() if isinstance(item, Mapping) else ""
        if drawing and drawing not in seen:
            seen.append(drawing)
    return seen


class ReviewFindingsStore:
    """JSONL revisions at ``<project>/review/findings.jsonl`` behind a thread + file lock."""

    def __init__(self, path: str | Path, *, project_ref: str = "") -> None:
        self.path = Path(path).expanduser().absolute()
        self.project_ref = str(project_ref or "")

    @property
    def lock_path(self) -> Path:
        return self.path.with_name(self.path.name + ".lock")

    def append(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        recorded_at: str | None = None,
    ) -> list[dict[str, Any]]:
        """Write each record as the next revision of its ``finding_id``."""

        pending = list(records)
        if not pending:
            return []
        stamp = recorded_at or utc_timestamp()
        written: list[dict[str, Any]] = []
        with self._locked(write=True):
            latest = _latest_by_id(self._read_unlocked())
            lines: list[str] = []
            for raw in pending:
                record = normalize_finding_record(
                    raw, project_ref=self.project_ref, recorded_at=stamp,
                )
                previous = latest.get(record["finding_id"])
                record["revision"] = int(previous["revision"]) + 1 if previous else 1
                latest[record["finding_id"]] = record
                lines.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
                written.append(record)
            self._append_lines(lines)
        return written

    def withdraw(
        self,
        finding_ids: Iterable[str],
        *,
        session_ref: str | None = None,
        recorded_at: str | None = None,
    ) -> tuple[list[str], list[str]]:
        """New ``withdrawn`` revisions. Returns (withdrawn, unknown); already withdrawn ids count as withdrawn."""

        wanted = list(dict.fromkeys(str(item).strip() for item in finding_ids if str(item or "").strip()))
        if not wanted:
            return [], []
        stamp = recorded_at or utc_timestamp()
        withdrawn: list[str] = []
        unknown: list[str] = []
        with self._locked(write=True):
            latest = _latest_by_id(self._read_unlocked())
            lines: list[str] = []
            for finding_id in wanted:
                current = latest.get(finding_id)
                if current is None:
                    unknown.append(finding_id)
                    continue
                withdrawn.append(finding_id)
                if current.get("status") == "withdrawn":
                    continue
                record = dict(current)
                record["revision"] = int(current.get("revision") or 0) + 1
                record["status"] = "withdrawn"
                record["recorded_at"] = stamp
                if session_ref is not None:
                    record["session_ref"] = session_ref
                latest[finding_id] = record
                lines.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            self._append_lines(lines)
        return withdrawn, unknown

    def revisions(self) -> list[dict[str, Any]]:
        with self._locked(write=False):
            return copy.deepcopy(self._read_unlocked())

    def latest(self) -> dict[str, dict[str, Any]]:
        """finding_id → latest revision, in first-recorded order."""

        with self._locked(write=False):
            return copy.deepcopy(_latest_by_id(self._read_unlocked()))

    def get(self, finding_id: str) -> dict[str, Any] | None:
        return self.latest().get(str(finding_id or "").strip())

    def query(
        self,
        *,
        inbox_entry_id: str | None = None,
        drawing_id: str | None = None,
        severities: Iterable[str] | None = None,
        status: str | None = "open",
    ) -> list[dict[str, Any]]:
        """Latest revisions matching every given filter; ``status`` None or ``all`` keeps both."""

        wanted_severities = {str(item) for item in severities or () if str(item or "").strip()}
        wanted_status = str(status or "all")
        entry = str(inbox_entry_id or "").strip()
        drawing = str(drawing_id or "").strip()
        rows: list[tuple[int, dict[str, Any]]] = []
        for order, record in enumerate(self.latest().values()):
            if wanted_status != "all" and record.get("status") != wanted_status:
                continue
            if entry and record.get("inbox_entry_id") != entry:
                continue
            if wanted_severities and record.get("severity") not in wanted_severities:
                continue
            if drawing and drawing not in finding_drawing_ids(record):
                continue
            rows.append((order, record))
        rows.sort(key=lambda item: (SEVERITY_RANK.get(str(item[1].get("severity")), 99), item[0]))
        return [record for _order, record in rows]

    def _read_unlocked(self) -> list[dict[str, Any]]:
        cache_key = str(self.path)
        try:
            stat = self.path.stat()
        except OSError:
            _ROW_CACHE.pop(cache_key, None)
            return []
        stamp = (stat.st_size, stat.st_mtime_ns)
        cached = _ROW_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        rows: list[dict[str, Any]] = []
        with self.path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(row, Mapping)
                    and row.get("record_type") == FINDING_RECORD_TYPE
                    and str(row.get("finding_id") or "").strip()
                ):
                    rows.append(dict(row))
        _ROW_CACHE[cache_key] = (stamp, rows)
        return rows

    def _append_lines(self, lines: Sequence[str]) -> None:
        if not lines:
            return
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write("".join(line + "\n" for line in lines))
            handle.flush()
            os.fsync(handle.fileno())

    @contextmanager
    def _locked(self, *, write: bool) -> Iterator[None]:
        # Readers never create the review directory; a project without
        # findings stays untouched by GET /review/findings.
        with _thread_lock(self.path):
            if write:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            if fcntl is None or not self.path.parent.is_dir():
                yield
                return
            with self.lock_path.open("a") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX if write else fcntl.LOCK_SH)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def normalize_finding_record(
    raw: Mapping[str, Any],
    *,
    project_ref: str = "",
    recorded_at: str | None = None,
) -> dict[str, Any]:
    """Spec field order and closed enums; raises ValueError on a malformed record."""

    finding_id = str(raw.get("finding_id") or "").strip()
    if not FINDING_ID_PATTERN.match(finding_id):
        raise ValueError(f"invalid finding_id: {finding_id!r}")
    status = str(raw.get("status") or "open")
    if status not in FINDING_STATUSES:
        raise ValueError(f"invalid status: {status!r}")
    provenance = str(raw.get("provenance") or "model_review")
    if provenance not in FINDING_PROVENANCES:
        raise ValueError(f"invalid provenance: {provenance!r}")
    severity = str(raw.get("severity") or "")
    if severity not in FINDING_SEVERITIES:
        raise ValueError(f"invalid severity: {severity!r}")
    category = str(raw.get("category") or "")
    if category not in FINDING_CATEGORIES:
        raise ValueError(f"invalid category: {category!r}")
    title = str(raw.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")
    anchor = raw.get("plan_anchor") if isinstance(raw.get("plan_anchor"), Mapping) else {}
    evidence: list[dict[str, Any]] = []
    for item in raw.get("evidence") or ():
        if not isinstance(item, Mapping) or not str(item.get("drawing_id") or "").strip():
            raise ValueError("evidence items need a drawing_id")
        row = {
            "drawing_id": str(item.get("drawing_id")).strip(),
            "drawing_title": _text_or_none(item.get("drawing_title")),
            "handles": [str(value) for value in item.get("handles") or ()],
            "fact_refs": [str(value) for value in item.get("fact_refs") or ()],
            "object_refs": [str(value) for value in item.get("object_refs") or ()],
            "components": evidence_components(item.get("components")),
            "note": _text_or_none(item.get("note")),
            "boxes": [
                [float(number) for number in box]
                for box in item.get("boxes") or ()
                if isinstance(box, (list, tuple)) and len(box) == 4
            ],
        }
        if item.get("auto_added") is True:
            row["auto_added"] = True
        evidence.append(row)
    record = {
        "schema_version": FINDING_SCHEMA_VERSION,
        "record_type": FINDING_RECORD_TYPE,
        "finding_id": finding_id,
        "revision": int(raw.get("revision") or 0),
        "status": status,
        "origin": FINDING_ORIGIN,
        "provenance": provenance,
        "project_ref": str(raw.get("project_ref") or project_ref or ""),
        "session_ref": _text_or_none(raw.get("session_ref")),
        "recorded_at": str(raw.get("recorded_at") or recorded_at or utc_timestamp()),
        "inbox_entry_id": str(raw.get("inbox_entry_id") or ""),
        "plan_title": _text_or_none(raw.get("plan_title")),
        "severity": severity,
        "category": category,
        "title": title,
        "label": str(raw.get("label") or "").strip() or title[:16],
        "reason": str(raw.get("reason") or ""),
        "suggestion": str(raw.get("suggestion") or ""),
        "plan_anchor": {
            "paragraph_id": _text_or_none(anchor.get("paragraph_id")),
            "section": _text_or_none(anchor.get("section")),
            "quote": str(anchor.get("quote") or ""),
        },
        "evidence": evidence,
        "source_finding_id": _text_or_none(raw.get("source_finding_id")),
    }
    normalized = {key: record[key] for key in RECORD_FIELDS}
    basis = [dict(entry) for entry in raw.get("assist_basis") or () if isinstance(entry, Mapping)]
    if basis:
        normalized["assist_basis"] = basis
    return normalized


def finding_display_item(
    record: Mapping[str, Any],
    *,
    drawing_id: str | None = None,
) -> dict[str, Any]:
    """One ``reveal_findings`` item; ``boxes`` only from ``drawing_id`` evidence when given."""

    anchor = record.get("plan_anchor") if isinstance(record.get("plan_anchor"), Mapping) else {}
    return {
        "finding_id": record.get("finding_id"),
        "label": record.get("label"),
        "title": record.get("title"),
        "severity": record.get("severity"),
        "category": record.get("category"),
        "reason": record.get("reason") or "",
        "suggestion": record.get("suggestion") or "",
        "plan_quote": anchor.get("quote") or "",
        "plan_section": anchor.get("section"),
        "plan_title": record.get("plan_title"),
        "boxes": [
            [float(number) for number in box]
            for item in _evidence_on(record, drawing_id)
            for box in item.get("boxes") or ()
        ],
    }


def finding_http_row(
    record: Mapping[str, Any],
    *,
    drawing_id: str | None = None,
    drawing_numbers: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """``GET /review/findings`` row: display item + entry/status + per-drawing evidence.

    ``drawing_numbers`` maps drawing_id → formal sheet number ("06/33"); evidence
    items carry ``drawing_number`` = None when the sheet number is unknown.
    ``assist_basis`` (when stamped) is the model recognitions behind the cited
    handles, verified or clue, for the finding card.
    """

    numbers = drawing_numbers or {}
    row = finding_display_item(record, drawing_id=drawing_id)
    basis = [
        {key: entry[key] for key in ("status", "label", "category", "mark", "drawing_id") if entry.get(key) is not None}
        for entry in record.get("assist_basis") or ()
        if isinstance(entry, Mapping) and (drawing_id is None or str(entry.get("drawing_id") or "") == drawing_id)
    ]
    if basis:
        row["assist_basis"] = basis
    row["inbox_entry_id"] = record.get("inbox_entry_id")
    row["recorded_at"] = record.get("recorded_at")
    row["status"] = record.get("status")
    row["evidence"] = [
        {
            "drawing_id": item.get("drawing_id"),
            "drawing_number": numbers.get(str(item.get("drawing_id") or "")) or None,
            "drawing_title": item.get("drawing_title"),
            "handles": list(item.get("handles") or ()),
            "fact_refs": list(item.get("fact_refs") or ()),
            "object_refs": list(item.get("object_refs") or ()),
            "components": evidence_components(item.get("components")),
            "note": item.get("note"),
            "boxes": [[float(number) for number in box] for box in item.get("boxes") or ()],
            **({"auto_added": True} if item.get("auto_added") is True else {}),
        }
        for item in _evidence_on(record, drawing_id)
    ]
    return row


def _evidence_on(record: Mapping[str, Any], drawing_id: str | None) -> list[Mapping[str, Any]]:
    return [
        item for item in record.get("evidence") or ()
        if isinstance(item, Mapping)
        and (drawing_id is None or str(item.get("drawing_id") or "") == drawing_id)
    ]


def _latest_by_id(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        finding_id = str(row.get("finding_id") or "")
        current = latest.get(finding_id)
        if current is None or int(row.get("revision") or 0) >= int(current.get("revision") or 0):
            latest[finding_id] = dict(row)
    return latest


def _text_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@contextmanager
def _thread_lock(path: Path) -> Iterator[None]:
    key = str(path.expanduser().absolute())
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
    with lock:
        yield


__all__ = [
    "ANCHOR_FIELDS",
    "EVIDENCE_FIELDS",
    "FINDING_CATEGORIES",
    "FINDING_PROVENANCES",
    "FINDING_RECORD_TYPE",
    "FINDING_SCHEMA_VERSION",
    "FINDING_SEVERITIES",
    "FINDING_STATUSES",
    "RECORD_FIELDS",
    "ReviewFindingsStore",
    "SEVERITY_RANK",
    "component_labels",
    "evidence_components",
    "finding_display_item",
    "finding_drawing_ids",
    "finding_http_row",
    "finding_id_for",
    "normalize_finding_record",
    "utc_timestamp",
]
