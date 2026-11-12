"""extract.column_extractor / extract.slab_extractor as the agent sees and calls them.

Catalog rows and Ground-writer approval, the bridge (per-ref fact check; the Ground index
holds a writer's facts before its refs are returned), extract.column_schedule_table listing
the column extractor's section-detail schedule rows without writing them, and the prompt
documents. The real-project checks run the bridge on a temporary copy of
``.runtime/desktop-projects/official-structure`` and skip when it is absent.

Run::
    .venv/bin/python -m unittest tests.test_column_slab_wiring -v
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cdm_ir.capabilities import p1_extractors
from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS
from cdm_ir.capabilities.column_slab_tools import (
    COLUMN_EXTRACTOR_ID,
    SLAB_EXTRACTOR_ID,
    column_extractor_spec,
    slab_extractor_spec,
)
from cdm_ir.capabilities.envelope import (
    from_executor_payload,
    host_rendered_bytes,
    recovery_hint_for,
    stub_recovery,
    wrap_ok,
)
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort
from cdm_ir.capabilities.p1_extractors import (
    SECTION_DETAIL_SOURCE,
    SCHEDULE_ROW_HELD_WARNING,
    make_column_schedule_executor,
)
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.ground import GroundStore
from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin, stable_id
from cdm_ir.review.evidence_boxes import approved_drawing_writers
from cdm_ir.vnext.desktop_bridge import tool_invoke
from cdm_ir.vnext.desktop_bridge.capabilities_dump import catalog_dump_rows
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.desktop_bridge.tool_invoke import (
    INDEX_NOT_REFRESHED_WARNING,
    INDEX_REBUILD_REQUIRED_WARNING,
    PER_REF_FACT_CHECK_CAPABILITIES,
    InvokeRepeatGuard,
    invoke_capability,
)
from cdm_ir.vnext.ports import build_capability_registry
from cdm_ir.vnext.runtime import ProjectRuntime


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_PROJECT = REPO_ROOT / ".runtime" / "desktop-projects" / "official-structure"
# The real section-detail column schedules (框架柱配筋表1–3).
REAL_SCHEDULE_DRAWINGS = ("11/33", "12/33", "13/33")
SKILLS = REPO_ROOT / "cdm_ir" / "skills"
PROJECT = "project:wpf-test"
# Scripted extractors read no drawing; the schema still asks for one.
NAMED = {"drawing_ids": ["01/01"]}
TOOLS = (COLUMN_EXTRACTOR_ID, SLAB_EXTRACTOR_ID)
STILL_STUBS = ("extract.beam_extractor", "extract.structure_schedule_row_extractor")
SCHEDULE_TABLE_ID = "extract.column_schedule_table"


def session_hub(runtime) -> SimpleNamespace:
    session = SimpleNamespace(
        session_id="s1", project_id="p1", turns=[], skill_ids=[], project_ref=runtime.project_ref,
        drawing_id=None, sheet_ref=None, disciplines=(), allowed_object_types=(),
    )
    return SimpleNamespace(
        get=lambda _session_id: session,
        runtime=lambda _project_id: runtime,
        display=SimpleNamespace(port=lambda: None),
    )


def invoke(hub, capability_id: str, arguments: dict) -> dict:
    body = {"capability_id": capability_id, "session_id": "s1", "arguments": arguments}
    return invoke_capability(hub, body, repeat_guard=InvokeRepeatGuard())["value"]


def copy_project(source: Path, target: Path) -> None:
    try:
        subprocess.run(["cp", "-c", "-R", str(source), str(target)], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)


# --------------------------------------------------------------------------- catalog and documents


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = {row["capability_id"]: row for row in catalog_dump_rows()}

    def test_both_tools_are_live_model_tools_approved_to_write_ground(self) -> None:
        for capability_id in TOOLS:
            with self.subTest(capability_id):
                row = self.rows[capability_id]
                self.assertTrue(row["enabled"])
                self.assertEqual(row["disposition"], "llm")
                self.assertFalse(row["read_only"])
                self.assertEqual(row["concurrency"], "exclusive")
                self.assertIn(capability_id, APPROVED_GROUND_WRITERS)
                self.assertIn(capability_id, approved_drawing_writers())
                self.assertIn(capability_id, PER_REF_FACT_CHECK_CAPABILITIES)
        for capability_id in STILL_STUBS:
            with self.subTest(capability_id):
                self.assertFalse(self.rows[capability_id]["enabled"])
                self.assertNotIn(capability_id, APPROVED_GROUND_WRITERS)

    def test_the_catalog_serves_the_tools_own_specs(self) -> None:
        registry = build_capability_registry(None)
        for spec in (column_extractor_spec(), slab_extractor_spec()):
            with self.subTest(spec.capability_id):
                served, executor = registry.resolve(spec.capability_id, spec.version)
                self.assertEqual(served.purpose, spec.purpose)
                self.assertEqual(served.input_schema, spec.input_schema)
                self.assertEqual(served.timeout_seconds, spec.timeout_seconds)
                self.assertEqual(getattr(executor, "capability_id", None), spec.capability_id)

    def test_without_drawing_outputs_they_say_so_instead_of_stub_text(self) -> None:
        registry = build_capability_registry(None)
        context = SimpleNamespace(writer=None, scope=RecordScope(project_ref=PROJECT), index=None)
        for capability_id in TOOLS:
            with self.subTest(capability_id):
                _spec, executor = registry.resolve(capability_id, "1.0.0")
                output = executor({}, context)
                self.assertEqual(output["error"]["code"], "precondition_missing")

    def test_page_caps_are_stated_not_enforced_by_the_schema(self) -> None:
        for capability_id in TOOLS:
            with self.subTest(capability_id):
                row = self.rows[capability_id]
                limit = row["input_schema"]["properties"]["limit"]
                self.assertEqual(limit.get("minimum"), 1)
                self.assertNotIn("maximum", limit)
                self.assertIn("最多 40", row["purpose"])
                self.assertIn("最多 40", load_l2_hint(capability_id))
                self.assertFalse({"path", "file", "code", "command"} & set(row["input_schema"]["properties"]))
        self.assertIn("最多 40", load_l2_hint(SCHEDULE_TABLE_ID))

    def test_hints_say_when_to_use_and_what_not_to_do(self) -> None:
        for capability_id in TOOLS:
            with self.subTest(capability_id):
                hint = load_l2_hint(capability_id)
                self.assertTrue(hint.startswith("# when_to_use"))
                self.assertIn("# do_not", hint)
                for needle in ("review.findings.record", "fact_ref", "not_refreshed", "not_written",
                               "superseded_moved", "revision_not_found"):
                    self.assertIn(needle, hint)
        self.assertIn("问编号板用 mark=板号、result_kind=instances", load_l2_hint(SLAB_EXTRACTOR_ID))
        self.assertIn(COLUMN_EXTRACTOR_ID, load_l2_hint(SCHEDULE_TABLE_ID))

    def test_no_document_calls_them_disabled(self) -> None:
        self.assertIn(COLUMN_EXTRACTOR_ID, recovery_hint_for("not_enabled"))
        self.assertIn(SLAB_EXTRACTOR_ID, recovery_hint_for("not_enabled"))
        self.assertIn(SLAB_EXTRACTOR_ID, stub_recovery("extract.unregistered_extractor"))
        self.assertIn(COLUMN_EXTRACTOR_ID, stub_recovery("extract.structure_schedule_row_extractor"))
        task = json.loads((SKILLS / "specs" / "task.column_object.json").read_text(encoding="utf-8"))
        self.assertFalse([line for line in task["instructions"] if "not enabled" in line])
        for name in ("discipline.structure.json", "drawing.structure_plan.json"):
            with self.subTest(name):
                spec = json.loads((SKILLS / "specs" / name).read_text(encoding="utf-8"))
                self.assertTrue(set(TOOLS) <= set(spec["allowed_capabilities"]))
        for name in ("task.column_object.md", "drawing.structure_plan.md"):
            with self.subTest(name):
                self.assertNotIn("未启用", (SKILLS / "system_docs" / "l3" / name).read_text(encoding="utf-8"))
        plan = (SKILLS / "system_docs" / "l3" / "drawing.structure_plan.md").read_text(encoding="utf-8")
        self.assertIn("问编号板（如某编号筏板）→ extract.slab_extractor（mark=板号，result_kind=instances）", plan)


# --------------------------------------------------------------------------- bridge


class BridgeIndexTests(unittest.TestCase):
    """The bridge on a project runtime whose column and slab extractors are scripted writers."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="wpf-bridge-")
        self.addCleanup(tmp.cleanup)
        self.runtime = ProjectRuntime.initialize(Path(tmp.name) / "project", PROJECT)
        self.runtime.ground.append(GroundFact(
            stable_key="ground.wpf-test:seed", scope=RecordScope(project_ref=PROJECT), fact_kind="cad_text",
            value={"text": "KZ-1"}, producer="extract.test", producer_version="1.0.0",
            source_revision_hash="sha:seed", origin=RecordOrigin.DETERMINISTIC,
        ))
        self.runtime.index_ground()
        self.seen: list[list[str]] = []
        registry = CapabilityRegistry()
        registry.register(column_extractor_spec(), self.writer_tool(COLUMN_EXTRACTOR_ID))
        registry.register(slab_extractor_spec(), self.writer_tool(SLAB_EXTRACTOR_ID, fails=True))
        view = SimpleNamespace(
            layout=self.runtime.layout, ground=self.runtime.ground, workspace=self.runtime.workspace,
            project_ref=PROJECT, ground_index=self.runtime.ground_index, capability_registry=lambda: registry,
        )
        self.hub = session_hub(view)

    def writer_tool(self, capability_id: str, *, fails: bool = False):
        def execute(parameters, context):
            self.seen.append(list(parameters.get("fact_refs") or ()))
            [(ref, _hash)] = context.writer.append_fact(
                context=context, stable_key=f"ground.wpf-test:{capability_id}:{len(self.seen)}",
                scope=context.scope, fact_kind="schedule_row", value={"mark": f"KZ-{len(self.seen)}"},
                source_revision_hash="sha:wpf",
            )
            if fails:
                raise RuntimeError("failed after writing")
            return wrap_ok(capability_id, "写入 1 条。", {"items": [{"fact_ref": ref}]}, refs={"facts": [ref]})

        execute.capability_id = capability_id
        return execute

    def indexed(self, ref: str) -> bool:
        return self.runtime.ground_index().get_many([ref])[0] is not None

    def test_a_writers_refs_are_indexed_before_they_are_returned(self) -> None:
        output = invoke(self.hub, COLUMN_EXTRACTOR_ID, NAMED)
        self.assertEqual(output["status"], "ok", output)
        [ref] = output["refs"]["facts"]
        self.assertTrue(self.indexed(ref))
        allowed, missing = tool_invoke._resolve_fact_refs(self.runtime.ground_index(), {"fact_refs": [ref]})
        self.assertEqual(missing, [])
        self.assertIn(ref, allowed)
        self.assertNotIn(INDEX_NOT_REFRESHED_WARNING, output["warnings"])

    def test_a_call_that_wrote_then_failed_is_indexed_too(self) -> None:
        with self.assertLogs("cdm_ir.vnext.desktop_bridge.tool_invoke", level="WARNING"):
            output = invoke(self.hub, SLAB_EXTRACTOR_ID, NAMED)
        self.assertEqual(output["error"]["code"], "internal", output)
        written = [json.loads(line) for line in self.runtime.layout.ground.read_text(encoding="utf-8").splitlines()]
        ref = f"{written[-1]['stable_key']}@{written[-1]['revision']}"
        self.assertEqual(written[-1]["producer"], SLAB_EXTRACTOR_ID)
        self.assertTrue(self.indexed(ref))

    def test_a_failed_index_update_is_said_in_the_result(self) -> None:
        with mock.patch.object(tool_invoke, "update_ground_index", side_effect=OSError("disk full")):
            with self.assertLogs("cdm_ir.vnext.desktop_bridge.tool_invoke", level="ERROR"):
                output = invoke(self.hub, COLUMN_EXTRACTOR_ID, NAMED)
        self.assertEqual(output["status"], "ok", output)
        self.assertIn(INDEX_NOT_REFRESHED_WARNING, output["warnings"])

    def test_a_call_that_appended_nothing_skips_the_index_update(self) -> None:
        invoke(self.hub, COLUMN_EXTRACTOR_ID, NAMED)
        with mock.patch.object(tool_invoke, "update_ground_index") as update:
            output = invoke(self.hub, COLUMN_EXTRACTOR_ID, {**NAMED, "limit": 0})
        self.assertEqual(output["error"]["code"], "invalid_args", output)
        update.assert_not_called()
        self.assertEqual(output["warnings"], [])

    def test_a_needed_full_rebuild_is_left_out_of_the_call(self) -> None:
        database = self.runtime.layout.ground_index
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE metadata SET value = '0.0.0' WHERE key = 'schema_version'")
        before = database.read_bytes()
        with self.assertLogs("cdm_ir.vnext.desktop_bridge.tool_invoke", level="WARNING"):
            output = invoke(self.hub, COLUMN_EXTRACTOR_ID, NAMED)
        self.assertEqual(output["status"], "ok", output)
        self.assertIn(INDEX_REBUILD_REQUIRED_WARNING, output["warnings"])
        self.assertNotIn(INDEX_NOT_REFRESHED_WARNING, output["warnings"])
        self.assertEqual(database.read_bytes(), before)

    def test_refs_missing_from_ground_reach_the_extractor(self) -> None:
        missing = "ground.wpf-test:gone@1"
        output = invoke(self.hub, COLUMN_EXTRACTOR_ID, {**NAMED, "fact_refs": [" " + missing]})
        self.assertEqual(output["status"], "ok", output)
        self.assertEqual(self.seen, [[missing]])

    def test_without_an_index_none_is_built(self) -> None:
        self.runtime.layout.ground_index.unlink()
        output = invoke(self.hub, COLUMN_EXTRACTOR_ID, NAMED)
        self.assertEqual(output["status"], "ok", output)
        self.assertFalse(self.runtime.layout.ground_index.exists())


