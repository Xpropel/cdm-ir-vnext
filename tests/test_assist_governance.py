"""WP0-3 governance (docs/llm-assisted-tools-architecture.md §4.1): only ``assist.resolve``
can reach a model; it writes no Ground; Ground writers write the same bytes with assist
on and off; the overlay deterministic tools get cannot reach a model; proposals keep to
their side. No test touches the network."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import tempfile
import threading
import time
import types
import unittest
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

from cdm_ir.capabilities.assist_background import AssistBackground
from cdm_ir.capabilities.assist_support import AssistServices, ProposalBook, subject_on_its_side
from cdm_ir.capabilities.assist_tools import ASSIST_RESOLVE_ID, assist_resolve_spec, executors as assist_executors
from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS, build_full_catalog
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.models import GroundedAction
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.runtime import GROUND_EMIT_TOKENS, ToolRuntime
from cdm_ir.ground import GroundFact
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin
from cdm_ir.kernel.store import AppendOnlyJsonlStore
from cdm_ir.llm.assist import (
    AssistEvidence,
    AssistJobs,
    AssistOption,
    AssistRegistry,
    AssistRunner,
    ClosedChoiceTask,
    JobControl,
    LLMProviderAdapter,
    RecordingProvider,
    ReplayProvider,
    ScriptedProvider,
)
from cdm_ir.vnext.runtime import ProjectRuntime, enable_assist_prewarm


PROJECT = "project:assist-governance"
PROVIDER_SIDE = (AssistRunner, LLMProviderAdapter, ScriptedProvider, ReplayProvider, RecordingProvider)
# anything that sends a model request, or submits background jobs that do
MODEL_SIDE = (AssistServices, AssistJobs, AssistBackground, JobControl, *PROVIDER_SIDE)
WALK_LIMIT = 400_000
_LEAVES = (str, bytes, bytearray, int, float, complex, bool, type(None), Path, type, types.ModuleType)


def reaches_model(root: object) -> bool:
    """True when ``root`` holds, directly or through attributes, closures, bound methods or
    containers, anything that can send a model request or submit a job. Module globals are
    not followed."""

    return reaches(root, MODEL_SIDE)


def reaches(root: object, targets: tuple[type, ...], *, opaque: tuple[type, ...] = ()) -> bool:
    """True when ``root`` holds an instance of ``targets`` (see ``reaches_model``) without
    passing through an instance of ``opaque``."""

    seen: set[int] = set()
    stack = [root]
    while stack:
        item = stack.pop()
        if id(item) in seen or isinstance(item, _LEAVES):
            continue
        seen.add(id(item))
        if len(seen) > WALK_LIMIT:
            raise AssertionError("object graph too large to decide")
        if isinstance(item, targets):
            return True
        if isinstance(item, opaque):
            continue
        if isinstance(item, Mapping):
            stack.extend(item.keys())
            stack.extend(item.values())
            continue
        if isinstance(item, (list, tuple, set, frozenset, deque)):
            stack.extend(item)
            continue
        if isinstance(item, types.MethodType):
            stack.extend((item.__self__, item.__func__))
            continue
        if isinstance(item, functools.partial):
            stack.extend((item.func, item.args, item.keywords))
            continue
        if isinstance(item, types.FunctionType):
            for cell in item.__closure__ or ():
                try:
                    stack.append(cell.cell_contents)
                except ValueError:
                    pass
            stack.extend(item.__defaults__ or ())
            stack.extend((item.__kwdefaults__ or {}).values())
            continue
        attributes = getattr(item, "__dict__", None)
        if isinstance(attributes, dict):
            stack.extend(attributes.values())
        for klass in type(item).__mro__:
            for slot in getattr(klass, "__slots__", ()):
                if isinstance(slot, str) and hasattr(item, slot):
                    stack.append(getattr(item, slot))
    return False


def model_holders(registry: CapabilityRegistry) -> set[str]:
    return {
        spec.capability_id
        for spec in registry.specs()
        if reaches_model(registry.resolve(spec.capability_id, spec.version)[1])
    }


def fact_task() -> ClosedChoiceTask:
    return ClosedChoiceTask(
        "drawing.candidate_resolve", "dcr-test-1", "判断抗渗等级的取值位置；只能引用给出的证据。",
        task_label="候选消歧", enabled_by_default=True,
    )


def side_task(task_id: str) -> ClosedChoiceTask:
    return ClosedChoiceTask(task_id, "side-test-1", "判断取值位置；只能引用给出的证据。", task_label="侧别", enabled_by_default=True)


def builder_for(task: ClosedChoiceTask, subject_of=None):
    def build(build):
        cases = []
        for index, record in enumerate(build.records, start=1):
            candidate = record["value"]["candidate"]
            ref = f"cad:{candidate['drawing_id']}:{candidate['handle']}"
            cases.append(task.make_case(
                f"c{index}", subject_of(record) if subject_of else record["record_id"], "抗渗等级的取值在哪里？",
                [AssistOption("o1", "取值在同一行", "verbatim"), AssistOption("o2", "与本构件无关")],
                [AssistEvidence("e1", ref, candidate["raw_text"], "same_line")],
                value_pattern=r"P(6|8|10|12)",
            ))
        return cases

    return build


def accept(request) -> dict:
    view = json.loads(request.prompt.split("\n", 1)[1])["candidates"]
    return {"task": request.task_id, "decisions": [
        {"case_id": case["case_id"], "option_id": "o1", "evidence_ids": ["e1"], "value_text": "P8", "value_from": "e1"}
        for case in view["cases"]
    ]}


def refuse(request):
    raise AssertionError("the overlay must not send a model request")


def action_for(spec, parameters: dict, allowed=(), session: str = "desktop:s1") -> GroundedAction:
    digest = hashlib.sha256(spec.capability_id.encode("utf-8")).hexdigest()
    return GroundedAction(
        action_id=f"test:{spec.capability_id}",
        goal="assist governance",
        capability_id=spec.capability_id,
        capability_version=spec.version,
        parameters=parameters,
        scope=RecordScope(project_ref=PROJECT),
        allowed_fact_refs=("desktop:empty-context", *allowed),
        allowed_object_types=(),
        allowed_properties=(),
        required_validators=spec.validators,
        skill_ref="constitution.grounded",
        skill_content_hash=digest,
        context_snapshot_hash=digest,
        schema_content_hashes=(digest,),
        model_version_hash=digest,
        session_ref=session,
    )


def run_tool(registry: CapabilityRegistry, capability_id: str, parameters: dict, *, runtime: ProjectRuntime, allowed=()) -> dict:
    """One call as the tool port makes it: approved Ground writers get a writer on the project's store."""

    spec = next(spec for spec in registry.specs() if spec.capability_id == capability_id)
    action = action_for(spec, parameters, allowed)
    context = dataclasses.replace(ToolRuntime._context_from_action(spec, action), index=runtime.ground_index())
    if capability_id in APPROVED_GROUND_WRITERS:
        context = dataclasses.replace(context, writer=CapabilityGroundWriter(runtime.ground, spec))
    tool_runtime = ToolRuntime(registry, approved_ground_writers=APPROVED_GROUND_WRITERS)
    return tool_runtime.execute(action, context).output


