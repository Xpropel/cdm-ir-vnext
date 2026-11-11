"""Assist budget (§3.11): run deadline, request cap, per-session quota.

Tool timeouts do not kill worker threads, so the runner stops itself: no
request starts with less than ``min_call_s`` left, every request gets a
timeout no longer than the time left before the run deadline, and a request
still running ``abandon_grace_s`` after its own timeout (or after the run
deadline) is abandoned — the run returns without it. Retrying is the
provider's job, inside that timeout (the DeepSeek backend retries 429, 5xx and
timeouts once); the runner never resends a request.

A request is admitted only after it holds a slot of the process-wide
concurrency gate; admission then counts it against ``max_calls`` and reserves
its timeout in the session quota, and the actual seconds are settled when it
ends or is abandoned. A session hook that raises blocks the request (or, in
``settle``, is recorded in ``BudgetTracker.errors``); it never fails the run.

Several drawings in one agent session share one quota; each run gets its own
budget and the runner settles every request it admitted, also when a run is
cut short::

    quota = config.new_session_quota()          # once per agent session
    if not quota.begin_tool_call():             # once per assist tool call
        return refuse("session_quota")
    started = time.monotonic()
    for drawing in drawings:
        budget = AssistBudget.for_tool(tool_timeout_s, max_calls=1,
                                       started_at=started, session=quota)
        outcome = runner.run(task, cases_for(drawing), budget)
        if outcome.status is AssistStatus.BUDGET_EXHAUSTED:
            break                               # deadline, max calls or quota spent
    quota.snapshot()                            # tool calls, seconds used / reserved

A tool timeout under ``DEFAULT_MIN_CALL_S / INTERNAL_DEADLINE_FRACTION`` (about 2.7 s)
sends no request at all: the run window is 75 % of it, less than ``min_call_s``.

Thinking levels. Each task declares one (``thinking``, default ``"max"``); its request
budgets come from ``LEVEL_BUDGETS`` unless the ``AssistBudget`` sets them: the cap of one
request (``call_timeout_s``), the least time a request may start with (``min_call_s``; an
explicit value can only raise it above the level's floor), the output budget sent with
every request (``max_tokens``) and a session quota that fits (``session_s``). A run whose
window or request cap is below the level's floor sends nothing and returns
``budget_exhausted`` / ``budget_too_small_for_level``: a 30–60 s tool call (22.5–45 s
window) cannot run ``high`` or ``max``.

Background jobs (``jobs``). ``AssistBudget.for_job`` gives every request the level's
whole cap and the run a window of ``ceil(calls / concurrency) + JOB_SPARE_WAVES``
requests at that cap, for at most ``JOB_MAX_CALLS`` requests: at ``max`` a 16-call
read-through fits even if every request runs to its 600 s cap. A job is charged to no
agent session; the session that polls for it spends ``SESSION_MAX_WAIT_S`` of waiting at
most. ``stop`` (a callable) ends a run early: nothing more is sent, and requests in
flight are abandoned within ``STOP_POLL_S`` (``OutcomeReason.STOPPED``).
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .contract import OutcomeReason


INTERNAL_DEADLINE_FRACTION = 0.75
DEFAULT_TIMEOUT_S = 20.0
DEFAULT_CALL_TIMEOUT_S = 20.0
DEFAULT_MIN_CALL_S = 2.0
DEFAULT_TOOL_CONCURRENCY = 4
DEFAULT_SPLIT_ALLOWANCE = 2
DEFAULT_ABANDON_GRACE_S = 1.0
SESSION_MAX_TOOL_CALLS = 12
SESSION_MAX_SECONDS = 120.0
SESSION_MAX_WAIT_S = 180.0  # seconds one session's tool calls may wait for background jobs
THINKING_LEVELS = ("off", "low", "high", "max")
JOB_MAX_CALLS = 16  # requests of one background job: a cross-sheet read-through is 13–16
JOB_SPARE_WAVES = 2  # requests at the cap a job window holds beyond its own: slots, splits
STOP_POLL_S = 0.25  # a stoppable run looks at its stop signal at least this often


@dataclass(frozen=True, slots=True)
class LevelBudget:
    """Request budgets of one thinking level (see the module docstring)."""

    call_timeout_s: float
    min_call_s: float
    max_tokens: int
    session_s: float


# deepseek-flash, measured 2026-11-10/11: closed choice took ~50 s (p50) at high and
# ~98 s at max, 170 s at most; a read-through at max with ~46K tokens in took 115 s
# (median), 233 s (p90), 314 s at most. "off" keeps the budgets above (4096 tokens, the
# backend's default for calls without thinking). The floors are about the closed-choice
# p50 rounded up; the caps are 3x the longest high call and the planner's 600 s for max;
# the output budgets are the backend's level defaults (3x the largest output measured);
# a session fits two requests at the cap. "low" was not measured on assist tasks and
# gets the budgets of "high" with the backend's smaller output budget.
LEVEL_BUDGETS: dict[str, LevelBudget] = {
    "off": LevelBudget(DEFAULT_CALL_TIMEOUT_S, DEFAULT_MIN_CALL_S, 4096, SESSION_MAX_SECONDS),
    "low": LevelBudget(300.0, 60.0, 32_768, 600.0),
    "high": LevelBudget(300.0, 60.0, 65_536, 600.0),
    "max": LevelBudget(600.0, 120.0, 131_072, 1200.0),
}


def level_budget(level: str) -> LevelBudget:
    """``LEVEL_BUDGETS[level]``; ValueError for anything but ``THINKING_LEVELS``."""

    budget = LEVEL_BUDGETS.get(level) if isinstance(level, str) else None
    if budget is None:
        raise ValueError(f"thinking level must be one of {', '.join(THINKING_LEVELS)}, not {level!r}")
    return budget


class SessionQuotaHook(Protocol):
    """Per-session quota consulted by the runner around every model request.

    ``reserve(seconds, min_seconds=…)`` → granted seconds or None, and
    ``settle(granted, used)`` are optional: with them the runner reserves a
    request's timeout at admission (so concurrent runs cannot overspend) and
    settles the seconds actually used; without them it only checks
    ``remaining_seconds`` before and ``charge``s after.
    """

    def admit_request(self) -> bool: ...

    def remaining_seconds(self) -> float | None: ...

    def charge(self, seconds: float) -> None: ...


@dataclass(frozen=True, slots=True)
class AssistBudget:
    timeout_s: float = DEFAULT_TIMEOUT_S  # wall clock for the whole run
    max_calls: int = 1  # model requests this run may send, besides the split allowance
    deadline: float | None = None  # absolute deadline on the runner clock, shared by several runs
    call_timeout_s: float | None = None  # cap of one request; None: the task level's
    min_call_s: float | None = None  # no request starts with less time left; None: the task level's
    max_concurrency: int = DEFAULT_TOOL_CONCURRENCY  # requests in flight within this run
    split_on_truncation: bool = True  # halve the batch once after finish_reason=length
    session: SessionQuotaHook | None = None
    split_allowance: int = DEFAULT_SPLIT_ALLOWANCE  # extra requests only the halves of a truncated batch may use
    abandon_grace_s: float = DEFAULT_ABANDON_GRACE_S  # a request is abandoned this long after its timeout
    stop: Callable[[], bool] | None = None  # True: send nothing more, abandon what is in flight

    def __post_init__(self) -> None:
        if not self.timeout_s > 0:
            raise ValueError("timeout_s must be > 0")
        for name in ("max_calls", "split_allowance"):
            value = getattr(self, name)
            if isinstance(value, bool) or int(value) != value or value < 0:
                raise ValueError(f"{name} must be an integer >= 0")
        if self.call_timeout_s is not None and not self.call_timeout_s > 0:
            raise ValueError("call_timeout_s must be > 0")
        if self.min_call_s is not None and not self.min_call_s >= 0:
            raise ValueError("min_call_s must be >= 0")
        if not self.abandon_grace_s >= 0:
            raise ValueError("abandon_grace_s must be >= 0")
        if int(self.max_concurrency) < 1:
            raise ValueError("max_concurrency must be >= 1")

    @classmethod
    def for_tool(
        cls,
        tool_timeout_s: float,
        *,
        max_calls: int,
        started_at: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        session: SessionQuotaHook | None = None,
        **overrides: Any,
    ) -> "AssistBudget":
        """Budget of one tool call: internal deadline at 75 % of the tool timeout."""

        start = clock() if started_at is None else float(started_at)
        window = float(tool_timeout_s) * INTERNAL_DEADLINE_FRACTION
        return cls(
            timeout_s=window,
            max_calls=max_calls,
            deadline=start + window,
            session=session,
            **overrides,
        )

    @classmethod
    def for_job(
        cls,
        level: str,
        *,
        planned: int,
        started_at: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_calls: int = JOB_MAX_CALLS,
        max_concurrency: int = DEFAULT_TOOL_CONCURRENCY,
        stop: Callable[[], bool] | None = None,
        **overrides: Any,
    ) -> "AssistBudget":
        """Budget of one background job of ``planned`` requests (see the module docstring)."""

        levels = level_budget(level)
        start = clock() if started_at is None else float(started_at)
        calls = max(1, min(int(planned), int(max_calls)))
        waves = math.ceil(calls / max(1, int(max_concurrency))) + JOB_SPARE_WAVES
        window = waves * levels.call_timeout_s
        return cls(
            timeout_s=window,
            max_calls=max_calls,
            deadline=start + window,
            call_timeout_s=levels.call_timeout_s,
            min_call_s=levels.min_call_s,
            max_concurrency=max_concurrency,
            stop=stop,
            **overrides,
        )


class BudgetTracker:
    """Budget state of one run. Admission runs on the coordinating thread only.

    ``deadline`` and ``abandon_at`` (deadline + grace) are fixed when the run
    starts; nothing of the run is waited for after ``abandon_at``. The same
    window also runs on the real monotonic clock (``real_deadline``,
    ``real_abandon_at``), so an injected clock that stops cannot stretch it.
    ``call_cap`` and ``floor`` are the budget's request cap and start floor,
    filled in from the task's thinking ``level``.
    """

    def __init__(
        self, budget: AssistBudget, *, clock: Callable[[], float] = time.monotonic, level: str = "off"
    ) -> None:
        levels = level_budget(level)
        self.budget = budget
        self.level = level
        self.call_cap = levels.call_timeout_s if budget.call_timeout_s is None else float(budget.call_timeout_s)
        floor = levels.min_call_s if budget.min_call_s is None else float(budget.min_call_s)
        self.floor = floor if level == "off" else max(floor, levels.min_call_s)
        self._clock = clock
        self.started_at = clock()
        real_started = time.monotonic()
        deadline = self.started_at + budget.timeout_s
        if budget.deadline is not None:
            deadline = min(deadline, float(budget.deadline))
        self.deadline = deadline
        self.abandon_at = deadline + budget.abandon_grace_s
        self.real_deadline = real_started + (deadline - self.started_at)
        self.real_abandon_at = self.real_deadline + budget.abandon_grace_s
        self.normal_calls = 0
        self.split_calls = 0
        self.charged_s = 0.0
        self.errors: list[str] = []  # session hook failures (the runner reports them)
        self._lock = threading.Lock()

    @property
    def reserved(self) -> int:
        """Requests admitted so far (split halves included)."""

        return self.normal_calls + self.split_calls

    def elapsed(self) -> float:
        return self._clock() - self.started_at

    def run_remaining(self) -> float:
        return self.deadline - self._clock()

    def real_remaining(self) -> float:
        return self.real_deadline - time.monotonic()

    def abandon_left(self) -> float:
        """Seconds until the run gives up waiting, on whichever clock is earlier."""

        return min(self.abandon_at - self._clock(), self.real_abandon_at - time.monotonic())

    def _hook_failed(self, name: str, error: BaseException) -> None:
        with self._lock:
            self.errors.append(f"session {name} failed ({type(error).__name__})")

    def session_remaining(self) -> float | None:
        """Seconds left in the session quota; 0 when the hook fails or reports nonsense."""

        session = self.budget.session
        if session is None:
            return None
        try:
            left = session.remaining_seconds()
            if left is None:
                return None
            left = float(left)
        except Exception as error:  # noqa: BLE001 - a broken hook blocks requests
            self._hook_failed("remaining_seconds", error)
            return 0.0
        return left if math.isfinite(left) else 0.0

    def remaining(self) -> float:
        left = self.run_remaining()
        session_left = self.session_remaining()
        return left if session_left is None else min(left, session_left)

    def calls_left(self, *, split: bool = False) -> int:
        """Requests still admissible; halves of a truncated batch may also use the split allowance."""

        overflow = max(0, self.split_calls - self.budget.split_allowance)
        normal = max(0, self.budget.max_calls - self.normal_calls - overflow)
        if not split:
            return normal
        return normal + max(0, self.budget.split_allowance - self.split_calls)

    def can_split(self) -> bool:
        return self.budget.split_on_truncation and self.calls_left(split=True) >= 2

    @property
    def stoppable(self) -> bool:
        return self.budget.stop is not None

    def stopped(self) -> bool:
        """The budget's stop signal is up; a signal that raises counts as up."""

        stop = self.budget.stop
        if stop is None:
            return False
        try:
            return bool(stop())
        except Exception as error:  # noqa: BLE001 - a broken signal stops the run
            self._hook_failed("stop", error)
            return True

    def blocked_reason(self, *, split: bool = False, count_call: bool = True) -> OutcomeReason | None:
        """Why another request may not start now, or None.

        ``count_call=False`` checks time and session only (the vision
        self-check, which is not a task call).
        """

        if self.stopped():
            return OutcomeReason.STOPPED
        if count_call and self.calls_left(split=split) <= 0:
            return OutcomeReason.MAX_CALLS
        floor = self.floor
        session = self.budget.session
        if session is not None:
            session_left = self.session_remaining()
            try:
                admitted = bool(session.admit_request())
            except Exception as error:  # noqa: BLE001 - a broken hook blocks requests
                self._hook_failed("admit_request", error)
                admitted = False
            if not admitted or (
                session_left is not None and (session_left <= 0 or session_left < floor)
            ):
                return OutcomeReason.SESSION_QUOTA
        left = min(self.run_remaining(), self.real_remaining())
        if left <= 0 or left < floor:
            return OutcomeReason.DEADLINE
        return None

    def admit(
        self, *, split: bool = False, count_call: bool = True, call_cap: float | None = None
    ) -> tuple[float, float | None] | OutcomeReason:
        """Admit one request: ``(timeout_s, reserved session seconds or None)``,
        or the reason it may not start. Settle every admitted request.

        ``call_cap`` lowers the request cap for this request only (the vision
        self-check is an "off" request whatever the task's level)."""

        reason = self.blocked_reason(split=split, count_call=count_call)
        if reason is not None:
            return reason
        cap = self.call_cap if call_cap is None else min(self.call_cap, float(call_cap))
        timeout = min(cap, self.run_remaining())
        granted: float | None = None
        session = self.budget.session
        if session is not None:
            reserve = getattr(session, "reserve", None)
            if callable(reserve):
                try:
                    granted = reserve(timeout, min_seconds=self.floor)
                    granted = None if granted is None else float(granted)
                except Exception as error:  # noqa: BLE001 - a broken hook blocks requests
                    self._hook_failed("reserve", error)
                    granted = None
                if granted is None or not math.isfinite(granted) or granted <= 0:
                    return OutcomeReason.SESSION_QUOTA
                timeout = min(timeout, granted)
            else:
                session_left = self.session_remaining()
                if session_left is not None:
                    timeout = min(timeout, session_left)
        if count_call:
            if split:
                self.split_calls += 1
            else:
                self.normal_calls += 1
        return max(0.0, timeout), granted

    def settle(self, granted: float | None, used: float) -> None:
        """Charge ``used`` seconds and release the reservation; never raises."""

        try:
            used = float(used)
        except (TypeError, ValueError):
            used = 0.0
        used = used if math.isfinite(used) and used > 0 else 0.0
        with self._lock:
            self.charged_s += used
        session = self.budget.session
        if session is None:
            return
        try:
            settle = getattr(session, "settle", None)
            if granted is not None and callable(settle):
                settle(granted, used)
            else:
                session.charge(used)
        except Exception as error:  # noqa: BLE001 - recorded; the run goes on
            self._hook_failed("settle", error)

    def reserve(self) -> None:
        self.normal_calls += 1

    def call_timeout(self) -> float:
        return max(0.0, min(self.call_cap, self.remaining()))

    def too_small_for_level(self) -> bool:
        """The run window or the request cap is below the start floor of a thinking level
        (``floor``: the level's, or the budget's ``min_call_s`` where that is higher)."""

        if self.level == "off":
            return False
        return min(self.run_remaining(), self.real_remaining(), self.call_cap) < self.floor

    def charge(self, seconds: float) -> None:
        self.settle(None, seconds)


