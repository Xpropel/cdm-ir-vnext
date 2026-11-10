"""Idempotent Ground write fingerprints. Does not weaken append-only identity."""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.kernel.contracts import canonical_hash


# Session stamps, revision identity, and churning catalog links are not
# "same content". Different value / producer / source hash still conflict.
_EXCLUDE = frozenset((
    "record_id",
    "revision",
    "supersedes_refs",
    "content_hash",
    "invoked_by_action",
    "session_ref",
    "input_refs",
    "evidence_refs",
))


def write_payload_fingerprint(record: Mapping[str, Any]) -> str:
    """Hash producer + input + value, ignoring session and revision stamps."""

    body = {key: record[key] for key in record if key not in _EXCLUDE}
    return canonical_hash(body)


def same_write_payload(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return write_payload_fingerprint(left) == write_payload_fingerprint(right)
