"""Minimal append-only JSONL storage with revision and origin policies."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from jsonschema import Draft202012Validator

from .contracts import deserialize_record, normalize_refs, verify_content_hash


StreamSignature = tuple[int, int, int, int, int]


class _AppendIndex:
    """What the append policy reads from one on-disk stream state.

    Every record_id, plus the (revision, record_type, record_id) of the highest
    revision per stable_key. ``signature`` is the stream's fstat signature,
    taken under the exclusive flock, at which this view is exact.
    """

    __slots__ = ("signature", "record_ids", "latest")

    def __init__(self, signature: StreamSignature) -> None:
        self.signature = signature
        self.record_ids: set[str] = set()
        self.latest: dict[Any, tuple[int, Any, str]] = {}

    def add(self, item: Mapping[str, Any]) -> None:
        record_id = str(item.get("record_id"))
        self.record_ids.add(record_id)
        key = item.get("stable_key")
        current = self.latest.get(key)
        revision = int(item["revision"])
        if current is None or revision > current[0]:
            self.latest[key] = (revision, item.get("record_type"), record_id)

    def stage(
        self, records: Iterable[Mapping[str, Any]], *, detailed: bool
    ) -> tuple[set[str], dict[Any, tuple[int, Any, str]]]:
        """Check an ordered batch; return its additions without mutating the view."""

        record_ids: set[str] = set()
        latest: dict[Any, tuple[int, Any, str]] = {}
        for record in records:
            record_id = str(record["record_id"])
            if record_id in self.record_ids or record_id in record_ids:
                raise ValueError(f"append-only store already contains {record_id!r}")
            key = record.get("stable_key")
            current = latest.get(key) or self.latest.get(key)
            revision = int(record["revision"])
            if current is None:
                if revision != 1 or record.get("supersedes_refs"):
                    raise ValueError(
                        "the first stable-key revision must be 1 without supersedes"
                    )
            else:
                if current[1] != record.get("record_type"):
                    raise ValueError("a stable_key cannot change record_type across revisions")
                expected = current[0] + 1
                if revision != expected:
                    raise ValueError(
                        f"revision must be monotonic and contiguous: expected {expected}"
                        if detailed
                        else "revision must be monotonic and contiguous"
                    )
                if normalize_refs(record.get("supersedes_refs") or ()) != (current[2],):
                    raise ValueError("a new revision must supersede exactly the latest revision")
            record_ids.add(record_id)
            latest[key] = (revision, record.get("record_type"), record_id)
        return record_ids, latest

    def commit(
        self,
        record_ids: set[str],
        latest: Mapping[Any, tuple[int, Any, str]],
        signature: StreamSignature,
    ) -> None:
        self.record_ids |= record_ids
        self.latest.update(latest)
        self.signature = signature


class AppendOnlyJsonlStore:
    allowed_origins: frozenset[str] = frozenset()
    allowed_model_types: tuple[type[Any], ...] = ()
    schema_path = Path(__file__).parents[2] / "schemas" / "vnext" / "core-record.schema.json"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self._iter_cache: tuple[tuple[int, int], tuple[Any, ...]] | None = None
        self._append_index: _AppendIndex | None = None

    def append(self, value: Any) -> dict[str, Any]:
        record = self._validated_record(value)
        self._append_locked((record,), detailed=True)
        return record

    def append_many(self, values: Iterable[Any]) -> tuple[dict[str, Any], ...]:
        """Append a validated batch under one lock.

        Parser-pack imports can contain tens of thousands of facts. Re-reading the
        complete JSONL stream for every item would make a legitimate Ground import
        quadratic, so the same append policy is applied once to the ordered batch.
        """

        records = tuple(self._validated_record(value) for value in values)
        if not records:
            return ()
        self._append_locked(records, detailed=False)
        return records

    def _append_locked(
        self, records: tuple[dict[str, Any], ...], *, detailed: bool
    ) -> None:
        """Check the append policy and write ``records`` under the stream's flock.

        The policy reads every record_id and the latest revision per
        stable_key. Re-reading the whole stream for that on every append made
        single appends cost a full parse of the file (10+ s on real projects),
        so the view is kept in memory and trusted only while the stream's
        fstat signature, taken under the lock, is the one it was built or
        advanced at; any other writer — thread, store instance, or process —
        moves the signature and forces a full re-scan. A warm iter_records
        snapshot of the pre-append state is carried forward the same way.
        """

        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            before = _descriptor_signature(descriptor)
            index = self._append_index
            if index is None or index.signature != before:
                index = self._scan_descriptor(descriptor, before)
                self._append_index = index
            added_ids, added_latest = index.stage(records, detailed=detailed)
            raw = "".join(
                json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                for record in records
            ).encode("utf-8")
            carried = self._carried_snapshot(before, raw)
            pending = memoryview(raw)
            while pending:
                written = os.write(descriptor, pending)
                pending = pending[written:]
            os.fsync(descriptor)
            after = _descriptor_signature(descriptor)
            if after[:2] == before[:2] and after[2] == before[2] + len(raw):
                index.commit(added_ids, added_latest, after)
                if carried is not None:
                    self._iter_cache = ((after[3], after[2]), carried)
            else:
                self._append_index = None
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _carried_snapshot(
        self, before: StreamSignature, raw: bytes
    ) -> tuple[Any, ...] | None:
        """The warm snapshot extended by ``raw`` when it is exactly the pre-append state.

        Appended lines get the same parse and content-hash check as a re-read,
        before the write, so a failure here can never follow a durable append.
        """

        cached = self._iter_cache
        if cached is None or cached[0] != (before[3], before[2]):
            return None
        return cached[1] + tuple(
            deserialize_record(json.loads(line))
            for line in raw.split(b"\n")
            if line.strip()
        )

    def version(self) -> Any | None:
        """Cheap change token for the store's readable state, or None."""
        return self._file_signature()

    def _file_signature(self) -> tuple[int, int] | None:
        """(st_mtime_ns, st_size) of the jsonl stream, or None when absent.

        Any append — from this or another process — rotates the signature
        and drops stale snapshots. Subclasses widen version(), so the cache
        key below must come from this non-overridable helper.
        """
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def iter_records(self) -> Iterable[Any]:
        """Yield deserialized records, from a per-file-state snapshot cache.

        View reads iterate the same unchanged stream hundreds of times per
        request; without the cache each pass re-reads the file and re-verifies
        every record's content hash (minutes on real projects). Records are
        deserialized — content hash verified — once per on-disk state; the
        (mtime_ns, size) key invalidates on any append, including ones made
        by other processes.
        """
        yield from self._snapshot()

    def _snapshot(self) -> tuple[Any, ...]:
        signature = self._file_signature()
        if signature is None:
            return ()
        cached = self._iter_cache
        if cached is not None and cached[0] == signature:
            return cached[1]
        with self.path.open(encoding="utf-8") as stream:
            loaded = tuple(
                deserialize_record(json.loads(line))
                for line in stream
                if line.strip()
            )
        # An append racing this read would pair new content with the older
        # signature; only install the snapshot when the file did not move.
        if self._file_signature() == signature:
            self._iter_cache = (signature, loaded)
        return loaded

    def _validate_policy(self, record: Mapping[str, Any]) -> None:
        if self.allowed_origins and record.get("origin") not in self.allowed_origins:
            raise ValueError(
                f"{type(self).__name__} rejects origin {record.get('origin')!r}"
            )

    def _validated_record(self, value: Any) -> dict[str, Any]:
        if isinstance(value, Mapping):
            raise TypeError(f"{type(self).__name__} accepts concrete vNext models, not mappings")
        if self.allowed_model_types and type(value) not in self.allowed_model_types:
            allowed = ", ".join(item.__name__ for item in self.allowed_model_types)
            raise TypeError(
                f"{type(self).__name__} rejects {type(value).__name__}; allowed: {allowed}"
            )
        record = value.to_record()
        verify_content_hash(record)
        self._validate_policy(record)
        Draft202012Validator(self._schema()).validate(record)
        restored = deserialize_record(record)
        if type(restored) is not type(value) or restored.to_record() != record:
            raise ValueError("record does not round-trip through its declared concrete model")
        return record

    @classmethod
    def _schema(cls) -> Mapping[str, Any]:
        return json.loads(cls.schema_path.read_text(encoding="utf-8"))

    def _validate_append(
        self, record: Mapping[str, Any], existing: list[dict[str, Any]]
    ) -> None:
        record_id = str(record["record_id"])
        if any(str(item.get("record_id")) == record_id for item in existing):
            raise ValueError(f"append-only store already contains {record_id!r}")
        same_key = [
            item for item in existing if item.get("stable_key") == record.get("stable_key")
        ]
        revision = int(record["revision"])
        if not same_key:
            if revision != 1 or record.get("supersedes_refs"):
                raise ValueError("the first stable-key revision must be 1 without supersedes")
            return
        latest = max(same_key, key=lambda item: int(item["revision"]))
        if latest.get("record_type") != record.get("record_type"):
            raise ValueError("a stable_key cannot change record_type across revisions")
        expected = int(latest["revision"]) + 1
        if revision != expected:
            raise ValueError(f"revision must be monotonic and contiguous: expected {expected}")
        supersedes = normalize_refs(record.get("supersedes_refs") or ())
        if supersedes != (str(latest["record_id"]),):
            raise ValueError("a new revision must supersede exactly the latest revision")

    @staticmethod
    def _scan_descriptor(descriptor: int, signature: StreamSignature) -> _AppendIndex:
        """Build the append view in one streaming pass over the locked stream.

        Lines split on b"\\n" only: json.dumps(ensure_ascii=False) leaves
        U+2028/U+0085 unescaped, which str.splitlines() would cut a record on.
        """

        index = _AppendIndex(signature)
        with open(descriptor, "rb", closefd=False) as stream:
            stream.seek(0)
            for line in stream:
                if line.strip():
                    index.add(json.loads(line))
        return index


def _descriptor_signature(descriptor: int) -> StreamSignature:
    stat = os.fstat(descriptor)
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
