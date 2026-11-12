"""Background runs of assist tasks for one project (docs/llm-assisted-tools-architecture.md
§3.15, 2026-11-11 update, and §6.3; docs/cross-sheet-completion-design.md §5.4).

A unit is one task on one scope (the project, one drawing, or a set of Ground candidates),
built from the current inputs. ``AssistBackground`` (``AssistServices.background``):

- ``status(unit)``: ``active`` while a job for its key is queued or running here;
  ``elsewhere`` while another process of the project runs it (its key lock is held:
  nothing is submitted meanwhile). Otherwise, by its last job on the same candidates
  (``basis``: the view and, for a task naming items, their fingerprints, so a job counts
  only for the fingerprints the overlay finds fresh): ``answered`` when that completed;
  when it spent requests and still ended
  partial or failed, ``answered`` (partial, proposals stored) or ``cooling`` (nothing
  stored) for ``FAILURE_COOLDOWN_S``, then ``new``; ``new`` at once when it was
  interrupted or failed before sending anything (switched off, no provider). Without
  such a job: ``answered`` when every candidate has a stored proposal or a settled answer
  (synchronous runs, journals lost, another process's run), else ``new``: drawings
  imported again with one note added or changed ask the unit again, and its unchanged
  requests come from the LLM cache without counting against any budget.
- ``answered(entry)`` / ``unsettled(entry)``: per candidate fingerprint, what the stored
  runs of a task settled, and what any run that sent requests asked without getting an
  answer (the whole reply of its batch was unusable, whether or not the rest of the run
  was): ``assist.resolve`` does not ask those again for ``FAILURE_COOLDOWN_S``, whatever
  set of candidates they come in, like a drawing unit whose run fell short.
- ``submit(unit)``: a job on the project's ``AssistJobs`` (``assist/jobs.jsonl``); a job
  already queued or running for the key is joined.
- ``run_unit(unit, budget)``: the run itself, on the services' shared runner; the
  proposals of completed and partial runs are stored in ``workspace/assist.jsonl``
  (``ProposalBook``) and nothing else is written. Jobs run it with
  ``AssistBudget.for_job``, ``assist.resolve`` without a background with its own window.
- ``prewarm()``: from a daemon thread, every enabled project and drawing task on every
  scope it has questions for, unless answered or running. Never raises; does nothing when
  assist is off.
- ``demand(task_id, drawing_id)``: the same for one drawing task on one drawing a
  deterministic tool met unread (``AssistOverlay.demand`` queues it, the services' own
  thread submits it): the tool returns its rules' result at once and the model's comes with
  a later call.

A job stops sending (cross-sheet design §5.4, "停止") when the table closes, when assist is
switched off for its task, or when its drawings are imported again; the switches and the
drawings are read at most every ``SWITCH_CHECK_S``, the project settings file is looked at
before every request. Every request of every job counts against the project budget,
``PROJECT_MAX_CALLS`` per drawings version (``ledger``), finished, running and earlier
processes' jobs together: once it is spent no job sends anything more, the job ends with
reason ``project_budget`` and the counts stay in ``assist/budget.jsonl``.

The drawings version is a digest of the drawings' ``cache_token``, which are file stamps
(the sheet folder's path, the size and modification time of its files), not contents:
compiling the drawings again with nothing changed, or moving the project folder, also
starts a new ledger and stops the drawing jobs running on the old stamps. The counts are
read when the job table opens; a second process on the same project counts only its own
requests from then on, so two processes can together send more than
``PROJECT_MAX_CALLS``. One bridge per project keeps that from happening (INT-0).

Units of a task's next run reuse the LLM cache, so a job interrupted by a restart costs
again only the requests that had not come back.

``JobStates`` (``AssistServices.overlay``) tells the overlay of deterministic tools whether
a unit's job is queued or running, here or in another process, and changes nothing.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cdm_ir.kernel.contracts import RecordScope, canonical_hash
from cdm_ir.llm.assist import (
    AssistBudget,
    AssistCallContext,
    AssistConfig,
    AssistOutcome,
    AssistRequestError,
    ItemState,
    JobControl,
    JobResult,
    JobsClosed,
    JobView,
    RegisteredTask,
    task_thinking,
)
from cdm_ir.llm.assist.budget import DEFAULT_TOOL_CONCURRENCY
from cdm_ir.llm.assist.jobs import (
    COMPLETED,
    FAILED,
    INTERRUPTED,
    PARTIAL,
    RUNNING,
    RUNNING_ELSEWHERE,
    key_status,
)

from .assist_support import (
    AssistBuild,
    GroundView,
    StoredProposal,
    candidates_basis,
    evidence_texts,
    expected_fingerprints,
    proposal_groups,
)

if TYPE_CHECKING:
    from .assist_support import AssistServices


logger = logging.getLogger(__name__)

ORIGIN_TOOL = "assist.resolve"
ORIGIN_PREWARM = "assist.prewarm"
ORIGIN_DEMAND = "assist.demand"  # a deterministic tool met an unread drawing (``AssistOverlay.demand``)
FAILURE_COOLDOWN_S = 1800.0  # a unit whose run failed or stopped short is not asked again sooner
PROJECT_MAX_CALLS = 40  # model requests of all jobs per drawings version (suggested value, §3.11)
PROJECT_BUDGET = "project_budget"
DRAWINGS_CHANGED = "drawings_changed"
SWITCH_CHECK_S = 1.0  # a running job reads the switches and the drawings at most this often
# Median seconds of one request, for the first ETA of a task without history: the
# LEVEL_BUDGETS measurements (closed choice ~98 s, read-through 115 s at max).
TYPICAL_CALL_S = {"off": 10.0, "low": 60.0, "high": 60.0, "max": 115.0}
SCOPED_KINDS = ("project", "drawing")


@dataclass(frozen=True, slots=True)
class AssistUnit:
    """One task on one scope, with the candidates built for it now."""

    entry: RegisteredTask
    kind: str  # project | drawing | facts
    candidates: Any
    basis: str
    drawing_id: str | None = None
    refs: tuple[str, ...] = ()  # facts: the Ground records asked about

    @property
    def task_id(self) -> str:
        return self.entry.task_id

    @property
    def level(self) -> str:
        return task_thinking(self.entry.task)

    @property
    def scope(self) -> dict[str, Any]:
        """The ``scope`` its proposals are stored with."""

        return {"kind": self.kind, "drawing_id": self.drawing_id} if self.drawing_id else {"kind": self.kind}

    @property
    def versions(self) -> dict[str, Any]:
        return {
            "prompt_version": self.entry.prompt_version,
            "rules_version": getattr(self.entry.task, "rules_version", None),
        }

    @property
    def key(self) -> str:
        """Its job key: task, prompt and rules version, scope and subjects (not the candidates)."""

        material = {"task": self.task_id, **self.versions, **self.scope, "refs": sorted(self.refs)}
        return f"{self.task_id}:{self.kind}:" + canonical_hash(material)[:24]


@dataclass(frozen=True, slots=True)
class UnitStatus:
    kind: str  # active | elsewhere | answered | cooling | new
    job: JobView | None = None


@dataclass(frozen=True, slots=True)
class JobStates:
    """Read-only states of a project's background jobs, for the overlay of deterministic
    tools. It holds the journal path and the table options, never a table (a deterministic
    tool reaches no model, docs/llm-assisted-tools-architecture.md §4.1): each read is a
    ``key_status`` of the unit's key, which looks at the process's table for the journal
    while one is open (the services' while they hold it), else at the key's lock only,
    and opens no table. Nothing is submitted or changed."""

    journal: Path | None
    options: Mapping[str, Any] = field(default_factory=dict)

    def running(self, entry: RegisteredTask, kind: str, drawing_id: str | None = None) -> dict[str, Any] | None:
        """The ``job`` block of the unit's job on ``kind`` / ``drawing_id`` while it is queued or
        running here, ``{"state": "running", "reason": "running_elsewhere"}`` while another
        process holds its key, else None (also without a journal: no job ever ran)."""

        if self.journal is None or not self.journal.is_file():
            return None
        job, elsewhere = key_status(self.journal, AssistUnit(entry, kind, None, "", drawing_id).key)
        if job is not None:
            return job.block()
        return {"state": RUNNING, "reason": RUNNING_ELSEWHERE} if elsewhere else None


@dataclass
class UnitRun:
    """What one run of a unit produced (a job's ``payload``)."""

    status: str
    reason: str | None = None
    outcome: AssistOutcome | None = None
    stored: tuple[StoredProposal, ...] = ()
    refused: int = 0
    evidence: Mapping[str, str] = field(default_factory=dict)
    calls: int = 0
    answered: dict[str, str] = field(default_factory=dict)
    unsettled: dict[str, str] = field(default_factory=dict)
    note: str | None = None


def drawings_version(entities: Any) -> str | None:
    """A digest of every drawing's ``cache_token``: changes when any drawing is imported
    again; None without sheets or tokens."""

    token_of = getattr(entities, "cache_token", None)
    if entities is None or not callable(token_of):
        return None
    tokens = tuple((drawing, token_of(drawing)) for drawing in entities.drawing_ids())
    if not tokens:
        return None
    return hashlib.sha256(repr(tokens).encode("utf-8")).hexdigest()[:24]


def job_state(run: UnitRun) -> str:
    if run.reason == "stopped":
        return INTERRUPTED
    if run.note and run.note.startswith("store_failed"):
        return FAILED
    if run.status == "completed":
        return COMPLETED
    return PARTIAL if run.status == "partial" else FAILED


def redacted(error: BaseException) -> str:
    from cdm_ir.vnext.credentials import redact

    return redact(f"{type(error).__name__}: {error}")[:200]


class AssistBackground:
    """The background side of one project's ``AssistServices`` (see the module docstring)."""

    def __init__(self, services: "AssistServices") -> None:
        self.services = services
        self._lock = threading.Lock()
        self._prewarming = False
        self._prewarm_again = False
        self._settled: tuple[Any, dict[str, str], dict[str, tuple[str, float | None]]] | None = None
        self._version: tuple[float, str | None] | None = None

    # -- units -----------------------------------------------------------------

    def unit(
        self,
        entry: RegisteredTask,
        kind: str,
        *,
        drawing_id: str | None = None,
        records: Sequence[Mapping[str, Any]] = (),
        entities: Any = None,
        ground: GroundView | None = None,
    ) -> AssistUnit | None:
        """The unit built from the current inputs, None when there is nothing to ask.
        Builder errors propagate (the caller reports them)."""

        services = self.services
        if ground is None:
            ground = GroundView(services.ground_index())
        build = AssistBuild(
            entry.task_id, kind, services.project_ref, drawing_id=drawing_id, records=tuple(records),
            entities=services.entities() if entities is None else entities, ground=ground,
        )
        candidates = services.build(entry, build)
        if not candidates:
            return None
        refs = tuple(str(record.get("record_id") or "") for record in records)
        return AssistUnit(entry, kind, candidates, candidates_basis(entry.task, candidates), drawing_id, refs)

    def status(self, unit: AssistUnit) -> UnitStatus:
        jobs = self.services.jobs
        last = jobs.latest(unit.key) if jobs is not None else None
        if last is not None and last.active:
            return UnitStatus("active", last)
        if last is not None and last.reason == RUNNING_ELSEWHERE:
            if jobs is not None and jobs.held_elsewhere(unit.key):
                return UnitStatus("elsewhere", last)
            # done there, or that process is gone: read as if no job of this table had run it
        elif last is not None and last.basis == unit.basis:
            if last.state == COMPLETED:
                return UnitStatus("answered", last)
            # a run that spent requests and still fell short cools off; one that spent none
            # (switched off, no provider) or was stopped is asked again at once
            if last.state != INTERRUPTED and last.calls > 0 and not self._cooled(last):
                return UnitStatus("answered" if last.stored else "cooling", last)
            return UnitStatus("new", last)
        if self.covered(unit):
            return UnitStatus("answered", None)
        return UnitStatus("new", last)

    def covered(self, unit: AssistUnit) -> bool:
        """Every candidate of ``unit`` has a live stored proposal or an answer a stored run
        settled (a unit whose task names no items: a proposal on its basis)."""

        stored = {item.fingerprint for item in self.stored(unit)}
        expected = set(expected_fingerprints(unit.entry.task, unit.candidates)) or {unit.basis}
        return bool(stored) and expected <= stored | set(self.answered(unit.entry))

    def _cooled(self, view: JobView) -> bool:
        if view.ended_ts is None:
            return True
        return self.services.wall_clock() - view.ended_ts >= FAILURE_COOLDOWN_S

    def stored(self, unit: AssistUnit, fingerprints: Iterable[str] | None = None) -> tuple[StoredProposal, ...]:
        """The live proposals made on this unit's candidates (or on ``fingerprints`` of them)."""

        entry = unit.entry
        wanted = set(fingerprints) if fingerprints is not None else set(
            expected_fingerprints(entry.task, unit.candidates)
        ) | {unit.basis}
        rules = getattr(entry.task, "rules_version", None)
        return tuple(
            stored for stored in self.services.proposals.live(entry.task_id)
            if stored.prompt_version == entry.prompt_version
            and stored.rules_version == rules
            and stored.fingerprint in wanted
            and str(stored.scope.get("kind") or "facts") == unit.kind
            and (unit.kind != "drawing" or stored.drawing_id == unit.drawing_id)
        )

    def answered(self, entry: RegisteredTask) -> dict[str, str]:
        """Fingerprint → item state, of every item a stored run of ``entry`` settled."""

        return self._settled_of(entry)[0]

    def unsettled(self, entry: RegisteredTask) -> dict[str, str]:
        """Fingerprint → reason, of the items a run of ``entry`` that sent requests asked in
        the last ``FAILURE_COOLDOWN_S`` without an answer (its batch's reply was unusable,
        however the run ended) and no stored run has settled since."""

        answered, asked = self._settled_of(entry)
        now = self.services.wall_clock()
        return {
            fingerprint: reason for fingerprint, (reason, ended) in asked.items()
            if fingerprint not in answered and ended is not None and now - ended < FAILURE_COOLDOWN_S
        }

    def _settled_of(self, entry: RegisteredTask) -> tuple[dict[str, str], dict[str, tuple[str, float | None]]]:
        jobs = self.services.jobs
        if jobs is None:
            return {}, {}
        rules = getattr(entry.task, "rules_version", None)
        token = (jobs.version, entry.task_id, entry.prompt_version, rules)
        cached = self._settled
        if cached is not None and cached[0] == token:
            return cached[1], cached[2]
        answered: dict[str, str] = {}
        asked: dict[str, tuple[str, float | None]] = {}
        for view in jobs.ended():
            if (
                view.task_id != entry.task_id
                or view.detail.get("prompt_version") != entry.prompt_version
                or view.detail.get("rules_version") != rules
            ):
                continue
            if view.stored:  # what a run settled counts once its proposals are stored
                answered.update({str(key): str(value) for key, value in view.answered.items()})
            if view.calls <= 0:
                continue
            for key, reason in view.unsettled.items():
                ended = view.ended_ts
                earlier = asked.get(str(key))
                if earlier is None or (ended or 0.0) >= (earlier[1] or 0.0):
                    asked[str(key)] = (str(reason), ended)
        self._settled = (token, answered, asked)
        return answered, asked

    # -- jobs ------------------------------------------------------------------

    def planned(self, unit: AssistUnit) -> int:
        """Requests a run of ``unit`` would send; ``AssistRequestError`` when it cannot be planned."""

        return len(self.services.runner(self.services.config()).preview(unit.entry.task, unit.candidates))

    def submit(
        self,
        unit: AssistUnit,
        *,
        origin: str = ORIGIN_TOOL,
        session_ref: str | None = None,
        planned: int | None = None,
    ) -> tuple[JobView, bool]:
        """``(job, joined)``; raises ``JobsClosed`` without a background and ``AssistRequestError``
        for candidates the task cannot plan."""

        jobs = self.services.jobs
        if jobs is None:
            raise JobsClosed("no background jobs in this process")
        if planned is None:
            planned = self.planned(unit)
        typical = TYPICAL_CALL_S.get(unit.level, TYPICAL_CALL_S["max"]) * math.ceil(
            max(1, planned) / DEFAULT_TOOL_CONCURRENCY
        )
        scope = {**unit.scope, **({"refs": list(unit.refs)} if unit.refs else {})}
        inputs = self._inputs_token(unit)
        return jobs.submit(
            unit.key, partial(self._work, unit, origin, session_ref, inputs),
            task_id=unit.task_id, scope=scope, origin=origin, total=planned, typical_s=typical, basis=unit.basis,
        )

    def _work(
        self, unit: AssistUnit, origin: str, session_ref: str | None, inputs: Any, control: JobControl,
    ) -> JobResult:
        """A job: the switches and the project budget as they are now, then ``run_unit`` with
        the job's budget (its stop signal and request hook, see the module docstring)."""

        services = self.services
        config = services.config()
        entry = unit.entry
        blocked = self._switched_off(entry, config)
        if blocked is not None:
            return JobResult(FAILED, blocked, basis=unit.basis, detail={**unit.versions, "status": "disabled"})
        charges = _ProjectCharges(control, self.ledger())
        if charges.spent() >= PROJECT_MAX_CALLS:
            return JobResult(
                FAILED, PROJECT_BUDGET, basis=unit.basis,
                detail={**unit.versions, "status": "budget_exhausted", **charges.detail()},
            )
        planned = len(services.runner(config).preview(entry.task, unit.candidates))
        stop = _JobStop(self, unit, control, inputs)
        budget = AssistBudget.for_job(unit.level, planned=planned, clock=services.clock, stop=stop, session=charges)
        context = AssistCallContext(
            project_ref=services.project_ref,
            session_ref=session_ref or "assist:background",
            action_id=control.job_id,
            capability_id=origin,
        )
        run = self.run_unit(unit, budget, context=context, config=config, progress=control.progress)
        if run.reason == "stopped" and run.status == "budget_exhausted":
            run.status = "timeout"  # the table closed before its first request: read as one closed later
        if stop.reason is not None:
            run.status = "timeout" if stop.reason == DRAWINGS_CHANGED else "disabled"
            run.reason = stop.reason
            return JobResult(
                INTERRUPTED, stop.reason, calls=run.calls, basis=unit.basis, unsettled=run.unsettled,
                detail={**unit.versions, "status": run.status}, payload=run,
            )
        if charges.refused:
            run.reason = PROJECT_BUDGET
        outcome = run.outcome
        detail: dict[str, Any] = {**unit.versions, "status": run.status}
        if outcome is not None:
            detail.update(
                counts={key: value for key, value in outcome.counts().items() if value},
                model=outcome.meta.get("model"),
                call_refs=list(outcome.meta.get("call_refs") or ())[:12],
                proposals=sum(len(stored.items) for stored in run.stored),
            )
        if charges.refused:
            detail.update(charges.detail())
        if run.note:
            detail["note"] = run.note
        return JobResult(
            job_state(run), run.reason, calls=run.calls, basis=unit.basis, answered=run.answered,
            unsettled=run.unsettled, detail=detail, payload=run,
        )

    # -- the stop rule and the project budget ---------------------------------

    def _switched_off(self, entry: RegisteredTask, config: AssistConfig | None = None) -> str | None:
        config = config or self.services.config()
        reason = config.disabled_reason(
            entry.task_id, enabled_by_default=entry.enabled_by_default,
            offline_provider=self.services.offline, needs_vision=entry.vision,
        )
        return None if reason is None else reason.value

    def stop_reason(self, unit: AssistUnit, inputs: Any) -> str | None:
        """Why a job of ``unit`` built on ``inputs`` (``_inputs_token``) must stop now, or None."""

        reason = self._switched_off(unit.entry)
        if reason is not None:
            return reason
        now = self._inputs_token(unit)
        if inputs is not None and now is not None and now != inputs:
            return DRAWINGS_CHANGED
        return None

    def ledger(self) -> str:
        """The project budget's ledger: the drawings as imported now. A new import starts a
        new one, and so does anything that changes their file stamps (see the module docstring)."""

        return "drawings:" + (self._drawings_version() or "none")

    def project_calls_left(self) -> int:
        """Requests the project budget still allows (``PROJECT_MAX_CALLS`` without a background)."""

        jobs = self.services.jobs
        if jobs is None:
            return PROJECT_MAX_CALLS
        return max(0, PROJECT_MAX_CALLS - jobs.charged(self.ledger()))

    def _drawings_version(self) -> str | None:
        now = time.monotonic()
        cached = self._version
        if cached is not None and 0 <= now - cached[0] < SWITCH_CHECK_S:
            return cached[1]
        try:
            version = drawings_version(self.services.entities())
        except Exception:  # noqa: BLE001 - unreadable sheets have no version
            version = None
        self._version = (now, version)
        return version

    def _inputs_token(self, unit: AssistUnit) -> Any:
        """What a re-import changes under ``unit``: its drawing's ``cache_token``, else the
        drawings version; None when unknown."""

        if unit.kind != "drawing" or not unit.drawing_id:
            return self._drawings_version()
        try:
            entities = self.services.entities()
            token_of = getattr(entities, "cache_token", None)
            return token_of(unit.drawing_id) if callable(token_of) else None
        except Exception:  # noqa: BLE001 - unreadable sheets: unknown
            return None

    def settings_stamp(self) -> Any:
        """The project settings file's stat, None without one."""

        path = self.services.reads.project_settings_path
        if path is None:
            return None
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size, stat.st_ino)

    def run_unit(
        self,
        unit: AssistUnit,
        budget: AssistBudget,
        *,
        context: AssistCallContext,
        config: AssistConfig | None = None,
        progress: Any = None,
    ) -> UnitRun:
        services = self.services
        config = config or services.config()
        entry = unit.entry
        try:
            outcome = services.runner(config).run(
                entry.task, unit.candidates, budget, context=context, config=config, progress=progress,
            )
        except AssistRequestError as error:
            return UnitRun("error", "task_error", note=redacted(error))
        # entries whose batch reply was unusable were asked, not answered, whether or not the
        # rest of the run was usable: they cool off on their own (``unsettled``)
        voided = {str(fingerprint) for fingerprint in outcome.meta.get("voided") or ()}
        reason_of = {item.fingerprint: item.drop_reason for item in outcome.items if item.fingerprint}
        run = UnitRun(
            str(outcome.status), outcome.meta.get("reason"), outcome=outcome,
            evidence=evidence_texts(unit.candidates), calls=int(outcome.meta.get("calls") or 0),
            answered={
                item.fingerprint: str(item.state) for item in outcome.items
                if item.fingerprint and item.state is not ItemState.NOT_ATTEMPTED and item.fingerprint not in voided
            },
            unsettled={fingerprint: str(reason_of.get(fingerprint) or "invalid_output") for fingerprint in voided},
        )
        groups, run.refused = proposal_groups(
            outcome,
            basis=unit.basis,
            scope=unit.scope,
            record_scope=RecordScope(
                project_ref=services.project_ref,
                drawing_ref=f"drawing:{unit.drawing_id}" if unit.drawing_id else None,
            ),
        )
        try:
            run.stored = services.proposals.write(groups)
        except Exception as error:  # noqa: BLE001 - verified, but not stored: the run says so
            run.note = "store_failed: " + redacted(error)
        return run

    # -- prewarm ---------------------------------------------------------------

    def prewarm(self) -> threading.Thread | None:
        """Starts ``prewarm_now`` on a daemon thread when assist is on (None otherwise)."""

        try:
            if not self._switched_on():
                return None
            thread = threading.Thread(target=self._prewarm_safely, name="assist-prewarm", daemon=True)
            thread.start()
            return thread
        except Exception:  # noqa: BLE001 - prewarming never fails its caller
            logger.warning("assist prewarm did not start for %s", self.services.project_ref, exc_info=True)
            return None

    def _switched_on(self) -> bool:
        config = self.services.config()
        return (
            config.assist_enabled and config.project_error is None and config.project.enabled is True
            and self.services.jobs is not None
        )

    def _prewarm_safely(self) -> None:
        try:
            self.prewarm_now()
        except Exception:  # noqa: BLE001 - prewarming never fails its caller
            logger.warning("assist prewarm failed for %s", self.services.project_ref, exc_info=True)

    def prewarm_now(self) -> list[JobView]:
        """Submits every unit still to ask (see the module docstring); the jobs submitted.
        A call while another runs makes that one go round again instead."""

        with self._lock:
            if self._prewarming:
                self._prewarm_again = True
                return []
            self._prewarming = True
        submitted: list[JobView] = []
        try:
            while True:
                with self._lock:
                    self._prewarm_again = False
                submitted.extend(self._prewarm_once())
                with self._lock:
                    if not self._prewarm_again:
                        return submitted
        finally:
            with self._lock:
                self._prewarming = False

    def _prewarm_once(self) -> list[JobView]:
        if not self._switched_on():
            return []
        services = self.services
        config = services.config()
        registry = services.registry()
        try:
            entities = services.entities()
        except Exception:  # noqa: BLE001 - without sheets only the project tasks are prewarmed
            logger.warning("assist prewarm without sheets for %s", services.project_ref, exc_info=True)
            entities = None
        try:
            ground = GroundView(services.ground_index())
        except Exception:  # noqa: BLE001 - builders that need Ground fail their own unit
            logger.warning("assist prewarm without a Ground index for %s", services.project_ref, exc_info=True)
            ground = GroundView(None)
        submitted: list[JobView] = []
        for task_id in registry.task_ids():
            entry = registry.find(task_id)
            if entry is None or entry.scope not in SCOPED_KINDS or entry.vision or config.disabled_reason(
                entry.task_id, enabled_by_default=entry.enabled_by_default,
                offline_provider=services.offline, needs_vision=False,
            ) is not None:
                continue
            if entry.scope == "drawing" and entities is None:
                continue
            drawings = [None] if entry.scope == "project" else list(entities.drawing_ids())
            for drawing in drawings:
                try:
                    unit = self.unit(entry, entry.scope, drawing_id=drawing, entities=entities, ground=ground)
                    if unit is None or self.status(unit).kind != "new":
                        continue
                    if self.project_calls_left() <= 0:
                        logger.info(
                            "assist prewarm stopped for %s: the project budget of %d model requests is spent",
                            services.project_ref, PROJECT_MAX_CALLS,
                        )
                        return submitted
                    view, joined = self.submit(unit, origin=ORIGIN_PREWARM)
                except JobsClosed:
                    return submitted
                except Exception:  # noqa: BLE001 - one unit that cannot be built or planned is skipped
                    logger.warning("assist prewarm skipped %s %s", entry.task_id, drawing or "", exc_info=True)
                    continue
                if not joined:
                    submitted.append(view)
        return submitted

    # -- on demand -------------------------------------------------------------

    def demand(self, task_id: str, drawing_id: str) -> dict[str, Any]:
        """Submits the drawing task ``task_id`` on ``drawing_id`` that a deterministic tool met
        unread (``AssistServices.demands``): the prewarm's unit, status rule and project budget,
        origin ``assist.demand``. Says what happened as ``{"state", "job"?, "reason"?}``."""

        if not self._switched_on():
            return {"state": "disabled"}
        entry = self.services.registry().find(task_id)
        if entry is None or entry.scope != "drawing":
            return {"state": "not_applicable"}
        off = self._switched_off(entry)
        if off is not None:
            return {"state": "disabled", "reason": off}
        unit = self.unit(entry, "drawing", drawing_id=drawing_id)
        if unit is None:
            return {"state": "not_applicable"}
        status = self.status(unit)
        if status.kind in ("active", "elsewhere"):
            return {"state": "running", "job": status.job.block() if status.job is not None else None}
        if status.kind in ("answered", "cooling"):
            return {"state": status.kind, "reason": status.job.reason if status.job is not None else None}
        if self.project_calls_left() <= 0:
            return {"state": "budget_exhausted", "reason": PROJECT_BUDGET}
        view, _joined = self.submit(unit, origin=ORIGIN_DEMAND)
        return {"state": "running" if view.state == RUNNING else "queued", "job": view.block()}


class _JobStop:
    """A job's stop signal (``AssistBudget.stop``): its table closing, or ``stop_reason``.
    The project settings file is stat'ed on every poll, so switching the project off there
    stops the job before its next request; the full check runs then, at the first poll
    and at most every ``SWITCH_CHECK_S`` after. ``reason``: why it stopped (None: the
    table closed, or it runs on)."""

    def __init__(self, background: AssistBackground, unit: AssistUnit, control: JobControl, inputs: Any) -> None:
        self.reason: str | None = None
        self._background = background
        self._unit = unit
        self._control = control
        self._inputs = inputs
        self._settings = background.settings_stamp()
        self._next = 0.0

    def __call__(self) -> bool:
        if self.reason is not None or self._control.stopped():
            return True
        now = time.monotonic()
        settings = self._background.settings_stamp()
        if now < self._next and settings == self._settings:
            return False
        self._next, self._settings = now + SWITCH_CHECK_S, settings
        self.reason = self._background.stop_reason(self._unit, self._inputs)
        return self.reason is not None


class _ProjectCharges:
    """A job budget's request hook (``SessionQuotaHook``): each request is counted against
    the project budget when admitted, and none is admitted once ``PROJECT_MAX_CALLS`` are
    counted on ``ledger``. Seconds are not limited."""

    def __init__(self, control: JobControl, ledger: str) -> None:
        self.ledger = ledger
        self.refused = False
        self._control = control

    def spent(self) -> int:
        return self._control.charged(self.ledger)

    def detail(self) -> dict[str, Any]:
        return {"project_calls": self.spent(), "project_limit": PROJECT_MAX_CALLS}

    def admit_request(self) -> bool:
        if self.spent() < PROJECT_MAX_CALLS:
            return True
        self.refused = True
        return False

    def remaining_seconds(self) -> float | None:
        return None

    def reserve(self, seconds: float, *, min_seconds: float = 0.0) -> float | None:
        if self._control.charge(self.ledger, PROJECT_MAX_CALLS):
            return float(seconds)
        self.refused = True
        return None

    def settle(self, granted: float, used: float) -> None:
        """A request counts once admitted, whatever it used."""

    def charge(self, seconds: float) -> None:
        """Seconds are not limited."""


__all__ = [
    "AssistBackground",
    "AssistUnit",
    "DRAWINGS_CHANGED",
    "FAILURE_COOLDOWN_S",
    "JobStates",
    "ORIGIN_PREWARM",
    "ORIGIN_TOOL",
    "PROJECT_BUDGET",
    "PROJECT_MAX_CALLS",
    "SWITCH_CHECK_S",
    "TYPICAL_CALL_S",
    "UnitRun",
    "UnitStatus",
    "drawings_version",
    "job_state",
]
