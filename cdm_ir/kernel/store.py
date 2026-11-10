"""Minimal append-only JSONL storage with revision and origin policies."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from jsonschema import Draft202012Validator

from .contracts import deserialize_record, normalize_refs, verify_content_hash


class AppendOnlyJsonlStore:
    allowed_origins: frozenset[str] = frozenset()
    allowed_model_types: tuple[type[Any], ...] = ()
    schema_path = Path(__file__).parents[2] / "schemas" / "vnext" / "core-record.schema.json"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self._iter_cache: tuple[tuple[int, int], tuple[Any, ...]] | None = None

    def append(self, value: Any) -> dict[str, Any]:
        record = self._validated_record(value)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_APPEND | os.O_CREAT | os.O_RDWR
        descriptor = os.open(self.path, flags, 0o644)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            existing = self._read_descriptor(descriptor)
            self._validate_append(record, existing)
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            pending = memoryview(line.encode("utf-8"))
            while pending:
                written = os.write(descriptor, pending)
                pending = pending[written:]
            os.fsync(descriptor)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            existing = self._read_descriptor(descriptor)
            record_ids = {str(item["record_id"]) for item in existing}
            latest_by_key: dict[str, dict[str, Any]] = {}
            for item in existing:
                key = str(item["stable_key"])
                current = latest_by_key.get(key)
                if current is None or int(item["revision"]) > int(current["revision"]):
                    latest_by_key[key] = item
            for record in records:
                record_id = str(record["record_id"])
                if record_id in record_ids:
                    raise ValueError(f"append-only store already contains {record_id!r}")
                key = str(record["stable_key"])
                latest = latest_by_key.get(key)
                revision = int(record["revision"])
                if latest is None:
                    if revision != 1 or record.get("supersedes_refs"):
                        raise ValueError(
                            "the first stable-key revision must be 1 without supersedes"
                        )
                else:
                    if latest.get("record_type") != record.get("record_type"):
                        raise ValueError("a stable_key cannot change record_type across revisions")
                    if revision != int(latest["revision"]) + 1:
                        raise ValueError("revision must be monotonic and contiguous")
                    if normalize_refs(record.get("supersedes_refs") or ()) != (
                        str(latest["record_id"]),
                    ):
                        raise ValueError(
                            "a new revision must supersede exactly the latest revision"
                        )
                record_ids.add(record_id)
                latest_by_key[key] = record
            raw = "".join(
                json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                for record in records
            ).encode("utf-8")
            pending = memoryview(raw)
            while pending:
                written = os.write(descriptor, pending)
                pending = pending[written:]
            os.fsync(descriptor)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
        return records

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
        signature = self._file_signature()
        if signature is None:
            return
        cached = self._iter_cache
        if cached is not None and cached[0] == signature:
            yield from cached[1]
            return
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
        yield from loaded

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
    def _read_descriptor(descriptor: int) -> list[dict[str, Any]]:
        os.lseek(descriptor, 0, os.SEEK_SET)
        raw = b""
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            raw += chunk
        records = []
        for line in raw.decode("utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
        return records