def seeded_project(root: Path) -> ProjectRuntime:
    runtime = ProjectRuntime.initialize(root, PROJECT)
    for name, point in (("p1", [0.0, 0.0]), ("p2", [3.0, 4.0])):
        runtime.ground.append(GroundFact(
            stable_key=f"ground.test:{name}",
            scope=RecordScope(project_ref=PROJECT),
            fact_kind="drawing_candidate",
            value={"point": point, "candidate": {
                "extractor_id": "test_extractor", "drawing_id": "84194", "handle": f"{name.upper()}A1",
                "raw_text": f"{name} 抗渗等级P8",
            }},
            producer="extract.test",
            producer_version="1.0.0",
            source_revision_hash="sha:test",
            origin=RecordOrigin.DETERMINISTIC,
        ))
    runtime.index_ground()
    return runtime


def switch_on(runtime: ProjectRuntime) -> None:
    runtime.layout.project_settings.parent.mkdir(parents=True, exist_ok=True)
    runtime.layout.project_settings.write_text(json.dumps({"assist": {"enabled": True}}), encoding="utf-8")


def services_for(runtime: ProjectRuntime, *, provider=None, registry=None) -> AssistServices:
    registry = registry or AssistRegistry()
    if not registry.task_ids():
        task = fact_task()
        registry.register(task, scope="facts", routes=("test_extractor",), builder=builder_for(task))
    return AssistServices.for_layout(
        runtime.layout, project_ref=PROJECT, provider=provider or ScriptedProvider(accept), registry=registry,
        environ={"CDM_IR_ASSIST": "1"},
    )


