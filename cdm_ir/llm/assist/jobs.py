"""Background assist jobs (docs/llm-assisted-tools-architecture.md §3.15, 2026-11-11 update;
docs/cross-sheet-completion-design.md §5.4).

At thinking ``max`` a request takes about two minutes (median 115 s, 314 s at most), longer
than any tool may block, so model work runs on background threads of the process that
holds the project runtime. ``AssistJobs`` is the job table of one project:

- ``submit(key, work, …)`` queues ``work(control)``, unless a job with the same ``key`` is
  queued or running: then that job is returned and ``joined`` is True. A key names a task
  and its scope; the caller builds it.
- States: ``queued`` → ``running`` → ``completed`` | ``partial`` | ``failed`` |
  ``interrupted``. ``work`` returns a ``JobResult``; one that raises fails its job
  (``job_error``). ``control.progress(done, total)`` reports progress and
  ``control.stopped()`` is the stop signal to pass to the run's budget.
- ``control.charge(ledger, limit)`` counts one request of the job against a named budget
  (the project's, see ``assist_background``): False, counting nothing, once ``limit``
  requests of ``ledger`` are counted, by this table's jobs or by earlier processes'.
  ``charged(ledger)`` is the count. Every count is appended to ``budget.jsonl`` beside
  the journal (one line: ledger, job, its count so far) and read back by a new table.
  A table reads that file once, when it opens: two processes on one project each count
  their own requests from then on, so together they can count more than ``limit``. The
  desktop runs one bridge per project, which keeps that from happening.
- ``wait(job_ids, timeout)`` blocks until those jobs end or ``timeout`` real seconds pass.
- Every state change is appended to the journal (``assist/jobs.jsonl``), one JSON line with
  the key, task, scope, state, reason, times, progress, request count, basis, answered
  and unsettled fingerprints, never prompts or answers. A new table reads the journal
  back: the last line of a key is its latest job, and one that was queued or running in
  a process that is gone reads as ``interrupted`` (``process_ended``).
- Two processes on one project have a table each. A job runs holding an exclusive
  ``fcntl`` lock on ``assist/locks/<key hash>.lock``, released before the job reads as
  ended; while another process holds it the job ends ``interrupted``
  (``running_elsewhere``) without running, and ``held_elsewhere(key)`` tells so without
  submitting anything. A look takes the shared lock for a moment, so a job that finds
  the key locked but its shared lock free tries again for up to ``KEY_LOCK_RETRY_S``.
  Journal lines are appended under a lock too. Without ``fcntl`` neither lock is taken.
- ``key_status(journal, key)`` is the look of a reader that opens no table (the overlay of
  deterministic tools): the process's table while one is open, else only the key's lock,
  without reading the journal.
- ``close()`` refuses new jobs, interrupts the queued ones, raises ``stopped()`` for the
  running ones (their runs send nothing more and abandon their requests in flight) and
  joins the workers for at most ``CLOSE_JOIN_S``. Workers are daemon threads, so a job
  that does not stop never holds the process up; tables still open at interpreter exit
  are closed by an ``atexit`` hook.

``open_jobs(path)`` shares one table per journal in the process, so a runtime reopened on
the same project (the desktop bridge reopens one after an import) joins the jobs of the
one before; ``release_jobs`` closes the table with its last holder.

``eta_s`` is the median run time of the task's last completed jobs (the journal's
included) less the time the job has run, else the ``typical_s`` given at submission; a
queued job adds the jobs ahead of it.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import statistics
import threading
import time
import uuid
import weakref
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .audit import scrub_secrets, utc_now
from .contract import plain

try:
    import fcntl
except ImportError:  # pragma: no cover - not on Windows
    fcntl = None  # type: ignore[assignment]


QUEUED = "queued"
RUNNING = "running"
COMPLETED = "completed"
PARTIAL = "partial"
FAILED = "failed"
INTERRUPTED = "interrupted"
JOB_STATES = (QUEUED, RUNNING, COMPLETED, PARTIAL, FAILED, INTERRUPTED)
ACTIVE_STATES = frozenset({QUEUED, RUNNING})
FINAL_STATES = frozenset({COMPLETED, PARTIAL, FAILED, INTERRUPTED})
STORED_STATES = frozenset({COMPLETED, PARTIAL})  # the runs whose proposals are in the Workspace

RECORD_JOB = "assist_job"
RECORD_CHARGE = "assist_charge"
BUDGET_JOURNAL = "budget.jsonl"  # beside the jobs journal
LOCKS_DIR = "locks"  # beside the jobs journal
DEFAULT_JOB_WORKERS = 5  # = config.DEFAULT_MAX_CONCURRENCY: one drawing task is one request
CLOSE_JOIN_S = 5.0
HISTORY_RUNS = 20  # completed runs per task the ETA median looks at
MIN_ETA_S = 5.0
RUNNING_ELSEWHERE = "running_elsewhere"  # the reason of a job whose key another process holds
KEY_LOCK_RETRY_S = 1.0  # how long a job waits out looks holding its key's shared lock
_KEY_LOCK_STEP_S = 0.005
_KEPT_JOBS = 4096
_BUSY = object()  # a key lock held by another process


class JobsClosed(RuntimeError):
    """``submit`` on a closed table."""


@dataclass(frozen=True, slots=True)
class JobResult:
    """What ``work`` returns. ``answered`` maps the fingerprints the run settled to their
    item state, ``unsettled`` those it asked without an answer (their whole reply was
    unusable) to the reason; ``detail`` is journaled (keep it small); ``payload`` stays in
    this process."""

    state: str
    reason: str | None = None
    calls: int = 0
    basis: str | None = None
    answered: Mapping[str, str] = field(default_factory=dict)
    detail: Mapping[str, Any] = field(default_factory=dict)
    payload: Any = None
    unsettled: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.state not in FINAL_STATES:
            raise ValueError(f"a job ends {', '.join(sorted(FINAL_STATES))}, not {self.state!r}")


@dataclass(frozen=True, slots=True)
class JobView:
    """A job as it stood when read."""

    job_id: str
    key: str
    task_id: str
    scope: Mapping[str, Any]
    state: str
    origin: str
    reason: str | None
    submitted_at: str
    started_at: str | None
    ended_at: str | None
    ended_ts: float | None  # wall clock (``time.time``) when it ended
    done: int
    total: int
    calls: int
    basis: str | None
    answered: Mapping[str, str]
    detail: Mapping[str, Any]
    eta_s: float | None
    run_s: float | None  # running: seconds so far; ended: the run's length
    previous: bool  # read from the journal of an earlier process
    payload: Any = field(default=None, compare=False, repr=False)
    unsettled: Mapping[str, str] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def stored(self) -> bool:
        return self.state in STORED_STATES

    def block(self) -> dict[str, Any]:
        """The ``job`` block of ``data.assist``."""

        block: dict[str, Any] = {"job_id": self.job_id, "state": self.state, "done": self.done, "total": self.total}
        if self.eta_s is not None and self.active:
            block["eta_s"] = int(round(self.eta_s))
        if self.run_s is not None:
            block["run_s"] = int(round(self.run_s))
        if self.reason:
            block["reason"] = self.reason
        return block


class _Job:
    __slots__ = (
        "job_id", "key", "task_id", "scope", "origin", "work", "state", "reason",
        "submitted_at", "started_at", "ended_at", "ended_ts", "started", "run_s", "done", "total", "calls",
        "basis", "answered", "unsettled", "detail", "payload", "typical_s", "previous",
    )

    def __init__(self, **values: Any) -> None:
        for name in self.__slots__:
            setattr(self, name, values.get(name))


class JobControl:
    """What ``work`` gets: the stop signal and the progress hook of its job."""

    __slots__ = ("_jobs", "_job")

    def __init__(self, jobs: "AssistJobs", job: _Job) -> None:
        self._jobs = jobs
        self._job = job

    @property
    def job_id(self) -> str:
        return self._job.job_id

    def stopped(self) -> bool:
        return self._jobs.closed

    def progress(self, done: int, total: int) -> None:
        self._jobs._progress(self._job, done, total)

    def charge(self, ledger: str, limit: int) -> bool:
        """Counts one request of this job against ``ledger``; False, counting nothing, once
        ``limit`` are counted."""

        return self._jobs._charge(self._job, ledger, limit)

    def charged(self, ledger: str) -> int:
        return self._jobs.charged(ledger)


class AssistJobs:
    """The job table of one project (see the module docstring)."""

    def __init__(
        self,
        journal: str | Path | None = None,
        *,
        workers: int = DEFAULT_JOB_WORKERS,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        redactor: Callable[[str], str] = scrub_secrets,
    ) -> None:
        self.journal = Path(journal) if journal is not None else None
        self.budget_journal = self.journal.parent / BUDGET_JOURNAL if self.journal is not None else None
        self.workers = max(1, int(workers))
        self.errors: list[str] = []
        self._clock = clock
        self._wall_clock = wall_clock
        self._redact = redactor
        self._cv = threading.Condition()
        self._locking = threading.Lock()  # key locks are taken or probed one at a time here
        self._jobs: dict[str, _Job] = {}  # job id → job of this process
        self._latest: dict[str, _Job] = {}  # key → its latest job (journal included)
        self._queue: deque[_Job] = deque()
        self._threads: set[threading.Thread] = set()
        self._durations: dict[str, deque[float]] = {}
        self._ledgers: dict[str, dict[str, int]] = {}  # ledger → job id → requests counted
        self._closed = False
        self._version = 0
        self._instance = uuid.uuid4().hex[:12]
        self._load()
        _LIVE.add(self)

    # -- reading ---------------------------------------------------------------

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def version(self) -> int:
        """Bumped on every change; a cache of anything read here keys on it."""

        return self._version

    def get(self, job_id: str) -> JobView | None:
        with self._cv:
            job = self._jobs.get(job_id)
            return None if job is None else self._view(job)

    def latest(self, key: str) -> JobView | None:
        """The key's job now queued or running, else its last one (journal included)."""

        with self._cv:
            job = self._latest.get(key)
            return None if job is None else self._view(job)

    def ended(self) -> list[JobView]:
        """The last job of every key that has ended, oldest first."""

        with self._cv:
            return [self._view(job) for job in self._latest.values() if job.state in FINAL_STATES]

    def charged(self, ledger: str) -> int:
        """Requests counted against ``ledger`` (journal included)."""

        with self._cv:
            return sum(self._ledgers.get(ledger, {}).values())

    def held_elsewhere(self, key: str) -> bool:
        """True while another process holds ``key``'s lock (it is running that key's job);
        never for a key this table has a job queued or running for, nor without locks."""

        with self._locking:
            with self._cv:
                current = self._latest.get(key)
                if current is not None and current.state in ACTIVE_STATES and not current.previous:
                    return False
            held = self._lock_key(key, shared=True)
            if held is _BUSY:
                return True
            if held is not None:
                held.close()
            return False

    def wait(self, job_ids: list[str] | tuple[str, ...], timeout: float) -> list[JobView]:
        """The jobs once all of them have ended, or as they stand after ``timeout`` seconds."""

        end = time.monotonic() + max(0.0, float(timeout))
        with self._cv:
            while True:
                jobs = [self._jobs.get(job_id) for job_id in job_ids]
                if all(job is None or job.state in FINAL_STATES for job in jobs):
                    break
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._cv.wait(left)
            return [self._view(job) for job in jobs if job is not None]

    # -- submitting ------------------------------------------------------------

    def submit(
        self,
        key: str,
        work: Callable[[JobControl], JobResult],
        *,
        task_id: str,
        scope: Mapping[str, Any] | None = None,
        origin: str = "tool",
        total: int = 0,
        typical_s: float | None = None,
        basis: str | None = None,
    ) -> tuple[JobView, bool]:
        """``(job, joined)``: the job queued for ``work``, or the one already queued or
        running for ``key`` (``joined``). Raises ``JobsClosed`` once the table is closed."""

        if not isinstance(key, str) or not key:
            raise ValueError("a job key must be a non-empty string")
        with self._cv:
            if self._closed:
                raise JobsClosed("the assist job table is closed")
            current = self._latest.get(key)
            if current is not None and current.state in ACTIVE_STATES and not current.previous:
                return self._view(current), True
            job = _Job(
                job_id="assist-job:" + uuid.uuid4().hex[:16],
                key=key,
                task_id=str(task_id),
                scope=dict(plain(scope or {})),
                origin=str(origin),
                work=work,
                state=QUEUED,
                submitted_at=utc_now(),
                done=0,
                total=max(0, int(total)),
                calls=0,
                basis=basis,
                answered={},
                detail={},
                typical_s=typical_s,
                previous=False,
            )
            if current is not None:
                current.payload = None  # only a key's latest job keeps its run in memory
            self._jobs[job.job_id] = job
            self._latest[key] = job
            self._queue.append(job)
            self._changed(job)
            self._staff()
            return self._view(job), False

    def _staff(self) -> None:
        """Starts a worker when jobs wait and fewer than ``workers`` run (lock held)."""

        self._threads = {thread for thread in self._threads if thread.is_alive()}
        if len(self._threads) >= self.workers or len(self._threads) >= len(self._queue) + self._running():
            return
        thread = threading.Thread(target=self._work, name="assist-job", daemon=True)
        self._threads.add(thread)
        thread.start()

    def _running(self) -> int:
        return sum(1 for job in self._jobs.values() if job.state == RUNNING)

    def _work(self) -> None:
        me = threading.current_thread()
        while True:
            with self._cv:
                if self._closed or not self._queue:
                    self._threads.discard(me)
                    self._cv.notify_all()
                    return
                job = self._queue.popleft()
                job.state = RUNNING
                job.started_at = utc_now()
                job.started = self._clock()
                self._changed(job)
            self._run(job)

    def _run(self, job: _Job) -> None:
        result: JobResult | None = None
        with self._locking:
            held = self._lock_key(job.key)
        try:
            if held is _BUSY:
                result = JobResult(INTERRUPTED, RUNNING_ELSEWHERE)
            else:
                result = job.work(JobControl(self, job))
                if not isinstance(result, JobResult):
                    result = JobResult(FAILED, "job_error", detail={"error": f"work returned {type(result).__name__}"})
        except Exception as error:  # noqa: BLE001 - a job never takes its worker down
            result = JobResult(FAILED, "job_error", detail={"error": self._redact(type(error).__name__)})
        finally:
            if result is None:  # the worker itself is going down (SystemExit and kin)
                result = JobResult(INTERRUPTED, "worker_ended")
            if held is not None and held is not _BUSY:
                # before the job reads as ended: whoever sees it ended and submits the key again
                # (this process included) finds the key free
                try:
                    held.close()
                except OSError:
                    pass
            with self._cv:
                self._end(job, result)
                self._prune()

    def _lock_key(self, key: str, *, shared: bool = False) -> Any:
        """An open file holding ``key``'s lock (exclusive, or ``shared`` for a probe);
        ``_BUSY`` while another holder keeps it; None when no lock can be taken (no journal,
        no ``fcntl``, an unwritable directory): the job then runs unlocked."""

        if self.journal is None or fcntl is None:
            return None
        try:
            path = _key_lock_path(self.journal, key)
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = path.open("a")
        except OSError:
            return None
        try:
            if shared:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            else:
                _lock_exclusive(handle)
        except BlockingIOError:
            handle.close()
            return _BUSY
        except OSError:
            handle.close()
            return None
        return handle

    def _progress(self, job: _Job, done: int, total: int) -> None:
        with self._cv:
            if job.state != RUNNING:
                return
            job.done, job.total = max(0, int(done)), max(0, int(total))
            self._version += 1

    def _charge(self, job: _Job, ledger: str, limit: int) -> bool:
        with self._cv:
            counts = self._ledgers.setdefault(str(ledger), {})
            if sum(counts.values()) >= int(limit):
                return False
            counts[job.job_id] = counts.get(job.job_id, 0) + 1
            self._append(self.budget_journal, {
                "record_type": RECORD_CHARGE,
                "at": utc_now(),
                "instance": self._instance,
                "job_id": job.job_id,
                "key": job.key,
                "ledger": str(ledger),
                "charged": counts[job.job_id],
            })
            return True

    def _end(self, job: _Job, result: JobResult) -> None:
        """Lock held."""

        job.state = result.state
        job.reason = result.reason
        job.calls = max(0, int(result.calls))
        job.basis = result.basis if result.basis is not None else job.basis
        job.answered = dict(plain(result.answered))
        job.unsettled = dict(plain(result.unsettled))
        job.detail = dict(plain(result.detail))
        job.payload = result.payload
        job.ended_at = utc_now()
        job.ended_ts = self._wall_clock()
        if job.started is not None:
            job.run_s = max(0.0, self._clock() - job.started)
            if job.state in STORED_STATES and job.calls:
                self._durations.setdefault(job.task_id, deque(maxlen=HISTORY_RUNS)).append(job.run_s)
        job.work = None
        self._changed(job)

    def _prune(self) -> None:
        if len(self._jobs) <= _KEPT_JOBS:
            return
        latest = {id(job) for job in self._latest.values()}
        for job_id, job in list(self._jobs.items()):
            if len(self._jobs) <= _KEPT_JOBS // 2:
                break
            if job.state in FINAL_STATES and id(job) not in latest:
                del self._jobs[job_id]

    # -- closing ---------------------------------------------------------------

    def close(self, timeout: float = CLOSE_JOIN_S) -> None:
        """See the module docstring; safe to call twice."""

        end = time.monotonic() + max(0.0, float(timeout))
        self._stop()
        with self._cv:
            threads = [thread for thread in self._threads if thread is not threading.current_thread()]
        for thread in threads:
            thread.join(max(0.0, end - time.monotonic()))
        with self._cv:
            for job in self._jobs.values():
                if job.state == RUNNING and job.reason != "closed":
                    # still running past the join: say so now; the worker appends its own end later
                    job.reason = "closed"
                    self._journal(job, state=INTERRUPTED)

    def _stop(self) -> None:
        """Refuse new jobs, interrupt the queued ones and raise the stop signal of the rest."""

        with self._cv:
            if self._closed:
                return
            self._closed = True
            while self._queue:
                job = self._queue.popleft()
                job.state, job.reason, job.work = INTERRUPTED, "closed", None
                job.ended_at, job.ended_ts = utc_now(), self._wall_clock()
                self._changed(job)
            self._cv.notify_all()

    # -- views, journal --------------------------------------------------------

    def _view(self, job: _Job) -> JobView:
        run_s = job.run_s
        if job.state == RUNNING and job.started is not None:
            run_s = max(0.0, self._clock() - job.started)
        return JobView(
            job_id=job.job_id,
            key=job.key,
            task_id=job.task_id,
            scope=dict(job.scope or {}),
            state=job.state,
            origin=job.origin,
            reason=job.reason,
            submitted_at=job.submitted_at,
            started_at=job.started_at,
            ended_at=job.ended_at,
            ended_ts=job.ended_ts,
            done=int(job.done or 0),
            total=int(job.total or 0),
            calls=int(job.calls or 0),
            basis=job.basis,
            answered=dict(job.answered or {}),
            detail=dict(job.detail or {}),
            eta_s=self._eta(job, run_s),
            run_s=run_s,
            previous=bool(job.previous),
            payload=job.payload,
            unsettled=dict(job.unsettled or {}),
        )

    def _eta(self, job: _Job, run_s: float | None) -> float | None:
        if job.state not in ACTIVE_STATES:
            return None
        history = self._durations.get(job.task_id)
        typical = statistics.median(history) if history else job.typical_s
        if typical is None:
            return None
        if job.state == RUNNING:
            return max(MIN_ETA_S, float(typical) - (run_s or 0.0))
        ahead = 0
        for queued in self._queue:
            if queued is job:
                break
            ahead += 1
        return float(typical) * (1 + (ahead + self._running()) / self.workers)

    def _changed(self, job: _Job) -> None:
        """Lock held: journal the job, bump the version, wake the waiters."""

        self._journal(job)
        self._version += 1
        self._cv.notify_all()

    def _journal(self, job: _Job, *, state: str | None = None) -> None:
        self._append(self.journal, {
            "record_type": RECORD_JOB,
            "at": utc_now(),
            "instance": self._instance,
            "job_id": job.job_id,
            "key": job.key,
            "task": job.task_id,
            "scope": job.scope,
            "origin": job.origin,
            "state": state or job.state,
            "reason": job.reason,
            "submitted_at": job.submitted_at,
            "started_at": job.started_at,
            "ended_at": job.ended_at,
            "ended_ts": job.ended_ts,
            "run_s": None if job.run_s is None else round(job.run_s, 3),
            "done": job.done,
            "total": job.total,
            "calls": job.calls,
            "basis": job.basis,
            "answered": job.answered,
            "unsettled": job.unsettled or {},
            "detail": job.detail,
        })

    def _append(self, path: Path | None, record: Mapping[str, Any]) -> None:
        if path is None:
            return
        try:
            line = self._redact(json.dumps(plain(record), ensure_ascii=False, sort_keys=True, separators=(",", ":")))
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)  # released when the file closes
                handle.write(line + "\n")
        except (OSError, TypeError, ValueError) as error:  # a journal that fails never fails the job
            note = f"jobs journal: {type(error).__name__}"
            if note not in self.errors:
                self.errors.append(note)

    def _read(self, path: Path | None, record_type: str) -> list[dict[str, Any]]:
        if path is None or not path.is_file():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            self.errors.append(f"jobs journal: {type(error).__name__}")
            return []
        records = []
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("record_type") == record_type:
                records.append(record)
        return records

    def _load(self) -> None:
        for record in self._read(self.budget_journal, RECORD_CHARGE):
            ledger, job_id = record.get("ledger"), record.get("job_id")
            if isinstance(ledger, str) and isinstance(job_id, str):
                counts = self._ledgers.setdefault(ledger, {})
                counts[job_id] = max(counts.get(job_id, 0), _count(record.get("charged")))
        for record in self._read(self.journal, RECORD_JOB):
            key, state = record.get("key"), record.get("state")
            if not isinstance(key, str) or not key or state not in JOB_STATES:
                continue
            reason = record.get("reason")
            if state in ACTIVE_STATES:
                state, reason = INTERRUPTED, "process_ended"
            run_s, ended_ts = record.get("run_s"), record.get("ended_ts")
            job = _Job(
                job_id=str(record.get("job_id") or ""),
                key=key,
                task_id=str(record.get("task") or ""),
                scope=record.get("scope") if isinstance(record.get("scope"), dict) else {},
                origin=str(record.get("origin") or ""),
                state=state,
                reason=reason if isinstance(reason, str) else None,
                submitted_at=record.get("submitted_at"),
                started_at=record.get("started_at"),
                ended_at=record.get("ended_at"),
                ended_ts=float(ended_ts) if isinstance(ended_ts, (int, float)) else None,
                run_s=float(run_s) if isinstance(run_s, (int, float)) else None,
                done=_count(record.get("done")),
                total=_count(record.get("total")),
                calls=_count(record.get("calls")),
                basis=record.get("basis") if isinstance(record.get("basis"), str) else None,
                answered=record.get("answered") if isinstance(record.get("answered"), dict) else {},
                unsettled=record.get("unsettled") if isinstance(record.get("unsettled"), dict) else {},
                detail=record.get("detail") if isinstance(record.get("detail"), dict) else {},
                previous=True,
            )
            self._latest[key] = job
            if state in STORED_STATES and job.calls and job.run_s is not None:
                self._durations.setdefault(job.task_id, deque(maxlen=HISTORY_RUNS)).append(job.run_s)