# --------------------------------------------------------------------------- one schedule_row producer


ROW_COUNT = 45
# What extract.column_schedule_table passes on: the drawing the call named.
SCHEDULE_DRAWING = "12/33"


def row_payload(number: int, *, section: str = "700x700") -> dict:
    return {
        "stable_key": f"ground.schedule-row:wpf-{number:03d}",
        "scope": RecordScope(project_ref=PROJECT, discipline="structure"),
        "fact_kind": "schedule_row",
        "value": {"mark": f"KZ-{number}", "section_mm": section},
        "source_revision_hash": "sha:schedule-sheet",
    }


def section_rows_tool(sections: dict[int, str] | None = None, *, status: str = "ok"):
    """Pages of schedule-row cards staged through ``context.writer`` as the column extractor does."""

    sections = sections or {}
    calls: list[dict] = []

    def execute(parameters, context):
        calls.append(dict(parameters))
        if status != "ok":
            return {"status": status, "data": {}, "warnings": []}
        page, limit = int(parameters["page"]), int(parameters["limit"])
        numbers = range((page - 1) * limit, min(page * limit, ROW_COUNT))
        batch = context.writer.fact_batch(context=context)
        cards = []
        for number in numbers:
            section = sections.get(number, "700x700")
            ref, _reused = batch.add(**row_payload(number, section=section))
            card = {"drawing": "12/33", "mark": f"KZ-{number}", "section_mm": section, "elevation": "基础顶面 - (-0.050)"}
            cards.append({"fact_ref": ref, **card} if ref else card)
        batch.commit()
        last = page * limit >= ROW_COUNT
        return {
            "status": "ok" if last else "truncated",
            "data": {"items": cards},
            "warnings": ["named_level_unresolved：基础顶面没有数值。", f"page {page} 之后还有", "not_refreshed：本页 1 条"],
            "page": {} if last else {"next": page + 1},
        }

    execute.capability_id = COLUMN_EXTRACTOR_ID
    execute.calls = calls
    return execute


