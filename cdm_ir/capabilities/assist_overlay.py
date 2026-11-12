"""Read-only overlay of stored assist proposals for deterministic tools
(docs/llm-assisted-tools-architecture.md §3.8, §6.4).

``AssistOverlay.read(task_id, scope)`` (the ``AssistOverlayReader`` protocol of the
column and slab tools) and ``read(subject_refs=…)`` return the verified items of the
live proposals, one mapping per item: the item's payload plus ``assist_ref`` (the
proposal record id), ``task_id``, ``subject_ref``, ``provenance="llm_assisted"``,
``dedup_key`` and ``evidence_refs`` (and ``drawing_id`` for drawing runs). It never
calls a model and never writes. ``job(task_id, scope)`` tells whether the task's
background job on that scope is queued or running (``assist_background.JobStates``; its
probe of another process's key lock may leave the key's empty lock file behind).
``demand(task_id, scope)`` asks for a drawing task not read yet on that drawing: it queues
the request for the services' own thread (``AssistDemands``) and returns at once.

An item is shown only when

- the project and its task are switched on (``enabled`` is False when the project is off,
  ``task_enabled(task_id)`` when the task is);
- its record has the task's current prompt and rules version;
- the task's builder, run on the current inputs, still asks for its fingerprint (or,
  for items keyed on the candidates, builds the same candidates): a revised drawing
  hides the proposals made on the old one, and so does a newer revision of the
  Ground fact a proposal is about;
- no item before it had the same ``dedup_key``.

Runs that ended in anything but completed or partial stored nothing, so they show
nothing here. ``value_span`` is turned into UTF-16 code units (``utf16_span``) of the
text of ``value_ref`` for a JavaScript overlay, and dropped when that text changed.
A builder that fails hides its task's items and is listed in ``errors``.
"""

from __future__ import annotations

import queue
import threading
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from cdm_ir.llm.assist import RegisteredTask, utf16_span
from cdm_ir.llm.assist.contract import sha256_ref

from .assist_support import (
    PROVENANCE,
    AssistBuild,
    AssistReads,
    GroundView,
    StoredProposal,
    candidates_basis,
    evidence_texts,
    expected_fingerprints,
)