def _count(value: Any) -> int:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _key_lock_path(journal: Path, key: str) -> Path:
    return journal.parent / LOCKS_DIR / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".lock")


def _lock_exclusive(handle: Any) -> None:
    """Takes ``handle``'s exclusive lock. Only a job holds it exclusively, so while the
    shared lock can still be had the key is held by looks, which let go at once: tried
    again until ``KEY_LOCK_RETRY_S``. ``BlockingIOError`` when a job holds it (at once)
    or when looks still hold it then."""

    end = time.monotonic() + KEY_LOCK_RETRY_S
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)  # raises while a job holds it
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            if time.monotonic() >= end:
                raise
        time.sleep(_KEY_LOCK_STEP_S)


def _key_held(journal: Path, key: str) -> bool:
    """Whether a job of any table holds ``key``'s lock; creates nothing (no lock file: no job
    ever ran the key)."""

    if fcntl is None:
        return False
    try:
        handle = _key_lock_path(journal, key).open("r")
    except OSError:
        return False
    with handle:  # closing it drops the shared lock
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
    return False


# --------------------------------------------------------------------------- one table per journal

_OPEN: dict[str, list[Any]] = {}  # resolved journal path → [table, holders]
_OPEN_LOCK = threading.Lock()
_LIVE: "weakref.WeakSet[AssistJobs]" = weakref.WeakSet()


