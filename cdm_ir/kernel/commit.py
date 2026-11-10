"""Content-bound commit tickets and receipts for atomic Ledger publication.

This is a capability boundary, not a defense against arbitrary code already
holding the authority secret. Ordinary stores and record constructors never
receive that secret and therefore cannot forge a publishable receipt.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from .contracts import canonical_hash, normalize_refs, stable_id


COMMIT_BUNDLE_VERSION = "1.1.0"
DEPENDENCY_MANIFEST_VERSION = "1.0.0"
DEPENDENCY_TARGET_KINDS = frozenset(("draft", "revision", "view", "cache"))


@dataclass(frozen=True, slots=True)
class CommitTicket:
    transaction_id: str
    receipt_ref: str
    authority_id: str
    validation_report_hash: str
    ground_content_hashes: tuple[str, ...]
    nonce: str
    signature: str

    def unsigned_payload(self) -> dict[str, Any]:
        return {
            "transaction_id": self.transaction_id,
            "receipt_ref": self.receipt_ref,
            "authority_id": self.authority_id,
            "validation_report_hash": self.validation_report_hash,
            "ground_content_hashes": list(self.ground_content_hashes),
            "nonce": self.nonce,
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.unsigned_payload(), "signature": self.signature}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CommitTicket":
        return cls(
            transaction_id=str(value["transaction_id"]),
            receipt_ref=str(value["receipt_ref"]),
            authority_id=str(value["authority_id"]),
            validation_report_hash=str(value["validation_report_hash"]),
            ground_content_hashes=normalize_refs(value.get("ground_content_hashes") or ()),
            nonce=str(value["nonce"]),
            signature=str(value["signature"]),
        )


@dataclass(frozen=True, slots=True)
class CommitReceipt:
    receipt_ref: str
    transaction_id: str
    authority_id: str
    validation_report_hash: str
    decision_ref: str
    decision_content_hash: str
    ground_content_hashes: tuple[str, ...]
    record_content_hashes: tuple[tuple[str, str], ...]
    dependency_manifest_hash: str
    ticket_signature: str
    signature: str

    def unsigned_payload(self) -> dict[str, Any]:
        return {
            "receipt_ref": self.receipt_ref,
            "transaction_id": self.transaction_id,
            "authority_id": self.authority_id,
            "validation_report_hash": self.validation_report_hash,
            "decision_ref": self.decision_ref,
            "decision_content_hash": self.decision_content_hash,
            "ground_content_hashes": list(self.ground_content_hashes),
            "record_content_hashes": [list(item) for item in self.record_content_hashes],
            "dependency_manifest_hash": self.dependency_manifest_hash,
            "ticket_signature": self.ticket_signature,
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.unsigned_payload(), "signature": self.signature}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CommitReceipt":
        return cls(
            receipt_ref=str(value["receipt_ref"]),
            transaction_id=str(value["transaction_id"]),
            authority_id=str(value["authority_id"]),
            validation_report_hash=str(value["validation_report_hash"]),
            decision_ref=str(value["decision_ref"]),
            decision_content_hash=str(value["decision_content_hash"]),
            ground_content_hashes=normalize_refs(value.get("ground_content_hashes") or ()),
            record_content_hashes=tuple(
                sorted((str(item[0]), str(item[1])) for item in value.get("record_content_hashes") or ())
            ),
            dependency_manifest_hash=str(value["dependency_manifest_hash"]),
            ticket_signature=str(value["ticket_signature"]),
            signature=str(value["signature"]),
        )


@dataclass(frozen=True, slots=True)
class CommitBundle:
    ticket: CommitTicket
    receipt: CommitReceipt
    dependency_manifest: Mapping[str, Any]
    decision: Mapping[str, Any]
    records: tuple[Mapping[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_version": COMMIT_BUNDLE_VERSION,
            "state": "complete",
            "transaction_id": self.ticket.transaction_id,
            "ticket": self.ticket.to_dict(),
            "receipt": self.receipt.to_dict(),
            "dependency_manifest": {
                "manifest_version": self.dependency_manifest["manifest_version"],
                "entries": [dict(item) for item in self.dependency_manifest["entries"]],
            },
            "decision": dict(self.decision),
            "records": [dict(item) for item in self.records],
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CommitBundle":
        if value.get("bundle_version") != COMMIT_BUNDLE_VERSION or value.get("state") != "complete":
            raise ValueError("commit bundle is not a completed supported transaction")
        ticket = CommitTicket.from_dict(value["ticket"])
        if value.get("transaction_id") != ticket.transaction_id:
            raise ValueError("commit bundle transaction identity mismatch")
        return cls(
            ticket=ticket,
            receipt=CommitReceipt.from_dict(value["receipt"]),
            dependency_manifest=_normalize_dependency_manifest(value["dependency_manifest"]),
            decision=dict(value["decision"]),
            records=tuple(dict(item) for item in value.get("records") or ()),
        )


class CommitAuthority:
    """HMAC authority injected only into the trusted validation/commit runtime."""

    def __init__(self, secret: bytes, *, authority_id: str | None = None) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("commit authority secret must contain at least 32 bytes")
        self.__secret = bytes(secret)
        derived_id = "commit-authority:sha256:" + hashlib.sha256(secret).hexdigest()[:24]
        self.authority_id = authority_id or derived_id

    @classmethod
    def generate(cls, *, authority_id: str | None = None) -> "CommitAuthority":
        return cls(secrets.token_bytes(32), authority_id=authority_id)

    @classmethod
    def load_or_create(
        cls,
        path: str | Path,
        *,
        authority_id: str | None = None,
    ) -> "CommitAuthority":
        """Load a project-local authority key or create it with mode 0600."""

        key_path = Path(path).expanduser().resolve()
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if not key_path.exists():
            secret = secrets.token_bytes(32)
            try:
                descriptor = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                try:
                    pending = memoryview(secret.hex().encode("ascii") + b"\n")
                    while pending:
                        pending = pending[os.write(descriptor, pending):]
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        raw = key_path.read_text(encoding="ascii").strip()
        try:
            secret = bytes.fromhex(raw)
        except ValueError as exc:
            raise ValueError("commit authority key file is not valid hexadecimal") from exc
        os.chmod(key_path, 0o600)
        return cls(secret, authority_id=authority_id)

    def issue_ticket(
        self, validation_report_hash: str, ground_content_hashes: Iterable[str]
    ) -> CommitTicket:
        validation_report_hash = _hash_value(validation_report_hash, "validation_report_hash")
        ground_hashes = _hashes(ground_content_hashes, "ground_content_hashes")
        if not ground_hashes:
            raise ValueError("commit ticket requires input Ground content hashes")
        nonce = secrets.token_hex(16)
        transaction_id = stable_id(
            "commit-transaction", self.authority_id, validation_report_hash, ground_hashes, nonce
        )
        receipt_ref = stable_id("commit-receipt", self.authority_id, transaction_id)
        unsigned = {
            "transaction_id": transaction_id,
            "receipt_ref": receipt_ref,
            "authority_id": self.authority_id,
            "validation_report_hash": validation_report_hash,
            "ground_content_hashes": list(ground_hashes),
            "nonce": nonce,
        }
        return CommitTicket(
            transaction_id=transaction_id,
            receipt_ref=receipt_ref,
            authority_id=self.authority_id,
            validation_report_hash=validation_report_hash,
            ground_content_hashes=ground_hashes,
            nonce=nonce,
            signature=self._sign(unsigned),
        )

    def finalize(
        self,
        ticket: CommitTicket,
        decision: Any,
        records: Iterable[Any],
        *,
        dependency_manifest: Mapping[str, Any],
    ) -> CommitBundle:
        self.verify_ticket(ticket)
        decision_record = _record(decision)
        record_values = tuple(_record(item) for item in records)
        record_hashes = tuple(sorted(
            (str(item["record_id"]), _hash_value(item["content_hash"], "record content_hash"))
            for item in record_values
        ))
        manifest = _normalize_dependency_manifest(dependency_manifest)
        manifest_hash = canonical_hash(manifest)
        unsigned = {
            "receipt_ref": ticket.receipt_ref,
            "transaction_id": ticket.transaction_id,
            "authority_id": ticket.authority_id,
            "validation_report_hash": ticket.validation_report_hash,
            "decision_ref": str(decision_record["record_id"]),
            "decision_content_hash": _hash_value(
                decision_record["content_hash"], "decision content_hash"
            ),
            "ground_content_hashes": list(ticket.ground_content_hashes),
            "record_content_hashes": [list(item) for item in record_hashes],
            "dependency_manifest_hash": manifest_hash,
            "ticket_signature": ticket.signature,
        }
        receipt = CommitReceipt(
            receipt_ref=ticket.receipt_ref,
            transaction_id=ticket.transaction_id,
            authority_id=ticket.authority_id,
            validation_report_hash=ticket.validation_report_hash,
            decision_ref=str(decision_record["record_id"]),
            decision_content_hash=str(decision_record["content_hash"]),
            ground_content_hashes=ticket.ground_content_hashes,
            record_content_hashes=record_hashes,
            dependency_manifest_hash=manifest_hash,
            ticket_signature=ticket.signature,
            signature=self._sign(unsigned),
        )
        return CommitBundle(ticket, receipt, manifest, decision_record, record_values)

    def verify_ticket(self, ticket: CommitTicket) -> None:
        if ticket.authority_id != self.authority_id:
            raise PermissionError("commit ticket belongs to an untrusted authority")
        expected_ref = stable_id("commit-receipt", self.authority_id, ticket.transaction_id)
        if ticket.receipt_ref != expected_ref:
            raise ValueError("commit ticket receipt reference mismatch")
        if not hmac.compare_digest(ticket.signature, self._sign(ticket.unsigned_payload())):
            raise PermissionError("commit ticket signature is invalid")

    def verify_bundle(self, bundle: CommitBundle) -> None:
        self.verify_ticket(bundle.ticket)
        receipt = bundle.receipt
        if (
            receipt.authority_id != self.authority_id
            or receipt.transaction_id != bundle.ticket.transaction_id
            or receipt.receipt_ref != bundle.ticket.receipt_ref
            or receipt.validation_report_hash != bundle.ticket.validation_report_hash
            or receipt.ground_content_hashes != bundle.ticket.ground_content_hashes
            or receipt.ticket_signature != bundle.ticket.signature
        ):
            raise ValueError("commit receipt does not bind its ticket")
        decision_hash = _hash_value(bundle.decision.get("content_hash"), "decision content_hash")
        if (
            receipt.decision_ref != bundle.decision.get("record_id")
            or receipt.decision_content_hash != decision_hash
        ):
            raise ValueError("commit receipt does not bind its Decision")
        actual_records = tuple(sorted(
            (str(item["record_id"]), _hash_value(item["content_hash"], "record content_hash"))
            for item in bundle.records
        ))
        if receipt.record_content_hashes != actual_records:
            raise ValueError("commit receipt does not bind all transaction records")
        manifest_hash = canonical_hash(_normalize_dependency_manifest(bundle.dependency_manifest))
        if receipt.dependency_manifest_hash != manifest_hash:
            raise ValueError("commit receipt does not bind the dependency manifest")
        if not hmac.compare_digest(receipt.signature, self._sign(receipt.unsigned_payload())):
            raise PermissionError("commit receipt signature is invalid")

    def _sign(self, value: Mapping[str, Any]) -> str:
        return hmac.new(
            self.__secret,
            canonical_hash(value).encode("ascii"),
            hashlib.sha256,
        ).hexdigest()


def _record(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if not hasattr(value, "to_record"):
        raise TypeError("commit bundle values must be vNext models")
    return value.to_record()


def _hash_value(value: Any, field: str) -> str:
    text = str(value or "")
    if len(text) != 64 or any(char not in "0123456789abcdef" for char in text):
        raise ValueError(f"{field} must be a lowercase SHA-256 hash")
    return text


def _hashes(values: Iterable[str], field: str) -> tuple[str, ...]:
    return normalize_refs(_hash_value(value, field) for value in values)


def _normalize_dependency_manifest(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("dependency manifest must be a mapping")
    if value.get("manifest_version") != DEPENDENCY_MANIFEST_VERSION:
        raise ValueError("unsupported dependency manifest version")
    entries = []
    seen_targets = set()
    for raw in value.get("entries") or ():
        if not isinstance(raw, Mapping):
            raise TypeError("dependency manifest entries must be mappings")
        dependent_ref = str(raw.get("dependent_ref") or "").strip()
        target_kind = str(raw.get("target_kind") or "").strip()
        input_refs = normalize_refs(
            str(item).strip() for item in raw.get("input_refs") or () if str(item).strip()
        )
        if not dependent_ref or target_kind not in DEPENDENCY_TARGET_KINDS or not input_refs:
            raise ValueError("dependency manifest entry is incomplete or unsupported")
        if dependent_ref in seen_targets:
            raise ValueError("dependency manifest contains duplicate targets")
        seen_targets.add(dependent_ref)
        entries.append({
            "dependent_ref": dependent_ref,
            "input_refs": list(input_refs),
            "target_kind": target_kind,
        })
    entries.sort(key=lambda item: item["dependent_ref"])
    return {"manifest_version": DEPENDENCY_MANIFEST_VERSION, "entries": entries}
