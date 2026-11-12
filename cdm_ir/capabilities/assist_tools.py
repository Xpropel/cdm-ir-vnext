"""``assist.resolve``: the one capability that calls a model (docs/llm-assisted-tools-architecture.md
§6.3, §3.15 2026-11-11 update).

Input, exactly one form:

- ``{fact_refs: [≤24]}``: Ground candidates. Each goes to the task whose ``routes`` hold
  its extractor id; a ref no task takes is reported, not guessed at.
- ``{task, drawing_ids?}``: a task run by scope, from the closed set of registered tasks
  with ``scope`` "project" or "drawing". A drawing task takes 1 to 5 drawings
  (``drawing_ids``, required); a project task takes none.

Read or submit. Model requests at ``max`` take minutes, so they run in background jobs
(``assist_background``). Per unit (the project, a drawing, the candidates still to ask):
proposals stored for the same candidates are returned at once; a unit being worked on is
waited for; any other is submitted as a job, at most ``MAX_MODEL_CALLS`` planned requests
of new jobs per call (the drawings left are named, with a hint to call again), and none
once the project budget is spent (``budget_exhausted``, ``project_budget``). The call
then waits for its jobs within its run window (75 % of the 60 s timeout, and at most
``SESSION_MAX_WAIT_S`` per session in all). Jobs not done by then are reported in
``data.assist`` as ``status="running"`` with a ``job`` block (state, progress, ``eta_s``)
and ``poll_after_s``: call again with the same arguments after that long; meanwhile go on
with other work. ``poll_after_s`` is present exactly when the same call should be made
again (jobs running, or drawings left), so the bridge does not count that call as a
repeat; never once the session may wait no more (its waiting seconds or its calls
spent): the jobs go on, their proposals reach the extractors through the overlay, and
the hint says not to call again, so polling cannot go on unbounded. A unit another
process of the project is asking (``running_elsewhere``) reads as running too and is
waited for the same way, until that process lets go of it; it is not submitted here
meanwhile, so polling it starts nothing and costs the session no call.

Without a background (closed, or services built with ``background=False``) the call runs
what fits its window itself, the old way: only tasks at ``off`` fit, the others are
``unavailable`` (``budget_too_small_for_level``).

Verified proposals are stored in ``workspace/assist.jsonl`` (``assist_support``) and
returned with their evidence. Switched off, without a provider or over the session quota:
``empty`` with a recovery hint (go on with the deterministic results, do not retry).
Never writes Ground.

X7 adds a ``{gap_ids}`` form (one more input property and one more entry of ``_FORMS``).
"""

from __future__ import annotations

import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cdm_ir.llm.assist import (
    AssistBudget,
    AssistCallContext,
    AssistJobs,
    AssistOutcome,
    AssistRequestError,
    JobsClosed,
    JobView,
    RegisteredTask,
    level_budget,
    task_thinking,
)
from cdm_ir.llm.assist.budget import INTERNAL_DEADLINE_FRACTION, BudgetTracker
from cdm_ir.llm.assist.jobs import RUNNING_ELSEWHERE

from .assist_background import DRAWINGS_CHANGED, ORIGIN_TOOL, PROJECT_BUDGET, PROJECT_MAX_CALLS, AssistUnit, UnitRun
from .assist_support import (
    PROVENANCE,
    AssistServices,
    GroundView,
    StoredProposal,
    evidence_texts,
    extractor_id_of,
)
from .drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    MISSING_HINT,
    MISSING_MESSAGE,
    TOO_MANY_HINT,
    drawing_ids_property,
    too_many_message,
)
from .envelope import envelope_output_schema, host_rendered_bytes, wrap_empty, wrap_error, wrap_ok, wrap_truncated
from .models import SCOPE_FIELDS, CapabilitySpec
from .paging import INLINE_BUDGET, page_policy


ASSIST_RESOLVE_ID = "assist.resolve"
ASSIST_RESOLVE_VERSION = "1.1.0"
ASSIST_RESOLVE_TIMEOUT_S = 60
MAX_FACT_REFS = 24
MAX_MODEL_CALLS = 8
MAX_PROPOSALS_RETURNED = 60
MAX_EVIDENCE_PER_PROPOSAL = 6
EVIDENCE_TEXT_MAX = 160
PENDING_LISTED = 20
POLL_MIN_S = 15
POLL_MAX_S = 300
ELSEWHERE_CHECK_S = 0.5  # a call waiting on another process's unit looks at its lock this often
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings
TASK_ID_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
SCOPED_TASKS = ("project", "drawing")

STOP = "继续使用确定性结果，不要重试。"
ASSIST_RESOLVE_TITLE = "模型辅助判读"
_SWITCH_TEXTS = {
    "real_llm_disabled": "真实模型调用未开启",
    "assist_off": "模型辅助总开关未开启",
    "config_missing": "缺少模型辅助配置，模型辅助未开启",
    "project_disabled": "本项目未开启模型辅助",
    "project_settings_invalid": "本项目的模型辅助设置无法读取，按未开启处理",
    "task_disabled": "这项辅助任务未开启",
    "vision_disabled": "图片类模型辅助未开启",
}
SWITCH_REASONS = frozenset(_SWITCH_TEXTS)
PROVIDER_REASONS = frozenset({
    "no_provider", "provider_not_ready", "provider_error", "rate_limited", "server_error",
    "concurrency_limit", "vision_model_not_allowed", "vision_self_check_failed",
})
# Synchronous runs after which the next drawing would fail the same way.
_STOPS_THE_LOOP = frozenset({"disabled", "unavailable", "budget_exhausted", "timeout"})
# Drawings left for these reasons are worth the same call again at once.
_CONTINUED = frozenset({"max_calls", "deadline"})
_SUBJECT_STATES = {"accepted": "proposed", "unverifiable_transcription": "unverifiable"}

ASSIST_RESOLVE_PURPOSE = (
    "模型辅助判读：对确定性工具没解出的候选（fact_refs，至多 24 个）或按范围运行的辅助任务"
    "（task；按图运行的 task 必须给 drawing_ids，1～5 张）取模型判读；已判读过的直接返回已存结果，没判读过的提交后台任务，"
    "没跑完时返回 running，稍后用同样的参数再调；只返回代码逐字核对过的提案和证据，存入工作区，"
    "不是图纸事实；辅助未开启或额度用完时返回 empty"
)

