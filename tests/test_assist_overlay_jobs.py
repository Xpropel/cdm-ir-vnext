"""The overlay of deterministic tools tells whether a task's background job is queued or
running (``AssistOverlay.job`` through ``assist_background.JobStates``), in this process or
another, without holding the job table, submitting anything or reaching a model
(docs/llm-assisted-tools-architecture.md §4.1), and whether the project runs a task at all
(``AssistOverlay.task_enabled``). No test touches the network."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import threading
import unittest
from pathlib import Path

from cdm_ir.capabilities.assist_background import AssistBackground, JobStates
from cdm_ir.capabilities.assist_support import AssistServices
from cdm_ir.ground import GroundFact
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin
from cdm_ir.llm.assist import (
    AssistEvidence,
    AssistJobs,
    AssistOption,
    AssistRegistry,
    ClosedChoiceTask,
    JobResult,
    ScriptedProvider,
)
from cdm_ir.vnext.runtime import ProjectRuntime

PROJECT = "project:overlay-jobs"
FACT = "ground.test:p1@1"


def project_task(task_id: str = "structure.test_overlay_jobs") -> ClosedChoiceTask:
    return ClosedChoiceTask(task_id, "otj-1", "判断取值位置；只能引用给出的证据。", task_label="作业状态", enabled_by_default=True)


def builder_for(task: ClosedChoiceTask):
    def build(request):
        record = request.ground.get(FACT)
        candidate = record["value"]["candidate"]
        return [task.make_case(
            "c1", record["record_id"], "抗渗等级的取值在哪里？",
            [AssistOption("o1", "取值在同一行", "verbatim"), AssistOption("o2", "与本构件无关")],
            [AssistEvidence("e1", f"cad:{candidate['drawing_id']}:{candidate['handle']}", candidate["raw_text"], "same_line")],
            value_pattern=r"P(6|8|10|12)",
        )]

    return build


def never(request):
    raise AssertionError("no model request may be sent")


class OverlayJobTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="assist-overlay-jobs-")
        self.addCleanup(tmp.cleanup)
        self.runtime = ProjectRuntime.initialize(Path(tmp.name) / "project", PROJECT)
        self.addCleanup(self.runtime.close)
        self.runtime.ground.append(GroundFact(
            stable_key="ground.test:p1",
            scope=RecordScope(project_ref=PROJECT),
            fact_kind="drawing_candidate",
            value={"point": [0.0, 0.0], "candidate": {
                "extractor_id": "test_extractor", "drawing_id": "84194", "handle": "P1A1", "raw_text": "抗渗等级P8",
            }},
            producer="extract.test",
            producer_version="1.0.0",
            source_revision_hash="sha:test",
            origin=RecordOrigin.DETERMINISTIC,
        ))
        self.runtime.index_ground()
        self.switch(True)
        self.task = project_task()
        self.registry = AssistRegistry()
        self.registry.register(self.task, scope="project", builder=builder_for(self.task))
        self.journal = self.runtime.layout.assist_jobs

    def switch(self, on: bool, tasks: dict[str, bool] | None = None) -> None:
        settings = self.runtime.layout.project_settings
        settings.parent.mkdir(parents=True, exist_ok=True)
        block = {"enabled": on, **({"tasks": tasks} if tasks else {})}
        settings.write_text(json.dumps({"assist": block}), encoding="utf-8")

    def services(self, **kwargs) -> AssistServices:
        services = AssistServices.for_layout(
            self.runtime.layout, project_ref=PROJECT, provider=ScriptedProvider(never), registry=self.registry,
            environ={"CDM_IR_ASSIST": "1"}, **kwargs,
        )
        self.addCleanup(services.close)
        return services

    def unit(self, services: AssistServices):
        unit = services.background.unit(self.registry.find(self.task.task_id), "project")
        self.assertIsNotNone(unit)
        return unit

    def blocking(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def work(control):
            started.set()
            release.wait(10.0)
            return JobResult("completed")

        return work, started, release

    def job(self, overlay, project: str = PROJECT):
        return overlay.job(self.task.task_id, {"project_ref": project})

    def test_a_job_of_this_process_reads_running_until_it_ends(self) -> None:
        services = self.services()
        overlay = services.overlay(index=self.runtime.ground_index())
        unit = self.unit(services)
        self.assertIsNone(self.job(overlay))
        work, started, release = self.blocking()
        view, joined = services.jobs.submit(unit.key, work, task_id=unit.task_id, scope=unit.scope, total=1)
        self.assertFalse(joined)
        self.assertTrue(started.wait(5.0))
        block = self.job(overlay)
        self.assertEqual({key: block[key] for key in ("job_id", "state", "done", "total")},
                         {"job_id": view.job_id, "state": "running", "done": 0, "total": 1})
        self.assertNotIn("reason", block)
        self.assertEqual(block, services.jobs.latest(unit.key).block() | {"run_s": block["run_s"]})
        self.assertEqual(overlay.read(self.task.task_id, {"project_ref": PROJECT}), ())
        release.set()
        services.jobs.wait([view.job_id], 5.0)
        self.assertEqual(services.jobs.get(view.job_id).state, "completed")
        self.assertIsNone(self.job(overlay))

    def test_another_processs_job_reads_running_elsewhere(self) -> None:
        services = self.services()
        overlay = services.overlay(index=self.runtime.ground_index())
        unit = self.unit(services)
        other = AssistJobs(self.journal)  # the table another process of the project has
        self.addCleanup(other.close)
        work, started, release = self.blocking()
        view, _ = other.submit(unit.key, work, task_id=unit.task_id, scope=unit.scope, total=1)
        self.assertTrue(started.wait(5.0))
        self.assertEqual(self.job(overlay), {"state": "running", "reason": "running_elsewhere"})
        release.set()
        other.wait([view.job_id], 5.0)
        self.assertIsNone(self.job(overlay))

    def test_a_drawing_task_reads_the_job_of_that_drawing_only(self) -> None:
        drawings = project_task("drawing.test_overlay_jobs")
        self.registry.register(drawings, scope="drawing", builder=builder_for(drawings))
        services = self.services()
        overlay = services.overlay(index=self.runtime.ground_index())
        unit = services.background.unit(self.registry.find(drawings.task_id), "drawing", drawing_id="84194")
        self.assertIsNotNone(unit)
        work, started, release = self.blocking()
        view, _ = services.jobs.submit(unit.key, work, task_id=unit.task_id, scope=unit.scope, total=1)
        self.assertTrue(started.wait(5.0))
        self.assertEqual(overlay.job(drawings.task_id, {"project_ref": PROJECT, "drawing_id": "84194"})["state"], "running")
        self.assertIsNone(overlay.job(drawings.task_id, {"project_ref": PROJECT, "drawing_id": "84195"}))
        self.assertIsNone(overlay.job(drawings.task_id, {"project_ref": PROJECT}))
        release.set()
        services.jobs.wait([view.job_id], 5.0)
        self.assertIsNone(overlay.job(drawings.task_id, {"project_ref": PROJECT, "drawing_id": "84194"}))

    def test_reading_states_holds_no_table_and_changes_nothing(self) -> None:
        services = self.services()
        overlay = services.overlay(index=self.runtime.ground_index())
        states = overlay._jobs
        self.assertIsInstance(states, JobStates)
        self.assertEqual({item.name for item in dataclasses.fields(states)}, {"journal", "options"})
        self.assertFalse(any(isinstance(value, (AssistServices, AssistJobs, AssistBackground))
                             for value in states.options.values()))
        self.assertIsNone(self.job(overlay))  # no journal yet: nothing opened, no lock probed
        self.assertFalse(self.journal.exists())
        self.assertFalse((self.journal.parent / "locks").exists())
        unit = self.unit(services)
        other = AssistJobs(self.journal)
        work, started, release = self.blocking()
        view, _ = other.submit(unit.key, work, task_id=unit.task_id, scope=unit.scope)
        self.assertTrue(started.wait(5.0))
        release.set()
        other.wait([view.job_id], 5.0)
        other.close()
        journal = self.journal.read_bytes()
        for _ in range(3):
            self.assertIsNone(self.job(overlay))
        self.assertEqual(self.journal.read_bytes(), journal)
        self.assertIsNone(services._jobs)  # the overlay did not open the services' table

    def test_nothing_is_read_for_another_project_a_switched_off_task_or_no_background(self) -> None:
        services = self.services()
        unit = self.unit(services)
        work, started, _ = self.blocking()
        services.jobs.submit(unit.key, work, task_id=unit.task_id, scope=unit.scope)
        self.assertTrue(started.wait(5.0))
        overlay = services.overlay(index=self.runtime.ground_index())
        self.assertEqual(self.job(overlay)["state"], "running")
        self.assertIsNone(self.job(overlay, "project:other"))
        self.assertIsNone(overlay.job("structure.unknown_task", {"project_ref": PROJECT}))
        facts = project_task("drawing.test_facts")
        self.registry.register(facts, scope="facts", builder=builder_for(facts))
        self.assertIsNone(overlay.job(facts.task_id, {"project_ref": PROJECT}))
        self.assertIsNone(self.services(background=False).overlay().job(self.task.task_id, {"project_ref": PROJECT}))
        self.switch(False)
        self.assertIsNone(self.job(overlay))

    def test_the_overlay_tells_whether_the_project_runs_a_task(self) -> None:
        dormant = ClosedChoiceTask(
            "structure.test_overlay_dormant", "otj-2", "判断取值位置；只能引用给出的证据。", task_label="默认关闭", enabled_by_default=False,
        )
        self.registry.register(dormant, scope="project", builder=builder_for(dormant))
        services = self.services()
        overlay = services.overlay(index=self.runtime.ground_index())
        self.assertTrue(overlay.task_enabled(self.task.task_id))
        self.assertFalse(overlay.task_enabled(dormant.task_id))  # off by default and not listed
        self.assertFalse(overlay.task_enabled("structure.unknown_task"))
        self.switch(True, {self.task.task_id: False, dormant.task_id: True})
        self.assertFalse(overlay.task_enabled(self.task.task_id))
        self.assertTrue(overlay.task_enabled(dormant.task_id))
        self.assertEqual(overlay.read(self.task.task_id, {"project_ref": PROJECT}), ())
        self.switch(False, {dormant.task_id: True})
        self.assertFalse(overlay.task_enabled(dormant.task_id))
        self.assertIsNone(services._jobs)  # telling opens no job table


if __name__ == "__main__":
    unittest.main()
