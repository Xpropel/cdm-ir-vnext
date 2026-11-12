"""tools/invoke keeps one capability registry per project runtime and display port
(``ProjectRuntime.tool_registry``): built once, rebuilt when what it was built from changed.

Builds are counted, never timed."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin
from cdm_ir.vnext import ports
from cdm_ir.vnext.desktop_bridge import tool_invoke
from cdm_ir.vnext.desktop_bridge.sessions import SessionHub, _capability_registry
from cdm_ir.vnext.desktop_bridge.tool_invoke import InvokeRepeatGuard, invoke_capability
from cdm_ir.vnext.inbox import register_inbox_bytes
from cdm_ir.vnext.runtime import ProjectRuntime


PROJECT = "project:registry-cache"
DRAWING = "84194"


class Canvas:
    """A display port whose canvas reports nothing."""

    def get_state(self, project_id: str):
        del project_id
        return None


class Builds:
    """``build_capability_registry`` with every call's arguments kept."""

    def __init__(self) -> None:
        self.real = ports.build_capability_registry
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    def __call__(self, index, **kwargs):
        with self._lock:
            self.calls.append({"index": index, **kwargs})
        return self.real(index, **kwargs)

    @property
    def count(self) -> int:
        return len(self.calls)


def append_fact(runtime: ProjectRuntime, name: str, kind: str, value: dict, *, drawing: str | None = DRAWING) -> str:
    record = runtime.ground.append(GroundFact(
        stable_key=f"ground.registry-cache:{name}",
        scope=RecordScope(project_ref=PROJECT, drawing_ref=f"drawing:{drawing}" if drawing else None),
        fact_kind=kind, value=value, producer="extract.test", producer_version="1.0.0",
        source_revision_hash=f"sha:{name}", origin=RecordOrigin.DETERMINISTIC,
    ))
    return record["record_id"]


class RegistryCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="registry-cache-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runtime = ProjectRuntime.initialize(self.root / "project", PROJECT)
        self.addCleanup(self.runtime.close)
        append_fact(self.runtime, "seed", "cad_text", {"text": "C30 垫层"})
        self.runtime.index_ground()
        self.builds = Builds()
        patcher = mock.patch.object(ports, "build_capability_registry", self.builds)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.display = Canvas()
        session = SimpleNamespace(
            session_id="s1", project_id="registry-cache", turns=[], skill_ids=[], project_ref=PROJECT,
            drawing_id=DRAWING, sheet_ref=None, disciplines=(), allowed_object_types=(),
        )
        self.hub = SimpleNamespace(
            get=lambda _session_id: session,
            runtime=lambda _project_id: self.runtime,
            display=SimpleNamespace(port=lambda: self.display),
        )

    def invoke(self, capability_id: str, arguments: dict) -> dict:
        body = {"capability_id": capability_id, "session_id": "s1", "arguments": arguments}
        return invoke_capability(self.hub, body, repeat_guard=InvokeRepeatGuard())["value"]

    def test_a_second_identical_call_does_not_rebuild(self) -> None:
        for _ in range(3):
            self.assertEqual(self.invoke("ground.search_text", {"text": "C30", "drawing_ids": [DRAWING]})["status"], "ok")
        self.assertEqual(self.builds.count, 1)
        self.assertIs(self.runtime.tool_registry(self.display), self.runtime.tool_registry(self.display))
        self.assertEqual(self.builds.count, 1)

    def test_facts_written_and_indexed_after_the_build_are_found_on_the_next_call(self) -> None:
        self.assertEqual(self.invoke("ground.search_text", {"text": "C45", "drawing_ids": [DRAWING]})["status"], "empty")
        ref = append_fact(self.runtime, "late", "cad_text", {"text": "C45 后浇带"})
        self.runtime.refresh_ground_index()
        self.assertEqual(self.invoke("ground.search_text", {"text": "C45", "drawing_ids": [DRAWING]})["refs"]["facts"], [ref])
        self.assertEqual(self.builds.count, 2)

    def test_an_index_built_after_the_registry_is_bound_on_the_next_call(self) -> None:
        self.runtime.layout.ground_index.unlink()
        self.assertEqual(self.invoke("ground.query", {"text": "C30", "drawing_ids": [DRAWING]})["status"], "error")
        self.assertIsNone(self.builds.calls[-1]["index"])
        self.runtime.index_ground()
        self.assertNotEqual(self.invoke("ground.query", {"text": "C30", "drawing_ids": [DRAWING]})["status"], "error")
        self.assertEqual(self.builds.calls[-1]["index"].database_path, self.runtime.layout.ground_index)
        self.assertEqual(self.builds.count, 2)

    def test_an_extractor_write_rebuilds_inside_its_call_and_the_next_call_sees_its_facts(self) -> None:
        append_fact(
            self.runtime, "axis", "axis_source",
            {"drawing_id": DRAWING, "label": "A", "text": "A", "bbox": [0, 0, 1, 10]}, drawing=None,
        )
        self.runtime.refresh_ground_index()
        self.invoke("ground.search_text", {"text": "C30", "drawing_ids": [DRAWING]})
        # extract.axis_grid is internal (the model is not offered it), and the one writer here that needs no compiler outputs.
        with mock.patch.object(tool_invoke, "ADMIN_DISPOSITIONS", frozenset({"admin"})):
            written = self.invoke("extract.axis_grid", {})
        self.assertEqual(written["status"], "ok", written)
        self.assertEqual(self.builds.count, 2)
        found = self.invoke("ground.expand", {"fact_refs": written["refs"]["facts"]})
        self.assertEqual(found["status"], "ok", found)
        self.assertEqual(
            sorted(card["fact_ref"] for card in found["data"]["facts"]), sorted(written["refs"]["facts"]),
        )
        self.assertEqual(self.builds.count, 2)

    def test_an_intake_is_visible_on_the_next_call(self) -> None:
        self.assertEqual(self.invoke("ground.search_text", {"text": "砂率", "drawing_ids": [DRAWING]})["status"], "empty")
        ref = append_fact(
            self.runtime, "candidate", "structure_extraction_candidate",
            {"raw_text": "砂率 35%", "publication_status": "active"},
        )
        self.runtime.refresh_ground_index()
        self.runtime._patch_manifest(intake_session_ref="session:intake", intake_catalog_hash="catalog:next")
        self.assertEqual(self.invoke("ground.search_text", {"text": "砂率", "drawing_ids": [DRAWING]})["refs"]["facts"], [ref])
        self.assertEqual(self.builds.count, 2)

    def test_a_plan_uploaded_after_the_build_is_read_and_once_taken_in_listed(self) -> None:
        self.assertEqual(self.invoke("plan.list", {})["status"], "empty")
        record = register_inbox_bytes(
            self.runtime.layout, "第一章 工程概况\n本工程采用 C35 混凝土。\n".encode(),
            filename="施工方案.txt", kind="reference",
        )
        entry = {"inbox_entry_id": record["entry_id"]}
        read = self.invoke("plan.read", entry)
        self.assertNotEqual(read["status"], "error", read)
        self.assertIn("C35", json.dumps(read, ensure_ascii=False))
        self.runtime.run_plan_intake(inbox_entry_id=record["entry_id"])
        listed = self.invoke("plan.list", {})
        self.assertIn(record["entry_id"], json.dumps(listed, ensure_ascii=False))

    def test_a_settings_switch_reaches_the_next_call_and_the_assist_services_stay(self) -> None:
        settings = self.runtime.layout.project_settings
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"assist": {"enabled": False}}), encoding="utf-8")
        registry = self.runtime.tool_registry(self.display)
        services = self.runtime.assist_services()
        self.assertIs(services.config().project.enabled, False)
        settings.write_text(json.dumps({"assist": {"enabled": True, "vision": True}}), encoding="utf-8")
        self.assertIs(services.config().project.enabled, True)
        self.assertIs(services.config().project.vision, True)
        self.assertIsNot(self.runtime.tool_registry(self.display), registry)
        self.assertIs(self.runtime.assist_services(), services)
        self.assertEqual(self.builds.count, 2)

    def test_another_display_port_or_compiler_outputs_rebuild(self) -> None:
        first = self.runtime.tool_registry(self.display)
        other = Canvas()
        second = self.runtime.tool_registry(other)
        self.assertIsNot(second, first)
        self.assertIs(self.builds.calls[-1]["display_port"], other)
        outputs = self.root / "outputs"
        outputs.mkdir()
        self.runtime.set_compiler_outputs_ref(outputs, auto_import=False)
        third = self.runtime.tool_registry(other)
        self.assertIsNot(third, second)
        self.assertEqual(self.builds.calls[-1]["compiler_outputs_dir"], str(outputs.resolve()))
        self.assertIs(self.builds.calls[-1]["intake_port"], self.runtime.intake_port())
        self.assertIs(self.runtime.tool_registry(other), third)
        self.assertEqual(self.builds.count, 3)

    def test_two_threads_share_one_build(self) -> None:
        started, release = threading.Event(), threading.Event()

        def held(index, **kwargs):
            started.set()
            release.wait(30)
            return self.builds(index, **kwargs)

        results: list = []

        def call() -> None:
            results.append(self.runtime.tool_registry(self.display))

        threads = [threading.Thread(target=call) for _ in range(2)]
        with mock.patch.object(ports, "build_capability_registry", held):
            threads[0].start()
            self.assertTrue(started.wait(30))
            threads[1].start()
            release.set()
            for thread in threads:
                thread.join(30)
        self.assertEqual(len(results), 2)
        self.assertIs(results[0], results[1])
        self.assertEqual(self.builds.count, 1)

    def test_concurrent_bridge_calls_all_succeed_on_one_build(self) -> None:
        barrier = threading.Barrier(2)
        statuses: list[str] = []

        def work() -> None:
            barrier.wait(30)
            for _ in range(3):
                statuses.append(self.invoke("ground.search_text", {"text": "C30", "drawing_ids": [DRAWING]})["status"])

        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(statuses, ["ok"] * 6)
        self.assertEqual(self.builds.count, 1)

    def test_the_prebuild_serves_the_first_call(self) -> None:
        hub = SimpleNamespace(display=self.hub.display)
        SessionHub._prebuild_tool_registry(hub, "registry-cache", self.runtime)
        self.assertEqual(self.builds.count, 1)
        self.assertEqual(self.invoke("ground.search_text", {"text": "C30", "drawing_ids": [DRAWING]})["status"], "ok")
        self.assertEqual(self.builds.count, 1)

    def test_a_failed_prebuild_is_logged_and_the_first_call_builds(self) -> None:
        hub = SimpleNamespace(display=self.hub.display)
        with mock.patch.object(ports, "build_capability_registry", side_effect=RuntimeError("boom")), \
                self.assertLogs("cdm_ir.vnext.desktop_bridge.sessions", level="WARNING"):
            SessionHub._prebuild_tool_registry(hub, "registry-cache", self.runtime)
        self.assertEqual(self.invoke("ground.search_text", {"text": "C30", "drawing_ids": [DRAWING]})["status"], "ok")
        self.assertEqual(self.builds.count, 1)

    def test_an_intake_through_the_bridge_rebuilds_before_it_returns(self) -> None:
        self.invoke("ground.search_text", {"text": "C30", "drawing_ids": [DRAWING]})
        written: list[str] = []

        def intake():
            written.append(append_fact(
                self.runtime, "candidate", "structure_extraction_candidate",
                {"raw_text": "砂率 35%", "publication_status": "active"},
            ))
            self.runtime.refresh_ground_index()
            self.runtime._patch_manifest(intake_session_ref="session:intake")
            return SimpleNamespace(
                session_id="session:intake", playbook_id="intake_pipeline",
                stop_reason=SimpleNamespace(value="completed"),
            )

        hub = SimpleNamespace(
            runtime=lambda _project_id: self.runtime,
            _intake_lock=lambda _project_id: threading.Lock(),
            display=self.hub.display,
        )
        hub._prebuild_tool_registry = lambda project_id, runtime: SessionHub._prebuild_tool_registry(
            hub, project_id, runtime,
        )
        with mock.patch.object(self.runtime, "run_intake", intake):
            self.assertEqual(SessionHub.run_intake(hub, "registry-cache")["stop_reason"], "completed")
        self.assertEqual(self.builds.count, 2)
        self.assertEqual(self.invoke("ground.search_text", {"text": "砂率", "drawing_ids": [DRAWING]})["refs"]["facts"], written)
        self.assertEqual(self.builds.count, 2)

    def test_a_background_plan_intake_rebuilds_before_its_thread_ends(self) -> None:
        from cdm_ir.vnext.server import BridgeApp

        self.invoke("plan.list", {})
        record = register_inbox_bytes(
            self.runtime.layout, "第一章 工程概况\n本工程采用 C35 混凝土。\n".encode(),
            filename="施工方案.txt", kind="reference",
        )
        hub = SimpleNamespace(runtime=lambda _project_id: self.runtime, display=self.hub.display)
        hub._prebuild_tool_registry = lambda project_id, runtime: SessionHub._prebuild_tool_registry(
            hub, project_id, runtime,
        )
        app = SimpleNamespace(hub=hub)
        app._record_plan_intake = lambda *args, **kwargs: BridgeApp._record_plan_intake(app, *args, **kwargs)
        app._run_plan_intake_and_record = lambda *args: BridgeApp._run_plan_intake_and_record(app, *args)
        BridgeApp._run_plan_intake_safe(app, "registry-cache", record["entry_id"])
        built = self.builds.count
        self.assertIn(record["entry_id"], json.dumps(self.invoke("plan.list", {}), ensure_ascii=False))
        self.assertEqual(self.builds.count, built)

    def test_overlay_errors_of_one_extractor_call_are_gone_at_the_next(self) -> None:
        services = self.runtime.assist_services()
        overlays: list = []
        build_overlay = type(services).overlay

        def overlay(this, **kwargs):
            overlays.append(build_overlay(this, **kwargs))
            return overlays[-1]

        with mock.patch.object(type(services), "overlay", overlay):
            self.invoke("ground.search_text", {"text": "C30", "drawing_ids": [DRAWING]})
        self.assertEqual(len(overlays), 1)
        overlays[0].errors.append("structure.level_alias: RuntimeError: an earlier call")
        self.invoke("extract.slab_extractor", {"drawing_ids": [DRAWING]})
        self.assertEqual(overlays[0].errors, [])

    def test_capability_registry_and_test_doubles_are_not_cached(self) -> None:
        self.assertIsNot(self.runtime.capability_registry(), self.runtime.capability_registry())
        registry = object()
        double = SimpleNamespace(capability_registry=lambda: registry)
        self.assertIs(_capability_registry(double, self.display), registry)
        self.assertEqual(self.builds.count, 2)


if __name__ == "__main__":
    unittest.main()
