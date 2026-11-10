from typing import Any

from cdm_ir.kernel.store import AppendOnlyJsonlStore

from .idempotency import same_write_payload
from .models import DeterministicDerivation, GroundFact


class GroundStore(AppendOnlyJsonlStore):
    """Append-only Ground stream; LLM, human, and commit origins are rejected."""

    allowed_origins = frozenset(("parser", "deterministic"))
    allowed_model_types = (GroundFact, DeterministicDerivation)

    def append(self, value: Any) -> dict[str, Any]:
        try:
            return super().append(value)
        except ValueError as error:
            reused = self._reuse_identical_write(value, error)
            if reused is not None:
                return reused
            raise

    def _reuse_identical_write(self, value: Any, error: ValueError) -> dict[str, Any] | None:
        if "already contains" not in str(error):
            return None
        incoming = value.to_record()
        record_id = str(incoming["record_id"])
        for item in self.iter_records():
            record = item.to_record()
            if str(record["record_id"]) != record_id:
                continue
            if same_write_payload(record, incoming):
                return record
            return None
        return None