class EmptyCatalogPort(NullIntakeCatalogPort):
    """A compiler catalogue without any row-style column schedule."""

    available = True


class ScheduleTableTests(unittest.TestCase):
    """extract.column_schedule_table over a project without row-style column schedules."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="wpf-schedule-")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ground" / "facts.jsonl"
        self.store = GroundStore(self.path)
        registry = build_capability_registry(None)
        self.table_spec, _executor = registry.resolve(SCHEDULE_TABLE_ID, "1.0.0")
        self.column_spec = column_extractor_spec()

    def write_rows(self, spec, numbers) -> dict[int, str]:
        writer = CapabilityGroundWriter(self.store, spec)
        return {number: writer.append_fact(**row_payload(number))[0][0] for number in numbers}

    def table(self, tool, **parameters) -> dict:
        parameters = {"drawing_id": SCHEDULE_DRAWING, **parameters}
        executor = make_column_schedule_executor(EmptyCatalogPort(), section_rows=tool)
        context = SimpleNamespace(
            writer=CapabilityGroundWriter(self.store, self.table_spec), scope=RecordScope(project_ref=PROJECT),
        )
        return from_executor_payload(SCHEDULE_TABLE_ID, executor(parameters, context), arguments=parameters)

    def ground_bytes(self) -> bytes:
        return self.path.read_bytes() if self.path.is_file() else b""

    def test_rows_are_listed_and_nothing_is_written(self) -> None:
        output = self.table(section_rows_tool())
        self.assertEqual(self.ground_bytes(), b"")
        self.assertEqual(output["status"], "truncated")
        self.assertEqual(output["data"]["source"], SECTION_DETAIL_SOURCE)
        self.assertEqual(output["counts"]["total"], ROW_COUNT)
        self.assertEqual(len(output["data"]["items"]), 40)
        self.assertEqual(output["data"]["items"][0]["section"], "700x700")
        self.assertEqual(output["data"]["items"][0]["drawing_id"], "12/33")
        self.assertEqual(output["data"]["coverage"], {
            "source": SECTION_DETAIL_SOURCE, "schedule_drawings": ["12/33"], "rows_by_drawing": {"12/33": ROW_COUNT},
            "copied_to_plan": False,
        })
        self.assertIn("截面大样式", output["summary"])
        self.assertEqual(output["refs"]["facts"], [])
        self.assertNotIn("provenance", {key for key, value in output.items() if value})
        uncited = [text for text in output["warnings"] if text.startswith("uncited_rows")]
        self.assertEqual(len(uncited), 1)
        self.assertEqual(output["next_hints"][0]["tool"], COLUMN_EXTRACTOR_ID)
        self.assertEqual(output["next_hints"][0]["args"], {"result_kind": "schedule_rows", "drawing_ids": [SCHEDULE_DRAWING]})
        self.assertIn("named_level_unresolved：基础顶面没有数值。", output["warnings"])
        self.assertFalse([text for text in output["warnings"] if text.startswith(("page ", "not_refreshed"))])

    def test_rows_cite_only_the_column_extractors_matching_revision(self) -> None:
        cited = self.write_rows(self.column_spec, range(0, 10))
        self.write_rows(self.table_spec, range(10, 20))
        changed = self.write_rows(self.column_spec, range(20, 25))
        before = self.ground_bytes()
        tool = section_rows_tool({number: "800x800" for number in changed})
        rows = [*self.table(tool)["data"]["items"], *self.table(tool, page=2)["data"]["items"]]
        self.assertEqual(self.ground_bytes(), before)
        self.assertEqual(len(rows), ROW_COUNT)
        self.assertEqual({row["mark"]: row["fact_ref"] for row in rows if "fact_ref" in row},
                         {f"KZ-{number}": ref for number, ref in cited.items()})
        self.assertEqual(
            tool.calls[0], {"result_kind": "schedule_rows", "limit": 40, "drawing_ids": [SCHEDULE_DRAWING], "page": 1},
        )

    def test_a_fully_cited_page_names_the_column_extractor_as_producer(self) -> None:
        self.write_rows(self.column_spec, range(ROW_COUNT))
        output = self.table(section_rows_tool(), page=2)
        self.assertEqual(output["status"], "ok")
        self.assertEqual(len(output["refs"]["facts"]), ROW_COUNT - 40)
        self.assertEqual(output["provenance"]["producer"], COLUMN_EXTRACTOR_ID)
        self.assertFalse([text for text in output["warnings"] if text.startswith("uncited_rows")])

    def test_a_drawing_filter_reaches_the_column_extractor(self) -> None:
        tool = section_rows_tool()
        output = self.table(tool, drawing_id="13/33")
        self.assertEqual({tuple(call["drawing_ids"]) for call in tool.calls}, {("13/33",)})
        self.assertEqual(output["next_hints"][0]["args"], {"result_kind": "schedule_rows", "drawing_ids": ["13/33"]})

    def test_without_a_drawing_the_column_extractor_is_not_asked(self) -> None:
        tool = section_rows_tool()
        output = self.table(tool, drawing_id="")
        self.assertEqual(tool.calls, [])
        self.assertNotEqual((output.get("data") or {}).get("source"), SECTION_DETAIL_SOURCE)

    def test_when_the_column_extractor_reads_nothing_the_row_style_answer_stands(self) -> None:
        output = self.table(section_rows_tool(status="error"))
        self.assertNotEqual((output.get("data") or {}).get("source"), SECTION_DETAIL_SOURCE)
        self.assertEqual(self.ground_bytes(), b"")

    def test_row_style_rows_leave_the_column_extractors_revisions_alone(self) -> None:
        elevation = "基础顶面~-0.050"
        rows = [
            {"kind": "column_schedule_row", "mark": mark, "section": "700x700", "elevation_range": elevation,
             "rebar_text": [], "drawing_id": "12/33", "evidence_refs": [], "cad_entity": None, "copied_to_plan": False}
            for mark in ("KZ-1", "KZ-2")
        ]
        held = stable_id("ground.schedule-row", PROJECT, "12/33", "KZ-1", elevation)
        CapabilityGroundWriter(self.store, self.column_spec).append_fact(**{
            **row_payload(1), "stable_key": held, "value": {"mark": "KZ-1", "section_mm": "700x700"},
        })
        context = SimpleNamespace(
            writer=CapabilityGroundWriter(self.store, self.table_spec), scope=RecordScope(project_ref=PROJECT),
            action=SimpleNamespace(action_id="action:wpf-row-style"), session_ref="s1",
        )
        harvest = {"rows": rows, "unresolved": []}
        with mock.patch.object(p1_extractors, "harvest_column_schedule_rows", return_value=harvest):
            raw = make_column_schedule_executor(EmptyCatalogPort())({}, context)
        output = from_executor_payload(SCHEDULE_TABLE_ID, raw, arguments={})
        cards = {item["mark"]: item for item in output["data"]["items"]}
        self.assertNotIn("fact_ref", cards["KZ-1"])
        self.assertTrue(cards["KZ-2"]["fact_ref"])
        latest = CapabilityGroundWriter(self.store, self.table_spec)
        self.assertEqual((latest.latest_fact(held).producer, latest.latest_fact(held).revision), (COLUMN_EXTRACTOR_ID, 1))
        self.assertEqual(latest.latest_fact(cards["KZ-2"]["fact_ref"].rsplit("@", 1)[0]).producer, SCHEDULE_TABLE_ID)
        self.assertIn(SCHEDULE_ROW_HELD_WARNING.format(count=1), output["warnings"])


# --------------------------------------------------------------------------- real project


@unittest.skipUnless((REAL_PROJECT / "project.json").is_file(), "real official-structure project is not present")
class RealProjectBridgeTests(unittest.TestCase):
    """The bridge on a temporary copy of the real project, in call order."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="wpf-real-")
        root = Path(cls._tmp.name) / REAL_PROJECT.name
        copy_project(REAL_PROJECT, root)
        cls.runtime = ProjectRuntime.open(root)
        cls.hub = session_hub(cls.runtime)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def call(self, capability_id: str, arguments: dict) -> dict:
        output = invoke(self.hub, capability_id, arguments)
        self.assertLessEqual(host_rendered_bytes(output), INLINE_BUDGET)
        self.assertNotIn(INDEX_NOT_REFRESHED_WARNING, output.get("warnings") or ())
        return output

    def ground_lines(self) -> int:
        with self.runtime.layout.ground.open("rb") as handle:
            return sum(1 for _ in handle)

    def schedule_rows(self) -> list[dict]:
        rows = []
        for drawing in REAL_SCHEDULE_DRAWINGS:
            page = 1
            while page:
                output = self.call(SCHEDULE_TABLE_ID, {"drawing_ids": [drawing], "page": page})
                rows.extend(output["data"]["items"])
                page = (output.get("page") or {}).get("next")
        return rows

    def plan_quote(self) -> tuple[str, str]:
        documents = self.call("plan.list", {})["data"].get("documents") or []
        if not documents:
            self.skipTest("the real project has no ingested plan")
        entry = str(documents[0]["inbox_entry_id"])
        chunks = self.call("plan.read", {"inbox_entry_id": entry, "limit": 5})["data"].get("chunks") or []
        lines = [line.strip() for chunk in chunks for line in str(chunk.get("text") or "").splitlines()]
        text = next((line for line in lines if len(line) >= 4), "")
        if not text:
            self.skipTest("the real plan has no readable paragraph")
        return entry, text[:12]

    def test_the_chain_from_extraction_to_evidence_boxes(self) -> None:
        lines = self.ground_lines()
        firsts = [self.call(SCHEDULE_TABLE_ID, {"drawing_ids": [drawing]}) for drawing in REAL_SCHEDULE_DRAWINGS]
        self.assertEqual({first["data"]["source"] for first in firsts}, {SECTION_DETAIL_SOURCE})
        self.assertEqual(sum(first["counts"]["total"] for first in firsts), 211)
        self.assertEqual(self.ground_lines(), lines)

        rows = self.call(COLUMN_EXTRACTOR_ID, {"result_kind": "schedule_rows", "mark": "KZ-1", "drawing_ids": ["12/33"]})
        write = rows["data"]["write"]
        self.assertGreater(write["written"] + write["reused"], 0)
        # A runtime whose Ground the extractors already wrote is copied with those facts and reuses them.
        if write["written"]:
            self.assertGreater(self.ground_lines(), lines)
        else:
            self.assertEqual(self.ground_lines(), lines)
        row = next(item for item in rows["data"]["items"] if item.get("fact_ref"))
        column = next(
            item for item in self.call(COLUMN_EXTRACTOR_ID, {"mark": "KZ-1", "limit": 5, "drawing_ids": ["08/33"]})["data"]["items"]
            if item.get("fact_ref")
        )
        panel = self.call(SLAB_EXTRACTOR_ID, {"result_kind": "panels", "drawing_ids": ["19/33"], "limit": 1})["data"]["items"][0]
        [raft] = self.call(SLAB_EXTRACTOR_ID, {"result_kind": "instances", "mark": "BPB01", "drawing_ids": ["05/33"]})["data"]["items"]
        refs = [column["fact_ref"], row["fact_ref"], panel["fact_ref"], raft["fact_ref"]]

        self.assertEqual(self.call("ground.query", {"fact_refs": refs})["status"], "ok")
        self.assertEqual(
            sorted(
                item["fact_ref"]
                for item in self.call(SLAB_EXTRACTOR_ID, {"fact_refs": refs[2:], "drawing_ids": ["19/33"]})["data"]["items"]
            ),
            sorted(refs[2:]),
        )

        table = self.schedule_rows()
        self.assertEqual(len(table), 211)
        producers = {row["producer"] for row in self.runtime.ground_index().get_many([item["fact_ref"] for item in table])}
        self.assertEqual(producers, {COLUMN_EXTRACTOR_ID})

        entry, quote = self.plan_quote()
        evidence = [
            {"drawing_id": column["drawing"], "fact_refs": [refs[0]]},
            {"drawing_id": row["drawing"], "fact_refs": [refs[1]]},
            {"drawing_id": panel["drawing"], "fact_refs": [refs[2]]},
            {"drawing_id": "05/33", "fact_refs": [refs[3]]},
            {"drawing_id": "06/33", "fact_refs": [refs[3]]},
        ]
        recorded = self.call("review.findings.record", {"inbox_entry_id": entry, "findings": [{
            "title": "柱、柱表、板与 BPB01 核对", "severity": "medium", "category": "needs_confirmation",
            "reason": "核对图纸。", "plan_anchor": {"quote": quote}, "evidence": evidence,
        }]})
        [finding] = recorded["data"]["recorded"]
        self.assertEqual(finding["unresolved_refs"], [])
        self.assertEqual(len(finding["drawing_ids"]), 5)
        stored = [
            json.loads(line) for line in self.runtime.layout.review_findings.read_text(encoding="utf-8").splitlines()
        ]
        latest = [item for item in stored if item.get("finding_id") == finding["finding_id"]][-1]
        self.assertEqual([len(item.get("boxes") or ()) >= 1 for item in latest["evidence"]], [True] * 5)


if __name__ == "__main__":
    unittest.main()
