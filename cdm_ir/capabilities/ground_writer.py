"""Runtime-owned facade for deterministic capability writes to Ground."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from cdm_ir.ground.idempotency import same_write_payload
from cdm_ir.ground.models import (
    DeterministicDerivation,
    GroundFact,
    is_forbidden_llm_producer,
)
from cdm_ir.ground.store import GroundStore
from cdm_ir.kernel.contracts import RecordOrigin

from .context import CapabilityContext
from .models import CapabilitySpec


WriteReceipt = list[tuple[str, str]]
_SERVER_OWNED_FIELDS = frozenset((
    "origin", "producer", "producer_version", "invoked_by_action", "session_ref",
))


class CapabilityGroundWriter:
    """Append Ground records while stamping the resolved capability identity."""

    def __init__(
        self,
        store: GroundStore,
        spec: CapabilitySpec,
        context: CapabilityContext | None = None,
    ) -> None:
        if not isinstance(store, GroundStore):
            raise TypeError("store must be a GroundStore")
        if not isinstance(spec, CapabilitySpec):
            raise TypeError("spec must be a CapabilitySpec")
        if not spec.deterministic:
            raise ValueError("Ground writers require a deterministic capability")
        if is_forbidden_llm_producer(spec.capability_id):
            raise ValueError("Ground writer capability_id must not be an LLM identifier")
        self._store = store
        self._spec = spec
        self._context = context
        self._latest_by_key: dict[str, GroundFact] | None = None
        self._latest_by_kind: dict[str, dict[str, GroundFact]] | None = None

    def bind_context(self, context: CapabilityContext) -> "CapabilityGroundWriter":
        return CapabilityGroundWriter(self._store, self._spec, context)

    def latest_fact(self, stable_key: str) -> GroundFact | None:
        self._ensure_latest_cache()
        assert self._latest_by_key is not None
        return self._latest_by_key.get(stable_key)

    def facts_of_kind(self, fact_kind: str) -> list[GroundFact]:
        self._ensure_latest_cache()
        assert self._latest_by_kind is not None
        return list(self._latest_by_kind.get(fact_kind, {}).values())

    def next_revision_fields(self, stable_key: str) -> dict[str, Any]:
        return _revision_fields(self.latest_fact(stable_key))

    def fact_batch(self, *, context: CapabilityContext | None = None) -> "GroundFactBatch":
        return GroundFactBatch(self, context if context is not None else self._context)

    def append_fact(
        self, *, context: CapabilityContext | None = None, **payload: Any
    ) -> WriteReceipt:
        ctx = context if context is not None else self._context
        fact = self._new_fact(payload, ctx)
        return self._commit_record(fact, self.latest_fact(fact.stable_key))

    def append_facts(
        self,
        payloads: Sequence[Mapping[str, Any]],
        *,
        context: CapabilityContext | None = None,
    ) -> list[tuple[str, bool]]:
        """Append a request-ordered batch; reused payloads keep their existing refs."""

        ctx = context if context is not None else self._context
        results: list[tuple[str, bool]] = []
        pending: list[GroundFact] = []
        pending_at: list[int] = []
        for payload in payloads:
            fact = self._new_fact(payload, ctx)
            latest = self.latest_fact(fact.stable_key)
            incoming = fact.to_record()
            if latest is not None and same_write_payload(latest.to_record(), incoming):
                existing = latest.to_record()
                results.append((str(existing["record_id"]), True))
                continue
            results.append(("", False))
            pending.append(fact)
            pending_at.append(len(results) - 1)
        if pending:
            records = self._store.append_many(pending)
            for fact, record, index in zip(pending, records, pending_at):
                self._remember_fact(fact)
                results[index] = (str(record["record_id"]), False)
        return results

    def append_derivation(
        self, *, context: CapabilityContext | None = None, **payload: Any
    ) -> WriteReceipt:
        ctx = context if context is not None else self._context
        clean = self._validated_payload(payload)
        derivation = DeterministicDerivation(
            **clean,
            producer=self._spec.capability_id,
            producer_version=self._spec.version,
            origin=RecordOrigin.DETERMINISTIC,
            invoked_by_action=self._action_id(ctx),
            session_ref=self._session_ref(ctx),
        )
        latest = None
        matches = [
            item for item in self._store.iter_records()
            if isinstance(item, DeterministicDerivation)
            and item.stable_key == derivation.stable_key
        ]
        if matches:
            latest = max(matches, key=lambda item: item.revision)
        return self._commit_record(derivation, latest)

    def _commit_record(self, record_model: Any, latest: Any) -> WriteReceipt:
        incoming = record_model.to_record()
        if latest is not None and same_write_payload(latest.to_record(), incoming):
            existing = latest.to_record()
            return [(str(existing["record_id"]), str(existing["content_hash"]))]
        record = self._store.append(record_model)
        if isinstance(record_model, GroundFact):
            self._remember_fact(record_model)
        return [(str(record["record_id"]), str(record["content_hash"]))]

    def _ensure_latest_cache(self) -> None:
        if self._latest_by_key is not None:
            return
        latest_by_key: dict[str, GroundFact] = {}
        latest_by_kind: dict[str, dict[str, GroundFact]] = {}
        for item in self._store.iter_records():
            if not isinstance(item, GroundFact):
                continue
            current = latest_by_key.get(item.stable_key)
            if current is None or item.revision > current.revision:
                latest_by_key[item.stable_key] = item
                latest_by_kind.setdefault(item.fact_kind, {})[item.stable_key] = item
        self._latest_by_key = latest_by_key
        self._latest_by_kind = latest_by_kind

    def _remember_fact(self, fact: GroundFact) -> None:
        self._ensure_latest_cache()
        assert self._latest_by_key is not None
        assert self._latest_by_kind is not None
        self._latest_by_key[fact.stable_key] = fact
        self._latest_by_kind.setdefault(fact.fact_kind, {})[fact.stable_key] = fact

    def _new_fact(
        self, payload: Mapping[str, Any], context: CapabilityContext | None
    ) -> GroundFact:
        clean = self._validated_payload(dict(payload))
        return GroundFact(
            **clean,
            producer=self._spec.capability_id,
            producer_version=self._spec.version,
            origin=RecordOrigin.DETERMINISTIC,
            invoked_by_action=self._action_id(context),
            session_ref=self._session_ref(context),
        )

    @staticmethod
    def _action_id(context: CapabilityContext | None) -> str:
        return "" if context is None else context.action.action_id

    @staticmethod
    def _session_ref(context: CapabilityContext | None) -> str:
        return "" if context is None else context.session_ref

    @staticmethod
    def _validated_payload(payload: dict[str, Any]) -> dict[str, Any]:
        overridden = _SERVER_OWNED_FIELDS.intersection(payload)
        if overridden:
            raise ValueError(
                f"Ground writer fields are runtime-owned: {sorted(overridden)}"
            )
        producer = payload.get("producer")
        if producer is not None and is_forbidden_llm_producer(str(producer)):
            raise ValueError("Ground writer rejects LLM producer identifiers")
        return dict(payload)


class GroundFactBatch:
    """Facts staged with their final refs, then written by one append_many.

    A ref is known before the write: the latest revision's ref when the payload
    is unchanged (reuse), else stable_key@next-revision. Later facts can cite
    earlier ones in input_refs inside one batch, and a repeated stable_key
    chains its revisions in request order.
    """

    def __init__(
        self, writer: CapabilityGroundWriter, context: CapabilityContext | None
    ) -> None:
        self._writer = writer
        self._context = context
        self._staged: dict[str, GroundFact] = {}
        self._pending: list[GroundFact] = []

    def add(self, **payload: Any) -> tuple[str, bool]:
        """Stage one fact (revision fields are derived here); return (ref, reused)."""

        stable_key = str(payload["stable_key"])
        latest = self._staged.get(stable_key)
        if latest is None:
            latest = self._writer.latest_fact(stable_key)
        fact = self._writer._new_fact(
            {**payload, **_revision_fields(latest)}, self._context
        )
        if latest is not None and same_write_payload(latest.to_record(), fact.to_record()):
            return _record_ref(latest), True
        self._staged[stable_key] = fact
        self._pending.append(fact)
        return _record_ref(fact), False

    def add_many(self, payloads: Sequence[Mapping[str, Any]]) -> list[tuple[str, bool]]:
        return [self.add(**dict(payload)) for payload in payloads]

    def commit(self) -> None:
        if self._pending:
            self._writer._store.append_many(self._pending)
            for fact in self._pending:
                self._writer._remember_fact(fact)
        self._pending = []
        self._staged = {}


def _revision_fields(latest: GroundFact | None) -> dict[str, Any]:
    if latest is None:
        return {"revision": 1, "supersedes_refs": ()}
    return {"revision": latest.revision + 1, "supersedes_refs": (_record_ref(latest),)}


def _record_ref(fact: GroundFact) -> str:
    return str(fact.to_record()["record_id"])


__all__ = ["CapabilityGroundWriter", "GroundFactBatch", "WriteReceipt"]