class SessionQuota:
    """Default session quota (§3.11): assist tool calls and cumulative request seconds.

    The capability layer calls ``begin_tool_call`` once per assist tool call;
    the runner reserves each request's timeout at admission (``reserve``) and
    settles the seconds it used (``settle``). Reserved seconds count as spent
    until settled. Thread-safe.
    """

    def __init__(
        self,
        *,
        max_tool_calls: int = SESSION_MAX_TOOL_CALLS,
        max_seconds: float = SESSION_MAX_SECONDS,
    ) -> None:
        if int(max_tool_calls) < 0 or max_seconds < 0:
            raise ValueError("session quota limits must be >= 0")
        self.max_tool_calls = int(max_tool_calls)
        self.max_seconds = float(max_seconds)
        self._tool_calls = 0
        self._seconds = 0.0
        self._reserved = 0.0
        self._lock = threading.Lock()

    def begin_tool_call(self) -> bool:
        with self._lock:
            self._tool_calls += 1
            return self._tool_calls <= self.max_tool_calls

    def _free(self) -> float:
        return self.max_seconds - self._seconds - self._reserved

    def admit_request(self) -> bool:
        with self._lock:
            return self._tool_calls <= self.max_tool_calls and self._free() > 0

    def remaining_seconds(self) -> float:
        with self._lock:
            return max(0.0, self._free())

    def reserve(self, seconds: float, *, min_seconds: float = 0.0) -> float | None:
        """Reserve up to ``seconds``; None when less than ``min_seconds`` (or nothing) is free."""

        with self._lock:
            if self._tool_calls > self.max_tool_calls:
                return None
            free = self._free()
            if free <= 0 or free < min_seconds:
                return None
            granted = min(max(0.0, float(seconds)), free)
            if granted <= 0:
                return None
            self._reserved += granted
            return granted

    def settle(self, granted: float, used: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - max(0.0, float(granted)))
            self._seconds += max(0.0, float(used))

    def charge(self, seconds: float) -> None:
        with self._lock:
            self._seconds += max(0.0, float(seconds))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "tool_calls": self._tool_calls,
                "max_tool_calls": self.max_tool_calls,
                "seconds_used": round(self._seconds, 3),
                "seconds_reserved": round(self._reserved, 3),
                "max_seconds": self.max_seconds,
            }