ASSIST_RESOLVE_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "fact_refs": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 200},
            "minItems": 1,
            "maxItems": MAX_FACT_REFS,
            "description": "要判读的 Ground 候选引用，至多 24 个，抄自工具返回值；与 task 二选一",
        },
        "task": {
            "type": "string",
            "pattern": TASK_ID_PATTERN,
            "maxLength": 64,
            "description": "按范围运行的辅助任务名，只用工具提示或报错里给出的名字；与 fact_refs 二选一",
        },
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"按图运行的 task 必填，1～{DRAWING_IDS_MAX} 张：只处理这几张图（写 ui.catalog.sheets 的 drawing_id，标题栏图号也认）；"
            "按项目运行的 task 和 fact_refs 不给"
        ),
    },
}

_OBJECTS = {"type": "array", "items": {"type": "object"}}
ASSIST_RESOLVE_OUTPUT_SCHEMA = envelope_output_schema({
    "assist": {"type": "object"},
    "proposals": _OBJECTS,
    "subjects": _OBJECTS,
    "runs": _OBJECTS,
    "pending": {"type": "object"},
    "recovery_hint": {"type": "string"},
})


def assist_resolve_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=ASSIST_RESOLVE_ID,
        version=ASSIST_RESOLVE_VERSION,
        category="workspace",
        discipline="common",
        purpose=ASSIST_RESOLVE_PURPOSE,
        input_schema=ASSIST_RESOLVE_INPUT_SCHEMA,
        output_schema=ASSIST_RESOLVE_OUTPUT_SCHEMA,
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("GroundFact", "catalog_source"),
        emits=("Claim", "PropertyHypothesis"),
        read_only=False,
        deterministic=False,
        idempotent=False,
        concurrency_safe=False,
        risk="medium",
        timeout_seconds=ASSIST_RESOLVE_TIMEOUT_S,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=(
            "invalid_args", "not_found", "assist_off", "session_quota", "project_budget",
            "budget_too_small_for_level", "provider_unavailable", "timeout",
        ),
        evidence_requirements=("permission_header", "scope", "closed_evidence_refs"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(MAX_PROPOSALS_RETURNED),
    )


def specs() -> tuple[CapabilitySpec, ...]:
    return (assist_resolve_spec(),)


def executors(assist: AssistServices | None = None) -> dict[str, Callable[..., Any]]:
    return {ASSIST_RESOLVE_ID: AssistResolveExecutor(assist)}


# --------------------------------------------------------------------------- arguments


class InvalidRequest(ValueError):
    def __init__(self, message: str, hint: str = "fact_refs 与 task 二选一；drawing_ids 只和按图运行的 task 一起用。") -> None:
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True, slots=True)
class ResolveArgs:
    form: str  # facts | task (X7: gaps)
    fact_refs: tuple[str, ...] = ()
    task: str | None = None
    drawing_ids: tuple[str, ...] = ()

    def as_arguments(self) -> dict[str, Any]:
        if self.form == "facts":
            return {"fact_refs": list(self.fact_refs)}
        return {"task": self.task, **({DRAWING_IDS_FIELD: list(self.drawing_ids)} if self.drawing_ids else {})}


def parse_request(parameters: Any) -> ResolveArgs:
    if not isinstance(parameters, Mapping):
        raise InvalidRequest("参数必须是对象")
    unknown = sorted(set(parameters) - set(ASSIST_RESOLVE_INPUT_SCHEMA["properties"]))
    if unknown:
        raise InvalidRequest(f"未知参数 {unknown}")
    refs, task, drawings = parameters.get("fact_refs"), parameters.get("task"), parameters.get(DRAWING_IDS_FIELD)
    if (refs is None) == (task is None):
        raise InvalidRequest("fact_refs 与 task 必须且只能给一个")
    if refs is not None:
        if drawings is not None:
            raise InvalidRequest("drawing_ids 只和按图运行的 task 一起用；fact_refs 已经指明了候选所在的图")
        if not isinstance(refs, list) or not refs or not all(isinstance(ref, str) and ref.strip() for ref in refs):
            raise InvalidRequest("fact_refs 必须是非空的引用列表")
        unique = tuple(dict.fromkeys(ref.strip() for ref in refs))
        if len(unique) > MAX_FACT_REFS:
            raise InvalidRequest(f"fact_refs 至多 {MAX_FACT_REFS} 个", hint="分批调用，每次至多 24 个。")
        return ResolveArgs("facts", fact_refs=unique)
    if not isinstance(task, str) or not re.fullmatch(TASK_ID_PATTERN, task):
        raise InvalidRequest("task 必须是辅助任务名，如 structure.slab_note_clause")
    if drawings is not None and (
        not isinstance(drawings, list) or not all(isinstance(item, str) and item.strip() for item in drawings)
    ):
        raise InvalidRequest("drawing_ids 必须是图号字符串数组，如 [\"582E3\"] 或 [\"10/33\"]", hint=MISSING_HINT)
    named = tuple(dict.fromkeys(item.strip() for item in drawings or ()))
    if len(named) > DRAWING_IDS_MAX:
        raise InvalidRequest(too_many_message(len(named)), hint=TOO_MANY_HINT)
    return ResolveArgs("task", task=task, drawing_ids=named)


# --------------------------------------------------------------------------- one call


@dataclass
class _Run:
    """One unit of this call: answered before, run now, or still running in a job."""

    task_id: str
    status: str
    reason: str | None = None
    drawing_id: str | None = None
    outcome: AssistOutcome | None = None
    stored: tuple[StoredProposal, ...] = ()
    evidence: Mapping[str, str] = field(default_factory=dict)
    calls: int = 0
    note: str | None = None
    job: JobView | None = None

    def row(self) -> dict[str, Any]:
        row: dict[str, Any] = {"task": self.task_id, "status": self.status}
        if self.drawing_id:
            row["drawing_id"] = self.drawing_id
        if self.reason:
            row["reason"] = self.reason
        if self.outcome is not None:
            row["counts"] = {key: value for key, value in self.outcome.counts().items() if value}
            row["model_calls"] = self.calls
        if self.stored:
            row["proposals"] = sum(len(stored.items) for stored in self.stored)
        job = self.job_block() if self.status == "running" else None
        if job is not None:
            row["job"] = job
        if self.note:
            row["note"] = self.note
        return row

    def job_block(self) -> dict[str, Any] | None:
        if self.job is not None:
            return self.job.block()
        if self.reason == RUNNING_ELSEWHERE:  # that process's job: its lock is all this one sees
            return {"state": "running", "reason": RUNNING_ELSEWHERE}
        return None

    def take(self, other: "_Run") -> None:
        for name in ("status", "reason", "outcome", "stored", "evidence", "calls", "note", "job"):
            setattr(self, name, getattr(other, name))