def _resolved(journal: str | Path) -> str:
    return str(Path(journal).expanduser().resolve())


def open_jobs(journal: str | Path, **kwargs: Any) -> AssistJobs:
    """The process's table for ``journal`` (opened on first use); pair with ``release_jobs``."""

    path = _resolved(journal)
    with _OPEN_LOCK:
        entry = _OPEN.get(path)
        if entry is None or entry[0].closed:
            entry = _OPEN[path] = [AssistJobs(path, **kwargs), 0]
        entry[1] += 1
        return entry[0]


def release_jobs(jobs: AssistJobs, *, timeout: float = CLOSE_JOIN_S) -> None:
    """Drops one hold on a table from ``open_jobs``; the last one closes it. A table not
    opened through ``open_jobs`` is closed at once."""

    with _OPEN_LOCK:
        for path, entry in list(_OPEN.items()):
            if entry[0] is jobs:
                entry[1] -= 1
                if entry[1] > 0:
                    return
                del _OPEN[path]
                break
    jobs.close(timeout)


def key_status(journal: str | Path, key: str) -> tuple[JobView | None, bool]:
    """``(job, held_elsewhere)`` of ``key`` for a reader that opens no table: ``job`` is the
    key's job queued or running in the process's table for ``journal`` while one is open,
    ``held_elsewhere`` whether another table holds the key's lock. With no table open the
    journal is not read and nothing is written; only the key's lock is looked at (a table
    read back from the journal has no job queued or running, so it could tell no more)."""

    path = _resolved(journal)
    with _OPEN_LOCK:
        entry = _OPEN.get(path)
        table = entry[0] if entry is not None and not entry[0].closed else None
        if table is not None:
            entry[1] += 1
    if table is None:
        return None, _key_held(Path(path), key)
    try:
        job = table.latest(key)
        if job is not None and job.active:
            return job, False
        return None, table.held_elsewhere(key)
    finally:
        release_jobs(table)