def int0_catalog(runtime: ProjectRuntime, services: AssistServices) -> CapabilityRegistry:
    """The catalog as INT-0 composes it: the project's tools plus ``assist.resolve`` on ``services``.

    ``services`` takes the place of the runtime's own: once INT-0 binds ``assist.resolve`` in
    the project catalog, it must still run on the scripted provider, never a real one."""

    with runtime._assist_lock:
        runtime._assist = services
    registry = runtime.capability_registry()
    spec = assist_resolve_spec()
    if ASSIST_RESOLVE_ID not in {item.capability_id for item in registry.specs()}:
        registry.register(spec, assist_executors(services)[ASSIST_RESOLVE_ID])
    return registry


def ground_bytes(runtime: ProjectRuntime) -> bytes:
    return runtime.layout.ground.read_bytes()


class RunnerHolderTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="assist-governance-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runtime = seeded_project(self.root / "project")
        self.addCleanup(self.runtime.close)
        switch_on(self.runtime)
        self.services = services_for(self.runtime)
        self.addCleanup(self.services.close)

    def test_only_assist_resolve_reaches_a_model(self) -> None:
        self.assertIsNotNone(self.services.jobs)
        self.assertIsNotNone(self.services.background)
        catalog = int0_catalog(self.runtime, self.services)
        self.assertEqual(model_holders(catalog), {ASSIST_RESOLVE_ID, "plan.read_images"})
        for capability_id in APPROVED_GROUND_WRITERS & {spec.capability_id for spec in catalog.specs()}:
            with self.subTest(capability_id):
                self.assertFalse(reaches_model(catalog.resolve(capability_id, "1.0.0")[1]))

    def test_the_walk_finds_a_model_however_it_is_held(self) -> None:
        services = self.services

        def closure(parameters, context=None):
            return services

        class Holder:
            def __init__(self) -> None:
                self.ports = {"assist": [services]}

        self.assertTrue(reaches_model(closure))
        self.assertTrue(reaches_model(Holder()))
        self.assertTrue(reaches_model(functools.partial(print, services.runner)))
        self.assertTrue(reaches_model(services.runner(services.config())))
        self.assertTrue(reaches_model(services.jobs))
        self.assertTrue(reaches_model(services.background))
        self.assertTrue(reaches(Holder(), PROVIDER_SIDE))
        self.assertFalse(reaches(Holder(), PROVIDER_SIDE, opaque=(AssistServices,)))
        self.assertFalse(reaches_model(services.reads))

    def test_only_the_services_hold_the_provider_also_while_jobs_run(self) -> None:
        sent, release = threading.Event(), threading.Event()

        def slow(request):
            sent.set()
            release.wait(10.0)
            return accept(request)

        services = services_for(self.runtime, provider=ScriptedProvider(slow))
        services.wait_cap_s = 0.05
        self.addCleanup(services.close)
        self.addCleanup(release.set)
        catalog = int0_catalog(self.runtime, services)
        refs = ["ground.test:p1@1", "ground.test:p2@1"]
        output = run_tool(catalog, ASSIST_RESOLVE_ID, {"fact_refs": refs}, runtime=self.runtime, allowed=refs)
        self.assertEqual(output["data"]["assist"]["status"], "running")
        self.assertTrue(sent.wait(5.0))
        jobs = services.jobs
        workers = list(jobs._threads)
        self.assertTrue(workers)
        job = jobs.get(output["data"]["assist"]["job"]["job_id"])
        for holder in (jobs, services.background, job, *workers):
            with self.subTest(holder=type(holder).__name__):
                self.assertFalse(reaches(holder, PROVIDER_SIDE, opaque=(AssistServices,)))
        self.assertTrue(reaches(jobs, (AssistServices,)))
        overlay = services.overlay(index=self.runtime.ground_index())
        self.assertFalse(reaches_model(overlay))
        self.assertEqual(model_holders(catalog), {ASSIST_RESOLVE_ID, "plan.read_images"})

    def test_background_jobs_and_prewarm_never_write_ground(self) -> None:
        task = side_task("structure.test_project")
        inner = builder_for(task)

        def build(request):
            records = tuple(request.ground.get(ref) for ref in ("ground.test:p1@1", "ground.test:p2@1"))
            return inner(dataclasses.replace(request, records=records))

        registry = AssistRegistry()
        registry.register(task, scope="project", builder=build)
        services = services_for(self.runtime, registry=registry)
        self.addCleanup(services.close)
        with self.runtime._assist_lock:
            self.runtime._assist = services
        enable_assist_prewarm()
        self.addCleanup(enable_assist_prewarm, False)
        ground = ground_bytes(self.runtime)
        index = self.runtime.layout.ground_index.read_bytes()
        outputs = self.root / "compiled"
        outputs.mkdir()
        self.runtime.set_compiler_outputs_ref(outputs, auto_import=False)
        thread = self.runtime.prewarm_assist()
        if thread is not None:
            thread.join(5.0)
        jobs = services.jobs
        end = time.monotonic() + 5.0
        while time.monotonic() < end and not any(view.state == "completed" for view in jobs.ended()):
            time.sleep(0.01)
        self.assertEqual([view.origin for view in jobs.ended()], ["assist.prewarm"])
        self.assertEqual(ground_bytes(self.runtime), ground)
        self.assertEqual(self.runtime.layout.ground_index.read_bytes(), index)
        self.assertTrue(self.runtime.layout.workspace_assist.is_file())
        output = run_tool(int0_catalog(self.runtime, services), ASSIST_RESOLVE_ID, {"task": task.task_id}, runtime=self.runtime)
        self.assertEqual(output["status"], "ok")
        self.assertEqual(output["data"]["assist"]["model_calls"], 0)
        self.assertEqual(len(services._provider.calls), 1)
        self.assertEqual(ground_bytes(self.runtime), ground)

    def test_the_project_catalog_hands_the_runner_to_assist_resolve_at_most(self) -> None:
        catalog = self.runtime.capability_registry()
        self.assertLessEqual(model_holders(catalog), {ASSIST_RESOLVE_ID, "plan.read_images"})

    def test_the_overlay_of_the_runtimes_own_services_reaches_no_model(self) -> None:
        services = self.runtime.assist_services()
        self.assertTrue(reaches_model(services))
        self.assertFalse(reaches_model(services.overlay(index=self.runtime.ground_index())))
        self.runtime.layout.manifest.write_text(
            json.dumps({**self.runtime.layout.read_manifest(), "compiler_outputs_ref": "/nowhere/compiled"}),
            encoding="utf-8",
        )
        self.assertEqual(services.reads._entities(), "/nowhere/compiled")

    def test_the_runner_holder_is_no_ground_writer(self) -> None:
        spec = assist_resolve_spec()
        self.assertFalse(spec.deterministic)
        self.assertNotIn(spec.capability_id, APPROVED_GROUND_WRITERS)
        self.assertFalse({token.lower() for token in spec.emits} & GROUND_EMIT_TOKENS)
        self.assertEqual(spec.derivation_outputs, ("none",))
        self.assertEqual(spec.category, "workspace")
        with self.assertRaises(ValueError):
            CapabilityGroundWriter(self.runtime.ground, spec)

    def test_assist_resolve_writes_workspace_records_and_never_ground(self) -> None:
        catalog = int0_catalog(self.runtime, self.services)
        before = ground_bytes(self.runtime)
        refs = ["ground.test:p1@1", "ground.test:p2@1"]
        output = run_tool(catalog, ASSIST_RESOLVE_ID, {"fact_refs": refs}, runtime=self.runtime, allowed=refs)
        self.assertEqual(output["status"], "ok")
        self.assertEqual(len(output["data"]["proposals"]), 2)
        self.assertEqual(ground_bytes(self.runtime), before)
        stream = self.runtime.layout.workspace_assist.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(stream), 2)
        self.assertFalse(self.runtime.layout.workspace.exists() and self.runtime.layout.workspace.read_text().strip())

    def test_the_overlay_reads_without_reaching_a_model_or_writing(self) -> None:
        catalog = int0_catalog(self.runtime, self.services)
        refs = ["ground.test:p1@1"]
        run_tool(catalog, ASSIST_RESOLVE_ID, {"fact_refs": refs}, runtime=self.runtime, allowed=refs)
        overlay = self.services.overlay(index=self.runtime.ground_index())
        self.assertFalse(reaches_model(overlay))
        for name in ("runner", "provider", "session_quota", "_provider"):
            self.assertFalse(hasattr(overlay, name), name)
        writers = (ProposalBook, AppendOnlyJsonlStore)
        self.assertFalse(reaches(overlay, writers))
        self.assertTrue(reaches(self.services, writers))  # the walk does find the proposal writer

        def deterministic_tool(parameters, context=None, *, assist_overlay=overlay):
            return {"rows": assist_overlay.read("drawing.candidate_resolve", {"project_ref": PROJECT})}

        self.assertFalse(reaches_model(deterministic_tool))
        self.assertFalse(reaches(deterministic_tool, writers))
        stream = self.runtime.layout.workspace_assist.read_bytes()
        refusing = services_for(self.runtime, provider=ScriptedProvider(refuse))
        rows = refusing.overlay(index=self.runtime.ground_index()).read("drawing.candidate_resolve", {"project_ref": PROJECT})
        self.assertEqual([row["subject_ref"] for row in rows], refs)
        self.assertEqual(refusing._provider.calls, [])
        self.assertEqual(self.runtime.layout.workspace_assist.read_bytes(), stream)


