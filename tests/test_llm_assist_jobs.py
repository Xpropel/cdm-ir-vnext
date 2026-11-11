"""Background assist jobs (``cdm_ir.llm.assist.jobs``), the job budget and the stop signal
of a run. Work is scripted; nothing touches the network."""

from __future__ import annotations

import contextlib
import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from pathlib import Path
from typing import Any
from unittest import mock

from cdm_ir.llm.assist import (
    JOB_MAX_CALLS,
    AssistBudget,
    AssistConfig,
    AssistEvidence,
    AssistJobs,
    AssistOption,
    AssistRequest,
    AssistRunner,
    AssistStatus,
    ClosedChoiceTask,
    JobResult,
    JobsClosed,
    ProjectAssistSettings,
    ScriptedProvider,
    close_all_jobs,
    key_status,
    level_budget,
    open_jobs,
    release_jobs,
)
from cdm_ir.llm.assist import jobs as jobs_module
from cdm_ir.llm.assist import runner as runner_module
from cdm_ir.llm.assist.budget import JOB_SPARE_WAVES, STOP_POLL_S
from cdm_ir.llm.assist.jobs import (
    BUDGET_JOURNAL,
    COMPLETED,
    FAILED,
    INTERRUPTED,
    LOCKS_DIR,
    MIN_ETA_S,
    PARTIAL,
    QUEUED,
    RUNNING,
    RUNNING_ELSEWHERE,
)


ON = AssistConfig(assist_enabled=True, project=ProjectAssistSettings(enabled=True))
WAIT = 5.0


class Gate:
    """Work that reports progress, then blocks until released or (if ``stoppable``) stopped."""

    def __init__(self, result: JobResult | None = None, *, stoppable: bool = True) -> None:
        self.result = result or JobResult(COMPLETED, calls=1)
        self.stoppable = stoppable
        self.started = threading.Event()
        self.release = threading.Event()
        self.controls: list[Any] = []

    def __call__(self, control) -> JobResult:
        self.controls.append(control)
        control.progress(1, 3)
        self.started.set()
        while not self.release.wait(0.01):
            if self.stoppable and control.stopped():
                return JobResult(INTERRUPTED, "stopped")
        return self.result


def journal_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def until(predicate, timeout: float = WAIT) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class JobsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="assist-jobs-")
        self.addCleanup(tmp.cleanup)
        self.journal = Path(tmp.name) / "assist" / "jobs.jsonl"

    def table(self, **kwargs: Any) -> AssistJobs:
        jobs = AssistJobs(self.journal, **kwargs)
        self.addCleanup(jobs.close, 1.0)
        return jobs

    def gate(self, *args: Any, **kwargs: Any) -> Gate:
        gate = Gate(*args, **kwargs)
        self.addCleanup(gate.release.set)
        return gate


