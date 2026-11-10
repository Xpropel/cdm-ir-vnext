"""Atomic, receipt-gated publication for Canonical Ledger revisions."""

from __future__ import annotations

import json
import os
import fcntl
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from jsonschema import Draft202012Validator

from cdm_ir.dependency.graph import mandatory_consumer_dependencies
from cdm_ir.governance.models import Decision
from cdm_ir.kernel.commit import CommitAuthority, CommitBundle
from cdm_ir.kernel.contracts import RecordOrigin, RecordStatus, deserialize_record
from cdm_ir.kernel.store import AppendOnlyJsonlStore

from .models import (
    CanonicalObjectRevision,
    CanonicalRelationRevision,
    DocumentBinding,
    GeometryBinding,
    PropertyRevision,
)

if TYPE_CHECKING:
    from cdm_ir.dependency.graph import DependencyGraph


LEDGER_MODEL_TYPES = (
    PropertyRevision,
    GeometryBinding,
    DocumentBinding,
    CanonicalRelationRevision,
    CanonicalObjectRevision,
)


def commit_bundle_root(path: str | Path) -> Path:
    return Path(path).expanduser().resolve().parent / ".cdm-ir-commit-bundles"


class LedgerStore(AppendOnlyJsonlStore):
    """Ledger reader/publisher; direct append is deliberately unavailable."""

    allowed_origins = frozenset(("commit",))
    allowed_model_types = LEDGER_MODEL_TYPES
    bundle_schema_path = (
        Path(__file__).parents[2] / "schemas" / "vnext" / "commit-bundle.schema.json"
    )

    def __init__(
        self,
        path: str | Path,
        *,
        trusted_authority: CommitAuthority | None = None,
        bundle_root: str | Path | None = None,
    ) -> None:
        super().__init__(path)
        self.trusted_authority = trusted_authority
        self.bundle_root = (
            Path(bundle_root).expanduser().resolve()
            if bundle_root is not None
            else commit_bundle_root(path)
        )
        self._records_cache: list[Any] | None = None

    def invalidate_records_cache(self) -> None:
        """Drop the in-memory ledger cache so the next read reloads from disk."""
        self._records_cache = None

    def version(self) -> tuple[int, int] | None:
        """Change token for the loaded record set, or None before first load.

        publish_bundle extends the cached list in place, so (identity, length)
        rotates on every publish; invalidation swaps in a fresh list object.
        """
        cache = self._records_cache
        if cache is None:
            return None
        return (id(cache), len(cache))

    def append(self, value: Any) -> dict[str, Any]:
        raise PermissionError("Ledger records require an atomic signed CommitBundle")

    def append_many(self, values: Iterable[Any]) -> tuple[dict[str, Any], ...]:
        raise PermissionError("Ledger records require an atomic signed CommitBundle")

    def publish_bundle(
        self,
        bundle: CommitBundle,
        *,
        dependency_graph: DependencyGraph | None = None,
        failpoint: str | None = None,
    ) -> str:
        authority = self._authority()
        authority.verify_bundle(bundle)
        Draft202012Validator(self._bundle_schema()).validate(bundle.to_dict())
        _, records = self._validate_bundle_semantics(bundle)
        self.bundle_root.mkdir(parents=True, exist_ok=True)
        lock_descriptor = os.open(
            self.bundle_root / ".publish.lock", os.O_CREAT | os.O_RDWR, 0o600
        )
        try:
            fcntl.flock(lock_descriptor, fcntl.LOCK_EX)
            return self._publish_locked(
                bundle, records, dependency_graph=dependency_graph, failpoint=failpoint
            )
        finally:
            fcntl.flock(lock_descriptor, fcntl.LOCK_UN)
            os.close(lock_descriptor)

    def _publish_locked(
        self,
        bundle: CommitBundle,
        records: tuple[dict[str, Any], ...],
        *,
        dependency_graph: DependencyGraph | None,
        failpoint: str | None,
    ) -> str:
        existing = [item.to_record() for item in self.iter_records()]
        prospective = list(existing)
        for record in records:
            self._validate_append(record, prospective)
            prospective.append(record)

        pending = self.bundle_root / "pending"
        complete = self.bundle_root / "complete"
        pending.mkdir(parents=True, exist_ok=True)
        complete.mkdir(parents=True, exist_ok=True)
        transaction_id = bundle.ticket.transaction_id
        pending_path = pending / f"{transaction_id}.json"
        complete_path = complete / f"{transaction_id}.json"
        if pending_path.exists() or complete_path.exists():
            raise ValueError(f"commit transaction already exists: {transaction_id}")
        if failpoint in {"dependency_prepare", "after_dependency_prepare"}:
            raise RuntimeError("injected commit failure during dependency prepare")
        raw = json.dumps(
            bundle.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        descriptor = os.open(pending_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            pending_bytes = memoryview(raw)
            while pending_bytes:
                written = os.write(descriptor, pending_bytes)
                pending_bytes = pending_bytes[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        self._fsync_directory(pending)
        if failpoint in {"after_prepare", "dependency_write", "after_dependency_write"}:
            stage = "after prepare" if failpoint == "after_prepare" else "during dependency write"
            raise RuntimeError(f"injected commit failure {stage}")
        if failpoint in {"dependency_finalize", "after_dependency_finalize"}:
            raise RuntimeError("injected commit failure during dependency finalize")
        os.replace(pending_path, complete_path)
        self._fsync_directory(complete)
        self._fsync_directory(pending)
        # The bundle is durable in complete/ from here on. Update the records
        # cache before dependency indexing so a post-finalize index failure
        # leaves same-instance readers consistent with the on-disk ledger
        # (the index itself is recovered via rebuild_from_bundles below).
        if self._records_cache is not None:
            self._records_cache.extend(deserialize_record(record) for record in records)
        if dependency_graph is not None:
            try:
                dependency_graph.apply_manifest(
                    bundle.dependency_manifest,
                    failpoint=(
                        "dependency_index"
                        if failpoint == "after_dependency_index" else failpoint
                    ),
                )
            except Exception:
                dependency_graph.rebuild_from_bundles(self.iter_bundles())
                raise
        elif failpoint in {"dependency_index", "after_dependency_index"}:
            raise RuntimeError("injected commit failure during dependency index")
        return bundle.receipt.receipt_ref

    def iter_bundles(self) -> Iterable[CommitBundle]:
        """Read complete bundles with the read-side trust checks.

        Reads verify the HMAC receipt signature (which binds every record's
        content_hash), recompute each record's content hash during
        deserialization, and re-run the referential semantic checks. The
        jsonschema and model round-trip passes run only at publish time:
        they validate the writer, and their outcome is sealed by the
        signature — re-running them per read made opening a real project
        take minutes (deep oneOf validation over tens of thousands of
        records).
        """

        complete = self.bundle_root / "complete"
        if not complete.is_dir():
            return
        authority = self._authority()
        for path in sorted(complete.glob("*.json")):
            bundle = CommitBundle.from_dict(json.loads(path.read_text(encoding="utf-8")))
            authority.verify_bundle(bundle)
            self._validate_bundle_semantics(bundle, deep=False)
            yield bundle

    def iter_records(self) -> Iterable[Any]:
        if self._records_cache is None:
            loaded: list[Any] = []
            for bundle in self.iter_bundles():
                loaded.extend(deserialize_record(record) for record in bundle.records)
            self._records_cache = loaded
        yield from self._records_cache

    def iter_bundles_priming_records(self) -> Iterable[CommitBundle]:
        """iter_bundles that also fills the records cache in the same pass.

        ProjectRuntime.open feeds bundles to the dependency graph rebuild and
        the first view read needs the same records; without this, both paid a
        full signed read of every bundle. The cache is only installed once the
        iterator is fully consumed, so a partially consumed or failed pass
        never leaves a truncated cache behind.
        """

        loaded: list[Any] = []
        for bundle in self.iter_bundles():
            loaded.extend(deserialize_record(record) for record in bundle.records)
            yield bundle
        self._records_cache = loaded

    def recover_incomplete(self) -> tuple[str, ...]:
        """Quarantine prepared transactions; they were never publicly visible."""

        pending = self.bundle_root / "pending"
        abandoned = self.bundle_root / "abandoned"
        if not pending.is_dir():
            return ()
        abandoned.mkdir(parents=True, exist_ok=True)
        recovered = []
        for path in sorted(pending.glob("*.json")):
            target = abandoned / path.name
            os.replace(path, target)
            recovered.append(path.stem)
        if recovered:
            self._fsync_directory(abandoned)
            self._fsync_directory(pending)
        return tuple(recovered)

    def _validate_bundle_semantics(
        self, bundle: CommitBundle, *, deep: bool = True
    ) -> tuple[Decision, tuple[dict[str, Any], ...]]:
        decision_value = deserialize_record(bundle.decision)
        if type(decision_value) is not Decision:
            raise TypeError("CommitBundle decision must be a concrete Decision")
        decision = decision_value
        if decision.origin is not RecordOrigin.COMMIT:
            raise ValueError("CommitBundle Decision must originate from Commit Engine")
        if (
            decision.commit_receipt_ref != bundle.receipt.receipt_ref
            or decision.validation_report_hash != bundle.receipt.validation_report_hash
            or decision.input_ground_hashes != bundle.receipt.ground_content_hashes
        ):
            raise ValueError("Decision does not close over receipt, validation, and Ground inputs")
        values = tuple(self._validated_signed_record(item, deep=deep) for item in bundle.records)
        dependency_entries = tuple(bundle.dependency_manifest["entries"])
        if decision.outcome in {"rejected", "human_review"}:
            if values:
                raise ValueError("rejected/human-review Decision cannot publish Ledger records")
            if dependency_entries:
                raise ValueError("Decision without Ledger records requires an empty dependency manifest")
            return decision, values
        if not values:
            raise ValueError("accepted/provisional Decision requires transaction records")
        expected_status = (
            RecordStatus.COMMITTED
            if decision.outcome == "accepted"
            else RecordStatus.PROVISIONAL
        )
        decision_ref = str(bundle.decision["record_id"])
        receipt_ref = bundle.receipt.receipt_ref
        record_refs = {str(item["record_id"]) for item in bundle.records}
        revision_targets = {
            str(item["dependent_ref"])
            for item in dependency_entries
            if item["target_kind"] == "revision"
        }
        if revision_targets != record_refs:
            raise ValueError("dependency manifest must cover every Ledger revision exactly")
        by_type: dict[type[Any], dict[str, Any]] = {kind: {} for kind in LEDGER_MODEL_TYPES}
        for record in values:
            value = deserialize_record(record)
            if value.status is not expected_status:
                raise ValueError("Ledger status must match accepted/provisional Decision outcome")
            if value.commit_receipt_ref != receipt_ref:
                raise ValueError("every Ledger record must reference the completed receipt")
            decision_refs = tuple(getattr(value, "decision_refs", ()))
            if decision_refs and decision_refs != (decision_ref,):
                raise ValueError("Ledger decision_refs must close over the bundle Decision")
            by_type[type(value)][str(record["record_id"])] = value

        properties = by_type[PropertyRevision]
        geometries = by_type[GeometryBinding]
        documents = by_type[DocumentBinding]
        relations = by_type[CanonicalRelationRevision]
        objects = by_type[CanonicalObjectRevision]
        if len(objects) != 1:
            raise ValueError(
                "accepted/provisional bundle requires exactly one CanonicalObjectRevision"
            )
        for document in documents.values():
            if document.decision_refs != (decision_ref,):
                raise ValueError("DocumentBinding requires the bundle Decision")
            if not set(document.source_draft_refs).issubset(decision.target_refs):
                raise ValueError("DocumentBinding source drafts are outside Decision targets")
        for relation in relations.values():
            if relation.decision_refs != (decision_ref,):
                raise ValueError("CanonicalRelationRevision requires the bundle Decision")
            if not set(relation.source_draft_refs).issubset(decision.target_refs):
                raise ValueError("relation source drafts are outside Decision targets")
        for obj in objects.values():
            if obj.decision_refs != (decision_ref,):
                raise ValueError("CanonicalObjectRevision requires the bundle Decision")
            if not set(obj.source_draft_refs).issubset(decision.target_refs):
                raise ValueError("object source drafts are outside Decision targets")
            embedded = {item.to_record()["record_id"]: item for item in obj.properties}
            if not set(properties).issubset(set(embedded)):
                raise ValueError("bundle PropertyRevision records must appear on the object")
            if self._records_cache is not None:
                existing_property_ids = {
                    str(item.to_record()["record_id"])
                    for item in self._records_cache
                    if isinstance(item, PropertyRevision)
                }
                for prop_ref in embedded:
                    if prop_ref in properties:
                        continue
                    if prop_ref not in existing_property_ids:
                        raise ValueError(
                            "object cites a property that is neither in this bundle nor the ledger"
                        )
            if not set(obj.geometry_binding_refs).issubset(geometries):
                raise ValueError("object geometry bindings are not closed within the bundle")
            if not set(obj.document_binding_refs).issubset(documents):
                raise ValueError("object document bindings are not closed within the bundle")
            if not set(obj.relation_refs).issubset(relations):
                raise ValueError("object relations are not closed within the bundle")
        canonical_ref, canonical = next(iter(objects.items()))
        expected_consumers = mandatory_consumer_dependencies(
            stable_key=canonical.stable_key,
            canonical_ref=canonical_ref,
            record_refs=record_refs,
            supersedes_refs=canonical.supersedes_refs,
            geometry_binding_refs=canonical.geometry_binding_refs,
            property_revision_refs=tuple(embedded),
        )
        actual_consumers = {
            str(item["dependent_ref"]): (
                str(item["target_kind"]), tuple(item["input_refs"])
            )
            for item in dependency_entries
            if item["target_kind"] != "revision"
        }
        if set(actual_consumers) != set(expected_consumers):
            raise ValueError(
                "dependency manifest must contain exactly the six mandatory consumers"
            )
        for consumer_ref, expected in expected_consumers.items():
            if actual_consumers[consumer_ref] != expected:
                raise ValueError(
                    f"dependency manifest consumer sources mismatch: {consumer_ref}"
                )
        return decision, values

    def _validated_signed_record(
        self, record: Mapping[str, Any], *, deep: bool = True
    ) -> dict[str, Any]:
        # deserialize_record recomputes and enforces the record content_hash.
        value = deserialize_record(record)
        if type(value) not in self.allowed_model_types:
            raise TypeError(f"CommitBundle contains non-Ledger type {type(value).__name__}")
        if not deep:
            normalized = dict(record)
            self._validate_policy(normalized)
            return normalized
        return self._validated_record(value)

    def _authority(self) -> CommitAuthority:
        if self.trusted_authority is None:
            raise PermissionError("LedgerStore has no trusted CommitAuthority")
        return self.trusted_authority

    @classmethod
    def _bundle_schema(cls) -> Mapping[str, Any]:
        return json.loads(cls.bundle_schema_path.read_text(encoding="utf-8"))

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