def close_all_jobs(timeout: float = CLOSE_JOIN_S) -> None:
    """Closes every table of the process (the ``atexit`` hook; the bridge may call it on shutdown)."""

    with _OPEN_LOCK:
        _OPEN.clear()
    tables = list(_LIVE)
    for table in tables:  # raise every stop signal first, then join within one timeout
        table._stop()
    end = time.monotonic() + max(0.0, float(timeout))
    for table in tables:
        table.close(max(0.0, end - time.monotonic()))


atexit.register(close_all_jobs)


__all__ = [
    "ACTIVE_STATES",
    "AssistJobs",
    "BUDGET_JOURNAL",
    "CLOSE_JOIN_S",
    "COMPLETED",
    "DEFAULT_JOB_WORKERS",
    "FAILED",
    "FINAL_STATES",
    "INTERRUPTED",
    "JOB_STATES",
    "JobControl",
    "JobResult",
    "JobView",
    "JobsClosed",
    "KEY_LOCK_RETRY_S",
    "LOCKS_DIR",
    "PARTIAL",
    "QUEUED",
    "RECORD_CHARGE",
    "RECORD_JOB",
    "RUNNING",
    "RUNNING_ELSEWHERE",
    "STORED_STATES",
    "close_all_jobs",
    "key_status",
    "open_jobs",
    "release_jobs",
]