def level_session_quota(level: str = "off", *, max_tool_calls: int = SESSION_MAX_TOOL_CALLS) -> SessionQuota:
    """A session quota sized for ``level``: ``LEVEL_BUDGETS[level].session_s`` seconds
    (never less than ``SESSION_MAX_SECONDS``), two requests at the level's cap."""

    return SessionQuota(
        max_tool_calls=max_tool_calls,
        max_seconds=max(SESSION_MAX_SECONDS, level_budget(level).session_s),
    )


class SessionQuotaBook:
    """(``session_ref``, thinking level) → ``SessionQuota``, created on first use by
    ``factory(level)`` (default ``level_session_quota``; the capability layer passes
    ``AssistConfig.new_session_quota``, which honours the project's
    ``max_calls_per_session``). Each level of a session has its own quota, so a
    session's "off" calls never wait for seconds its "max" calls reserved. At most
    ``max_sessions`` sessions are kept, least recently used first out. Thread-safe."""

    def __init__(
        self,
        factory: Callable[[str], SessionQuota] | None = None,
        *,
        max_sessions: int = 256,
    ) -> None:
        if int(max_sessions) < 1:
            raise ValueError("max_sessions must be >= 1")
        self._factory = factory or level_session_quota
        self.max_sessions = int(max_sessions)
        self._sessions: OrderedDict[str, dict[str, SessionQuota]] = OrderedDict()
        self._lock = threading.Lock()

    def for_session(self, session_ref: str, level: str = "off") -> SessionQuota:
        level_budget(level)
        ref = str(session_ref)
        with self._lock:
            levels = self._sessions.get(ref)
            if levels is None:
                while len(self._sessions) >= self.max_sessions:
                    self._sessions.popitem(last=False)
                levels = self._sessions[ref] = {}
            self._sessions.move_to_end(ref)
            quota = levels.get(level)
            if quota is None:
                quota = levels[level] = self._factory(level)
            return quota


__all__ = [
    "AssistBudget",
    "BudgetTracker",
    "DEFAULT_ABANDON_GRACE_S",
    "DEFAULT_CALL_TIMEOUT_S",
    "DEFAULT_MIN_CALL_S",
    "DEFAULT_SPLIT_ALLOWANCE",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_TOOL_CONCURRENCY",
    "INTERNAL_DEADLINE_FRACTION",
    "JOB_MAX_CALLS",
    "JOB_SPARE_WAVES",
    "LEVEL_BUDGETS",
    "LevelBudget",
    "SESSION_MAX_SECONDS",
    "SESSION_MAX_TOOL_CALLS",
    "SESSION_MAX_WAIT_S",
    "STOP_POLL_S",
    "SessionQuota",
    "SessionQuotaBook",
    "SessionQuotaHook",
    "THINKING_LEVELS",
    "level_budget",
    "level_session_quota",
]
