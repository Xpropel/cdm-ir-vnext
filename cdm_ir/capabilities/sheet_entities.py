"""Read-only sheet-entity port: presenter-view entities and sheet contexts for executors.

Executors get a sheet's raw entity rows, index and document-layer context from a
compiler outputs directory. Nothing here writes; unknown or unsafe ids resolve to
``None`` (fail closed). Every method accepts an internal id in any case or a formal
number (``06/33``) and works on the sheet directory's own name, so lookups do not
depend on a case-insensitive filesystem. Entity rows are read strictly: a malformed
or missing row raises :class:`SheetDataError` instead of yielding a partial sheet, and
so does an ``index.json`` that exists but cannot be read (a missing one is ``None``).
Parsing into reader types is ``readers.load_sheet``'s job.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Hashable, Iterator, Mapping
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cdm_ir.review.evidence_boxes import drawing_catalog, presenter_root, resolve_drawing_id

__all__ = [
    "CompilerSheetEntityPort",
    "NullSheetEntityPort",
    "SheetDataError",
    "SheetEntityPort",
]

_SAFE_ID = re.compile(r"^[0-9A-Za-z_\-]{1,64}$")
_INDEX_CACHE_LIMIT = 64


class SheetDataError(ValueError):
    """A sheet's ``entities.jsonl`` is malformed or holds fewer or more rows than its index says, or its
    ``index.json`` exists but is not a readable JSON object."""


@runtime_checkable
class SheetEntityPort(Protocol):
    available: bool

    def drawing_ids(self) -> tuple[str, ...]: ...

    def resolve_drawing_id(self, token: str) -> str | None: ...

    def drawing_info(self, drawing_id: str) -> Mapping[str, Any] | None: ...

    def sheet_index(self, drawing_id: str) -> Mapping[str, Any] | None: ...

    def iter_entity_rows(self, drawing_id: str) -> Iterator[Mapping[str, Any]]: ...

    def sheet_context(self, drawing_id: str) -> Mapping[str, Any] | None: ...

    def source_revision(self, drawing_id: str) -> str | None: ...

    def cache_token(self, drawing_id: str) -> Hashable | None: ...


class NullSheetEntityPort:
    available = False

    def drawing_ids(self) -> tuple[str, ...]:
        return ()

    def resolve_drawing_id(self, token: str) -> str | None:
        return None

    def drawing_info(self, drawing_id: str) -> Mapping[str, Any] | None:
        return None

    def sheet_index(self, drawing_id: str) -> Mapping[str, Any] | None:
        return None

    def iter_entity_rows(self, drawing_id: str) -> Iterator[Mapping[str, Any]]:
        return iter(())

    def sheet_context(self, drawing_id: str) -> Mapping[str, Any] | None:
        return None

    def source_revision(self, drawing_id: str) -> str | None:
        return None

    def cache_token(self, drawing_id: str) -> Hashable | None:
        return None


class CompilerSheetEntityPort:
    """Sheets under ``<compiler_root>/presenter-view/sheets/<drawing_id>/``."""

    def __init__(self, compiler_root: str | Path) -> None:
        self.root = Path(compiler_root).expanduser().resolve()
        self._lock = threading.Lock()
        self._index_cache: OrderedDict[tuple[str, int, int], Mapping[str, Any]] = OrderedDict()
        self._contexts: tuple[tuple[int, int], Mapping[str, tuple[Mapping[str, Any], str]]] | None = None
        self._listing: tuple[int, Mapping[str, str]] | None = None
        self._sheets_path: Path | None = None

    @property
    def available(self) -> bool:
        return self._sheets_dir() is not None

    def drawing_ids(self) -> tuple[str, ...]:
        sheets = self._sheets_dir()
        if sheets is None:
            return ()
        catalog = drawing_catalog(self.root)
        on_disk = [name for name in self._names().values() if (sheets / name / "entities.jsonl").is_file()]
        return tuple(sorted(on_disk, key=lambda item: (catalog[item].number if item in catalog else "~", item)))

    def resolve_drawing_id(self, token: str) -> str | None:
        canonical = self._canonical(token)
        sheets = self._sheets_dir()
        if canonical is None or sheets is None or not (sheets / canonical / "entities.jsonl").is_file():
            return None
        return canonical

    def drawing_info(self, drawing_id: str) -> Mapping[str, Any] | None:
        canonical = self._canonical(drawing_id)
        info = drawing_catalog(self.root).get(canonical) if canonical else None
        if info is None:
            return None
        return {
            "drawing_id": info.drawing_id,
            "number": info.number,
            "title": info.title,
            "aliases": list(info.aliases),
        }

    def sheet_index(self, drawing_id: str) -> Mapping[str, Any] | None:
        """The sheet's ``index.json``; None when there is none, :class:`SheetDataError` when it cannot be read."""

        path = self._sheet_file(drawing_id, "index.json")
        stamp = _stamp(path) if path is not None else None
        if path is None or stamp is None:
            return None
        key = (str(path), *stamp)
        with self._lock:
            cached = self._index_cache.get(key)
            if cached is not None:
                self._index_cache.move_to_end(key)
                return cached
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SheetDataError(f"{path}: unreadable ({exc})") from exc
        if not isinstance(payload, Mapping):
            raise SheetDataError(f"{path}: not a JSON object")
        with self._lock:
            self._index_cache[key] = payload
            while len(self._index_cache) > _INDEX_CACHE_LIMIT:
                self._index_cache.popitem(last=False)
        return payload

    def iter_entity_rows(self, drawing_id: str) -> Iterator[Mapping[str, Any]]:
        """Rows of ``entities.jsonl``; raises :class:`SheetDataError` part-way when the file is damaged, at once
        when ``index.json`` is.

        A line that is not a JSON object, or a row count different from the index's
        ``n_entities``, is damage (a file cut at a line boundary still parses).
        """

        path = self._sheet_file(drawing_id, "entities.jsonl")
        if path is None:
            return iter(())
        index = self.sheet_index(drawing_id) or {}
        expected = index.get("n_entities")
        return _iter_entity_rows(path, expected if isinstance(expected, int) and not isinstance(expected, bool) else None)

    def sheet_context(self, drawing_id: str) -> Mapping[str, Any] | None:
        canonical = self._canonical(drawing_id)
        found = self._sheet_contexts().get(canonical.upper()) if canonical else None
        return found[0] if found else None

    def source_revision(self, drawing_id: str) -> str | None:
        try:
            index = self.sheet_index(drawing_id)
        except SheetDataError:
            return None
        revision = index.get("artifact_fingerprint") if index else None
        return str(revision) if revision else None

    def cache_token(self, drawing_id: str) -> Hashable | None:
        """Changes whenever anything ``load_sheet`` reads for the sheet changes.

        Covers ``entities.jsonl`` and ``index.json`` (mtime and size), the sheet's own
        ``sheet_contexts.jsonl`` row (content digest) and its catalog number and title.
        """

        canonical = self._canonical(drawing_id)
        sheets = self._sheets_dir()
        if canonical is None or sheets is None:
            return None
        folder = sheets / canonical
        entities = _stamp(folder / "entities.jsonl")
        if entities is None:
            return None
        context = self._sheet_contexts().get(canonical.upper())
        info = drawing_catalog(self.root).get(canonical)
        return (
            "presenter-sheet",
            str(folder),
            entities,
            _stamp(folder / "index.json"),
            context[1] if context else None,
            (info.number, info.title) if info else None,
        )

    def _sheets_dir(self) -> Path | None:
        known = self._sheets_path
        if known is not None and known.is_dir():
            return known
        root = presenter_root(self.root) if self.root.is_dir() else None
        sheets = root / "sheets" if root is not None else None
        self._sheets_path = sheets if sheets is not None and sheets.is_dir() else None
        return self._sheets_path

    def _names(self) -> Mapping[str, str]:
        """Upper-cased sheet directory name → the name on disk (cached until the directory changes)."""

        sheets = self._sheets_dir()
        if sheets is None:
            return {}
        try:
            stamp = sheets.stat().st_mtime_ns
        except OSError:
            return {}
        with self._lock:
            if self._listing is not None and self._listing[0] == stamp:
                return self._listing[1]
        names = {path.name.upper(): path.name for path in sheets.iterdir() if path.is_dir() and _SAFE_ID.match(path.name)}
        with self._lock:
            self._listing = (stamp, names)
        return names

    def _canonical(self, token: Any) -> str | None:
        """The sheet directory name for an id in any case or a formal number; None when unknown or unsafe."""

        text = str(token or "").strip()
        names = self._names() if text else {}
        if not names:
            return None
        name = names.get(text.upper()) if _SAFE_ID.match(text) else None
        if name is None:
            resolved = resolve_drawing_id(drawing_catalog(self.root), text)
            if resolved and _SAFE_ID.match(resolved):
                name = names.get(resolved.upper())
        return name

    def _sheet_file(self, drawing_id: str, name: str) -> Path | None:
        canonical = self._canonical(drawing_id)
        sheets = self._sheets_dir()
        if canonical is None or sheets is None:
            return None
        path = sheets / canonical / name
        return path if path.is_file() else None

    def _sheet_contexts(self) -> Mapping[str, tuple[Mapping[str, Any], str]]:
        path = self.root / "documents" / "sheet_contexts.jsonl"
        stamp = _stamp(path)
        if stamp is None:
            return {}
        with self._lock:
            if self._contexts is not None and self._contexts[0] == stamp:
                return self._contexts[1]
        contexts: dict[str, tuple[Mapping[str, Any], str]] = {}
        for record in _iter_jsonl(path):
            drawing = str(record.get("drawing_number") or "").strip().upper()
            if drawing and drawing not in contexts:
                digest = hashlib.sha256(
                    json.dumps(record, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
                ).hexdigest()
                contexts[drawing] = (record, digest)
        with self._lock:
            self._contexts = (stamp, contexts)
        return contexts


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _iter_entity_rows(path: Path, expected: int | None) -> Iterator[Mapping[str, Any]]:
    try:
        handle = path.open(encoding="utf-8")
    except OSError as exc:
        raise SheetDataError(f"{path}: unreadable ({exc})") from exc
    count = 0
    with handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError as exc:
                raise SheetDataError(f"{path}: line {number} is not valid JSON (truncated or corrupt)") from exc
            if not isinstance(record, Mapping):
                raise SheetDataError(f"{path}: line {number} is not a JSON object")
            count += 1
            yield record
    if expected is not None and count != expected:
        raise SheetDataError(f"{path}: {count} rows, index.json says {expected}")


def _iter_jsonl(path: Path) -> Iterator[Mapping[str, Any]]:
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, Mapping):
                yield record
