"""Inbox registry: user DWG/DXF and reference documents. Derivative of Ground."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

SCHEMA_VERSION = "1.0.0"
MAX_STORED_NAME = 120
MAX_REFERENCE_CATALOG = 20
KINDS = frozenset({"dwg", "dxf", "reference"})
REFERENCE_SUFFIXES = frozenset({".txt", ".md", ".docx", ".pdf"})
KIND_SUFFIXES = {
    ".dwg": "dwg",
    ".dxf": "dxf",
    ".txt": "reference",
    ".md": "reference",
    ".docx": "reference",
    ".pdf": "reference",
}
MEDIA_TYPES = {
    ".dwg": "application/acad",
    ".dxf": "image/vnd.dxf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
}
_SAFE_STORED = re.compile(r"[^A-Za-z0-9._-]+")
_MANIFEST_KEYS = (
    "schema_version",
    "entry_id",
    "kind",
    "filename",
    "stored_name",
    "sha256",
    "bytes",
    "received_at",
    "status",
    "original_name",
    "media_type",
    "title",
    "notes",
)


def infer_inbox_kind(filename: str) -> str:
    suffix = Path(filename).suffix.casefold()
    kind = KIND_SUFFIXES.get(suffix)
    if kind is None:
        raise ValueError(f"unsupported inbox filename suffix: {suffix or filename!r}")
    return kind


def sanitize_stored_name(filename: str, *, digest: str = "") -> str:
    raw = Path(str(filename or "")).name.replace("\\", "/").split("/")[-1]
    stem = Path(raw).stem
    suffix = Path(raw).suffix
    safe_stem = _SAFE_STORED.sub("_", stem).strip("._") or "file"
    safe_suffix = "".join(ch for ch in suffix if ch.isalnum() or ch in {".", "-", "_"})
    name = f"{safe_stem}{safe_suffix}"[:MAX_STORED_NAME]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        name = f"file-{digest[:8] or 'inbox'}{safe_suffix}"[:MAX_STORED_NAME]
    return name


def read_inbox_manifest(layout: Any) -> list[dict[str, Any]]:
    path = layout.inbox_manifest
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if isinstance(item, Mapping):
            rows.append(dict(item))
    return rows


def reference_catalog(layout: Any, *, limit: int = MAX_REFERENCE_CATALOG) -> list[dict[str, Any]]:
    rows = []
    for item in read_inbox_manifest(layout):
        if item.get("kind") != "reference":
            continue
        rows.append({
            "entry_id": str(item.get("entry_id") or ""),
            "title": str(item.get("title") or item.get("filename") or item.get("stored_name") or ""),
            "kind": "reference",
            "bytes": int(item.get("bytes") or 0),
        })
        if len(rows) >= limit:
            break
    return rows


_LIST_KEYS = (
    "entry_id",
    "stored_name",
    "category",
    "bytes",
    "received_at",
    "kind",
    "title",
    "status",
    "media_type",
)


def inbox_category(kind: str) -> str:
    folded = str(kind or "").strip().casefold()
    return "dwg" if folded in {"dwg", "dxf"} else "reference"


def _public_stored_name(value: str) -> str:
    name = Path(str(value or "")).name.replace("\\", "/").split("/")[-1]
    if not name or "/" in name or "\\" in name:
        return ""
    return name


def _looks_like_path(value: Any) -> bool:
    text = str(value or "")
    if not text:
        return False
    if text.startswith("/") or text.startswith("\\\\"):
        return True
    return len(text) >= 3 and text[1] == ":" and text[2] == "\\"


def list_inbox_entries(layout: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in read_inbox_manifest(layout):
        stored = _public_stored_name(str(item.get("stored_name") or item.get("filename") or ""))
        if not stored:
            continue
        kind = str(item.get("kind") or "").strip().casefold()
        row = {
            "entry_id": str(item.get("entry_id") or ""),
            "stored_name": stored,
            "category": inbox_category(kind),
            "bytes": int(item.get("bytes") or 0),
            "received_at": str(item.get("received_at") or ""),
            "kind": kind if kind in KINDS else inbox_category(kind),
            "title": str(item.get("title") or Path(stored).stem),
            "status": str(item.get("status") or ""),
            "media_type": str(item.get("media_type") or ""),
        }
        if any(_looks_like_path(row[key]) for key in _LIST_KEYS):
            continue
        rows.append({key: row[key] for key in _LIST_KEYS})
    return rows


def register_inbox_file(
    layout: Any,
    source: str | Path,
    *,
    kind: str | None = None,
    original_name: str | None = None,
    title: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    path = Path(source).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"inbox source is not a file: {path}")
    return register_inbox_bytes(
        layout,
        path.read_bytes(),
        filename=original_name or path.name,
        kind=kind,
        title=title,
        notes=notes,
    )


def register_inbox_bytes(
    layout: Any,
    data: bytes,
    *,
    filename: str,
    kind: str | None = None,
    title: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    layout.ensure_space()
    name = Path(str(filename or "file")).name
    folded_kind = str(kind or infer_inbox_kind(name)).strip().casefold()
    if folded_kind not in KINDS:
        raise ValueError(f"unsupported inbox kind: {kind!r}")
    suffix = Path(name).suffix.casefold()
    expected = KIND_SUFFIXES.get(suffix)
    if expected is None:
        raise ValueError(f"unsupported inbox filename suffix: {suffix or name!r}")
    if folded_kind == "reference" and suffix not in REFERENCE_SUFFIXES:
        raise ValueError(f"reference inbox only accepts {sorted(REFERENCE_SUFFIXES)}")
    if folded_kind in {"dwg", "dxf"} and expected != folded_kind:
        raise ValueError(f"{folded_kind} inbox requires a .{folded_kind} file")
    digest = hashlib.sha256(data).hexdigest()
    stored = sanitize_stored_name(name, digest=digest)
    folder = layout.inbox / ("dwg" if folded_kind in {"dwg", "dxf"} else "references")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / stored
    if dest.exists():
        existing = hashlib.sha256(dest.read_bytes()).hexdigest()
        if existing != digest:
            stem = Path(stored).stem
            extra = Path(stored).suffix
            stored = f"{stem}-{digest[:8]}{extra}"[:MAX_STORED_NAME]
            dest = folder / stored
    dest.write_bytes(data)
    status = "compile_required" if folded_kind in {"dwg", "dxf"} else "registered"
    stem_title = Path(name).stem
    record = {
        "schema_version": SCHEMA_VERSION,
        "entry_id": f"inbox:{folded_kind}:{digest[:16]}",
        "kind": folded_kind,
        "filename": stored,
        "stored_name": stored,
        "sha256": digest,
        "bytes": len(data),
        "received_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "original_name": name,
        "media_type": MEDIA_TYPES.get(suffix, "application/octet-stream"),
        "title": str(title or stem_title),
        "notes": str(notes or ""),
    }
    if "path" in record or any("/" in str(record[key]) for key in ("filename", "stored_name")):
        raise ValueError("inbox manifest must not store paths")
    _append_manifest(layout, record)
    return record


def _append_manifest(layout: Any, record: Mapping[str, Any]) -> None:
    path = layout.inbox_manifest
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: record[key] for key in _MANIFEST_KEYS if key in record}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")


PLAN_INTAKE_STATUSES = frozenset({"running", "completed", "failed"})
PLAN_INTAKE_ERROR_MAX = 400
_ABSOLUTE_PATH = re.compile(r"(?<![\w.])(?:[A-Za-z]:\\|/)(?:[^\s/\\'\"]+[/\\])+([^\s/\\'\"]*)")


def record_plan_intake_status(
    layout: Any,
    entry_id: str,
    status: str,
    *,
    error: str | None = None,
) -> dict[str, Any]:
    """Append one background plan-intake outcome; the latest row per entry wins."""

    if status not in PLAN_INTAKE_STATUSES:
        raise ValueError(f"unsupported plan intake status: {status!r}")
    text = _ABSOLUTE_PATH.sub(lambda match: match.group(1) or "<path>", str(error or "")).strip()
    row = {
        "entry_id": str(entry_id or ""),
        "status": status,
        "error": text[:PLAN_INTAKE_ERROR_MAX] or None,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    path = layout.plan_intake_status
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return row


def read_plan_intake_statuses(layout: Any) -> dict[str, dict[str, Any]]:
    path = getattr(layout, "plan_intake_status", None)
    if path is None or not Path(path).is_file():
        return {}
    latest: dict[str, dict[str, Any]] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, Mapping) and str(item.get("entry_id") or ""):
            latest[str(item["entry_id"])] = dict(item)
    return latest
