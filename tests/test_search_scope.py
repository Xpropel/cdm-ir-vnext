"""Which drawing the read-only Ground lookups look at, and how drawings are compared.

A drawing is ``drawing:<id>`` in a scope (``canonical_drawing_ref``) but Ground also
holds facts scoped with the bare id, and facts that name their drawing only in their
value; ``fact_drawing_key`` puts each fact on one drawing. ``ground.search_text`` reads the
drawings its ``drawing_ids`` name, whatever the canvas shows, and counts the hits on the others;
``extract.axis_grid`` without fact_refs reads the drawing on the canvas (the bridge's
``read_scope``) while what it writes keeps the session's scope. The model is not offered it (the
intake runs it), so the bridge refuses it from the catalog's registry.

Run::
    .venv/bin/python -m unittest tests.test_search_scope -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.catalog import CONSTITUTION_CAPABILITY_IDS, SEARCH_TEXT_INPUT
from cdm_ir.capabilities.drawing_scope import MISSING_MESSAGE
from cdm_ir.capabilities.extract_tools import _collect_axis_sources, make_search_text_executor
from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.runtime import FORBIDDEN_PARAMETER_KEYS
from cdm_ir.capabilities.envelope import wrap_ok
from cdm_ir.ground.index.sqlite_index import canonical_drawing_ref, drawing_key, fact_drawing_key
from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin
from cdm_ir.vnext.desktop_bridge.errors import BridgeError
from cdm_ir.vnext.desktop_bridge.sessions import capability_disposition, load_l2_hint
from cdm_ir.vnext.desktop_bridge.tool_invoke import InvokeRepeatGuard, invoke_capability
from cdm_ir.vnext.ports import ALL_SCOPE_FIELDS, build_capability_registry
from cdm_ir.vnext.runtime import ProjectRuntime


PROJECT = "project:scope-test"
D06, D01, D04 = "6D8D4", "84944", "84194"
SESSION_SHEET = f"sheet:test:frame-{D04}"
SESSION_SCOPE = RecordScope(
    project_ref=PROJECT, drawing_ref=f"drawing:{D04}", sheet_ref=SESSION_SHEET, discipline="structure",
)
CATALOG_ROWS = (
    {"drawing_number": D06, "title_block_drawing_number": "06/33", "original_title": "水池处筏板基础底板配筋图"},
    {"drawing_number": D01, "title_block_drawing_number": "01/33", "original_title": "结构施工图设计总说明"},
    {"drawing_number": D04, "title_block_drawing_number": "04/33", "original_title": "地下室工程结构设计总说明"},
)
# name: (fact_kind, scope drawing_ref, value)
FACTS = {
    "candidate_06_bare": ("structure_extraction_candidate", D06, {"raw_text": "C35 混凝土；抗渗等级P6"}),
    "column_06_prefixed": ("cad_text", f"drawing:{D06}", {"text": "C35 垫层"}),
    "axis_06_unscoped": ("axis_source", None, {"drawing_id": D06, "label": "A", "text": "A", "bbox": [0, 0, 1, 10]}),
    # Stamped with the 06/33 session's scope by an extractor that read it off 01/33.
    "axis_01_restamped": ("axis_source", f"drawing:{D06}", {"drawing_id": D01, "label": "B", "text": "B", "bbox": [5, 0, 6, 10]}),
    "candidate_01": ("structure_extraction_candidate", D01, {"raw_text": "C35 基础"}),
    "claim_project": ("plan_structure_claim", None, {"text": "方案：C35 抗渗混凝土"}),
    "column_mark_06": ("cad_text", D06, {"text": "KZ-10 600x600 配筋率1.2%"}),
}
# Marks glued to Chinese, one character longer or shorter, letters running into digits;
# CAD handles and hashes, which search text also holds.
BOUNDARY_FACTS = {
    "column_glued": ("cad_text", D06, {"text": "柱KZ-1详图"}),
    "column_longer": ("cad_text", D06, {"text": "KZ-10"}),
    "beam": ("cad_text", D06, {"text": "KL2(1) 300x600"}),
    "roof_beam": ("cad_text", D06, {"text": "WKL5"}),
    "grade": ("cad_text", D06, {"handle": "B4C35", "text": "C35P6"}),
    "grade_glued": ("cad_text", D06, {"text": "C35混凝土"}),
    "handles": ("cad_geometry_profile", D06, {"handles": ["35C35", "B4C35"], "ref": "evidence:17c35bc02706d5529da23bfc"}),
}


def seed_project(root: Path, facts=FACTS) -> tuple[ProjectRuntime, dict[str, str]]:
    runtime = ProjectRuntime.initialize(root, PROJECT)
    refs: dict[str, str] = {}
    for name, (kind, drawing_ref, value) in facts.items():
        record = runtime.ground.append(GroundFact(
            stable_key=f"ground.scope-test:{name}",
            scope=RecordScope(project_ref=PROJECT, drawing_ref=drawing_ref),
            fact_kind=kind, value=value, producer="extract.test", producer_version="1.0.0",
            source_revision_hash=f"sha:{name}", origin=RecordOrigin.DETERMINISTIC,
        ))
        refs[name] = record["record_id"]
    runtime.index_ground()
    return runtime, refs


def write_catalog(outputs: Path) -> None:
    documents = outputs / "documents"
    documents.mkdir(parents=True)
    (documents / "sheet_contexts.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in CATALOG_ROWS), encoding="utf-8",
    )


class GroundFixture(unittest.TestCase):
    facts = FACTS

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="search-scope-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runtime, refs = seed_project(self.root / "project", self.facts)
        self.index = self.runtime.ground_index()
        self.names = {ref: name for name, ref in refs.items()}

    def found(self, rows) -> set[str]:
        return {self.names[str(row["record_id"])] for row in rows}


class DrawingKeyTests(unittest.TestCase):
    def test_one_spelling_for_scopes_and_one_key_for_comparing(self) -> None:
        for raw in (D06, f"drawing:{D06}", f" drawing:{D06} ", f" {D06}", f"Drawing:{D06}", "DRAWING:６Ｄ８Ｄ４"):
            self.assertEqual(drawing_key(raw), D06, raw)
            self.assertEqual(canonical_drawing_ref(raw), f"drawing:{D06}", raw)
        self.assertEqual(drawing_key("6／33"), "6/33")
        for raw in (None, "", "  ", "\u3000", "drawing:", "Drawing: ", True, ["x"]):
            self.assertIsNone(drawing_key(raw), raw)
            self.assertIsNone(canonical_drawing_ref(raw), raw)

    def test_a_fact_is_on_the_drawing_its_value_names_before_its_scope(self) -> None:
        def record(value, drawing_ref=None):
            scope = {"project_ref": PROJECT, **({"drawing_ref": drawing_ref} if drawing_ref else {})}
            return {"value": value, "scope": scope}

        self.assertEqual(fact_drawing_key(record({"drawing_id": D01}, f"drawing:{D06}")), D01)
        self.assertEqual(fact_drawing_key(record({"payload": {"drawing_id": f"drawing:{D01}"}}, D06)), D01)
        self.assertEqual(fact_drawing_key(record({"text": "x"}, D06)), D06)
        self.assertEqual(fact_drawing_key(record({"text": "x"}, f"drawing:{D06}")), D06)
        self.assertIsNone(fact_drawing_key(record({"text": "x"})))


class IndexDrawingFilterTests(GroundFixture):
    def test_drawing_takes_both_spellings_and_unscoped_facts_named_in_their_value(self) -> None:
        self.assertEqual(
            self.found(self.index.query(project_ref=PROJECT, drawing=D06, limit=50)),
            {"candidate_06_bare", "column_06_prefixed", "axis_06_unscoped", "column_mark_06"},
        )
        self.assertEqual(
            self.found(self.index.query(project_ref=PROJECT, drawing=f"drawing:{D01}", limit=50)),
            {"candidate_01"},
        )
        self.assertEqual(self.index.query(project_ref=PROJECT, drawing=D04, limit=50), [])

    def test_a_fact_whose_value_names_another_drawing_is_not_put_on_its_scope_drawing(self) -> None:
        self.assertNotIn("axis_01_restamped", self.found(self.index.query(project_ref=PROJECT, drawing=D06, limit=50)))
        self.assertIn("axis_01_restamped", self.found(self.index.query(project_ref=PROJECT, limit=50)))

    def test_drawing_ref_stays_the_stored_string(self) -> None:
        self.assertEqual(
            self.found(self.index.query(project_ref=PROJECT, drawing_ref=D06, limit=50)),
            {"candidate_06_bare", "column_mark_06"},
        )
        self.assertEqual(
            self.found(self.index.query(project_ref=PROJECT, drawing_ref=f"drawing:{D06}", limit=50)),
            {"column_06_prefixed", "axis_01_restamped"},
        )

    def test_the_limit_counts_facts_on_the_drawing(self) -> None:
        rows = self.index.query(project_ref=PROJECT, drawing=D06, evidence_classes=("axis", "text"), limit=2)
        self.assertEqual(len(rows), 2)
        self.assertNotIn("axis_01_restamped", self.found(rows))

    def test_search_on_a_drawing(self) -> None:
        self.assertEqual(
            self.found(self.index.search("C35", project_ref=PROJECT, drawing=D06, limit=20)),
            {"candidate_06_bare", "column_06_prefixed"},
        )
        self.assertEqual(self.found(self.index.search("B", project_ref=PROJECT, drawing=D06, limit=20)), set())
        self.assertEqual(self.found(self.index.search("B", project_ref=PROJECT, limit=20)), {"axis_01_restamped"})
        self.assertEqual(
            self.found(self.index.search("C35", project_ref=PROJECT, limit=20)),
            {"candidate_06_bare", "column_06_prefixed", "candidate_01", "claim_project"},
        )

    def test_substring_finds_cjk_glued_text_but_not_longer_marks(self) -> None:
        self.assertEqual(self.index.search("抗渗", project_ref=PROJECT, limit=20), [])
        self.assertEqual(
            self.found(self.index.search("抗渗", project_ref=PROJECT, substring=True, limit=20)),
            {"candidate_06_bare", "claim_project"},
        )
        self.assertEqual(
            self.found(self.index.search("抗渗", project_ref=PROJECT, drawing=D06, substring=True, limit=20)),
            {"candidate_06_bare"},
        )
        self.assertEqual(self.index.search("KZ-1", project_ref=PROJECT, substring=True, limit=20), [])
        self.assertEqual(
            self.found(self.index.search("KZ-10", project_ref=PROJECT, substring=True, limit=20)), {"column_mark_06"},
        )
        self.assertEqual(
            self.found(self.index.search("1.2%", project_ref=PROJECT, substring=True, limit=20)), {"column_mark_06"},
        )
        self.assertEqual(self.index.search("C_5", project_ref=PROJECT, substring=True, limit=20), [])

    def test_token_hits_come_before_substring_hits(self) -> None:
        rows = self.index.search("C35", project_ref=PROJECT, substring=True, limit=20)
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row["record_id"] for row in rows}), 4)


class SubstringBoundaryTests(GroundFixture):
    facts = BOUNDARY_FACTS

    def search(self, text: str, limit: int = 20) -> set[str]:
        return self.found(self.index.search(text, project_ref=PROJECT, substring=True, limit=limit))

    def test_only_a_character_of_the_same_kind_runs_on(self) -> None:
        cases = {
            "KZ-1": {"column_glued"},
            "kz-1": {"column_glued"},
            "Z-1": set(),
            "KZ-10": {"column_longer"},
            "KL": {"beam"},
            "C35": {"grade", "grade_glued"},
            "35": {"grade"},
        }
        for text, names in cases.items():
            with self.subTest(text):
                self.assertEqual(self.search(text), names)

    def test_handles_and_hashes_are_not_searched_inside(self) -> None:
        self.assertNotIn("handles", self.search("C35"))
        self.assertEqual(self.search("17c35"), set())
        self.assertEqual(self.search("B4C35"), {"grade", "handles"})

    def test_the_limit_holds_when_substring_hits_follow_token_hits(self) -> None:
        self.assertEqual(self.search("KZ"), {"column_glued", "column_longer"})
        self.assertEqual(len(self.index.search("KZ", project_ref=PROJECT, substring=True, limit=1)), 1)


class SearchExecutorTests(GroundFixture):
    def setUp(self) -> None:
        super().setUp()
        self.outputs = self.root / "outputs"
        write_catalog(self.outputs)
        self.execute = make_search_text_executor(self.index, compiler_outputs_dir=self.outputs)

    def context(self, read_drawing: str | None = D06, *, scope: RecordScope = SESSION_SCOPE):
        read_scope = RecordScope(project_ref=PROJECT, drawing_ref=canonical_drawing_ref(read_drawing))
        return SimpleNamespace(scope=scope, read_scope=read_scope, index=None, allowed_fact_refs=())

    def search(self, text: str, context=None, **parameters) -> dict:
        return self.execute({"text": text, **parameters}, context or self.context())

    def names_of(self, output: dict) -> set[str]:
        return {self.names[card["fact_ref"]] for card in output["data"]["facts"]}

    def test_the_named_drawing_is_searched_and_named(self) -> None:
        output = self.search("C35", drawing_ids=["06/33"])
        self.assertEqual(output["status"], "ok")
        self.assertEqual(self.names_of(output), {"candidate_06_bare", "column_06_prefixed"})
        self.assertEqual(
            output["data"]["searched"],
            {"drawing_id": D06, "formal_number": "06/33", "drawing_title": "水池处筏板基础底板配筋图"},
        )
        for card in output["data"]["facts"]:
            self.assertEqual((card["drawing_id"], card["formal_number"]), (D06, "06/33"))
        self.assertTrue(output["summary"].startswith("图纸 06/33 上命中 2 条「C35」"), output["summary"])
        self.assertEqual(
            output["warnings"],
            ["另有 1 条「C35」的命中因不在所给图纸上未列出（在 01/33《结构施工图设计总说明》），需要时把这些图传进来再查（每次最多 5 张）。"],
        )

    def test_neither_the_canvas_nor_the_session_drawing_stands_in_for_drawing_ids(self) -> None:
        for context in (self.context(), SimpleNamespace(scope=SESSION_SCOPE, index=None, allowed_fact_refs=())):
            output = self.search("C35", context)
            self.assertEqual((output["status"], output["error"]["code"]), ("error", "invalid_args"))
            self.assertEqual(output["error"]["message"], MISSING_MESSAGE)

    def test_drawing_ids_take_either_spelling_and_several_are_grouped(self) -> None:
        self.assertEqual(self.names_of(self.search("C35", drawing_ids=["01/33"])), {"candidate_01"})
        for token, drawing, number in (
            ("01/33", D01, "01/33"), ("1/33", D01, "01/33"), (D01, D01, "01/33"), (f"drawing:{D01}", D01, "01/33"),
            (D06.lower(), D06, "06/33"), (f"Drawing:{D06}", D06, "06/33"), ("6／33", D06, "06/33"),
            ("０６/３３", D06, "06/33"),
        ):
            with self.subTest(token):
                searched = self.search("C35", drawing_ids=[token])["data"]["searched"]
                self.assertEqual((searched["drawing_id"], searched["formal_number"]), (drawing, number))
        both = self.search("C35", drawing_ids=["06/33", D01])
        self.assertEqual(self.names_of(both), {"candidate_06_bare", "column_06_prefixed", "candidate_01"})
        self.assertEqual(
            [(group["drawing_number"], group["searched"]["drawing_id"]) for group in both["data"]["groups"]],
            [("06/33", D06), ("01/33", D01)],
        )
        # A fact on no drawing is on none of those named, nor counted as on another.
        self.assertEqual(both["warnings"], [])

    def test_a_project_level_read_scope_does_not_widen_the_search(self) -> None:
        output = self.search("抗渗", self.context(None), drawing_ids=[D06])
        self.assertEqual(self.names_of(output), {"candidate_06_bare"})
        self.assertEqual(output["data"]["searched"]["drawing_id"], D06)

    def test_an_unknown_drawing_is_refused(self) -> None:
        for token in ("99/33", " "):
            with self.subTest(token):
                output = self.search("C35", drawing_ids=[token])
                self.assertEqual(output["error"]["code"], "invalid_args")
                self.assertIn(token.strip() or "drawing_ids", output["error"]["message"])

    def test_without_a_catalog_ids_still_work(self) -> None:
        execute = make_search_text_executor(self.index)
        output = execute({"text": "C35", "drawing_ids": [D01]}, self.context())
        self.assertEqual(self.names_of(output), {"candidate_01"})
        self.assertEqual(output["data"]["searched"], {"drawing_id": D01})
        self.assertNotIn("formal_number", output["data"]["facts"][0])

    def test_truncation_is_said_without_a_page(self) -> None:
        output = self.search("C35", drawing_ids=[D06], limit=1)
        self.assertEqual(output["status"], "truncated")
        self.assertEqual(output["counts"], {"returned": 1, "truncated": True})
        self.assertIsNone(output["page"]["next"])
        self.assertIn("result_size_truncated", output["warnings"])

    def test_the_drawing_argument_is_declared_and_allowed(self) -> None:
        spec, _executor = build_capability_registry(None).resolve("ground.search_text", "1.0.0")
        self.assertEqual(spec.input_schema, SEARCH_TEXT_INPUT)
        declared = spec.input_schema["properties"]["drawing_ids"]
        self.assertEqual((declared["type"], declared["items"]["type"]), ("array", "string"))
        self.assertIn("06/33", declared["description"])
        self.assertEqual(spec.input_schema["required"], ["drawing_ids"])
        self.assertFalse(spec.input_schema["additionalProperties"])
        self.assertNotIn("drawing_ids", FORBIDDEN_PARAMETER_KEYS)
        self.assertNotIn("drawing_ids", ALL_SCOPE_FIELDS)
        self.assertIn("drawing_ids", spec.purpose)
        validator = Draft202012Validator(spec.input_schema)
        self.assertTrue(validator.is_valid({"text": "C35", "drawing_ids": [" 06/33"]}))
        for wrong in ({"text": "C35"}, {"text": "C35", "drawing_ids": []}, {"text": "C35", "drawing_id": "06/33"}):
            self.assertFalse(validator.is_valid(wrong), wrong)

    def test_the_hint_says_which_drawings_are_searched(self) -> None:
        hint = load_l2_hint("ground.search_text")
        self.assertTrue(hint.startswith("# when_to_use"))
        self.assertIn("# do_not", hint)
        for phrase in ("drawing_ids（必填", "ui.state.get", "formal_number（如 03/12）", "最多 20", "不分页", "ui.show_sheet", "另有多少条"):
            self.assertIn(phrase, hint)


# The slab extractor's values for thirty slabs, read off a note and filed under 06/33.
CROSS_COPIES = {
    f"cross_value_{i}": ("cross_sheet_value", D06, {
        "property": "material.concrete.grade", "status": "resolved", "value": "C35", "label": "混凝土强度等级 C35",
        "statements": [{"drawing_id": D01, "text": "C35 C35 混凝土", "value": "C35"}],
    })
    for i in range(30)
}


class SearchSkipsCrossSheetValuesTests(GroundFixture):
    facts = {**FACTS, **CROSS_COPIES}

    def test_a_search_finds_the_drawing_text_not_the_values_copied_from_a_note(self) -> None:
        execute = make_search_text_executor(self.index)
        context = SimpleNamespace(
            scope=SESSION_SCOPE, read_scope=RecordScope(project_ref=PROJECT, drawing_ref=canonical_drawing_ref(D06)),
            index=None, allowed_fact_refs=(),
        )
        first = self.found(self.index.search("C35", project_ref=PROJECT, drawing=D06, substring=True, limit=3))
        self.assertTrue(any(name.startswith("cross_value_") for name in first), first)
        for limit in (1, 2, 20):
            with self.subTest(limit=limit):
                output = execute({"text": "C35", "drawing_ids": [D06], "limit": limit}, context)
                names = {self.names[card["fact_ref"]] for card in output["data"]["facts"]}
                self.assertLessEqual(names, {"candidate_06_bare", "column_06_prefixed"})
                self.assertEqual(len(names), min(limit, 2))
                self.assertEqual(output["status"], "truncated" if limit < 2 else "ok")


class AxisSourceTests(unittest.TestCase):
    def test_named_refs_are_kept_to_the_project_not_to_the_drawing(self) -> None:
        records = {
            "ours": {"fact_kind": "axis_source", "scope": {"project_ref": PROJECT, "drawing_ref": D01}, "value": {"label": "A"}},
            "theirs": {"fact_kind": "axis_source", "scope": {"project_ref": "project:other"}, "value": {"label": "B"}},
        }
        index = SimpleNamespace(get_many=lambda refs: [records.get(ref) for ref in refs])
        context = SimpleNamespace(
            scope=SESSION_SCOPE, read_scope=RecordScope(project_ref=PROJECT, drawing_ref=f"drawing:{D06}"),
            allowed_fact_refs=(),
        )
        sources, truncated = _collect_axis_sources({"fact_refs": ["ours", "theirs"]}, context, index)
        self.assertEqual(([item["source_ref"] for item in sources], truncated), (["ours"], False))


class Canvas:
    def __init__(self, drawing: str | None = None, *, fails: bool = False) -> None:
        self.drawing, self.fails = drawing, fails

    def get_state(self, project_id: str):
        if self.fails:
            raise BridgeError("unavailable", "display offline")
        return {"project_id": project_id, "drawing_id": self.drawing} if self.drawing else None


class BridgeReadScopeTests(GroundFixture):
    """The bridge reads the canvas drawing; the session scope still stamps writes and the call."""

    def hub(self, registry, display) -> SimpleNamespace:
        session = SimpleNamespace(
            session_id="s1", project_id="p1", turns=[], skill_ids=[], project_ref=PROJECT,
            drawing_id=D04, sheet_ref=SESSION_SHEET, disciplines=("structure",), allowed_object_types=(),
        )
        view = SimpleNamespace(
            layout=self.runtime.layout, ground=self.runtime.ground, workspace=self.runtime.workspace,
            project_ref=PROJECT, ground_index=self.runtime.ground_index, capability_registry=lambda: registry,
        )
        return SimpleNamespace(
            get=lambda _session_id: session,
            runtime=lambda _project_id: view,
            display=SimpleNamespace(port=lambda: display),
        )

    def invoke(self, hub, capability_id: str, arguments: dict) -> dict:
        body = {"capability_id": capability_id, "session_id": "s1", "arguments": arguments}
        return invoke_capability(hub, body, repeat_guard=InvokeRepeatGuard())["value"]

    def registry(self):
        return build_capability_registry(self.index, intake_port=NullIntakeCatalogPort())

    def axis_registry(self) -> CapabilityRegistry:
        spec, executor = self.registry().resolve("extract.axis_grid", "1.0.0")
        registry = CapabilityRegistry()
        registry.register(spec, executor)
        return registry

    def test_the_context_carries_both_scopes(self) -> None:
        spec, _executor = self.registry().resolve("ground.search_text", "1.0.0")
        seen = []

        def probe(parameters, context):
            seen.append((context.scope, context.read_scope, context.action.scope))
            return wrap_ok("ground.search_text", "probe", {"facts": []})

        probe.capability_id = "ground.search_text"
        registry = CapabilityRegistry()
        registry.register(spec, probe)
        cases = {
            "canvas": (Canvas(D06), f"drawing:{D06}"),
            "no snapshot": (Canvas(None), f"drawing:{D04}"),
            "display error": (Canvas(fails=True), f"drawing:{D04}"),
            "no display": (None, f"drawing:{D04}"),
        }
        for label, (display, read_drawing) in cases.items():
            with self.subTest(label):
                seen.clear()
                arguments = {"text": "C35", "drawing_ids": [D06]}
                self.assertEqual(self.invoke(self.hub(registry, display), "ground.search_text", arguments)["status"], "ok")
                [(scope, read_scope, action_scope)] = seen
                self.assertEqual(scope, SESSION_SCOPE)
                self.assertEqual(action_scope, SESSION_SCOPE)
                self.assertEqual(read_scope, RecordScope(project_ref=PROJECT, drawing_ref=read_drawing))

    def test_search_reads_the_named_drawings_not_the_canvas(self) -> None:
        hub = self.hub(self.registry(), Canvas(D06))
        output = self.invoke(hub, "ground.search_text", {"text": "C35", "drawing_ids": [D01]})
        self.assertEqual({self.names[ref] for ref in output["refs"]["facts"]}, {"candidate_01"})
        self.assertEqual(output["data"]["searched"]["drawing_id"], D01)
        unnamed = self.invoke(hub, "ground.search_text", {"text": "C35"})
        self.assertEqual(unnamed["error"]["code"], "invalid_args")
        self.assertEqual(unnamed["error"]["message"], MISSING_MESSAGE)

    def test_the_same_search_on_another_drawing_is_not_a_repeat(self) -> None:
        canvas = Canvas(D06)
        hub, guard = self.hub(self.registry(), canvas), InvokeRepeatGuard()
        def status(drawing: str) -> str:
            body = {"capability_id": "ground.search_text", "session_id": "s1", "arguments": {"text": "C35", "drawing_ids": [drawing]}}
            return invoke_capability(hub, body, repeat_guard=guard)["value"]["status"]

        self.assertEqual([status(drawing) for drawing in (D06, D01, D04)], ["ok", "ok", "empty"])
        self.assertEqual([status(D04) for _ in range(2)], ["empty", "error"])

    def test_axis_grid_reads_the_canvas_drawing_and_writes_under_the_session_scope(self) -> None:
        output = self.invoke(self.hub(self.axis_registry(), Canvas(D06)), "extract.axis_grid", {})
        self.assertEqual(output["status"], "ok", output)
        self.assertEqual(output["data"]["labels"], ["A"])
        written = self.runtime.ground_index().get_many(output["refs"]["facts"])
        self.assertEqual([record["fact_kind"] for record in written], ["axis_member", "axis_grid"])
        for record in written:
            self.assertEqual(record["scope"], SESSION_SCOPE.to_record())

    def test_axis_grid_on_a_drawing_without_axes_finds_none(self) -> None:
        output = self.invoke(self.hub(self.axis_registry(), Canvas(D04)), "extract.axis_grid", {})
        self.assertEqual(output["status"], "empty", output)
        self.assertEqual(output["refs"]["facts"], [])

    def test_axis_grid_writes_no_grid_of_no_axes(self) -> None:
        registry = self.axis_registry()
        self.invoke(self.hub(registry, Canvas(D06)), "extract.axis_grid", {})
        # That grid is stamped with the session drawing, 04/33, and names no axis label itself.
        output = self.invoke(self.hub(registry, Canvas(D04)), "extract.axis_grid", {})
        self.assertEqual((output["status"], output["refs"]["facts"]), ("empty", []))
        grids = self.runtime.ground_index().query(project_ref=PROJECT, fact_kinds=("axis_grid",), limit=10)
        self.assertEqual(len(grids), 1)

    def test_the_intake_extractors_are_not_offered_to_the_model(self) -> None:
        registry = self.registry()
        for capability_id in (
            "extract.axis_grid", "extract.region_extractor", "extract.title_block_extractor",
            "extract.structure_specialist_ground",
        ):
            self.assertEqual(capability_disposition(registry, capability_id), "internal")
            self.assertNotIn(capability_id, CONSTITUTION_CAPABILITY_IDS)
            output = self.invoke(self.hub(registry, Canvas(D06)), capability_id, {})
            self.assertEqual(output["error"]["code"], "not_authorized", capability_id)


if __name__ == "__main__":
    unittest.main()
