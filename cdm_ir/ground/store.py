from typing import Any

from cdm_ir.kernel.contracts import revision_id
from cdm_ir.kernel.store import AppendOnlyJsonlStore

from .idempotency import same_write_payload
from .models import DeterministicDerivation, GroundFact


class GroundStore(AppendOnlyJsonlStore):
    """Append-only Ground stream; LLM, human, and commit origins are rejected."""

    allowed_origins = frozenset(("parser", "deterministic"))
    allowed_model_types = (GroundFact, DeterministicDerivation)

    def __init__(self, path: Any) -> None:
        super().__init__(path)
        self._by_id: tuple[tuple[Any, ...], dict[str, Any]] | None = None

    def append(self, value: Any) -> dict[str, Any]:
        try:
            return super().append(value)
        except ValueError as error:
            reused = self._reuse_identical_write(value, error)
            if reused is not None:
                return reused
            raise

    def get_record(self, record_id: str) -> Any | None:
        """First record with ``record_id`` in the current on-disk state, or None.

        Resolving emitted refs one by one with a to_record() scan cost a full
        pass over the stream per ref; the id map is built once per snapshot.
        """

        records = self._snapshot()
        cached = self._by_id
        if cached is None or cached[0] is not records:
            by_id: dict[str, Any] = {}
            for item in records:
                # GroundFact/DeterministicDerivation.to_record() identity.
                by_id.setdefault(
                    str(item.record_id or revision_id(item.stable_key, item.revision)),
                    item,
                )
            cached = (records, by_id)
            self._by_id = cached
        return cached[1].get(str(record_id))

    def _reuse_identical_write(self, value: Any, error: ValueError) -> dict[str, Any] | None:
        if "already contains" not in str(error):
            return None
        incoming = value.to_record()
        existing = self.get_record(str(incoming["record_id"]))
        if existing is None:
            return None
        record = existing.to_record()
        if same_write_payload(record, incoming):
            return record
        return None