class GroundWriterIdentityTests(unittest.TestCase):
    def test_ground_writers_write_the_same_bytes_with_assist_on_and_off(self) -> None:
        outputs = {}
        written = {}
        with tempfile.TemporaryDirectory(prefix="assist-identity-") as tmp:
            for state in ("off", "on"):
                runtime = seeded_project(Path(tmp) / state)
                environ = {"CDM_IR_ASSIST": "1"} if state == "on" else {}
                with mock.patch.dict(os.environ, environ, clear=False):
                    if state == "off":
                        os.environ.pop("CDM_IR_ASSIST", None)
                    services = services_for(runtime)
                    self.addCleanup(services.close)
                    catalog = int0_catalog(runtime, services)
                    if state == "on":
                        switch_on(runtime)
                        refs = ["ground.test:p1@1", "ground.test:p2@1"]
                        resolved = run_tool(catalog, ASSIST_RESOLVE_ID, {"fact_refs": refs}, runtime=runtime, allowed=refs)
                        self.assertEqual(resolved["status"], "ok")
                        self.assertTrue(services.overlay().enabled)
                    refs = ["ground.test:p1@1", "ground.test:p2@1"]
                    outputs[state] = run_tool(
                        catalog, "compute.measure_distance", {"a": refs[0], "b": refs[1]}, runtime=runtime, allowed=refs,
                    )
                    written[state] = ground_bytes(runtime)
        self.assertEqual(outputs["on"]["data"], outputs["off"]["data"])
        self.assertEqual(outputs["on"]["data"]["distance"], 5.0)
        self.assertEqual(written["on"], written["off"])


