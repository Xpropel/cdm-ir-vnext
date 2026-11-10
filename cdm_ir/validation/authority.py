"""Trusted execution receipts for deterministic validation.

The validation key is deliberately separate from the commit key.  A commit
authority can publish only reports that were signed by the validation runtime;
it cannot manufacture proof that validators actually executed.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.kernel.contracts import canonical_hash, normalize_refs


VALIDATION_RECEIPT_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class ValidationReceipt:
    authority_id: str
    algorithm_version: str
    issued_at: str
    nonce: str
    report_hash: str
    validation_input_hash: str
    assembly_hash: str
    ground_content_hashes: tuple[tuple[str, str], ...]
    context_snapshot_hash: str
    scope_hash: str
    permission_header_hash: str
    validator_registry_hash: str
    required_validator_ids: tuple[str, ...]
    validator_result_hashes: tuple[tuple[str, str], ...]
    signature: str

    def unsigned_payload(self) -> dict[str, Any]:
        return {
            "authority_id": self.authority_id,
            "algorithm_version": self.algorithm_version,
            "issued_at": self.issued_at,
            "nonce": self.nonce,
            "report_hash": self.report_hash,
            "validation_input_hash": self.validation_input_hash,
            "assembly_hash": self.assembly_hash,
            "ground_content_hashes": [list(item) for item in self.ground_content_hashes],
            "context_snapshot_hash": self.context_snapshot_hash,
            "scope_hash": self.scope_hash,
            "permission_header_hash": self.permission_header_hash,
            "validator_registry_hash": self.validator_registry_hash,
            "required_validator_ids": list(self.required_validator_ids),
            "validator_result_hashes": [list(item) for item in self.validator_result_hashes],
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.unsigned_payload(), "signature": self.signature}


class ValidationAuthority:
    """HMAC authority owned only by the deterministic validation boundary."""

    def __init__(self, secret: bytes, *, authority_id: str | None = None) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("validation authority secret must contain at least 32 bytes")
        self.__secret = bytes(secret)
        derived = "validation-authority:sha256:" + hashlib.sha256(secret).hexdigest()[:24]
        self.authority_id = authority_id or derived

    @classmethod
    def generate(cls, *, authority_id: str | None = None) -> "ValidationAuthority":
        return cls(secrets.token_bytes(32), authority_id=authority_id)

    @classmethod
    def load_or_create(
        cls, path: str | Path, *, authority_id: str | None = None,
    ) -> "ValidationAuthority":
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
        try:
            secret = bytes.fromhex(key_path.read_text(encoding="ascii").strip())
        except ValueError as exc:
            raise ValueError("validation authority key file is not valid hexadecimal") from exc
        os.chmod(key_path, 0o600)
        return cls(secret, authority_id=authority_id)

    def issue(
        self,
        *,
        report: Any,
        assembly_hash: str,
        scope_hash: str,
        permission_header_hash: str,
        validator_registry_hash: str,
    ) -> ValidationReceipt:
        missing = set(report.required_validator_ids) - set(report.validator_proofs)
        if missing:
            raise PermissionError(f"validation execution is missing validators: {sorted(missing)}")
        result_hashes = tuple(sorted(
            (item.validator_id, canonical_hash(item.to_dict())) for item in report.results
        ))
        fields = {
            "authority_id": self.authority_id,
            "algorithm_version": VALIDATION_RECEIPT_VERSION,
            "issued_at": datetime.now(timezone.utc).isoformat(),
            "nonce": secrets.token_hex(16),
            "report_hash": report.content_hash,
            "validation_input_hash": report.validation_input_hash,
            "assembly_hash": _hash(assembly_hash, "assembly_hash"),
            "ground_content_hashes": tuple(sorted(report.ground_content_hashes)),
            "context_snapshot_hash": report.context_snapshot_hash,
            "scope_hash": _hash(scope_hash, "scope_hash"),
            "permission_header_hash": _hash(permission_header_hash, "permission_header_hash"),
            "validator_registry_hash": _hash(validator_registry_hash, "validator_registry_hash"),
            "required_validator_ids": normalize_refs(report.required_validator_ids),
            "validator_result_hashes": result_hashes,
        }
        return ValidationReceipt(**fields, signature=self._sign(fields))

    def verifier(self) -> "ValidationVerifier":
        """Return a verify-only capability; it cannot issue new receipts."""

        return ValidationVerifier(self.__secret, authority_id=self.authority_id)

    def _sign(self, value: Mapping[str, Any]) -> str:
        return hmac.new(
            self.__secret, canonical_hash(value).encode("ascii"), hashlib.sha256
        ).hexdigest()


class ValidationVerifier:
    """Verify-only validation capability injected into CommitEngine."""

    def __init__(self, secret: bytes, *, authority_id: str) -> None:
        self.__secret = bytes(secret)
        self.authority_id = authority_id

    def verify(
        self,
        receipt: ValidationReceipt | None,
        *,
        report: Any,
        assembly_hash: str,
        scope_hash: str,
        permission_header_hash: str,
    ) -> None:
        if receipt is None:
            raise PermissionError("validation report has no trusted execution receipt")
        if receipt.authority_id != self.authority_id:
            raise PermissionError("validation receipt belongs to an untrusted authority")
        if receipt.algorithm_version != VALIDATION_RECEIPT_VERSION:
            raise PermissionError("validation receipt algorithm is unsupported")
        expected_results = tuple(sorted(
            (item.validator_id, canonical_hash(item.to_dict())) for item in report.results
        ))
        expected = {
            "report_hash": report.content_hash,
            "validation_input_hash": report.validation_input_hash,
            "assembly_hash": _hash(assembly_hash, "assembly_hash"),
            "ground_content_hashes": tuple(sorted(report.ground_content_hashes)),
            "context_snapshot_hash": report.context_snapshot_hash,
            "scope_hash": _hash(scope_hash, "scope_hash"),
            "permission_header_hash": _hash(permission_header_hash, "permission_header_hash"),
            "required_validator_ids": normalize_refs(report.required_validator_ids),
            "validator_result_hashes": expected_results,
        }
        for name, value in expected.items():
            if getattr(receipt, name) != value:
                raise PermissionError(f"validation receipt does not bind {name}")
        if set(report.required_validator_ids) - set(report.validator_proofs):
            raise PermissionError("validation report is missing required validator proofs")
        if not hmac.compare_digest(receipt.signature, self._sign(receipt.unsigned_payload())):
            raise PermissionError("validation receipt signature is invalid")

    def _sign(self, value: Mapping[str, Any]) -> str:
        return hmac.new(
            self.__secret, canonical_hash(value).encode("ascii"), hashlib.sha256
        ).hexdigest()


def _hash(value: Any, field: str) -> str:
    text = str(value or "")
    if len(text) != 64 or any(char not in "0123456789abcdef" for char in text):
        raise ValueError(f"{field} must be a lowercase SHA-256 hash")
    return text
