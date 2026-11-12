"""Same mark, separate definitions (``cdm_ir.capabilities.same_mark_definitions``) and how the
column and slab extractors report it.

The detection is checked on constructed rows; the executors on the synthetic sheets of
``tests.test_column_slab_tools``, with a second column schedule that redefines KZ-1.

Run::
    .venv/bin/python -m unittest tests.test_same_mark_definitions -v
"""

from __future__ import annotations

import unittest
from unittest import mock

from cdm_ir.capabilities import column_slab_tools as tools
from cdm_ir.capabilities.column_slab_tools import clear_column_slab_memo
from cdm_ir.capabilities.same_mark_definitions import column_definitions, slab_definitions
from cdm_ir.disciplines.structure.extractors.readers import clear_sheet_cache
from tests.test_column_slab_tools import Harness, column_schedule, host_rendered_bytes, items, synthetic_project

CODE = "same_mark_separate_definitions"
SCHEDULES = ["03/07", "08/08"]


def row(drawing, source, lower, upper, section, *, mark="KZ-1", ref=None, plans=()):
    """A definition row; ``lower`` / ``upper`` are metres or a level name."""

    def end(value):
        return (f"{value:.3f}", value, f"{value:g}") if isinstance(value, float) else (f"name:{value}", None, value)

    (low_key, low_m, low_text), (up_key, up_m, up_text) = end(lower), end(upper)
    return {
        "mark_key": mark.replace("-", ""), "mark": mark, "source": source, "drawing_id": drawing,
        "segment": (low_key, up_key), "lower_m": low_m, "upper_m": up_m, "lower_text": low_text, "upper_text": up_text,
        "section_mm": [float(part) for part in section.split("x")], "elevation": f"{low_text}-{up_text}",
        "section": section, "longitudinal": "16φ25", "stirrup": "φ10@100",
        "ref_keys": [ref or f"{drawing}:{lower}"], "plans": list(plans),
    }


TABLE = [
    row("CS1", "table", "基础顶面", -0.05, "700x700", plans=("PL1", "PL2")),
    row("CS1", "table", -0.05, 7.75, "700x700", plans=("PL1",)),
    row("CS1", "table", 7.75, 22.45, "500x500"),
]
ORDER = {"PL1": 0, "PL2": 1, "CS1": 2, "CS2": 3, "PL9": 4}


class ColumnDetectionTests(unittest.TestCase):
    def test_table_and_in_place_annotation_that_differ_are_two_definitions(self) -> None:
        in_place = [
            row("PL9", "in_place", "基础顶面", -0.05, "500x700"),
            row("PL9", "in_place", -0.05, 7.65, "500x700"),
            row("PL9", "in_place", -0.05, 7.65, "500x700", ref="second instance"),
        ]
        found = column_definitions([*in_place, *TABLE], ORDER)
        self.assertEqual(list(found), ["KZ1"])
        groups = found["KZ1"]["groups"]
        self.assertEqual([(group["source"], group["drawing_id"]) for group in groups], [("table", "CS1"), ("in_place", "PL9")])
        self.assertEqual(groups[0]["plans"], ["PL1", "PL2"])
        self.assertEqual(groups[0]["elevation_range"], "基础顶面 至 22.45")
        self.assertEqual([segment["section"] for segment in groups[0]["segments"]], ["700x700", "700x700", "500x500"])
        self.assertEqual(len(groups[1]["segments"]), 2)
        self.assertEqual(groups[1]["ref_keys"], ["PL9:基础顶面", "PL9:-0.05", "second instance"])
        self.assertEqual(found["KZ1"]["differs"]["sections"], ["700x700", "500x700"])

    def test_numeric_ranges_that_overlap_are_compared(self) -> None:
        other = [row("CS2", "table", 4.15, 11.5, "600x600")]
        self.assertEqual(column_definitions([*TABLE, *other], ORDER)["KZ1"]["differs"]["drawings"], ["CS1", "CS2"])

    def test_one_table_changing_section_with_height_is_one_definition(self) -> None:
        self.assertEqual(column_definitions(TABLE, ORDER), {})

    def test_sources_that_agree_are_not_reported(self) -> None:
        agreeing = [
            row("PL9", "in_place", "基础顶面", -0.05, "700x700"),
            row("PL9", "in_place", 7.75, 22.45, "500x500"),
            row("CS2", "table", -0.05, 7.75, "700x700"),
        ]
        self.assertEqual(column_definitions([*TABLE, *agreeing], ORDER), {})
        turned = [row("PL9", "in_place", -0.05, 7.75, "700x700"), row("CS2", "table", -0.05, 7.75, "700x701")]
        self.assertEqual(column_definitions(turned, ORDER), {})

    def test_ranges_that_only_touch_or_cannot_be_compared_are_not_compared(self) -> None:
        continued = [row("CS2", "table", 22.4, 30.0, "400x400")]
        self.assertEqual(column_definitions([*TABLE, *continued], ORDER), {})
        named = [row("PL9", "in_place", "基础顶面", "屋面", "400x400")]
        self.assertEqual(column_definitions([*TABLE, *named], ORDER), {})

    def test_other_marks_stay_apart(self) -> None:
        other = [row("PL9", "in_place", -0.05, 7.75, "500x700", mark="KZ-10")]
        self.assertEqual(column_definitions([*TABLE, *other], ORDER), {})