class SubjectSideTests(unittest.TestCase):
    def test_sides(self) -> None:
        self.assertTrue(subject_on_its_side("plan.read_images", "plan-image:sha256:" + "a" * 64))
        self.assertTrue(subject_on_its_side("plan.read_images", "plan:doc-1#p3"))
        self.assertFalse(subject_on_its_side("plan.read_images", "cad:84194:1A"))
        self.assertFalse(subject_on_its_side("plan.read_images", "ground.test:p1@1"))
        for subject in ("ground.test:p1@1", "ground:fact-1@1", "cad:84194:1A"):
            self.assertTrue(subject_on_its_side("structure.slab_note_clause", subject), subject)
        self.assertFalse(subject_on_its_side("structure.slab_note_clause", "plan:doc-1#p3"))
        self.assertFalse(subject_on_its_side("structure.slab_note_clause", "plan-image:sha256:" + "a" * 64))
        self.assertFalse(subject_on_its_side("structure.slab_note_clause", None))

    def test_proposals_about_the_other_side_are_not_stored(self) -> None:
        with tempfile.TemporaryDirectory(prefix="assist-side-") as tmp:
            runtime = seeded_project(Path(tmp) / "project")
            switch_on(runtime)
            registry = AssistRegistry()
            plan_task = side_task("plan.test_side")
            registry.register(plan_task, scope="facts", routes=("test_extractor",), builder=builder_for(plan_task))
            services = services_for(runtime, registry=registry)
            self.addCleanup(services.close)
            catalog = int0_catalog(runtime, services)
            refs = ["ground.test:p1@1"]
            output = run_tool(catalog, ASSIST_RESOLVE_ID, {"fact_refs": refs}, runtime=runtime, allowed=refs)
            self.assertEqual(output["status"], "empty")
            self.assertIn("1 条提案的主体不属于本任务这一侧（方案/图纸），未存储。", output["warnings"])
            self.assertFalse(runtime.layout.workspace_assist.exists())