class AssistResolveExecutor:
    """``assist.resolve``; ``assist`` is the project's ``AssistServices`` (None: not wired)."""

    capability_id = ASSIST_RESOLVE_ID
    enabled = True

    def __init__(self, assist: AssistServices | None = None) -> None:
        self.assist = assist

    def __call__(self, parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        try:
            args = parse_request(parameters)
        except InvalidRequest as error:
            return _refused("invalid_args", str(error), error.hint)
        if self.assist is None:
            hint = "本项目未接入模型辅助；" + STOP
            return wrap_empty(
                ASSIST_RESOLVE_ID, "模型辅助未接入，未运行。",
                {"assist": {"status": "unavailable", "reason": "assist_not_wired"}},
                next_hints=[], recovery_hint=hint,
            )
        return _Call(self.assist, args, context).respond()


class _Call:
    def __init__(self, services: AssistServices, args: ResolveArgs, context: Any) -> None:
        self.services = services
        self.args = args
        self.started = services.clock()
        self.config = services.config()
        self.registry = services.registry()
        action = getattr(context, "action", None)
        self.session_ref = str(
            getattr(context, "session_ref", None) or getattr(action, "session_ref", None) or "session:anonymous"
        )
        self.call_context = AssistCallContext(
            project_ref=services.project_ref,
            session_ref=self.session_ref,
            action_id=getattr(action, "action_id", None),
            capability_id=ASSIST_RESOLVE_ID,
        )
        index = getattr(context, "index", None)
        self.ground = GroundView(index if index is not None else services.ground_index())
        self.jobs = services.jobs  # kept: a table closed during the call still reports its jobs
        self.background = self.jobs is not None
        self.bg = services.background
        self.quota = services.session_waits(self.session_ref)
        self.calls_left = MAX_MODEL_CALLS  # planned requests of new jobs (or requests run here)
        self.submitted = False
        self.runs: list[_Run] = []
        self.watched: list[tuple[_Run, AssistUnit]] = []
        self.subjects: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.subject_runs: list[tuple[_Run, list[str]]] = []
        self.pending: list[str] = []
        self.pending_reason: str | None = None
        self.warnings: list[str] = []
        self._admitted: bool | None = None
        self._can_wait: bool | None = None
        self._entities: Any = None
        self._entities_read = False

    # -- shared steps --------------------------------------------------------

    def respond(self) -> dict[str, Any]:
        return _FORMS[self.args.form](self)

    def remaining(self) -> float:
        window = ASSIST_RESOLVE_TIMEOUT_S * INTERNAL_DEADLINE_FRACTION
        return self.started + window - self.services.clock()

    def budget(self, max_calls: int, quota: Any = None) -> AssistBudget:
        return AssistBudget.for_tool(
            ASSIST_RESOLVE_TIMEOUT_S, max_calls=max(1, max_calls), started_at=self.started,
            clock=self.services.clock, session=quota,
        )

    def entities(self) -> Any:
        if not self._entities_read:
            self._entities, self._entities_read = self.services.entities(), True
        return self._entities

    def admitted(self) -> bool:
        """Counts this call against the session's calls that start model work (once, at
        its first new job or run); False when over. Reading and waiting are not counted."""

        if self._admitted is None:
            self._admitted = self.quota.begin_tool_call()
        return self._admitted

    def blocked(self, entry: RegisteredTask) -> tuple[str, str] | None:
        """(status, reason) when ``entry`` may not run in this call; checked before anything is built."""

        reason = self.config.disabled_reason(
            entry.task_id,
            enabled_by_default=entry.enabled_by_default,
            offline_provider=self.services.offline,
            needs_vision=entry.vision,
        )
        if reason is not None:
            return "disabled", reason.value
        if entry.vision:
            return "unavailable", "vision_not_synchronous"
        if not self.background:
            tracker = BudgetTracker(self.budget(1), clock=self.services.clock, level=task_thinking(entry.task))
            if tracker.too_small_for_level():
                return "unavailable", "budget_too_small_for_level"
        return None

    def out_of_budget(self, entry: RegisteredTask) -> str | None:
        """Synchronous runs only: why the next one may not start."""

        if self.calls_left <= 0:
            return "max_calls"
        if self.remaining() < level_budget(task_thinking(entry.task)).min_call_s:
            return "deadline"
        return None

    def unit(self, entry: RegisteredTask, kind: str, **scope: Any) -> tuple[AssistUnit | None, str | None]:
        try:
            unit = self.bg.unit(entry, kind, entities=self.entities(), ground=self.ground, **scope)
        except Exception as error:  # noqa: BLE001 - a broken builder fails its unit, not the call
            return None, _note(error)
        return unit, None

    def handle(self, unit: AssistUnit) -> _Run | None:
        """The unit read, joined, submitted or (without a background) run; None when its
        job would take more requests than this call has left (it waits for the next call)."""

        status = self.bg.status(unit)
        if status.kind == "active":
            return self.watch(unit, status.job)
        if status.kind == "elsewhere":
            return self.elsewhere(unit)
        if status.kind in ("answered", "cooling"):
            return self.from_store(unit, status.job)
        if self.background:
            if self.bg.project_calls_left() <= 0:
                return _Run(unit.task_id, "budget_exhausted", PROJECT_BUDGET, drawing_id=unit.drawing_id)
            try:
                planned = self.bg.planned(unit)
            except AssistRequestError as error:
                return _Run(unit.task_id, "error", "task_error", drawing_id=unit.drawing_id, note=_note(error))
            if self.submitted and planned > self.calls_left:
                return None
            if not self.admitted():
                return _Run(unit.task_id, "budget_exhausted", "session_quota", drawing_id=unit.drawing_id)
            try:
                view, _joined = self.bg.submit(
                    unit, origin=ORIGIN_TOOL, session_ref=self.session_ref, planned=planned,
                )
            except JobsClosed:
                self.background = False
            except AssistRequestError as error:
                return _Run(unit.task_id, "error", "task_error", drawing_id=unit.drawing_id, note=_note(error))
            else:
                self.submitted = True
                self.calls_left = max(0, self.calls_left - planned)
                return self.watch(unit, view)
        if not self.admitted():
            return _Run(unit.task_id, "budget_exhausted", "session_quota", drawing_id=unit.drawing_id)
        return self.run_now(unit)

    def watch(self, unit: AssistUnit, view: JobView) -> _Run:
        run = _Run(unit.task_id, "running", drawing_id=unit.drawing_id, job=view)
        self.watched.append((run, unit))
        return run

    def elsewhere(self, unit: AssistUnit, *, watched: bool = True) -> _Run:
        """A unit another process of the project is asking: running, waited for like a job
        of this one, and not submitted here meanwhile."""

        run = _Run(unit.task_id, "running", RUNNING_ELSEWHERE, drawing_id=unit.drawing_id)
        if watched:
            self.watched.append((run, unit))
        return run

    def from_store(self, unit: AssistUnit, view: JobView | None) -> _Run:
        """The unit as its stored proposals and its last job (if any) left it."""

        stored = self.bg.stored(unit)
        if view is None or view.state == "completed":
            status, reason = "completed", "answered_before"
        elif view.state == "interrupted" and view.reason == RUNNING_ELSEWHERE:
            return self.elsewhere(unit, watched=False)
        elif view.state == "interrupted":
            status, reason = _interrupted(view.reason)
        elif str(view.detail.get("note") or "").startswith("store_failed"):
            status, reason = "error", "store_failed"
        else:
            status = str(view.detail.get("status") or ("partial" if view.stored else "error"))
            reason = view.reason or status
        return _Run(
            unit.task_id, status, reason, drawing_id=unit.drawing_id, stored=stored,
            evidence=_texts(unit), job=view,
        )

    def run_now(self, unit: AssistUnit) -> _Run:
        level = unit.level
        quota = self.services.session_quota(self.session_ref, level)
        run = self.bg.run_unit(unit, self.budget(self.calls_left, quota), context=self.call_context, config=self.config)
        self.calls_left = max(0, self.calls_left - run.calls)
        return self.from_unit_run(unit, run)

    def from_unit_run(self, unit: AssistUnit, run: UnitRun, job: JobView | None = None) -> _Run:
        if run.refused:
            self.warnings.append(f"{run.refused} 条提案的主体不属于本任务这一侧（方案/图纸），未存储。")
        if run.note and run.note.startswith("store_failed"):
            self.warnings.append("提案已核对但未能存入工作区，本次未返回。")
        return _Run(
            unit.task_id, run.status, run.reason, drawing_id=unit.drawing_id, outcome=run.outcome,
            stored=run.stored, evidence=run.evidence, calls=run.calls, note=run.note, job=job,
        )

    def wait(self) -> None:
        """Waits for the watched jobs, and for the units other processes are asking, within
        the window and the session's waiting quota."""

        jobs = self.jobs
        if not self.watched or jobs is None:
            return
        window = self.remaining()
        if self.services.wait_cap_s is not None:
            window = min(window, float(self.services.wait_cap_s))
        granted = self.quota.reserve(window) if window > 0 else None
        began = time.monotonic()
        ids = [run.job.job_id for run, _unit in self.watched if run.job is not None]
        others = [unit for run, unit in self.watched if run.job is None]
        views = {view.job_id: view for view in _wait_for(jobs, ids, others, granted or 0.0)}
        if granted is not None:
            self.quota.settle(granted, time.monotonic() - began)
        for run, unit in self.watched:
            if run.job is None:  # another process's: read back once it is done there
                if self.bg.status(unit).kind == "answered":
                    run.take(self.from_store(unit, None))
                continue
            view = views.get(run.job.job_id, run.job)
            if view is None or view.active:
                run.job = view
                continue
            payload = view.payload if isinstance(view.payload, UnitRun) else None
            run.take(self.from_unit_run(unit, payload, view) if payload is not None else self.from_store(unit, view))

    # -- {fact_refs} ---------------------------------------------------------

    def facts(self) -> dict[str, Any]:
        routed: OrderedDict[str, tuple[RegisteredTask, list[Mapping[str, Any]]]] = OrderedDict()
        for ref in self.args.fact_refs:
            subject = self.subjects[ref] = {"fact_ref": ref}
            record = self.ground.get(ref)
            if record is None:
                subject["state"] = "not_found"
                continue
            extractor = extractor_id_of(record)
            entry = self.registry.route(extractor) if extractor else None
            if entry is None:
                subject["state"] = "no_assist_task"
                continue
            routed.setdefault(entry.task_id, (entry, []))[1].append(record)
        for entry, records in routed.values():
            refs = [str(record.get("record_id") or "") for record in records]
            stop = self.blocked(entry)
            if stop is None and not self.background and (reason := self.out_of_budget(entry)) is not None:
                stop = ("budget_exhausted", reason)
            if stop is not None:
                self.runs.append(_Run(entry.task_id, *stop))
                self._mark(refs, "not_run", stop[1])
                continue
            self._facts_of(entry, records, refs)
        self.wait()
        for run, refs in self.subject_runs:
            self._mark_outcome(run, refs)
        return self.response()

    def _facts_of(self, entry: RegisteredTask, records: list[Mapping[str, Any]], refs: list[str]) -> None:
        unit, note = self.unit(entry, "facts", records=records)
        if note is not None:
            self.runs.append(_Run(entry.task_id, "error", "builder_failed", note=note))
            self._mark(refs, "not_run", "builder_failed")
            return
        if unit is None:
            self._mark(refs, "no_question")
            return
        fingerprint_of = _fingerprints_by_subject(unit)
        if fingerprint_of:
            refs = self._known(entry, unit, refs, fingerprint_of)
            records = [record for record in records if str(record.get("record_id") or "") in refs]
            if not records:
                return
            if len(refs) < len(unit.refs):
                unit, note = self.unit(entry, "facts", records=records)
                if note is not None or unit is None:
                    self.runs.append(_Run(entry.task_id, "error", "builder_failed", note=note))
                    self._mark(refs, "not_run", "builder_failed")
                    return
        run = self.handle(unit)
        if run is None:  # the first unit of a call is never left over, and a facts call has one per task
            run = _Run(entry.task_id, "budget_exhausted", "max_calls")
        self.runs.append(run)
        self.subject_runs.append((run, refs))

    def _known(
        self, entry: RegisteredTask, unit: AssistUnit, refs: list[str], fingerprint_of: Mapping[str, str],
    ) -> list[str]:
        """Marks the refs whose question an earlier run settled (one row of their stored
        proposals), those an earlier run asked without an answer within the cooldown, and
        those without a question; the refs still to ask."""

        answered = self.bg.answered(entry)
        unsettled = self.bg.unsettled(entry)
        stored = {item.fingerprint: item for item in self.bg.stored(unit)}
        settled = [ref for ref in refs if fingerprint_of.get(ref) in answered or fingerprint_of.get(ref) in stored]
        cooling = [ref for ref in refs if ref not in settled and fingerprint_of.get(ref) in unsettled]
        self._mark([ref for ref in refs if ref not in fingerprint_of], "no_question")
        if settled:
            served = {
                stored[fingerprint_of[ref]].record_id: stored[fingerprint_of[ref]]
                for ref in settled if fingerprint_of[ref] in stored
            }
            self.runs.append(_Run(
                entry.task_id, "completed", "answered_before", stored=tuple(served.values()), evidence=_texts(unit),
            ))
        if cooling:  # their batch's reply was unusable: the run reads as that failure, cooling off
            self.runs.append(_Run(entry.task_id, "invalid_output", unsettled[fingerprint_of[cooling[0]]]))
        for ref in settled:
            fingerprint = fingerprint_of[ref]
            subject = self.subjects[ref]
            if fingerprint in stored:
                subject.update(state="proposed", answered_before=True, proposal_ref=stored[fingerprint].record_id)
            else:
                state = answered[fingerprint]
                subject.update(state=_SUBJECT_STATES.get(state, state), answered_before=True)
        for ref in cooling:  # asked again once the cooldown is over
            self.subjects[ref].update(state="dropped", reason=unsettled[fingerprint_of[ref]], answered_before=True)
        return [ref for ref in refs if ref in fingerprint_of and ref not in settled and ref not in cooling]

    def _mark(self, refs: Sequence[str], state: str, reason: str | None = None) -> None:
        for ref in refs:
            subject = self.subjects.get(ref)
            if subject is not None:
                subject["state"] = state
                if reason:
                    subject["reason"] = reason

    def _mark_outcome(self, run: _Run, refs: Sequence[str]) -> None:
        if run.status == "running":
            self._mark(refs, "running")
            return
        proposal_of = {
            str(item.get("subject_ref")): stored.record_id for stored in run.stored for item in stored.items
        }
        if run.outcome is None and run.status in ("completed", "partial"):  # read from the store
            for ref in refs:
                subject = self.subjects.get(ref)
                if subject is not None and ref in proposal_of:
                    subject.update(state="proposed", proposal_ref=proposal_of[ref], answered_before=True)
                elif subject is not None:
                    subject.update(state="no_proposal", answered_before=True)
            return
        usable = run.outcome is not None and run.outcome.usable
        seen: set[str] = set()
        for item in run.outcome.items if usable else ():
            ref = item.subject_ref
            subject = self.subjects.get(ref) if ref else None
            if subject is None or ref in seen:
                continue
            seen.add(ref)
            state = _SUBJECT_STATES.get(str(item.state), str(item.state))
            subject["state"] = state
            if state == "proposed" and ref in proposal_of:
                subject["proposal_ref"] = proposal_of[ref]
            if item.drop_reason:
                # a batch left unsent for budget: say which budget, so the hint can tell a retry apart
                budget = state == "not_attempted" and item.drop_reason == "budget_exhausted" and run.reason
                subject["reason"] = budget or item.drop_reason
        rest = [ref for ref in refs if ref not in seen]
        if usable:
            self._mark(rest, "no_question")
        else:
            self._mark(rest, "not_run", run.reason or run.status)

    # -- {task, drawing_id?} --------------------------------------------------

    def scoped(self) -> dict[str, Any]:
        entry = self.registry.find(self.args.task or "")
        if entry is None or entry.scope not in SCOPED_TASKS:
            runnable = sorted(item.task_id for item in self.registry if item.scope in SCOPED_TASKS)
            if self.services.task_errors:
                self.warnings.append("部分辅助任务模块未能加载。")
            listed = [f"{task_id}（{self.label(task_id)}）" if self.label(task_id) else task_id for task_id in runnable]
            return _refused(
                "invalid_args", f"没有按范围运行的辅助任务 {self.args.task}",
                (f"可用的 task：{'、'.join(listed)}；" if listed else "目前没有按范围运行的辅助任务；")
                + "判读候选改传 fact_refs。",
                warnings=self.warnings or None,
            )
        if entry.scope == "project" and self.args.drawing_ids:
            return _refused(
                "invalid_args", f"{self.what()}按项目运行，不接受 drawing_ids", "去掉 drawing_ids，task 不变。",
            )
        if entry.scope == "drawing" and not self.args.drawing_ids:
            return _refused("invalid_args", MISSING_MESSAGE, MISSING_HINT)
        drawings: list[str] = []
        if entry.scope == "drawing":
            entities = self.entities()
            for token in self.args.drawing_ids if entities is not None else ():
                drawing = entities.resolve_drawing_id(token)
                if drawing is None:
                    return _refused(
                        "not_found", f"找不到图 {token}",
                        "drawing_ids 写 ui.catalog.sheets 返回的 drawing_id（标题栏图号也认）。",
                    )
                if drawing not in drawings:
                    drawings.append(drawing)
        stop = self.blocked(entry)
        if stop is not None:
            self.runs.append(_Run(entry.task_id, *stop))
            return self.response()
        if entry.scope == "project":
            self._scope(entry, "project", None, explicit=True)
        elif self.entities() is None:
            self.runs.append(_Run(entry.task_id, "unavailable", "no_drawings"))
        else:
            self._drawings(entry, drawings)
        self.wait()
        return self.response()

    def _scope(self, entry: RegisteredTask, kind: str, drawing: str | None, *, explicit: bool) -> str:
        """One project or drawing unit: ``left`` when it waits for the next call, else its run's status."""

        if not self.background and (reason := self.out_of_budget(entry)) is not None:
            self.runs.append(_Run(entry.task_id, "budget_exhausted", reason, drawing_id=drawing))
            return "budget_exhausted"
        unit, note = self.unit(entry, kind, drawing_id=drawing)
        if note is not None:
            self.runs.append(_Run(entry.task_id, "error", "builder_failed", drawing_id=drawing, note=note))
            return "error"
        if unit is None:
            if explicit:
                self.runs.append(_Run(entry.task_id, "completed", "nothing_to_ask", drawing_id=drawing))
            return "completed"
        run = self.handle(unit)
        if run is None:
            return "left"
        self.runs.append(run)
        return run.status

    def _drawings(self, entry: RegisteredTask, drawings: list[str]) -> None:
        explicit = bool(self.args.drawing_ids)
        for position, drawing in enumerate(drawings):
            if not self.background and (reason := self.out_of_budget(entry)) is not None:
                self._leave(drawings[position:], reason)
                return
            status = self._scope(entry, "drawing", drawing, explicit=explicit)
            if status == "left":
                self._leave(drawings[position:], "max_calls")
                return
            run = self.runs[-1] if self.runs else None
            if run is None or run.drawing_id != drawing:
                continue
            if run.reason in ("session_quota", PROJECT_BUDGET) or not self.background and (
                run.status in _STOPS_THE_LOOP or (run.status == "partial" and run.reason in _CONTINUED)
            ):
                self._leave(drawings[position + 1:], run.reason or run.status)
                return

    def _leave(self, drawings: Sequence[str], reason: str) -> None:
        if drawings:
            self.pending.extend(drawings)
            self.pending_reason = self.pending_reason or reason

    # -- the envelope --------------------------------------------------------

    def running(self) -> list[_Run]:
        return [run for run in self.runs if run.status == "running"]

    def can_wait(self) -> bool:
        """The session may still wait (its waiting seconds and its calls not spent); once
        not, no call is asked to be made again. Read once, after ``wait``, so one response
        says one thing."""

        if self._can_wait is None:
            self._can_wait = self.quota.admit_request()
        return self._can_wait

    def poll_after_s(self) -> int | None:
        """Seconds until the same call is worth making again; None when it is not, or when
        the session may wait no more."""

        if not self.can_wait():
            return None
        running = self.running()
        if running:
            etas = [run.job.eta_s for run in running if run.job is not None and run.job.eta_s is not None]
            return min(POLL_MAX_S, max(POLL_MIN_S, math.ceil(max(etas) if etas else 60.0)))
        if self.pending and self.pending_reason in _CONTINUED:
            return 0
        return None

    def response(self) -> dict[str, Any]:
        proposals = [row for run in self.runs for row in _proposal_rows(run)]
        data: dict[str, Any] = {"assist": self._assist_block()}
        if self.args.form == "facts":
            data["subjects"] = list(self.subjects.values())
        if self.runs:
            data["runs"] = [run.row() for run in self.runs][:PENDING_LISTED]
        if self.pending:
            data["pending"] = _pending_block(self.pending, self.pending_reason)
        hints = self._hints()
        if self.pending and not hints:
            # A drawing is left for its run's reason or, without one, its run's status.
            why = _reason_text(self.pending_reason, self.pending_reason) or "本次不再继续"
            self.warnings.append(f"还有 {len(self.pending)} 张图本次未处理：{why}；" + STOP)
        if not proposals:
            hint = self._running_hint() or (None if hints else _recovery_hint(self.runs, form=self.args.form))
            return wrap_empty(
                ASSIST_RESOLVE_ID, self._summary(0, 0), data,
                warnings=self.warnings or None, next_hints=hints, recovery_hint=hint,
            )
        returned = min(len(proposals), MAX_PROPOSALS_RETURNED)
        while True:
            envelope = self._envelope(data, proposals, returned, hints)
            if returned <= 1 or host_rendered_bytes(envelope) <= RESPONSE_BUDGET:
                return envelope
            returned = max(1, min(returned - 1, returned * 3 // 4))

    def _envelope(
        self, data: Mapping[str, Any], proposals: Sequence[Mapping[str, Any]], returned: int,
        hints: list[dict[str, Any]],
    ) -> dict[str, Any]:
        shown = list(proposals[:returned])
        payload = {**data, "proposals": shown}
        refs = {"drafts": list(dict.fromkeys(str(row["proposal_ref"]) for row in shown))}
        counts = {"total": len(proposals), "returned": len(shown), "truncated": len(shown) < len(proposals)}
        summary = self._summary(len(proposals), len(shown))
        warnings = list(self.warnings)
        if self.running():
            warnings.append(self._running_hint())
        if len(shown) < len(proposals):
            warnings.append(
                f"本次 {len(proposals)} 条提案只返回前 {len(shown)} 条，全部已存入工作区；" + self._rest_hint()
            )
            return wrap_truncated(
                ASSIST_RESOLVE_ID, summary, payload, counts=counts, refs=refs,
                warnings=warnings, next_hints=hints,
            )
        return wrap_ok(
            ASSIST_RESOLVE_ID, summary, payload, counts=counts, refs=refs,
            warnings=warnings or None, next_hints=hints,
        )

    def _progress(self) -> str:
        running = self.running()
        jobs = [run.job for run in running if run.job is not None]
        parts = []
        if jobs:
            done, total = sum(job.done for job in jobs), sum(job.total for job in jobs)
            etas = [job.eta_s for job in jobs if job.eta_s is not None]
            text = f"{len(jobs)} 个任务，模型请求 {done}/{total}"
            if etas:
                text += f"，预计还需约 {int(round(max(etas)))} 秒"
            parts.append(text)
        if len(jobs) < len(running):
            parts.append(f"{len(running) - len(jobs)} 个由本项目的另一进程在判读")
        return "；".join(parts)

    def _rest_hint(self) -> str:
        """How to see the proposals a truncated result left out."""

        if self.args.form == "facts":
            return "要看其余的请分批少传几个候选，已答过的直接读取，不再请求模型。"
        entry = self.registry.find(self.args.task or "")
        if entry is not None and entry.scope == "drawing" and len(self.args.drawing_ids) > 1:
            return "要看其余的请按单张图调用，已答过的直接读取，不再请求模型。"
        return "提取器会经叠加层读到全部已存提案，不必为此再调本工具。"

    def _running_hint(self) -> str | None:
        if not self.running():
            return None
        poll = self.poll_after_s()
        if poll is None:
            return (
                f"模型判读仍在后台进行（{self._progress()}），本会话的等待额度已用完：结果会出现在下一次提取器调用的"
                "叠加里，不要再调本工具；先按确定性结果继续，并说明模型辅助尚未完成。"
            )
        return (
            f"模型判读正在后台进行（{self._progress()}，建议约 {poll} 秒后再取）；"
            "稍后用同样的参数再调取回结果，期间可以先做别的。"
        )

    def label(self, task_id: str | None) -> str | None:
        entry = self.registry.find(task_id or "")
        label = getattr(entry.task, "task_label", None) if entry is not None else None
        if not isinstance(label, str) or not label.strip():
            return None
        return label.strip()

    def what(self) -> str:
        """The tasks of this call by their Chinese names (``task_label``), never by id."""

        ids = list(dict.fromkeys(run.task_id for run in self.runs)) or [self.args.task]
        labels = [label for label in (self.label(task_id) for task_id in ids) if label]
        return "、".join(dict.fromkeys(labels)) or ASSIST_RESOLVE_TITLE

    def _summary(self, total: int, shown: int) -> str:
        what = self.what()
        if total:
            text = f"{what}：{total} 条模型提案已逐字核对并存入工作区（不是图纸事实）"
            if shown < total:
                text += f"，返回前 {shown} 条"
        elif self.running():
            text = f"{what}：模型判读正在后台进行"
        else:
            head = next((run for run in self.runs if run.reason), None) or next(
                (run for run in self.runs if run.status != "completed"), None
            )
            why = _reason_text(head.status, head.reason) if head is not None else ""
            text = f"{what}：没有新的已核对提案" + (f"（{why}）" if why else "")
        if self.running() and total:
            text += f"；{len(self.running())} 个任务仍在后台进行"
        if self.pending:
            text += f"；还有 {len(self.pending)} 张图待处理"
        return text + "。"

    def _assist_block(self) -> dict[str, Any]:
        calls = sum(run.calls for run in self.runs)
        running = self.running()
        tasks = list(dict.fromkeys(run.task_id for run in self.runs)) or [self.args.task]
        task = tasks[0] if len(tasks) == 1 else tasks
        outcomes = [run.outcome for run in self.runs if run.outcome is not None]
        reason = next((run.reason for run in self.runs if run.reason and run.status not in ("completed", "running")), None)
        if running:
            block: dict[str, Any] = {"status": "running", "task": task, "job": _job_block(running)}
        elif not self.runs:
            block = {"status": "completed", "reason": "nothing_to_ask"}
        elif len(self.runs) == 1 and outcomes:
            block = outcomes[0].summary()
        elif not outcomes:
            status = _overall([run.status for run in self.runs])
            block = {"status": status, "task": task}
            reason = reason or next((run.reason for run in self.runs if run.reason), None)
        else:
            counts: dict[str, int] = {}
            dropped: dict[str, int] = {}
            cache = {"hits": 0, "misses": 0}
            call_refs: list[str] = []
            for outcome in outcomes:
                summary = outcome.summary()
                for key, value in summary["counts"].items():
                    counts[key] = counts.get(key, 0) + int(value)
                for key, value in summary["dropped_reasons"].items():
                    dropped[key] = dropped.get(key, 0) + int(value)
                for key in cache:
                    cache[key] += int(summary["cache"][key])
                call_refs.extend(summary["call_refs"])
            block = {
                "status": _overall([run.status for run in self.runs]),
                "task": task,
                "model": next((outcome.meta.get("model") for outcome in outcomes if outcome.meta.get("model")), None),
                "counts": counts,
                "dropped_reasons": dict(sorted(dropped.items())),
                "cache": cache,
                "call_refs": call_refs[:12],
                "runs": len(self.runs),
            }
        if reason:
            block["reason"] = reason
        block["model_calls"] = calls
        poll = self.poll_after_s()
        if poll is not None:
            block["poll_after_s"] = poll
        return {key: value for key, value in block.items() if value is not None}

    def _hints(self) -> list[dict[str, Any]]:
        """Calls of this tool worth making next; none once the session may wait no more.
        The same call is advised exactly when ``poll_after_s`` is given."""

        hints: list[dict[str, Any]] = []
        if not self.can_wait():
            return hints
        poll = self.poll_after_s()
        if self.running():
            hints.append({
                "tool": ASSIST_RESOLVE_ID,
                "why": f"后台判读未完成，约 {poll} 秒后用同样的参数再调取回结果",
                "args": self.args.as_arguments(),
            })
        elif poll is not None:
            hints.append({
                "tool": ASSIST_RESOLVE_ID,
                "why": f"还有 {len(self.pending)} 张图待处理，再调一次继续（已答过的直接读取，不再请求模型）",
                "args": self.args.as_arguments(),
            })
        waiting = [
            ref for ref, subject in self.subjects.items()
            if subject.get("state") in ("not_run", "not_attempted") and subject.get("reason") in ("max_calls", "deadline")
        ]
        if waiting and not self.running():
            hints.append({
                "tool": ASSIST_RESOLVE_ID,
                "why": f"还有 {len(waiting)} 个候选因本次额度未判读，再调一次",
                "args": {"fact_refs": waiting},
            })
        return hints


_FORMS: dict[str, Callable[[_Call], dict[str, Any]]] = {"facts": _Call.facts, "task": _Call.scoped}


# --------------------------------------------------------------------------- rows and hints


_HIDDEN_ANSWER_KEYS = frozenset({"value_span", "case_id", "item_id", "subject_ref"})


def _texts(unit: AssistUnit) -> dict[str, str]:
    return evidence_texts(unit.candidates)


def _fingerprints_by_subject(unit: AssistUnit) -> dict[str, str]:
    """Asked ref → fingerprint of the item about it ({}: the task names no items, the unit
    is answered as a whole)."""

    hook = getattr(unit.entry.task, "expected_items", None)
    items = hook(unit.candidates) if callable(hook) else ()
    asked = set(unit.refs)
    found: dict[str, str] = {}
    for item in items or ():
        subject, fingerprint = getattr(item, "subject_ref", None), getattr(item, "fingerprint", None)
        if subject in asked and isinstance(fingerprint, str) and fingerprint:
            found.setdefault(subject, fingerprint)
    return found


def _job_block(running: Sequence[_Run]) -> dict[str, Any]:
    if len(running) == 1:
        return running[0].job_block() or {"state": "running"}
    jobs = [run.job for run in running if run.job is not None]
    elsewhere = len(running) - len(jobs)
    etas = [job.eta_s for job in jobs if job.eta_s is not None]
    block: dict[str, Any] = {
        "jobs": len(running),
        "state": "running" if elsewhere or any(job.state == "running" for job in jobs) else "queued",
        "done": sum(job.done for job in jobs),
        "total": sum(job.total for job in jobs),
    }
    if elsewhere:
        block[RUNNING_ELSEWHERE] = elsewhere
    if etas:
        block["eta_s"] = int(round(max(etas)))
    return block


def _wait_for(jobs: AssistJobs, ids: list[str], others: list[AssistUnit], timeout: float) -> list[JobView]:
    """``jobs.wait(ids, timeout)``, and until no unit of ``others`` is held by another
    process any more (looked at every ``ELSEWHERE_CHECK_S``)."""

    if not others:
        return jobs.wait(ids, timeout)
    end = time.monotonic() + max(0.0, timeout)
    while True:
        step = min(ELSEWHERE_CHECK_S, max(0.0, end - time.monotonic()))
        began = time.monotonic()
        views = jobs.wait(ids, step)
        if time.monotonic() >= end or not (
            any(view.active for view in views) or any(jobs.held_elsewhere(unit.key) for unit in others)
        ):
            return views
        time.sleep(max(0.0, step - (time.monotonic() - began)))


def _interrupted(reason: str | None) -> tuple[str, str]:
    """(status, reason) of a unit whose last job was interrupted (not ``running_elsewhere``:
    that one is still running, see ``_Call.elsewhere``)."""

    if reason in SWITCH_REASONS:
        return "disabled", str(reason)
    if reason == DRAWINGS_CHANGED:
        return "timeout", reason
    return "timeout", "stopped"


def _overall(statuses: Sequence[str]) -> str:
    usable = [status for status in statuses if status in ("completed", "partial")]
    if statuses and len(usable) == len(statuses) and "partial" not in usable:
        return "completed"
    if usable:
        return "partial"
    return statuses[0] if statuses else "completed"


def _answer(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in payload.items()
        if value is not None and key not in _HIDDEN_ANSWER_KEYS and not key.endswith("_sha256")
    }


def _proposal_rows(run: _Run) -> list[dict[str, Any]]:
    rows = []
    for stored in run.stored:
        for item in stored.items:
            refs = [str(ref) for ref in item.get("evidence_refs") or ()][:MAX_EVIDENCE_PER_PROPOSAL]
            row: dict[str, Any] = {
                "proposal_ref": stored.record_id,
                "task": stored.task_id,
                "subject_ref": item.get("subject_ref") or stored.subject_ref,
                "provenance": PROVENANCE,
                "answer": _answer(item.get("payload") or {}),
                "evidence": [_evidence(ref, run.evidence.get(ref)) for ref in refs],
            }
            if stored.drawing_id:
                row["drawing_id"] = stored.drawing_id
            if item.get("flags"):
                row["flags"] = list(item["flags"])
            if not stored.written:
                row["unchanged"] = True
            rows.append(row)
    return rows


def _evidence(ref: str, text: str | None) -> dict[str, str]:
    if not text:
        return {"ref": ref}
    clipped = text if len(text) <= EVIDENCE_TEXT_MAX else text[: EVIDENCE_TEXT_MAX - 1] + "…"
    return {"ref": ref, "text": clipped}


def _pending_block(pending: Sequence[str], reason: str | None) -> dict[str, Any]:
    return {"count": len(pending), "drawing_ids": list(pending[:PENDING_LISTED]), "reason": reason}


def _recovery_hint(runs: Sequence[_Run], *, form: str) -> str:
    if not runs:
        if form == "facts":
            return "这些候选不在图纸事实里，或没有对应的辅助任务；" + STOP
        return "没有需要模型判读的内容；" + STOP
    head = next((run for run in runs if run.status != "completed"), runs[0])
    if head.reason == "answered_before" and head.status == "completed":
        return "这些内容之前已判读过，没有可采纳的提案；" + STOP
    why = _reason_text(head.status, head.reason) or "模型没有给出能通过核对的结论（弃权、无可问或被丢弃）"
    return why + "；" + STOP


def _reason_text(status: str | None, reason: str | None) -> str:
    """Why a run gave nothing, in the words the agent may pass on ("": nothing to say).
    Summaries, warnings and hints say this; the codes stay in ``data``."""

    if reason in _SWITCH_TEXTS:
        return _SWITCH_TEXTS[reason]
    if reason == "session_quota":
        return "本会话的模型辅助额度已用完"
    if reason == PROJECT_BUDGET:
        return f"本项目这一版图纸的后台模型判读已用满项目预算 {PROJECT_MAX_CALLS} 次请求，图纸重新入库后才重置"
    if reason == DRAWINGS_CHANGED:
        return "图纸已重新入库，按旧图纸进行的判读已停止"
    if reason == "max_calls":
        return "本次调用可发的模型请求已用完"
    if reason == "deadline":
        return "本次调用的时间已用完"
    if reason == "budget_too_small_for_level":
        return "后台任务不可用，而该任务的思考档位放不进一次同步工具调用，本轮不运行"
    if reason == "vision_not_synchronous":
        return "图片类辅助任务不在本工具里运行"
    if reason == "no_drawings":
        return "本项目还没有可读的图纸数据，不能按图运行"
    if reason == "nothing_to_ask":
        return "没有需要模型判读的内容"
    if reason == "answered_before":
        return "之前已判读过"
    if reason == "store_failed":
        return "提案已核对，但未能存入工作区"
    if reason in ("builder_failed", "task_error", "job_error"):
        return "辅助任务的候选构建失败"
    if reason in PROVIDER_REASONS or status == "unavailable":
        return "模型服务暂不可用"
    if status == "timeout" or reason in ("call_timeout", "stopped"):
        return "模型辅助超时或被中断"
    if status == "invalid_output":
        return "模型的回答没有通过代码核对，已丢弃"
    if status == "budget_exhausted":
        return "模型辅助额度已用完"
    if status == "disabled":
        return "模型辅助未开启"
    if status == "error":
        return "辅助任务出错"
    return ""


def _refused(code: str, message: str, hint: str, *, warnings: list[str] | None = None) -> dict[str, Any]:
    return wrap_error(
        ASSIST_RESOLVE_ID, code, message, recovery_hint=hint, warnings=warnings,
        summary=f"{ASSIST_RESOLVE_TITLE}失败：{message}",
    )


def _note(error: BaseException) -> str:
    from cdm_ir.vnext.credentials import redact

    return redact(f"{type(error).__name__}: {error}")[:200]


__all__ = [
    "ASSIST_RESOLVE_ID",
    "ASSIST_RESOLVE_INPUT_SCHEMA",
    "ASSIST_RESOLVE_OUTPUT_SCHEMA",
    "ASSIST_RESOLVE_TIMEOUT_S",
    "ASSIST_RESOLVE_VERSION",
    "AssistResolveExecutor",
    "InvalidRequest",
    "MAX_FACT_REFS",
    "MAX_MODEL_CALLS",
    "POLL_MAX_S",
    "POLL_MIN_S",
    "ResolveArgs",
    "assist_resolve_spec",
    "executors",
    "parse_request",
    "specs",
]