class LifecycleTests(JobsTestCase):
    def test_submit_runs_reports_progress_and_ends(self) -> None:
        jobs = self.table(workers=1)
        result = JobResult(
            COMPLETED, calls=2, basis="basis:1", answered={"fp:1": "accepted"}, detail={"proposals": 1}, payload="kept here",
        )
        gate = self.gate(result)
        view, joined = jobs.submit("t.a:project:k", gate, task_id="t.a", scope={"kind": "project"}, total=3, typical_s=100.0)
        self.assertFalse(joined)
        self.assertIn(view.state, (QUEUED, RUNNING))
        self.assertTrue(gate.started.wait(WAIT))
        running = jobs.get(view.job_id)
        self.assertEqual((running.state, running.done, running.total), (RUNNING, 1, 3))
        self.assertGreaterEqual(running.eta_s, MIN_ETA_S)
        self.assertLessEqual(running.eta_s, 100.0)
        self.assertIn("eta_s", running.block())
        self.assertEqual(jobs.wait([view.job_id], 0.05)[0].state, RUNNING)

        gate.release.set()
        [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual(ended.state, COMPLETED)
        self.assertEqual((ended.calls, ended.basis, ended.answered, ended.detail), (2, "basis:1", {"fp:1": "accepted"}, {"proposals": 1}))
        self.assertEqual(ended.payload, "kept here")
        self.assertIsNotNone(ended.run_s)
        self.assertIsNone(ended.eta_s)
        self.assertNotIn("eta_s", ended.block())
        self.assertTrue(ended.stored)
        self.assertEqual(jobs.latest("t.a:project:k").job_id, view.job_id)
        self.assertEqual([job.job_id for job in jobs.ended()], [view.job_id])

        lines = journal_lines(self.journal)
        self.assertEqual([line["state"] for line in lines], [QUEUED, RUNNING, COMPLETED])
        self.assertEqual({line["record_type"] for line in lines}, {"assist_job"})
        self.assertFalse(any("payload" in line or "prompt" in line for line in lines))
        self.assertEqual(lines[-1]["answered"], {"fp:1": "accepted"})

    def test_the_same_key_joins_the_job_in_flight_and_a_later_one_starts_anew(self) -> None:
        jobs = self.table()
        gate = self.gate(JobResult(COMPLETED, calls=1, payload="first"))
        never = mock.Mock(side_effect=AssertionError("a joined submission must not run"))
        first, joined = jobs.submit("k", gate, task_id="t.a")
        self.assertFalse(joined)
        again, joined = jobs.submit("k", never, task_id="t.a")
        self.assertTrue(joined)
        self.assertEqual(again.job_id, first.job_id)
        other, joined = jobs.submit("k2", self.gate(), task_id="t.a")
        self.assertFalse(joined)
        self.assertNotEqual(other.job_id, first.job_id)
        gate.release.set()
        self.assertEqual(jobs.wait([first.job_id], WAIT)[0].payload, "first")
        later, joined = jobs.submit("k", self.gate(), task_id="t.a")
        self.assertFalse(joined)
        self.assertNotEqual(later.job_id, first.job_id)
        self.assertIsNone(jobs.get(first.job_id).payload)  # only a key's latest job keeps its run
        never.assert_not_called()

    def test_workers_bound_the_jobs_running_at_once_and_queued_ones_wait_longer(self) -> None:
        jobs = self.table(workers=2)
        gates = [self.gate() for _ in range(3)]
        views = [jobs.submit(f"k{index}", gate, task_id="t.a", typical_s=100.0)[0] for index, gate in enumerate(gates)]
        self.assertTrue(gates[0].started.wait(WAIT) and gates[1].started.wait(WAIT))
        self.assertFalse(gates[2].started.wait(0.1))
        states = [jobs.get(view.job_id).state for view in views]
        self.assertEqual(states, [RUNNING, RUNNING, QUEUED])
        self.assertLessEqual(len(jobs._threads), 2)
        queued = jobs.get(views[2].job_id)
        self.assertGreater(queued.eta_s, jobs.get(views[0].job_id).eta_s)
        self.assertEqual(queued.eta_s, 200.0)
        for gate in gates:
            gate.release.set()
        self.assertEqual({view.state for view in jobs.wait([view.job_id for view in views], WAIT)}, {COMPLETED})
        self.assertTrue(until(lambda: not any(thread.is_alive() for thread in jobs._threads)))

    def test_work_that_raises_fails_its_job_and_the_journal_keeps_no_message(self) -> None:
        jobs = self.table()

        def boom(control):
            raise RuntimeError("sk-live-abcdef0123456789 leaked")

        view, _ = jobs.submit("k", boom, task_id="t.a")
        [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual((ended.state, ended.reason, ended.detail), (FAILED, "job_error", {"error": "RuntimeError"}))
        odd, _ = jobs.submit("k2", lambda control: "not a result", task_id="t.a")
        self.assertEqual(jobs.wait([odd.job_id], WAIT)[0].reason, "job_error")
        text = self.journal.read_text(encoding="utf-8")
        self.assertNotIn("sk-live", text)
        self.assertNotIn("leaked", text)
        with self.assertRaises(ValueError):
            JobResult(RUNNING)
        with self.assertRaises(ValueError):
            jobs.submit("", boom, task_id="t.a")

    def test_eta_comes_from_the_tasks_finished_runs(self) -> None:
        clock = [0.0]
        jobs = self.table(workers=1, clock=lambda: clock[0])
        for seconds, result in (
            (40.0, JobResult(COMPLETED, calls=1)),
            (60.0, JobResult(COMPLETED, calls=1)),
            (80.0, JobResult(COMPLETED, calls=1)),
            (900.0, JobResult(FAILED, "invalid_output", calls=1)),  # failed runs and runs that sent
            (700.0, JobResult(COMPLETED, calls=0)),  # nothing say nothing about how long a run takes
        ):
            gate = self.gate(result)
            view, _ = jobs.submit(f"k{seconds}", gate, task_id="t.a", typical_s=500.0)
            self.assertTrue(gate.started.wait(WAIT))
            clock[0] += seconds
            gate.release.set()
            jobs.wait([view.job_id], WAIT)
        gate = self.gate()
        view, _ = jobs.submit("k-next", gate, task_id="t.a", typical_s=500.0)
        self.assertTrue(gate.started.wait(WAIT))
        clock[0] += 10.0
        self.assertEqual(jobs.get(view.job_id).eta_s, 50.0)  # median 60 less the 10 s run so far
        other, _ = jobs.submit("k-other", self.gate(), task_id="t.b", typical_s=500.0)
        self.assertEqual(jobs.get(other.job_id).eta_s, 1000.0)  # no history: typical, one job ahead


class CloseTests(JobsTestCase):
    def test_close_stops_running_jobs_interrupts_queued_ones_and_refuses_new_ones(self) -> None:
        jobs = self.table(workers=1)
        running, queued = self.gate(), self.gate()
        first, _ = jobs.submit("k1", running, task_id="t.a")
        second, _ = jobs.submit("k2", queued, task_id="t.a")
        self.assertTrue(running.started.wait(WAIT))
        threads = set(jobs._threads)
        started = time.monotonic()
        jobs.close(2.0)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(running.controls[0].stopped())
        self.assertEqual((jobs.get(first.job_id).state, jobs.get(first.job_id).reason), (INTERRUPTED, "stopped"))
        self.assertEqual((jobs.get(second.job_id).state, jobs.get(second.job_id).reason), (INTERRUPTED, "closed"))
        self.assertFalse(queued.started.is_set())
        self.assertFalse(any(thread.is_alive() for thread in threads))
        with self.assertRaises(JobsClosed):
            jobs.submit("k3", self.gate(), task_id="t.a")
        jobs.close(0.1)  # twice is fine

    def test_a_job_that_ignores_the_stop_is_journaled_as_interrupted_and_never_holds_close_up(self) -> None:
        jobs = self.table(workers=1)
        stubborn = self.gate(stoppable=False)
        view, _ = jobs.submit("k", stubborn, task_id="t.a")
        self.assertTrue(stubborn.started.wait(WAIT))
        started = time.monotonic()
        jobs.close(0.2)
        self.assertLess(time.monotonic() - started, 1.0)
        lines = journal_lines(self.journal)
        self.assertEqual((lines[-1]["state"], lines[-1]["reason"]), (INTERRUPTED, "closed"))
        self.assertTrue(all(thread.daemon for thread in jobs._threads))
        stubborn.release.set()
        self.assertTrue(until(lambda: journal_lines(self.journal)[-1]["state"] == COMPLETED))
        self.assertEqual(AssistJobs(self.journal).latest("k").state, COMPLETED)

    def test_close_all_jobs_stops_every_table(self) -> None:
        with mock.patch.object(jobs_module, "_LIVE", weakref.WeakSet()), mock.patch.object(jobs_module, "_OPEN", {}):
            shared = open_jobs(self.journal)
            own = AssistJobs(None)
            gate = self.gate()
            shared.submit("k", gate, task_id="t.a")
            self.assertTrue(gate.started.wait(WAIT))
            close_all_jobs(1.0)
            self.assertTrue(shared.closed and own.closed)
            self.assertTrue(gate.controls[0].stopped())
            self.assertEqual(jobs_module._OPEN, {})


class JournalTests(JobsTestCase):
    def test_a_new_table_reads_the_journal_back(self) -> None:
        clock = [0.0]
        first = AssistJobs(self.journal, workers=2, clock=lambda: clock[0])
        done = self.gate(JobResult(COMPLETED, calls=3, basis="basis:a", answered={"fp:a": "abstained"}, detail={"prompt_version": "p1"}))
        view, _ = first.submit("k-done", done, task_id="t.a", scope={"kind": "drawing", "drawing_id": "84200"}, total=3)
        self.assertTrue(done.started.wait(WAIT))
        clock[0] += 30.0
        done.release.set()
        first.wait([view.job_id], WAIT)
        crashed = self.gate(stoppable=False)
        first.submit("k-crashed", crashed, task_id="t.a")
        self.assertTrue(crashed.started.wait(WAIT))

        later = self.table()  # the first table's process "died" with k-crashed running
        answered = later.latest("k-done")
        self.assertTrue(answered.previous)
        self.assertEqual((answered.state, answered.calls, answered.basis), (COMPLETED, 3, "basis:a"))
        self.assertEqual(answered.answered, {"fp:a": "abstained"})
        self.assertEqual(answered.detail, {"prompt_version": "p1"})
        self.assertEqual(answered.scope, {"kind": "drawing", "drawing_id": "84200"})
        self.assertEqual(answered.run_s, 30.0)
        self.assertIsNone(answered.payload)
        lost = later.latest("k-crashed")
        self.assertEqual((lost.state, lost.reason, lost.previous), (INTERRUPTED, "process_ended", True))
        self.assertEqual({job.key for job in later.ended()}, {"k-done", "k-crashed"})
        again, joined = later.submit("k-crashed", self.gate(), task_id="t.a", typical_s=999.0)
        self.assertFalse(joined)
        self.assertLessEqual(later.get(again.job_id).eta_s, 30.0)  # the journal's run times count
        crashed.release.set()
        first.close(1.0)

    def test_unreadable_lines_are_skipped(self) -> None:
        self.journal.parent.mkdir(parents=True)
        good = {"record_type": "assist_job", "key": "k", "state": PARTIAL, "task": "t.a", "calls": 2, "job_id": "j1"}
        self.journal.write_text(
            "not json\n" + json.dumps({"record_type": "other"}) + "\n"
            + json.dumps({**good, "state": "exploded"}) + "\n" + json.dumps(good) + "\n",
            encoding="utf-8",
        )
        jobs = self.table()
        self.assertEqual((jobs.latest("k").state, jobs.latest("k").calls), (PARTIAL, 2))
        self.assertEqual(len(jobs.ended()), 1)


class LedgerTests(JobsTestCase):
    def test_charges_stop_at_the_limit_across_jobs_and_are_read_back(self) -> None:
        jobs = self.table()
        granted: dict[str, list[bool]] = {}

        def charging(name: str, times: int, ledger: str = "drawings:v1"):
            def work(control) -> JobResult:
                granted[name] = [control.charge(ledger, 3) for _ in range(times)]
                return JobResult(COMPLETED, calls=sum(granted[name]))

            return work

        for name, times, ledger in (("first", 2, "drawings:v1"), ("second", 2, "drawings:v1"), ("other", 1, "drawings:v2")):
            view, _ = jobs.submit(f"k-{name}", charging(name, times, ledger), task_id="t.a")
            jobs.wait([view.job_id], WAIT)
        self.assertEqual(granted, {"first": [True, True], "second": [True, False], "other": [True]})
        self.assertEqual((jobs.charged("drawings:v1"), jobs.charged("drawings:v2")), (3, 1))
        charges = journal_lines(self.journal.parent / BUDGET_JOURNAL)
        self.assertEqual(
            [(line["record_type"], line["ledger"], line["charged"]) for line in charges],
            [("assist_charge", "drawings:v1", 1), ("assist_charge", "drawings:v1", 2),
             ("assist_charge", "drawings:v1", 1), ("assist_charge", "drawings:v2", 1)],
        )
        self.assertEqual({line["record_type"] for line in journal_lines(self.journal)}, {"assist_job"})
        later = self.table()
        self.assertEqual((later.charged("drawings:v1"), later.charged("drawings:v2"), later.charged("drawings:v3")), (3, 1, 0))
        view, _ = later.submit("k-late", charging("late", 1), task_id="t.a")
        later.wait([view.job_id], WAIT)
        self.assertEqual(granted["late"], [False])

    def test_jobs_charging_at_once_never_pass_the_limit(self) -> None:
        jobs = self.table(workers=4)
        together = threading.Barrier(4)
        counted: list[int] = []

        def work(control) -> JobResult:
            together.wait(WAIT)
            counted.append(sum(control.charge("drawings:v1", 10) for _ in range(5)))
            return JobResult(COMPLETED)

        views = [jobs.submit(f"k{number}", work, task_id="t.a")[0] for number in range(4)]
        jobs.wait([view.job_id for view in views], WAIT)
        self.assertEqual((sum(counted), jobs.charged("drawings:v1")), (10, 10))


@contextlib.contextmanager
def locked_elsewhere(path: Path, *, shared: bool = False):
    """``path`` flock'ed by another process until the block ends (``shared``: as a look holds it)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", (
            "import fcntl, sys\n"
            "handle = open(sys.argv[1], 'a')\n"
            "fcntl.flock(handle.fileno(), fcntl.LOCK_SH if sys.argv[2] == 'shared' else fcntl.LOCK_EX)\n"
            "print('locked', flush=True)\n"
            "sys.stdin.read()\n"
        ), str(path), "shared" if shared else "exclusive"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "locked"
        yield
    finally:
        assert holder.stdin is not None
        holder.stdin.close()
        holder.wait(WAIT)
        holder.stdout.close()


def key_lock(journal: Path, key: str) -> Path:
    return journal.parent / LOCKS_DIR / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".lock")


@unittest.skipIf(jobs_module.fcntl is None, "no fcntl on this platform")
class ProcessLockTests(JobsTestCase):
    def test_a_key_another_process_is_running_is_not_run_twice(self) -> None:
        jobs = self.table()
        ran: list[str] = []

        def work(control) -> JobResult:
            ran.append(control.job_id)
            return JobResult(COMPLETED, calls=1)

        with locked_elsewhere(key_lock(self.journal, "t.a:drawing:k")):
            view, _ = jobs.submit("t.a:drawing:k", work, task_id="t.a")
            [ended] = jobs.wait([view.job_id], WAIT)
            self.assertEqual((ended.state, ended.reason, ended.calls), (INTERRUPTED, RUNNING_ELSEWHERE, 0))
            self.assertEqual(ran, [])
            other, _ = jobs.submit("t.a:drawing:other", work, task_id="t.a")
            self.assertEqual(jobs.wait([other.job_id], WAIT)[0].state, COMPLETED)
        again, _ = jobs.submit("t.a:drawing:k", work, task_id="t.a")
        self.assertEqual(jobs.wait([again.job_id], WAIT)[0].state, COMPLETED)
        self.assertEqual(ran, [other.job_id, again.job_id])

    def test_a_running_job_holds_its_key_until_it_ends(self) -> None:
        jobs = self.table()
        gate = self.gate()
        view, _ = jobs.submit("t.a:drawing:k", gate, task_id="t.a")
        self.assertTrue(gate.started.wait(WAIT))
        probe = key_lock(self.journal, "t.a:drawing:k").open("a")
        self.addCleanup(probe.close)
        with self.assertRaises(BlockingIOError):
            jobs_module.fcntl.flock(probe.fileno(), jobs_module.fcntl.LOCK_EX | jobs_module.fcntl.LOCK_NB)
        gate.release.set()
        jobs.wait([view.job_id], WAIT)
        jobs_module.fcntl.flock(probe.fileno(), jobs_module.fcntl.LOCK_EX | jobs_module.fcntl.LOCK_NB)

    def test_the_key_is_free_before_its_job_reads_as_ended(self) -> None:
        jobs = self.table()
        seen: list[str] = []
        lock_key = jobs._lock_key

        class Watched:
            def __init__(self, handle: Any) -> None:
                self.handle = handle

            def close(self) -> None:
                seen.append(jobs.latest("k").state)
                self.handle.close()

        with mock.patch.object(jobs, "_lock_key", side_effect=lambda key, **kwargs: Watched(lock_key(key, **kwargs))):
            view, _ = jobs.submit("k", lambda control: JobResult(COMPLETED, calls=1), task_id="t.a")
            [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual((ended.state, seen), (COMPLETED, [RUNNING]))

    def test_held_elsewhere_tells_a_key_another_process_is_running(self) -> None:
        jobs = self.table()
        bare = AssistJobs(None)
        self.addCleanup(bare.close, 1.0)
        key = "t.a:drawing:k"
        self.assertFalse(jobs.held_elsewhere(key))
        with locked_elsewhere(key_lock(self.journal, key)):
            self.assertTrue(jobs.held_elsewhere(key))
            self.assertTrue(jobs.held_elsewhere(key))  # looking does not take it
            self.assertFalse(jobs.held_elsewhere("t.a:drawing:other"))
            self.assertFalse(bare.held_elsewhere(key))  # no journal: no locks
            with mock.patch.object(jobs_module, "fcntl", None):
                self.assertFalse(jobs.held_elsewhere(key))
        self.assertFalse(jobs.held_elsewhere(key))
        gate = self.gate()
        view, _ = jobs.submit(key, gate, task_id="t.a")
        self.assertTrue(gate.started.wait(WAIT))
        self.assertFalse(jobs.held_elsewhere(key))  # held by this table's own job
        gate.release.set()
        self.assertEqual(jobs.wait([view.job_id], WAIT)[0].state, COMPLETED)

    def test_looking_at_a_key_never_makes_a_job_of_this_table_find_it_busy(self) -> None:
        jobs = self.table()
        probing, go_on = threading.Event(), threading.Event()
        lock_key = jobs._lock_key

        def slow_probe(key: str, *, shared: bool = False) -> Any:
            held = lock_key(key, shared=shared)
            if shared:  # the look holds the key's shared lock while a job of this table starts
                probing.set()
                go_on.wait(WAIT)
            return held

        with mock.patch.object(jobs, "_lock_key", side_effect=slow_probe):
            looker = threading.Thread(target=jobs.held_elsewhere, args=("k",))
            looker.start()
            self.addCleanup(looker.join, WAIT)
            self.addCleanup(go_on.set)
            self.assertTrue(probing.wait(WAIT))
            view, _ = jobs.submit("k", lambda control: JobResult(COMPLETED, calls=1), task_id="t.a")
            time.sleep(0.2)  # its worker reaches the key lock meanwhile
            go_on.set()
            [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual((ended.state, ended.reason), (COMPLETED, None))

    def test_journal_lines_are_appended_under_the_file_lock(self) -> None:
        jobs = self.table()
        flock = jobs_module.fcntl.flock
        exclusive: list[int] = []

        def spy(descriptor: int, operation: int) -> None:
            if operation == jobs_module.fcntl.LOCK_EX:
                exclusive.append(descriptor)
            flock(descriptor, operation)

        with mock.patch.object(jobs_module.fcntl, "flock", side_effect=spy):
            view, _ = jobs.submit("k", lambda control: JobResult(COMPLETED, calls=1), task_id="t.a")
            jobs.wait([view.job_id], WAIT)
        self.assertEqual(len(exclusive), len(journal_lines(self.journal)))

    def key_tries(self) -> tuple[Any, list[bool]]:
        """A patch of ``flock`` that notes each try of a key's exclusive lock (True: it was had)."""

        flock = jobs_module.fcntl.flock
        tries: list[bool] = []

        def spy(descriptor: int, operation: int) -> None:
            exclusive = operation == jobs_module.fcntl.LOCK_EX | jobs_module.fcntl.LOCK_NB
            try:
                flock(descriptor, operation)
            except BlockingIOError:
                if exclusive:
                    tries.append(False)
                raise
            if exclusive:
                tries.append(True)

        return mock.patch.object(jobs_module.fcntl, "flock", side_effect=spy), tries

    def test_a_job_waits_out_another_processs_look_at_its_key(self) -> None:
        jobs = self.table()
        key = "t.a:drawing:k"
        spy, tries = self.key_tries()
        with mock.patch.object(jobs_module, "KEY_LOCK_RETRY_S", 60.0), spy:
            with locked_elsewhere(key_lock(self.journal, key), shared=True):
                view, _ = jobs.submit(key, lambda control: JobResult(COMPLETED, calls=1), task_id="t.a")
                self.assertTrue(until(lambda: len(tries) >= 2))
                self.assertTrue(jobs.latest(key).active)
            [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual((ended.state, ended.reason, ended.calls), (COMPLETED, None, 1))
        self.assertEqual((tries[0], tries[-1], tries.count(True)), (False, True, 1))

    def test_another_processs_job_is_told_at_once_however_long_looks_are_waited_out(self) -> None:
        jobs = self.table()
        key = "t.a:drawing:k"
        spy, tries = self.key_tries()
        with mock.patch.object(jobs_module, "KEY_LOCK_RETRY_S", 60.0), spy:
            with locked_elsewhere(key_lock(self.journal, key)):
                view, _ = jobs.submit(key, lambda control: JobResult(COMPLETED, calls=1), task_id="t.a")
                [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual((ended.state, ended.reason, tries), (INTERRUPTED, RUNNING_ELSEWHERE, [False]))

    def test_looks_holding_the_key_past_the_retry_window_end_the_job_running_elsewhere(self) -> None:
        jobs = self.table()
        key = "t.a:drawing:k"
        spy, tries = self.key_tries()
        with mock.patch.object(jobs_module, "KEY_LOCK_RETRY_S", 0.05), spy:
            with locked_elsewhere(key_lock(self.journal, key), shared=True):
                view, _ = jobs.submit(key, lambda control: JobResult(COMPLETED, calls=1), task_id="t.a")
                [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual((ended.state, ended.reason, ended.calls), (INTERRUPTED, RUNNING_ELSEWHERE, 0))
        self.assertGreater(len(tries), 1)
        self.assertNotIn(True, tries)


@unittest.skipIf(jobs_module.fcntl is None, "no fcntl on this platform")
class KeyStatusTests(JobsTestCase):
    def test_with_no_table_open_only_the_keys_lock_is_looked_at(self) -> None:
        key = "t.a:drawing:k"
        ran = self.table()
        view, _ = ran.submit(key, lambda control: JobResult(COMPLETED, calls=1), task_id="t.a")
        ran.wait([view.job_id], WAIT)
        ran.close(1.0)
        before = self.journal.read_bytes()
        unread = mock.patch.object(AssistJobs, "_load", side_effect=AssertionError("the journal was read"))
        with mock.patch.object(jobs_module, "_OPEN", {}), unread:
            self.assertEqual(key_status(self.journal, key), (None, False))
            self.assertEqual(key_status(self.journal, "t.a:drawing:never"), (None, False))
            with locked_elsewhere(key_lock(self.journal, key)):
                self.assertEqual(key_status(self.journal, key), (None, True))
                with mock.patch.object(jobs_module, "fcntl", None):
                    self.assertEqual(key_status(self.journal, key), (None, False))
            with locked_elsewhere(key_lock(self.journal, key), shared=True):  # another reader's look
                self.assertEqual(key_status(self.journal, key), (None, False))
            self.assertEqual(jobs_module._OPEN, {})
        self.assertEqual(self.journal.read_bytes(), before)
        self.assertFalse(key_lock(self.journal, "t.a:drawing:never").exists())

    def test_the_processs_open_table_tells_its_own_jobs(self) -> None:
        key = "t.a:drawing:k"
        with mock.patch.object(jobs_module, "_OPEN", {}):
            jobs = open_jobs(self.journal)
            self.addCleanup(jobs.close, 1.0)
            gate = self.gate()
            view, _ = jobs.submit(key, gate, task_id="t.a")
            self.assertTrue(gate.started.wait(WAIT))
            job, elsewhere = key_status(self.journal, key)
            self.assertEqual((job.job_id, job.state, elsewhere), (view.job_id, RUNNING, False))
            self.assertEqual(jobs_module._OPEN[str(self.journal.resolve())][1], 1)
            with locked_elsewhere(key_lock(self.journal, "t.a:drawing:other")):
                self.assertEqual(key_status(self.journal, "t.a:drawing:other"), (None, True))
            gate.release.set()
            jobs.wait([view.job_id], WAIT)
            self.assertEqual(key_status(self.journal, key), (None, False))
            release_jobs(jobs, timeout=1.0)
            self.assertTrue(jobs.closed)
            with mock.patch.object(AssistJobs, "_load", side_effect=AssertionError("the journal was read")):
                self.assertEqual(key_status(self.journal, key), (None, False))
            self.assertEqual(jobs_module._OPEN, {})


class UnsettledTests(JobsTestCase):
    def test_unsettled_fingerprints_are_journaled_and_read_back(self) -> None:
        jobs = self.table()
        result = JobResult(PARTIAL, calls=2, answered={"fp:1": "accepted"}, unsettled={"fp:2": "invalid_output"})
        view, _ = jobs.submit("k", lambda control: result, task_id="t.a")
        [ended] = jobs.wait([view.job_id], WAIT)
        self.assertEqual((ended.answered, ended.unsettled), ({"fp:1": "accepted"}, {"fp:2": "invalid_output"}))
        self.assertEqual(journal_lines(self.journal)[-1]["unsettled"], {"fp:2": "invalid_output"})
        self.assertEqual(self.table().latest("k").unsettled, {"fp:2": "invalid_output"})

    def test_voided_names_the_items_whose_whole_reply_was_unusable(self) -> None:
        def answer(request: AssistRequest):
            if "KZ2" in request.prompt:
                return "not json"
            reply = accept(request)
            if "KZ3" in request.prompt:
                reply["decisions"][0]["value_text"] = "P6"  # not in its evidence: dropped by its own check
            return reply

        task = closed_task(max_cases_per_call=1)
        outcome = AssistRunner(ScriptedProvider(answer), config=ON).run(
            task, cases(task, 3), AssistBudget(timeout_s=60.0, max_calls=3),
        )
        self.assertEqual(outcome.status, AssistStatus.PARTIAL)
        items = {item.subject_ref: item for item in outcome.items}
        self.assertEqual([str(items[f"ground:fact-{n}@1"].state) for n in (1, 2, 3)], ["accepted", "dropped", "dropped"])
        self.assertEqual(items["ground:fact-2@1"].drop_reason, "invalid_output")
        self.assertNotEqual(items["ground:fact-3@1"].drop_reason, "invalid_output")
        self.assertEqual(outcome.meta["voided"], [items["ground:fact-2@1"].fingerprint])


class SharingTests(JobsTestCase):
    def test_open_jobs_shares_one_table_per_journal_until_its_last_holder_releases_it(self) -> None:
        with mock.patch.object(jobs_module, "_OPEN", {}):
            first = open_jobs(self.journal)
            second = open_jobs(self.journal.parent / ".." / "assist" / "jobs.jsonl")
            self.assertIs(first, second)
            release_jobs(first, timeout=0.1)
            self.assertFalse(first.closed)
            release_jobs(second, timeout=0.1)
            self.assertTrue(first.closed)
            third = open_jobs(self.journal)
            self.assertIsNot(third, first)
            release_jobs(third, timeout=0.1)
        alone = AssistJobs(None)
        release_jobs(alone, timeout=0.1)
        self.assertTrue(alone.closed)


class JobBudgetTests(unittest.TestCase):
    def test_a_job_window_holds_its_requests_at_the_level_cap(self) -> None:
        cap = level_budget("max").call_timeout_s
        one = AssistBudget.for_job("max", planned=1, started_at=100.0)
        self.assertEqual((one.timeout_s, one.deadline), ((1 + JOB_SPARE_WAVES) * cap, 100.0 + (1 + JOB_SPARE_WAVES) * cap))
        self.assertEqual((one.call_timeout_s, one.min_call_s, one.max_calls), (cap, level_budget("max").min_call_s, JOB_MAX_CALLS))
        read_through = AssistBudget.for_job("max", planned=16, started_at=0.0)
        self.assertEqual(read_through.timeout_s, (4 + JOB_SPARE_WAVES) * cap)
        self.assertEqual(AssistBudget.for_job("max", planned=40, started_at=0.0).timeout_s, read_through.timeout_s)
        self.assertEqual(AssistBudget.for_job("max", planned=0, started_at=0.0).timeout_s, one.timeout_s)
        off = AssistBudget.for_job("off", planned=1, started_at=0.0)
        self.assertEqual(off.call_timeout_s, level_budget("off").call_timeout_s)
        self.assertGreaterEqual(read_through.timeout_s, 314.0 * 4)  # the longest measured request, four waves
        flag = threading.Event()
        self.assertIs(AssistBudget.for_job("max", planned=1, stop=flag.is_set).stop.__self__, flag)


def closed_task(**overrides: Any) -> ClosedChoiceTask:
    params: dict[str, Any] = {"task_label": "候选消歧", "enabled_by_default": True, "thinking": "off", **overrides}
    return ClosedChoiceTask("drawing.candidate_resolve", "dcr-jobs-1", "判断抗渗等级的取值位置；只能引用给出的证据。", **params)


def cases(task: ClosedChoiceTask, count: int) -> list:
    return [
        task.make_case(
            f"c{index}", f"ground:fact-{index}@1", "抗渗等级的取值在哪里？",
            [AssistOption("o1", "取值在同一行", "verbatim"), AssistOption("o2", "与本构件无关")],
            [AssistEvidence("e1", f"cad:84194:{index:X}A1", f"KZ{index} 抗渗等级P8", "same_line")],
            value_pattern=r"P(6|8|10|12)",
        )
        for index in range(1, count + 1)
    ]


def accept(request: AssistRequest) -> dict:
    view = json.loads(request.prompt.split("\n", 1)[1])["candidates"]
    return {"task": request.task_id, "decisions": [
        {"case_id": case["case_id"], "option_id": "o1", "evidence_ids": ["e1"], "value_text": "P8", "value_from": "e1"}
        for case in view["cases"]
    ]}


class StopSignalTests(unittest.TestCase):
    def test_a_stopped_run_sends_nothing_more_and_abandons_what_is_in_flight(self) -> None:
        sent, release, stop = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hold(request: AssistRequest) -> None:
            sent.set()
            release.wait(WAIT)

        provider = ScriptedProvider(accept, on_call=hold)
        task = closed_task(max_cases_per_call=1)
        budget = AssistBudget(timeout_s=60.0, max_calls=4, max_concurrency=1, stop=stop.is_set)
        result: list[Any] = []
        thread = threading.Thread(target=lambda: result.append(AssistRunner(provider, config=ON).run(task, cases(task, 3), budget)))
        thread.start()
        self.assertTrue(sent.wait(WAIT))
        started = time.monotonic()
        stop.set()
        thread.join(WAIT)
        self.assertLess(time.monotonic() - started, 1.0 + 4 * STOP_POLL_S)
        [outcome] = result
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual((outcome.status, outcome.meta["reason"], outcome.items), (AssistStatus.TIMEOUT, "stopped", ()))

    def test_a_run_stopped_before_it_starts_sends_nothing(self) -> None:
        provider = ScriptedProvider(accept)
        task = closed_task()
        outcome = AssistRunner(provider, config=ON).run(task, cases(task, 2), AssistBudget(timeout_s=60.0, stop=lambda: True))
        self.assertEqual(provider.calls, [])
        self.assertEqual(outcome.meta["reason"], "stopped")

    def test_a_stop_signal_that_raises_stops_the_run(self) -> None:
        def broken() -> bool:
            raise RuntimeError("broken")

        provider = ScriptedProvider(accept)
        task = closed_task()
        outcome = AssistRunner(provider, config=ON).run(task, cases(task, 1), AssistBudget(timeout_s=60.0, stop=broken))
        self.assertEqual(provider.calls, [])
        self.assertEqual(outcome.meta["reason"], "stopped")
        self.assertTrue(any("stop" in error for error in outcome.meta["errors"]))

    def test_waiting_for_a_process_slot_ends_with_the_stop_signal(self) -> None:
        gate = runner_module._ProcessGate()
        held = gate.acquire(1, 1.0)
        self.assertIsNotNone(held)
        stop = threading.Event()
        threading.Timer(0.1, stop.set).start()
        started = time.monotonic()
        self.assertIsNone(gate.acquire(1, 30.0, stop.is_set))
        self.assertLess(time.monotonic() - started, 0.1 + 4 * STOP_POLL_S)
        gate.release(held)
        self.assertIsNotNone(gate.acquire(1, 0.1))

    def test_progress_hears_every_settled_batch(self) -> None:
        heard: list[tuple[int, int]] = []
        task = closed_task(max_cases_per_call=1)
        outcome = AssistRunner(ScriptedProvider(accept), config=ON).run(
            task, cases(task, 3), AssistBudget(timeout_s=60.0, max_calls=3), progress=lambda done, total: heard.append((done, total)),
        )
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(heard[0], (0, 3))
        self.assertEqual(heard[-1], (3, 3))
        self.assertEqual([done for done, _ in heard], sorted(done for done, _ in heard))

        def deaf(done: int, total: int) -> None:
            raise RuntimeError("listener down")

        outcome = AssistRunner(ScriptedProvider(accept), config=ON).run(task, cases(task, 1), progress=deaf)
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertIn("progress listener failed (RuntimeError)", outcome.meta["errors"])


if __name__ == "__main__":
    unittest.main()