class SwitchTests(unittest.TestCase):
    def test_no_argument_reaches_a_switch_or_a_level(self) -> None:
        names = set(assist_resolve_spec().input_schema["properties"])
        self.assertEqual(names, {"fact_refs", "task", "drawing_ids"})
        self.assertFalse(assist_resolve_spec().input_schema.get("additionalProperties", True))

    def test_the_project_catalog_registers_assist_resolve_on_the_runtimes_services(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="assist-catalog-")
        self.addCleanup(tmp.cleanup)
        runtime = ProjectRuntime.initialize(Path(tmp.name) / "project", PROJECT)
        self.addCleanup(runtime.close)
        catalog = runtime.capability_registry()
        self.assertIn(ASSIST_RESOLVE_ID, {spec.capability_id for spec in catalog.specs()})
        self.assertEqual(catalog.disposition(ASSIST_RESOLVE_ID), "llm")
        executor = catalog.resolve(ASSIST_RESOLVE_ID, assist_resolve_spec().version)[1]
        self.assertIs(executor.assist, runtime.assist_services())
        bare = build_full_catalog(CapabilityRegistry())
        self.assertIsNone(bare.resolve(ASSIST_RESOLVE_ID, assist_resolve_spec().version)[1].assist)


if __name__ == "__main__":
    unittest.main()
