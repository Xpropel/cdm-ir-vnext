"""extract.project_skeleton: the drawing set's level system, read-only, with evidence the review record can box.

The facts are checked on ``outputs/official-structure`` when it is present."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cdm_ir.capabilities import skeleton_tools as st
from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS, CONSTITUTION_CAPABILITY_IDS
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.disciplines.structure.extractors.readers import skeleton as sk
from cdm_ir.disciplines.structure.extractors.readers.entities import clear_sheet_cache
from cdm_ir.review.evidence_boxes import EvidenceResolver, drawing_catalog, resolve_drawing_id
from cdm_ir.vnext.desktop_bridge.capabilities_dump import catalog_dump_rows
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
CONSTITUTION = REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json"
ID = st.CAPABILITY_ID


def offline():
    return st.make_project_skeleton_executor(None)


def cited_pairs(value, out: list[tuple[str, tuple[str, ...]]]) -> list[tuple[str, tuple[str, ...]]]:
    if isinstance(value, dict):
        if isinstance(value.get("drawing_id"), str) and isinstance(value.get("handles"), list):
            out.append((value["drawing_id"], tuple(value["handles"])))
        for item in value.values():
            cited_pairs(item, out)
    elif isinstance(value, list):
        for item in value:
            cited_pairs(item, out)
    return out


class CatalogTests(unittest.TestCase):
    def test_a_read_only_llm_tool_that_never_writes_ground(self) -> None:
        spec = st.project_skeleton_spec()
        self.assertEqual(spec.capability_id, ID)
        self.assertTrue(spec.read_only and spec.idempotent and spec.concurrency_safe)
        self.assertEqual(tuple(spec.emits), ())
        self.assertNotIn(ID, APPROVED_GROUND_WRITERS)
        row = {item["capability_id"]: item for item in catalog_dump_rows()}[ID]
        self.assertTrue(row["enabled"])
        self.assertEqual(row["disposition"], "llm")
        self.assertEqual(row["concurrency"], "parallel")
        limit = row["input_schema"]["properties"]["limit"]
        self.assertEqual(limit.get("minimum"), 1)
        self.assertNotIn("maximum", limit)
        self.assertIn(f"最多 {st.LEVELS_LIMIT_MAX}", row["purpose"])
        self.assertIn(f"最多 {st.VIEWS_LIMIT_MAX}", row["purpose"])

    def test_listed_in_the_constitution_in_catalog_order(self) -> None:
        self.assertIn(ID, CONSTITUTION_CAPABILITY_IDS)
        granted = json.loads(CONSTITUTION.read_text(encoding="utf-8"))["allowed_capabilities"]
        self.assertEqual(granted.index(ID), CONSTITUTION_CAPABILITY_IDS.index(ID))

    def test_the_catalog_serves_the_tools_own_spec(self) -> None:
        registry = build_capability_registry(None)
        spec = st.project_skeleton_spec()
        served, executor = registry.resolve(ID, spec.version)
        self.assertEqual(served.purpose, spec.purpose)
        self.assertEqual(served.input_schema, spec.input_schema)
        self.assertEqual(getattr(executor, "capability_id", None), ID)
        self.assertEqual(executor({}, None)["error"]["code"], "precondition_missing")

    def test_the_hint_says_how_to_check_a_plan_overview(self) -> None:
        hint = load_l2_hint(ID)
        self.assertTrue(hint.startswith("# when_to_use"))
        self.assertIn("# do_not", hint)
        for needle in ("层数", "层高", "地下层高", "屋面标高", "scope_mismatch", "口径未声明",
                       "review.findings.record", "不要把相邻标高之差说成图纸写明的层高"):
            self.assertIn(needle, hint)


class OfflineTests(unittest.TestCase):
    def test_bad_arguments_are_refused_before_the_drawings_are_needed(self) -> None:
        run = offline()
        for arguments in ({"section": "roofs"}, {"what": 1}, {"limit": 0}, {"level_min": 5, "level_max": 1}):
            with self.subTest(arguments):
                self.assertEqual(run(arguments, None)["error"]["code"], "invalid_args")

    def test_without_drawings_it_says_so(self) -> None:
        self.assertEqual(offline()({}, None)["error"]["code"], "precondition_missing")
        with tempfile.TemporaryDirectory(prefix="skeleton-tool-") as tmp:
            run = st.executors(compiler_outputs_dir=tmp)[ID]
            self.assertEqual(run({"section": "levels"}, None)["error"]["code"], "precondition_missing")


def zone(zone_id: str, bbox: tuple[float, float, float, float] | None, kind: str = "axis_rectangle") -> sk.Zone:
    return sk.Zone(zone_id, sk.MAIN_FRAME, kind, None, None, bbox, (), ())


def level(value: float, role: str, *zone_ids: str) -> sk.Level:
    return sk.Level(f"lv:{value}", sk.MAIN_FRAME, (), value, None, sk.NATURE_STRUCTURAL, role, None, zone_ids, (),
                    sk.LEVEL_STATED, zone_status=sk.ZONE_SEVERAL)


class LocalStepsTests(unittest.TestCase):
    """Part-grid levels: a level placed on a zone holds on every zone within it."""

    WHOLE = zone("whole", (0, 0, 90000, 50000), kind="frame")
    LEFT = zone("left", (0, 0, 9000, 50000))
    RIGHT = zone("right", (81000, 0, 90000, 50000))
    RIGHT_SOUTH = zone("right-south", (81000, 0, 90000, 8000))
    RIGHT_NORTH = zone("right-north", (81000, 42000, 90000, 50000))
    ROOF = level(22.5, sk.ROLE_ROOF, "whole")

    def rows(self, zones: list[sk.Zone], levels: list[sk.Level]) -> dict[str, list[str]]:
        words = SimpleNamespace(
            skeleton=SimpleNamespace(zones=[self.WHOLE, *zones], levels=[self.ROOF, *levels]),
            zones={item.zone_id: item.zone_id for item in [self.WHOLE, *zones]},
            label=lambda item: st._Words.label(None, item),
        )
        chain = st._Chain(sk.MAIN_FRAME, "whole", (), (self.ROOF,))
        return {row["where"]: row["heights"] for row in st._locals(words, chain)}

    def test_a_zone_within_another_adds_no_steps_of_its_own(self) -> None:
        zones = [self.LEFT, self.RIGHT, self.RIGHT_SOUTH, self.RIGHT_NORTH]
        levels = [
            level(26.2, sk.ROLE_ROOF, "left", "right"),
            level(28.25, sk.ROLE_FLOOR, "right"),
            level(31.6, sk.ROLE_ROOF, "right", "right-south", "right-north"),
        ]
        self.assertEqual(self.rows(zones, levels), {
            "left": ["22.500→26.200：3.700"],
            "right": ["22.500→26.200：3.700", "26.200→28.250：2.050", "28.250→31.600：3.350"],
        })

    def test_a_zone_within_another_steps_through_the_levels_of_both(self) -> None:
        zones = [self.RIGHT, self.RIGHT_SOUTH, self.RIGHT_NORTH]
        levels = [
            level(26.2, sk.ROLE_ROOF, "right"),
            level(31.6, sk.ROLE_ROOF, "right-south"),
        ]
        self.assertEqual(self.rows(zones, levels), {
            "right": ["22.500→26.200：3.700"],
            "right-south": ["22.500→26.200：3.700", "26.200→31.600：5.400"],
        })

    def test_an_unplaced_zone_lends_its_levels_to_no_other(self) -> None:
        loose = zone("loose", None)
        levels = [level(26.2, sk.ROLE_ROOF, "right"), level(40.0, sk.ROLE_ROOF, "loose")]
        self.assertEqual(self.rows([self.RIGHT, loose], levels), {
            "right": ["22.500→26.200：3.700"],
            "loose": ["22.500→40.000：17.500"],
        })


@unittest.skipUnless((REAL_OUTPUTS / "presenter-view").is_dir(), "outputs/official-structure is not present")
class OfficialSetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = staticmethod(st.executors(compiler_outputs_dir=REAL_OUTPUTS)[ID])
        cls.overview = cls.tool({}, None)

    def call(self, arguments: dict) -> dict:
        result = self.tool(arguments, None)
        self.assertIn(result["status"], ("ok", "truncated", "empty"), result)
        return result

    def all_pages(self, section: str, limit: int) -> list[dict]:
        pages = [self.call({"section": section, "limit": limit})]
        while pages[-1]["page"]["next"]:
            pages.append(self.call({"section": section, "limit": limit, "page": pages[-1]["page"]["next"]}))
        return pages

    def test_storey_count_is_stated_but_its_basis_is_not(self) -> None:
        data = self.overview["data"]
        self.assertIn("地上3层", data["stated"][0]["text"])
        main = data["storeys"][0]
        self.assertEqual(main["where"], "1-10/A-G 全范围")
        self.assertEqual(main["floors"], ["-0.050", "4.150", "7.750", "11.500", "15.250", "18.850"])
        self.assertIn("不是图纸写的层高", main["basis"])
        local = {row["where"]: row["levels"] for row in main["local"]}
        self.assertEqual(sorted(local), ["1-2/A-G 局部", "9-10/A-G 局部"])
        self.assertEqual(local["9-10/A-G 局部"], ["26.200 楼电梯屋面（屋面）", "28.250（楼面）", "31.600 楼电梯屋面（屋面）"])
        self.assertFalse(any("22.500→31.600" in line for line in data["digest"]))
        undetermined = {row["what"]: row["note"] for row in data["undetermined"]}
        self.assertIn("没有写哪些标高计为一层", undetermined["层数计数口径"])
        self.assertIn("层高只能由相邻标高之差推出", undetermined["层高"])
        self.assertTrue(any(line.startswith("【标高链推出】1-10/A-G") for line in data["digest"]))

    def test_the_top_storey_height_depends_on_which_roof_is_taken(self) -> None:
        data = self.overview["data"]
        self.assertTrue(data["roofs"][0].startswith("22.450；结构，用途未定；仅房间："))
        self.assertTrue(data["roofs"][1].startswith("22.500 主屋面（22.500～23.000）；结构，屋面；1-10/A-G 全范围"))
        for level in ("26.200", "28.250", "31.600"):
            self.assertTrue(any(roof.startswith(level) for roof in data["roofs"]), level)
        top = {row["what"]: row["note"] for row in data["undetermined"]}["顶部算到哪个标高"]
        for needle in ("15.250→22.450：7.200", "15.250→22.500：7.250", "图纸没有说明"):
            self.assertIn(needle, top)
        tier = next(row for row in data["column_tiers"] if row["drawing_id"] == "10/33")
        self.assertEqual((tier["from"], tier["to"], tier["height"]), ("15.250", "22.500 主屋面", "7.250"))
        self.assertTrue(any("22.450" in line and "仅房间" in line and "不能当整层楼面" in line for line in data["digest"]))

    def test_below_ground_there_are_only_bottoms_and_local_plans(self) -> None:
        below = self.overview["data"]["below_zero"]
        self.assertEqual(below["ground_floor"], "-0.050")
        self.assertEqual(below["floors_below_ground"], [])
        self.assertEqual([row["level"] for row in below["levels"]], ["-3.100", "-3.000", "-2.000"])
        local = {row["drawing_id"]: row["where"] for row in below["views"]}
        self.assertEqual(local["06/33"], "3-8/C-E 局部")
        self.assertEqual(local["05/33"], "1-10/A-G 全范围")
        note = {row["what"]: row["note"] for row in self.overview["data"]["undetermined"]}["地下层高"]
        self.assertIn("地下层高无法由标高链推出", note)

    def test_the_datum_is_stated(self) -> None:
        datum = self.overview["data"]["datum"]
        self.assertEqual(datum["status"], "图纸写明")
        self.assertEqual(datum["absolute"], "±0.000 相当于85国家高程 4.700 m")

    def test_every_cited_handle_boxes_on_its_drawing(self) -> None:
        envelopes = [self.overview, *self.all_pages("levels", st.LEVELS_LIMIT_MAX),
                     *self.all_pages("views", st.VIEWS_LIMIT_MAX)]
        pairs = sorted({pair for envelope in envelopes for pair in cited_pairs(envelope["data"], [])})
        self.assertGreater(len(pairs), 50)
        catalog = drawing_catalog(REAL_OUTPUTS)
        resolver = EvidenceResolver(REAL_OUTPUTS)
        for token, handles in pairs:
            with self.subTest(drawing=token, handles=handles):
                self.assertLessEqual(len(handles), st.HANDLES_MAX)
                drawing_id = resolve_drawing_id(catalog, token)
                self.assertIsNotNone(drawing_id)
                boxed = resolver.resolve(drawing_id, handles=list(handles))
                self.assertTrue(boxed.boxes)
                self.assertEqual(list(boxed.unresolved), [])

    def test_the_same_question_gets_the_same_answer(self) -> None:
        first = json.dumps(self.overview, ensure_ascii=False, sort_keys=True)
        self.assertEqual(json.dumps(self.tool({}, None), ensure_ascii=False, sort_keys=True), first)
        clear_sheet_cache()
        self.assertEqual(json.dumps(self.tool({}, None), ensure_ascii=False, sort_keys=True), first)

    def test_every_page_fits_the_inline_budget(self) -> None:
        self.assertLessEqual(host_rendered_bytes(self.overview), INLINE_BUDGET)
        for section, limit in (("levels", st.LEVELS_LIMIT_MAX), ("views", st.VIEWS_LIMIT_MAX)):
            for page in self.all_pages(section, limit):
                with self.subTest(section=section, page=page["page"]["page"]):
                    self.assertLessEqual(host_rendered_bytes(page), INLINE_BUDGET)

    def test_pages_and_the_limit_cap(self) -> None:
        first = self.call({"section": "levels"})
        self.assertEqual(first["page"], {"page": 1, "limit": st.LEVELS_DEFAULT_LIMIT, "next": 2})
        self.assertEqual(first["counts"]["total"], self.overview["counts"]["total"])
        follow = first["next_hints"][0]
        self.assertEqual(follow["args"], {"section": "levels", "limit": st.LEVELS_DEFAULT_LIMIT, "page": 2})
        capped = self.call({"section": "levels", "limit": 1000})
        self.assertEqual(capped["page"]["limit"], st.LEVELS_LIMIT_MAX)
        self.assertTrue(any(f"超过每页上限 {st.LEVELS_LIMIT_MAX}" in warning for warning in capped["warnings"]))
        listed = [row["level"] for page in self.all_pages("levels", st.LEVELS_DEFAULT_LIMIT)
                  for row in page["data"]["levels"]]
        self.assertEqual(listed, [row["level"] for row in self.overview["data"]["levels"]])

    def test_filters_by_level_band_and_drawing(self) -> None:
        band = self.call({"section": "levels", "level_min": 22, "level_max": 23})
        self.assertEqual([row["level"] for row in band["data"]["levels"]], ["22.450", "22.500"])
        sheet = self.call({"section": "levels", "drawing_id": "27/33"})
        self.assertEqual(sheet["data"]["filter"], {"drawing_id": "27/33"})
        for row in sheet["data"]["levels"]:
            self.assertEqual({source["drawing_id"] for source in row["evidence"]}, {"27/33"})
        views = self.call({"section": "views", "level_min": 20})
        self.assertIn("10/33", [row["drawing_id"] for row in views["data"]["views"]])
        self.assertTrue(any("没有标高数值" in warning for warning in views["warnings"]))
        missing = self.tool({"section": "views", "drawing_id": "99/99"}, None)
        self.assertEqual(missing["error"]["code"], "not_found")
        ranged = self.call({"level_min": 22, "level_max": 23})
        self.assertEqual([row["level"] for row in ranged["data"]["levels"]], ["22.450", "22.500"])
        self.assertEqual(ranged["data"]["storeys"], self.overview["data"]["storeys"])


if __name__ == "__main__":
    unittest.main()