def reading(drawing, *, thickness=600, bottom=-3.1, linked=(), mark="BPB01"):
    return {
        "mark_key": mark, "mark": mark, "drawing_id": drawing, "linked": [drawing, *linked],
        "values": {"thickness_mm": thickness, "bottom_elevation_m": bottom, "top_elevation_m": None, "concrete": "C35",
                   "impermeability": None},
        "ref_key": f"slab:{mark}", "mark_handle": f"{drawing}-mark",
    }


class SlabDetectionTests(unittest.TestCase):
    def test_unlinked_readings_with_different_values_are_two_definitions(self) -> None:
        found = slab_definitions([reading("FD2", thickness=500), reading("FD1")], {"FD1": 0, "FD2": 1})
        groups = found["BPB01"]["groups"]
        self.assertEqual([group["drawing_id"] for group in groups], ["FD1", "FD2"])
        self.assertEqual(groups[1]["values"], {"thickness_mm": 500, "bottom_elevation_m": -3.1, "concrete": "C35"})
        self.assertEqual(found["BPB01"]["differs"]["quantities"], ["thickness_mm"])

    def test_equal_or_linked_readings_are_not_reported(self) -> None:
        self.assertEqual(slab_definitions([reading("FD1"), reading("FD2", thickness=None)]), {})
        self.assertEqual(slab_definitions([reading("FD1", linked=("FD2",)), reading("FD2", thickness=500)]), {})
        self.assertEqual(slab_definitions([reading("FD1"), reading("FD1", thickness=500)]), {})


def redefined_schedule() -> list[dict]:
    """The synthetic schedule with KZ-1 written 500x700 in both of its segments."""

    rows, made = column_schedule()
    texts = {handle for key in ("a1_texts", "a2_texts") for handle in made[key]}
    changed = []
    for item in rows.rows:
        if item["handle"] in texts and item["text"]["content"] == "700x700":
            label = {**item["draw_ops"][0]["label"], "text": "500x700"}
            item = {**item, "text": {**item["text"], "content": "500x700"}, "draw_ops": [{**item["draw_ops"][0], "label": label}]}
        changed.append(item)
    return changed


def definitions(envelope: dict) -> list[dict]:
    """``data.same_mark_definitions`` of a call naming several drawings: on each page that has it, the same."""

    found = [group["same_mark_definitions"] for group in envelope["data"]["groups"] if "same_mark_definitions" in group]
    assert found and all(item == found[0] for item in found), found
    return found[0]


class ExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_column_slab_memo()
        clear_sheet_cache()
        self.addCleanup(clear_column_slab_memo)
        self.addCleanup(clear_sheet_cache)

    def harness(self, port) -> Harness:
        harness = Harness(port)
        self.addCleanup(harness.close)
        return harness

    def calls(self, harness: Harness) -> dict[str, dict]:
        found = {}
        for kind in tools.COLUMN_RESULT_KINDS:
            found[f"columns {kind}"] = harness.columns(result_kind=kind)
            found[f"columns {kind} KZ-1"] = harness.columns(result_kind=kind, mark="KZ-1")
        found["slabs instances"] = harness.slabs(result_kind="instances")
        found["slabs instances BPB01"] = harness.slabs(result_kind="instances", mark="BPB01")
        return found

    def test_output_is_unchanged_when_nothing_is_detected(self) -> None:
        port, _ = synthetic_project()
        harness = self.harness(port)
        harness.columns()
        harness.slabs()
        detected = self.calls(harness)
        clear_column_slab_memo()
        with mock.patch.object(tools, "column_definitions", return_value={}), \
                mock.patch.object(tools, "slab_definitions", return_value={}):
            without = self.calls(harness)
        for name, envelope in detected.items():
            with self.subTest(call=name):
                self.assertEqual(envelope, without[name])
                self.assertNotIn("same_mark_definitions", envelope["data"])
                self.assertFalse([text for text in envelope["warnings"] if text.startswith(CODE)])

    def two_schedules(self) -> Harness:
        port, _ = synthetic_project()
        port.sheets["CS2"] = (redefined_schedule(), "08/08", "厂廊柱表")
        port.generations["CS2"] = 1
        return self.harness(port)

    def test_two_schedules_defining_a_mark_differently_are_reported_in_every_result_kind(self) -> None:
        harness = self.two_schedules()
        # The plan whose KZ-1 follow the first schedule, and both schedules.
        for kind in tools.COLUMN_RESULT_KINDS:
            with self.subTest(kind=kind):
                envelope = harness.columns(result_kind=kind, mark="KZ-1", drawing_ids=["01/07", *SCHEDULES])
                self.assertTrue(items(envelope))
                warning = next(text for text in envelope["warnings"] if text.startswith(CODE))
                self.assertIn("KZ-1 有 2 套：03/07《框架柱配筋表1》柱表 截面 700x700", warning)
                self.assertIn("08/08《厂廊柱表》柱表 截面 500x700", warning)
                self.assertIn("不要合并，也不要只取一套；这不等于图纸冲突", warning)
                (entry,) = definitions(envelope)
                self.assertEqual(entry["mark"], "KZ-1")
                self.assertEqual([(group["drawing"], group["title"], group["sections"]) for group in entry["groups"]],
                                 [("03/07", "框架柱配筋表1", ["700x700"]), ("08/08", "厂廊柱表", ["500x700"])])
                for group in entry["groups"]:
                    self.assertTrue(group["fact_ref"].startswith("ground.schedule-row:"))
                    self.assertIn(group["fact_ref"], envelope["refs"]["facts"])
                    self.assertEqual(len(group["segments"]), 2)
        for mark in ("KZ-10", "KZ-2"):
            with self.subTest(mark=mark):
                envelope = harness.columns(result_kind="types", mark=mark, drawing_id="03/07")
                self.assertEqual(len(items(envelope)), 1)
                self.assertNotIn("same_mark_definitions", envelope["data"])
        listing = harness.columns(result_kind="types", drawing_ids=SCHEDULES)
        (entry,) = definitions(listing)
        self.assertNotIn("segments", entry["groups"][0])

    def test_a_page_without_room_keeps_its_items_and_names_the_marks(self) -> None:
        harness = self.two_schedules()
        with mock.patch.object(tools, "_grouped", wraps=tools._grouped) as grouped:
            full = harness.columns(result_kind="types", drawing_ids=SCHEDULES)
        pages = [page for _drawing, page in grouped.call_args.args[4]]
        # Each drawing's page gets its share of the budget: one byte short for the smaller page as it is.
        with mock.patch.object(tools, "INLINE_BUDGET", len(pages) * (min(map(host_rendered_bytes, pages)) - 1)):
            brief = harness.columns(result_kind="types", drawing_ids=SCHEDULES)
        self.assertEqual(items(brief), items(full))
        self.assertFalse([group for group in brief["data"]["groups"] if "same_mark_definitions" in group])
        self.assertFalse([text for text in brief["warnings"] if text.startswith("result_size_fit")])
        warning = next(text for text in brief["warnings"] if text.startswith(CODE))
        self.assertIn("KZ-1（03/07、08/08）", warning)
        self.assertIn("请用 mark 逐个查询", warning)

    def test_marked_slab_read_differently_on_two_sheets_is_reported(self) -> None:
        port, _ = synthetic_project()
        harness = self.harness(port)
        harness.slabs(result_kind="instances")
        (record,) = harness.of_kind(tools.SLAB_INSTANCE_KIND)
        mark_key = record["value"]["mark_key"]
        detected = {mark_key: {"mark": "BPB01", "mark_key": mark_key, "groups": [
            {"drawing_id": "FD1", "values": {"thickness_mm": 600.0}, "ref_key": record["stable_key"], "mark_handle": "A1"},
            {"drawing_id": "FD2", "values": {"thickness_mm": 500.0}, "ref_key": record["stable_key"], "mark_handle": "B1"},
        ], "differs": {"drawings": ["FD1", "FD2"], "quantities": ["thickness_mm"]}}}
        clear_column_slab_memo()
        with mock.patch.object(tools, "slab_definitions", return_value=detected):
            envelope = harness.slabs(result_kind="instances", mark="BPB01", drawing_ids=["05/07", "06/07"])
            fields = harness.slabs(result_kind="fields", drawing_ids=["05/07", "06/07"])
        warning = next(text for text in envelope["warnings"] if text.startswith(CODE))
        self.assertIn("BPB01 有 2 套：05/07《基础平面布置图》 板厚 600；06/07《筏板配筋图》 板厚 500", warning)
        self.assertIn("BPB01 的卡片按 05/07 那一套给值", warning)
        (entry,) = definitions(envelope)
        self.assertEqual([(group["drawing"], group["thickness_mm"], group["mark_handle"]) for group in entry["groups"]],
                         [("05/07", 600.0, "A1"), ("06/07", 500.0, "B1")])
        self.assertEqual({group["fact_ref"] for group in entry["groups"]}, {items(envelope)[0]["fact_ref"]})
        self.assertFalse([group for group in fields["data"]["groups"] if "same_mark_definitions" in group])


if __name__ == "__main__":
    unittest.main()