class AssistDemands:
    """Drawings deterministic tools asked to be read, one ``(task_id, drawing_id)`` each, for the
    services' own thread (``AssistServices.demands``) to submit, and the last answer per key. It
    holds no services, jobs or provider: an overlay holding it still reaches no model."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._changed = threading.Condition()
        self._pending: set[tuple[str, str]] = set()
        self._answers: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}

    def ask(self, task_id: str, drawing_id: str, *, wait_s: float = 0.0) -> dict[str, Any] | None:
        """Queues the key unless queued already; the answer given after it, when one comes
        within ``wait_s``, else the last one (None before any)."""

        key = (task_id, drawing_id)
        with self._changed:
            seen = self._answers.get(key, (0, {}))[0]
            if key not in self._pending:
                self._pending.add(key)
                self._queue.put(key)
            if wait_s > 0:
                self._changed.wait_for(lambda: self._answers.get(key, (0, {}))[0] > seen, timeout=wait_s)
            found = self._answers.get(key)
        return dict(found[1]) if found else None

    def take(self, timeout: float) -> tuple[str, str] | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def settle(self, key: tuple[str, str], answer: Mapping[str, Any]) -> None:
        with self._changed:
            self._pending.discard(key)
            self._answers[key] = (self._answers.get(key, (0, {}))[0] + 1, dict(answer))
            self._changed.notify_all()

    def close(self) -> None:
        self._queue.put(None)


class AssistOverlay:
    def __init__(self, reads: AssistReads, *, index: Any = None, jobs: Any = None, demands: AssistDemands | None = None) -> None:
        self._reads = reads
        self._index = index
        self._jobs = jobs  # assist_background.JobStates: job states, never the table
        self._demands = demands
        self.errors: list[str] = []

    @property
    def enabled(self) -> bool:
        config = self._reads.config()
        return config.assist_enabled and config.project_error is None and config.project.enabled is True

    def read(
        self,
        task_id: str | None = None,
        scope: Mapping[str, Any] | None = None,
        *,
        subject_refs: Iterable[str] | None = None,
    ) -> tuple[dict[str, Any], ...]:
        if task_id is None and subject_refs is None:
            raise ValueError("AssistOverlay.read needs a task_id or subject_refs")
        scope = dict(scope or {})
        project = scope.get("project_ref")
        if (project and project != self._reads.project_ref) or not self.enabled:
            return ()
        subjects = None if subject_refs is None else {str(ref) for ref in subject_refs}
        drawing = self._drawing(scope.get("drawing_id"))
        config = self._reads.config()
        rows: list[dict[str, Any]] = []
        seen: set[Any] = set()
        for name in [task_id] if task_id is not None else self._reads.registry().task_ids():
            entry = self._entry(name, config)
            if entry is None:
                continue
            records = [
                stored for stored in self._reads.proposals.live(entry.task_id)
                if stored.prompt_version == entry.prompt_version
                and stored.rules_version == getattr(entry.task, "rules_version", None)
                and (drawing is None or stored.drawing_id in (None, drawing))
                and (subjects is None or any(_subject(stored, item) in subjects for item in stored.items))
            ]
            for stored, texts in self._fresh(entry, records):
                for position, item in enumerate(stored.items):
                    if subjects is not None and _subject(stored, item) not in subjects:
                        continue
                    key = item.get("dedup_key") or (stored.record_id, position)
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(_row(stored, item, texts))
        return tuple(rows)

    def job(self, task_id: str, scope: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        """The ``job`` block of the task's background job on ``scope`` (the project, or the
        drawing ``drawing_id`` names) while it is queued or running, in ``assist.resolve``'s
        shape (``{"state": "running", "reason": "running_elsewhere"}`` while another process
        runs it); None otherwise, for a task that is off and without job states."""

        if self._jobs is None:
            return None
        scope = dict(scope or {})
        project = scope.get("project_ref")
        if (project and project != self._reads.project_ref) or not self.enabled:
            return None
        entry = self._entry(task_id, self._reads.config())
        if entry is None or entry.scope not in ("project", "drawing"):
            return None
        drawing = self._drawing(scope.get("drawing_id")) if entry.scope == "drawing" else None
        if entry.scope == "drawing" and drawing is None:
            return None
        try:
            return self._jobs.running(entry, entry.scope, drawing)
        except Exception as error:  # noqa: BLE001 - an overlay never fails the deterministic result
            self.errors.append(f"{entry.task_id} job: {type(error).__name__}: {error}"[:200])
            return None

    def demand(self, task_id: str, scope: Mapping[str, Any] | None = None, *, wait_s: float = 0.0) -> dict[str, Any] | None:
        """Asks the background to read the drawing ``scope`` names for the drawing task
        ``task_id`` (``AssistDemands``); never waits for the model. The answer as far as it is
        known within ``wait_s`` (``{"state": queued | running | answered | cooling |
        not_applicable | disabled | budget_exhausted | not_run, "job"?, "reason"?}``), None
        without a background or for a task that is off or not a drawing task."""

        if self._demands is None:
            return None
        scope = dict(scope or {})
        project = scope.get("project_ref")
        if (project and project != self._reads.project_ref) or not self.enabled:
            return None
        entry = self._entry(task_id, self._reads.config())
        drawing = self._drawing(scope.get("drawing_id"))
        if entry is None or entry.scope != "drawing" or drawing is None:
            return None
        return self._demands.ask(entry.task_id, drawing, wait_s=wait_s) or {"state": "queued"}

    def task_enabled(self, task_id: str) -> bool:
        """Whether the project runs ``task_id`` at all: the project is on and the task is
        registered and switched on (its ``tasks`` setting, else its default), whatever the
        provider. A task that is off has no items here and no job; deterministic tools read
        it ``disabled`` and point nowhere."""

        return self._entry(task_id, self._reads.config()) is not None

    def _entry(self, task_id: str, config: Any) -> RegisteredTask | None:
        """The registered task when ``config`` lets it run, the provider aside (``disabled_reason``
        checks the switches ``enabled`` does first)."""

        entry = self._reads.registry().find(task_id)
        if entry is None or config.disabled_reason(
            entry.task_id, enabled_by_default=entry.enabled_by_default, offline_provider=True, needs_vision=entry.vision,
        ) is not None:
            return None
        return entry

    def _drawing(self, token: Any) -> str | None:
        if not isinstance(token, str) or not token.strip():
            return None
        entities = self._reads.entities()
        resolve = getattr(entities, "resolve_drawing_id", None)
        return (resolve(token) if callable(resolve) else None) or token

    def _fresh(
        self, entry: RegisteredTask, records: list[StoredProposal],
    ) -> Iterator[tuple[StoredProposal, Mapping[str, str]]]:
        """The records whose case the current candidates still ask for, with their evidence texts."""

        groups: OrderedDict[tuple[str, str | None], list[StoredProposal]] = OrderedDict()
        for stored in records:
            kind = str(stored.scope.get("kind") or "facts")
            which = stored.drawing_id if kind == "drawing" else None if kind == "project" else stored.subject_ref
            groups.setdefault((kind, which), []).append(stored)
        for (kind, which), members in groups.items():
            build = self._build_for(entry, kind, which)
            if build is None:
                continue
            try:
                candidates = self._reads.build(entry, build)
                if not candidates:
                    continue
                fingerprints = expected_fingerprints(entry.task, candidates)
                basis = candidates_basis(entry.task, candidates)
            except Exception as error:  # noqa: BLE001 - an overlay never fails the deterministic result
                self.errors.append(f"{entry.task_id}: {type(error).__name__}: {error}"[:200])
                continue
            texts = evidence_texts(candidates)
            for stored in members:
                if stored.fingerprint in fingerprints or stored.fingerprint == basis:
                    yield stored, texts

    def _build_for(self, entry: RegisteredTask, kind: str, which: str | None) -> AssistBuild | None:
        index = self._index if self._index is not None else self._reads.ground_index()
        ground = GroundView(index)
        entities = self._reads.entities()
        project_ref = self._reads.project_ref
        if kind == "drawing":
            if entities is None or not which:
                return None
            return AssistBuild(entry.task_id, "drawing", project_ref, drawing_id=which, entities=entities, ground=ground)
        if kind == "project":
            return AssistBuild(entry.task_id, "project", project_ref, entities=entities, ground=ground)
        record = ground.get(which or "")
        if record is None or not ground.is_latest(record):
            return None
        return AssistBuild(entry.task_id, "facts", project_ref, records=(record,), entities=entities, ground=ground)


def _subject(stored: StoredProposal, item: Mapping[str, Any]) -> str:
    return str(item.get("subject_ref") or stored.subject_ref)


def _row(stored: StoredProposal, item: Mapping[str, Any], texts: Mapping[str, str]) -> dict[str, Any]:
    payload = dict(item.get("payload") or {})
    row = {
        **payload,
        "assist_ref": stored.record_id,
        "task_id": stored.task_id,
        "subject_ref": _subject(stored, item),
        "provenance": PROVENANCE,
        "dedup_key": item.get("dedup_key"),
        "evidence_refs": list(item.get("evidence_refs") or ()),
    }
    if stored.drawing_id and not row.get("drawing_id"):
        row["drawing_id"] = stored.drawing_id
    span = payload.get("value_span")
    if span is not None:
        text = texts.get(str(payload.get("value_ref") or ""))
        valid = (
            isinstance(span, (list, tuple)) and len(span) == 2
            and all(isinstance(part, int) and not isinstance(part, bool) for part in span)
        )
        if valid and text is not None and sha256_ref(text) == payload.get("value_ref_sha256"):
            row["value_span"] = list(utf16_span(text, span[0], span[1]))
        else:
            row.pop("value_span")
    return row


__all__ = ["AssistDemands", "AssistOverlay"]
