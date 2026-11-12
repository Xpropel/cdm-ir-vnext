"""extract.beam_extractor and extract.foundation_extractor: read-only member tools over the rule readers.

The readers are replaced by synthetic cards, so these tests pin the tools' own work: scope, filters,
paging, the items they build from a card, evidence and 3D ids, and what they say when nothing is found."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cdm_ir.capabilities import beam_tools as bt
from cdm_ir.capabilities import foundation_tools as ft
from cdm_ir.capabilities import reader_tools as rt
from cdm_ir.capabilities import skeleton_tools
from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS, CONSTITUTION_CAPABILITY_IDS
from cdm_ir.disciplines.structure.extractors.readers.marks import mark_key
from cdm_ir.kernel.contracts import stable_id
from cdm_ir.review.evidence_boxes import DrawingInfo, formal_number_key
from cdm_ir.scene3d.cards import component_id
from cdm_ir.vnext.desktop_bridge.capabilities_dump import catalog_dump_rows
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext import selection_resolve
from cdm_ir.vnext.ports import build_capability_registry
from cdm_ir.vnext.selection_resolve import SelectionQuery

REPO_ROOT = Path(__file__).resolve().parents[1]
CONSTITUTION = REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json"
PROJECT = "project:test"
CONTEXT = SimpleNamespace(scope={"project_ref": PROJECT})
CATALOG = {
    drawing: DrawingInfo(drawing, title, number, aliases=(formal_number_key(number),))
    for drawing, title, number in (
        ("D1", "二层梁配筋图", "01/06"),
        ("D2", "三层梁配筋图", "02/06"),
        ("D3", "基础平面图", "03/06"),
        ("D4", "基础顶~标高3.600柱平面图", "04/06"),
        ("D5", "楼梯详图", "05/06"),
        ("D6", "结构设计总说明", "06/06"),
    )
}


def end(written: str):
    return SimpleNamespace(written=written, name=None)


def registration(drawing: str, view_type: str, *, start: str = "标高3.600", frame: str | None = "main"):
    return SimpleNamespace(
        drawing_id=drawing, view_key="primary", view_type=view_type, formal_number=CATALOG[drawing].number,
        registered=frame is not None, frame_id=frame, unit=None,
        level=SimpleNamespace(ends=(end(start),), raw=f"{start}~标高7.200"),
    )


class Skeleton:
    def __init__(self, registrations):
        self.registrations = registrations

    def grid_ref(self, frame, x, y):
        return SimpleNamespace(text=f"{frame}:{x:.0f}/{y:.0f}")

    def to_frame(self, drawing, view_key, x, y):
        return SimpleNamespace(x_mm=x, y_mm=y, patch_index=0)

    def frame(self, frame_id):
        return SimpleNamespace(located_in=None)


SKELETON = Skeleton([
    registration("D1", "beam_plan"),
    registration("D2", "beam_slab_plan"),
    registration("D3", "foundation_plan"),
    registration("D4", "column_plan", start="基础顶面"),
    registration("D5", "stair_detail"),
    registration("D6", "general_notes"),
])
PORT = SimpleNamespace(drawing_ids=lambda: list(CATALOG))


def project_set(_port):
    return SimpleNamespace(skeleton=SKELETON)


# --------------------------------------------------------------------------- beams


def span(mark: str, index: int, count: int, *, drawing: str = "D1", handle: str = "m1", reader_id: str | None = None,
         located: bool = True) -> dict:
    return {
        "component_id": reader_id or f"beam:{drawing}:{mark}:{index}",
        "mark": mark,
        "span": {"index": index, "count": count},
        "section_mm": [300, 600],
        "section_basis": "concentrated",
        "status": "resolved",
        "issues": [],
        "vertical": {
            "top": {"status": "resolved", "value_m": 3.55, "offset_basis": "concentrated", "offset_mm": -50},
            "bottom": {"value_m": 2.95},
        },
        "plan": {
            "status": "located", "frame_id": "main", "start_mm": [index * 6000, 0], "end_mm": [index * 6000 + 6000, 0],
            "length_mm": 6000, "ends": {"start": "column", "end": "beam"},
        } if located else {"status": "unlocated", "reason": "view_in_frame:annex:D1"},
        "source": {
            "drawing_ids": [drawing], "mark_handle": handle, "annotation_text": f"{mark}({count}) 300x600 | 8@100/200(2)",
            "handles": {"mark": handle, "edges": ["e1", "E1", "e2"]},
        },
    }


BEAMS = {
    "D1": SimpleNamespace(
        instances=[span("KL1", index, 25) for index in range(25)] + [span("KL10", 0, 1, handle="m10")],
        views=[{"drawing_id": "D1", "view_key": "primary", "status": "read",
                "level": {"status": "resolved", "value_m": 3.6, "written": "标高3.600m处"}}],
    ),
    "D2": SimpleNamespace(
        instances=[span("KL2", index, 2, drawing="D2", handle="m2") for index in range(2)],
        views=[{"drawing_id": "D2", "view_key": "primary", "status": "read",
                "level": {"status": "unresolved", "reason": "view_level_unresolved", "written": "屋面"}}],
    ),
}


class BeamToolTests(unittest.TestCase):
    def setUp(self) -> None:
        patches = (
            mock.patch.object(bt, "read_beams", lambda _port, drawing: BEAMS[drawing]),
            mock.patch.object(skeleton_tools, "project_set", project_set),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.run_tool = bt.make_beam_extractor_executor(PORT, catalog=lambda: CATALOG)

    def test_a_span_card_becomes_one_item_with_position_level_and_evidence(self) -> None:
        item = bt.span_item(span("KL1", 1, 3, reader_id="beam:abc"), SKELETON)
        self.assertEqual(item["mark"], "KL1")
        self.assertEqual(item["span"], "2/3")
        self.assertEqual(item["section_mm"], [300, 600])
        self.assertEqual(item["section_from"], "集中标注")
        self.assertEqual((item["top_m"], item["bottom_m"]), (3.55, 2.95))
        self.assertEqual(item["top_from"], "本层标高-0.050（集中标注高差）")
        self.assertEqual(item["grid"], {"from": "main:6000/0", "to": "main:12000/0"})
        self.assertEqual(item["supports"], "柱—梁")
        self.assertEqual(item["annotation"], "KL1(3) 300x600")
        self.assertEqual(item["evidence"], [{"drawing_id": "D1", "handles": ["M1", "E1", "E2"]}])
        self.assertEqual(item["component_id"], component_id("beam", "beam:abc"))

    def test_an_unplaced_span_says_why_and_has_no_3d_id(self) -> None:
        item = bt.span_item(span("KL1", 0, 1, located=False), SKELETON)
        self.assertNotIn("grid", item)
        self.assertNotIn("component_id", item)
        self.assertIn("独立坐标系", item["unlocated"])
        self.assertNotIn("annex", json.dumps(item, ensure_ascii=False))

    def test_pages_one_drawing_by_span(self) -> None:
        first = self.run_tool({"drawing_ids": ["D1"]}, CONTEXT)
        self.assertEqual(first["status"], "truncated")
        self.assertEqual(len(first["data"]["items"]), rt.PAGE_LIMIT_DEFAULT)
        self.assertEqual(first["counts"]["total"], 26)
        self.assertEqual(first["next_hints"][0]["args"], {"drawing_ids": ["D1"], "page": 2})
        self.assertEqual(first["data"]["level"]["value_m"], 3.6)
        last = self.run_tool({"drawing_ids": ["D1"], "page": 2}, CONTEXT)
        self.assertEqual(last["status"], "ok")
        self.assertEqual(len(last["data"]["items"]), 6)
        self.assertEqual(last["data"]["items"][-1]["mark"], "KL10", "natural order: KL1 spans before KL10")

    def test_the_limit_is_capped_with_a_warning(self) -> None:
        output = self.run_tool({"drawing_ids": ["D1"], "limit": 80}, CONTEXT)
        self.assertEqual(output["page"]["limit"], rt.PAGE_LIMIT_MAX)
        self.assertEqual(len(output["data"]["items"]), 26)
        self.assertTrue([text for text in output["warnings"] if f"已调整为 {rt.PAGE_LIMIT_MAX}" in text])

    def test_a_mark_is_matched_normalised_and_exactly(self) -> None:
        output = self.run_tool({"drawing_ids": ["01/06"], "mark": "KL-1", "limit": 40}, CONTEXT)
        self.assertEqual({item["mark"] for item in output["data"]["items"]}, {"KL1"})
        self.assertEqual(output["counts"]["total"], 25)

    def test_a_mark_drawn_elsewhere_is_pointed_at(self) -> None:
        output = self.run_tool({"drawing_ids": ["D1"], "mark": "KL2"}, CONTEXT)
        self.assertEqual(output["status"], "empty")
        self.assertTrue([text for text in output["warnings"] if "02/06" in text])
        self.assertEqual(output["next_hints"][0]["args"]["drawing_ids"], ["D2"])
        self.assertEqual(output["next_hints"][0]["args"]["mark"], "KL2")

    def test_a_drawing_that_is_not_a_beam_plan_names_the_beam_plans(self) -> None:
        output = self.run_tool({"drawing_ids": ["D3"]}, CONTEXT)
        self.assertEqual(output["status"], "empty")
        self.assertIn("不是梁平面图", output["summary"])
        self.assertEqual(output["next_hints"][0]["args"], {"drawing_ids": ["D1", "D2"]})

    def test_an_unresolved_storey_level_is_said_not_filled(self) -> None:
        output = self.run_tool({"drawing_ids": ["D2"]}, CONTEXT)
        self.assertEqual(output["data"]["level"]["status"], "未解")
        self.assertNotIn("unresolved", json.dumps(output["data"]["level"], ensure_ascii=False))

    def test_several_drawings_are_grouped(self) -> None:
        output = self.run_tool({"drawing_ids": ["D1", "D2"], "mark": "KL2"}, CONTEXT)
        self.assertEqual(output["data"]["drawing_ids"], ["D1", "D2"])
        self.assertEqual(output["counts"]["total"], 2)

    def test_a_pick_on_a_compile_time_beam_band_points_at_the_tool_not_the_band(self) -> None:
        band = {"object_type": "BeamInstance", "object_id": "beam-instance:1", "handles": ["AB12"],
                "bbox": [0, 0, 100, 100], "section": "300x600"}
        note = selection_resolve._compiler_not_committed_note(SelectionQuery(handle="AB12"), [band])
        self.assertIn(bt.CAPABILITY_ID, note)
        self.assertNotIn("300x600", note)
        wall = {**band, "object_type": "WallInstance"}
        self.assertNotIn(bt.CAPABILITY_ID, selection_resolve._compiler_not_committed_note(SelectionQuery(handle="AB12"), [wall]))

    def test_bad_arguments_and_missing_drawings(self) -> None:
        self.assertEqual(self.run_tool({}, CONTEXT)["error"]["code"], "invalid_args")
        self.assertEqual(self.run_tool({"drawing_ids": ["D1"], "kind": "x"}, CONTEXT)["error"]["code"], "invalid_args")
        self.assertEqual(self.run_tool({"drawing_ids": ["09/06"]}, CONTEXT)["status"], "error")
        offline = bt.make_beam_extractor_executor(None)
        self.assertEqual(offline({"drawing_ids": ["D1"]}, CONTEXT)["error"]["code"], "precondition_missing")


# --------------------------------------------------------------------------- foundations


def footing(mark: str, reader_id: str, *, x: float = 0.0, located: bool = True) -> dict:
    return {
        "component_id": reader_id, "family": "footing", "mark": mark,
        "plan": {"status": "located" if located else "unlocated", "frame_id": "main", "center_mm": [x, 0],
                 "size_mm": [2400.0, 2400.0], "top_size_mm": [600.0, 600.0]},
        "section_mm": {"form": "sloped", "h_mm": [300, 300]},
        "vertical": {
            "bottom": {"value_m": -2.0, "basis": "note_default", "raw": "未注明的基础底标高均为-2.000m", "handles": ["n1"]},
            "top": {"value_m": -1.4, "basis": "bottom_plus_written_heights_22G101-3"},
        },
        "source": {"drawing_ids": ["D3"], "annotation_text": f"{mark},300/300",
                   "handles": {"mark": "f1", "outline": ["o1", "o2"]}},
    }


SUMP = {
    "component_id": "sump:1", "family": "sump", "name": "集水坑",
    "plan": {"status": "located", "frame_id": "main", "center_mm": [5000, 5000]},
    "section_mm": {"a": 800, "b": 800, "depth": 700},
    "vertical": {"top": {"value_m": -1.5, "basis": "host_raft_top"}, "bottom": {"value_m": -2.2, "basis": "written_depth"}},
    "relations": {"part_of": ["raft:LPB1"]},
    "source": {"drawing_ids": ["D3"], "annotation_text": "800x800x700(h)集水坑", "handles": {"label": "s1", "symbol": ["s2"]}},
}
FOUNDATION_BEAM = {
    "component_id": "foundation_beam:1", "family": "foundation_beam", "mark": "JL1", "type_id": "jl1", "span_index": 1,
    "section_mm": [400, 900],
    "plan": {"status": "located", "frame_id": "main", "start_mm": [0, 0], "end_mm": [6000, 0], "length_mm": 6000,
             "ends": {"start": "column", "end": "column"}},
    "vertical": {"bottom": {"value_m": -2.1, "basis": "written_level_difference"},
                 "top": {"value_m": -1.2, "basis": "bottom_plus_written_h"}},
    "source": {"drawing_ids": ["D3"], "annotation_text": "JL1(2) 400x900", "handles": {"label": "j1", "edges": ["j2"]}},
}
FOUNDATIONS = SimpleNamespace(
    instances=[footing("DJ1", "footing:1"), footing("DJ1", "footing:2", x=6000), footing("DJ2", "footing:3", x=12000),
               SUMP, FOUNDATION_BEAM],
    types=[
        {"family": "footing", "mark": "DJ1", "instances": 2, "source": {"drawing_ids": ["D3"]},
         "section": {"form": "sloped", "h_mm": [300, 300], "plan_sizes_mm": [[2400, 2400]], "top_sizes_mm": [[600, 600]]},
         "material": {"concrete": "C30"}},
        {"family": "foundation_beam", "type_id": "jl1", "mark": "JL1", "section": {"spans_written": 2}},
    ],
    views=[{"drawing_id": "D3", "view_key": "primary", "status": "read"}],
    rafts=[],
)
FLIGHT = {
    "component_id": "stair:f1", "stair": "楼梯1", "part": "flight", "mark": "AT1",
    "section_mm": {"risers": 12, "riser": 150.0, "rise": 1800.0, "treads": 11, "tread": 280.0, "run": 3080.0},
    "vertical": {"bottom": {"value_m": 0.0}, "top": {"value_m": 1.8}},
    "plan": {"status": "located", "frame_id": "main", "start_mm": [0, 0], "end_mm": [3080, 0]},
    "source": {"drawing_ids": ["D5"], "annotation_text": "150x12=1800", "handles": {"risers_text": "t1", "lines": ["l1"]}},
}
LANDING = {
    "component_id": "stair:l1", "stair": "楼梯1", "part": "landing",
    "vertical": {"top": {"value_m": 1.8}, "bottom": {"value_m": 1.7}, "thickness_mm": 100.0},
    "plan": {"status": "located", "frame_id": "main", "outline_mm": [[0, 0], [1000, 0], [1000, 2000], [0, 2000]]},
    "source": {"drawing_ids": ["D5"], "handles": {"lines": ["p1"]}},
}
STRIP = {
    "component_id": "post_pour_strip:1",
    "plan": {"status": "located", "frame_id": "main", "start_mm": [0, 0], "end_mm": [0, 20000], "length_mm": 20000.0,
             "width_mm": 800.0, "width_basis": "dimension", "anchor": {"grid": "5+3800"}},
    "vertical": {"top": {"value_m": 3.6}},
    "source": {"drawing_ids": ["D2"], "view_key": "primary", "annotation_text": "后浇带", "handles": {"labels": ["b1"]}},
}


def column_base(mark: str, on: str) -> dict:
    return {"kind": "column_base", "mark": mark, "status": "已解", "foundation_top_m": -1.4,
            "on": {"family": "独立基础", "mark": on}, "evidence": [{"drawing_id": "D4", "handles": ["C1"]}]}


class FoundationToolTests(unittest.TestCase):
    def setUp(self) -> None:
        patches = (
            mock.patch.object(ft, "read_foundations", lambda _port, _skeleton: FOUNDATIONS),
            mock.patch.object(ft, "read_rafts", lambda _port, _skeleton: ()),
            mock.patch.object(ft, "read_stairs", lambda _port, _skeleton: SimpleNamespace(instances=[FLIGHT, LANDING])),
            mock.patch.object(ft, "read_strips", lambda _port, _skeleton: SimpleNamespace(instances=[STRIP])),
            mock.patch.object(ft, "read_column_bases", lambda _ctx, drawing: (
                [column_base("KZ1", "DJ1"), column_base("KZ2", "DJ2")], []) if drawing == "D4" else ([], [])),
            mock.patch.object(skeleton_tools, "project_set", project_set),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.ctx = ft._Ctx(PORT, SKELETON, PROJECT)
        self.run_tool = ft.make_foundation_extractor_executor(PORT, catalog=lambda: CATALOG)

    def test_a_footing_item_says_where_each_value_comes_from(self) -> None:
        item = ft.footing_item(self.ctx, footing("DJ1", "footing:1"))
        self.assertEqual(item["size_mm"], [2400, 2400])
        self.assertEqual(item["top_size_mm"], [600, 600])
        self.assertEqual(item["h_mm"], [300, 300])
        self.assertEqual((item["bottom_m"], item["top_m"]), (-2.0, -1.4))
        self.assertTrue(item["bottom_from"].startswith("说明默认值："))
        self.assertIn("22G101-3", item["top_from"])
        self.assertEqual(item["evidence"], [{"drawing_id": "D3", "handles": ["F1", "O1", "O2", "N1"]}])
        self.assertEqual(item["component_id"], component_id("footing", "footing:1"))
        self.assertNotIn("component_id", ft.footing_item(self.ctx, footing("DJ1", "footing:9", located=False)))

    def test_a_sump_names_its_raft_and_depth(self) -> None:
        item = ft.sump_item(self.ctx, SUMP)
        self.assertEqual((item["size_mm"], item["depth_mm"]), ([800, 800], 700))
        self.assertEqual((item["top_m"], item["bottom_m"]), (-1.5, -2.2))
        self.assertEqual(item["top_from"], "所在筏板顶面 LPB1")
        self.assertEqual(item["host"], "LPB1")

    def test_a_foundation_beam_span_counts_against_the_written_spans(self) -> None:
        item = ft.foundation_beam_item(self.ctx, FOUNDATION_BEAM, {"jl1": 2})
        self.assertEqual(item["span"], "1/2")
        self.assertEqual(item["section_mm"], [400, 900])
        self.assertEqual(item["supports"], "柱—柱")
        self.assertEqual(item["grid"], {"from": "main:0/0", "to": "main:6000/0"})

    def test_stairs_give_steps_and_landings(self) -> None:
        flight = ft.stair_item(self.ctx, FLIGHT)
        self.assertEqual((flight["part"], flight["mark"]), ("梯段", "AT1"))
        self.assertEqual(flight["steps"], "12×150=1800")
        self.assertEqual(flight["treads"], "11×280=3080")
        landing = ft.stair_item(self.ctx, LANDING)
        self.assertEqual((landing["part"], landing["thickness_mm"], landing["top_m"]), ("平台", 100, 1.8))
        self.assertEqual(landing["grid"], "main:500/1000")

    def test_a_post_pour_strip_gives_storey_position_and_width(self) -> None:
        storeys = {("D2", "primary"): "标高3.600~标高7.200"}
        item = ft.strip_item(self.ctx, STRIP, storeys)
        self.assertEqual(item["storey"], "标高3.600~标高7.200")
        self.assertEqual((item["width_mm"], item["width_from"]), (800, "尺寸标注"))
        self.assertEqual(item["grid"]["at"], "5+3800")

    def test_a_raft_is_found_on_every_drawing_it_is_drawn_on(self) -> None:
        def value(number, basis="mark_text", drawing="D3"):
            return SimpleNamespace(value=number, drawing_id=drawing, handles=["v1"], basis=basis, raw="h=500",
                                   status="read", corroboration=(), reason=None, conflicts=(), quantity="thickness")

        raft = SimpleNamespace(
            mark="LPB1", drawing_id="D3", mark_handle="r1",
            thickness=value(500), bottom_elevation=value(-2.0), top_elevation=value(-1.5, "derived_bottom_plus_thickness"),
            concrete=SimpleNamespace(value="C35"), impermeability=SimpleNamespace(value="P6"),
            occurrences=[SimpleNamespace(drawing_id="D4", formal_number="04/06", matched_by="axis_outline",
                                         outline_handles=["x1", "x2"])],
            grid=SimpleNamespace(x=("1", "5"), y=("A", "C")), size_mm=(24000.0, 12000.0),
        )
        with mock.patch.object(ft, "read_rafts", lambda _port, _skeleton: (raft,)):
            items = ft.raft_items(self.ctx, "D4")
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual((item["thickness_mm"], item["top_m"], item["bottom_m"]), (500, -1.5, -2.0))
        self.assertEqual(item["from"]["top"], "由板底标高加板厚推出")
        self.assertEqual(item["extent"], {"grid": "1~5/A~C", "size_mm": [24000, 12000]})
        self.assertEqual([entry["drawing_id"] for entry in item["evidence"]], ["D4", "D3"])
        expected = component_id("raft", stable_id("ground.slab-instance", PROJECT, mark_key("LPB1")))
        self.assertEqual(item["component_id"], expected)

    def test_column_bases_come_from_column_plans_that_start_at_the_foundation_top(self) -> None:
        self.assertEqual([item.drawing_id for item in ft.base_views(SKELETON)], ["D4"])

    def test_a_column_on_a_footing_gets_its_top_and_both_drawings_as_evidence(self) -> None:
        column = SimpleNamespace(mark=SimpleNamespace(raw="KZ1"), center=(100.0, 0.0), handles=["c1", "c2"])
        candidates = [
            {"component_id": "footing:1", "family": "footing", "mark": "DJ1", "top_m": -1.4, "handles": ["o1"]},
            {"component_id": "foundation_beam:1", "family": "foundation_beam", "mark": "JL1", "top_m": -1.2, "handles": ["j1"]},
        ]
        top = SimpleNamespace(at=lambda x, y: {
            "status": "resolved", "value_m": -1.4, "component_id": "footing:1", "family": "footing", "mark": "DJ1",
            "basis": "footing:bottom_plus_written_heights_22G101-3", "position": "top_face", "candidates": candidates,
        })
        owners = {"footing:1": {"drawing_id": "D3", "component_id": "cmp:footing:x"}}
        item = ft._column_base_item(self.ctx, registration("D4", "column_plan", start="基础顶面"), column, top, owners,
                                    (0.0, 0.0), None)
        self.assertEqual((item["status"], item["foundation_top_m"]), ("已解", -1.4))
        self.assertEqual(item["on"], {"family": "独立基础", "mark": "DJ1", "component_id": "cmp:footing:x"})
        self.assertEqual(item["also_under"], ["基础梁 JL1 顶 -1.200"])
        self.assertEqual(item["evidence"], [{"drawing_id": "D4", "handles": ["C1", "C2"]},
                                            {"drawing_id": "D3", "handles": ["O1"]}])
        missed = SimpleNamespace(at=lambda x, y: {"status": "unresolved", "nearest": {"distance_mm": 950.0}})
        unresolved = ft._column_base_item(self.ctx, registration("D4", "column_plan"), column, missed, owners, (0.0, 0.0), None)
        self.assertEqual(unresolved["status"], "未解")
        self.assertIn("950 mm", unresolved["reason"])
        apart = ft._column_base_item(self.ctx, registration("D4", "column_plan"), column, top, owners, None, "视图在独立坐标系")
        self.assertEqual((apart["status"], apart["reason"]), ("未解", "视图在独立坐标系"))

    def test_a_foundation_plan_gives_its_members_and_footing_types(self) -> None:
        output = self.run_tool({"drawing_ids": ["03/06"]}, CONTEXT)
        self.assertEqual(output["status"], "ok")
        self.assertEqual(output["data"]["kinds"], ["独立基础", "集水坑", "基础梁跨"])
        self.assertEqual(output["data"]["counts"], {"独立基础": 3, "集水坑": 1, "基础梁跨": 1})
        self.assertEqual(output["data"]["footing_types"][0]["count"], 2)
        self.assertEqual([item["kind"] for item in output["data"]["items"]],
                         ["footing", "footing", "footing", "sump", "foundation_beam"])

    def test_kind_and_mark_filter_with_normalised_marks(self) -> None:
        output = self.run_tool({"drawing_ids": ["D3"], "kind": "footing", "mark": "DJ-1"}, CONTEXT)
        self.assertEqual([item["mark"] for item in output["data"]["items"]], ["DJ1", "DJ1"])
        bases = self.run_tool({"drawing_ids": ["D4"], "mark": "DJ2"}, CONTEXT)
        self.assertEqual([item["mark"] for item in bases["data"]["items"]], ["KZ2"], "column_base also matches its footing")

    def test_a_kind_not_on_the_drawing_points_at_where_it_is(self) -> None:
        output = self.run_tool({"drawing_ids": ["D3"], "kind": "stair"}, CONTEXT)
        self.assertEqual(output["status"], "empty")
        self.assertTrue([text for text in output["warnings"] if text.startswith("kind_not_on_drawing")])
        self.assertEqual(output["next_hints"][0]["args"]["drawing_ids"], ["D5"])

    def test_unsized_pits_are_said_for_pit_questions_only(self) -> None:
        views = [{"drawing_id": "D3", "view_key": "primary", "status": "read", "pits_without_size": ["P1", "P2"]}]
        pitted = SimpleNamespace(**{**vars(FOUNDATIONS), "views": views})
        with mock.patch.object(ft, "read_foundations", lambda _port, _skeleton: pitted):
            pits = self.run_tool({"drawing_ids": ["D3"], "kind": "sump"}, CONTEXT)
            marked = self.run_tool({"drawing_ids": ["D3"], "mark": "DJ1"}, CONTEXT)
        self.assertIn("pit_size_not_written：另有 2 处坑未写尺寸，未列出（handles P1、P2）。", pits["warnings"])
        self.assertFalse([text for text in marked["warnings"] if text.startswith("pit_size_not_written")])

    def test_a_drawing_with_nothing_to_read_lists_where_each_kind_is(self) -> None:
        output = self.run_tool({"drawing_ids": ["D6"]}, CONTEXT)
        self.assertEqual(output["status"], "empty")
        why = output["next_hints"][0]["why"]
        for text in ("独立基础在 03/06", "柱下基础顶面在 04/06", "楼梯梯段/平台在 05/06", "后浇带在 02/06"):
            self.assertIn(text, why)
        self.assertIn("recovery_hint", output["data"])

    def test_bad_arguments_and_missing_drawings(self) -> None:
        self.assertEqual(self.run_tool({}, CONTEXT)["error"]["code"], "invalid_args")
        self.assertEqual(self.run_tool({"drawing_ids": ["D3"], "kind": "pile"}, CONTEXT)["error"]["code"], "invalid_args")
        offline = ft.make_foundation_extractor_executor(None)
        self.assertEqual(offline({"drawing_ids": ["D3"]}, CONTEXT)["error"]["code"], "precondition_missing")


# --------------------------------------------------------------------------- catalog


class CatalogTests(unittest.TestCase):
    def test_read_only_llm_tools_that_never_write_ground(self) -> None:
        rows = {item["capability_id"]: item for item in catalog_dump_rows()}
        for spec in (bt.beam_extractor_spec(), ft.foundation_extractor_spec()):
            with self.subTest(spec.capability_id):
                self.assertTrue(spec.read_only and spec.idempotent and spec.concurrency_safe)
                self.assertEqual(tuple(spec.emits), ())
                self.assertNotIn(spec.capability_id, APPROVED_GROUND_WRITERS)
                row = rows[spec.capability_id]
                self.assertTrue(row["enabled"])
                self.assertEqual(row["disposition"], "llm")
                self.assertEqual(row["input_schema"]["required"], ["drawing_ids"])
                limit = row["input_schema"]["properties"]["limit"]
                self.assertEqual(limit.get("minimum"), 1)
                self.assertNotIn("maximum", limit)
                self.assertIn(f"最多 {rt.PAGE_LIMIT_MAX}", spec.purpose)

    def test_listed_in_the_constitution_in_catalog_order(self) -> None:
        granted = json.loads(CONSTITUTION.read_text(encoding="utf-8"))["allowed_capabilities"]
        for capability_id in (bt.CAPABILITY_ID, ft.CAPABILITY_ID):
            with self.subTest(capability_id):
                self.assertEqual(granted.index(capability_id), CONSTITUTION_CAPABILITY_IDS.index(capability_id))

    def test_the_catalog_serves_the_tools_own_specs(self) -> None:
        registry = build_capability_registry(None)
        for spec in (bt.beam_extractor_spec(), ft.foundation_extractor_spec()):
            with self.subTest(spec.capability_id):
                served, executor = registry.resolve(spec.capability_id, spec.version)
                self.assertEqual(served.purpose, spec.purpose)
                self.assertEqual(served.input_schema, spec.input_schema)
                self.assertEqual(executor({"drawing_ids": ["D1"]}, None)["error"]["code"], "precondition_missing")

    def test_the_hints_say_when_to_use_each_tool(self) -> None:
        beam = load_l2_hint(bt.CAPABILITY_ID)
        foundation = load_l2_hint(ft.CAPABILITY_ID)
        for hint in (beam, foundation):
            self.assertTrue(hint.startswith("# when_to_use"))
            self.assertIn("# do_not", hint)
            self.assertIn(f"最多 {rt.PAGE_LIMIT_MAX}", hint)
            self.assertIn("review.findings.record", hint)
        self.assertIn("extract.pingfa_beam_mark", beam)
        for kind in ft.KINDS:
            self.assertIn(kind, foundation)
        record = load_l2_hint("review.findings.record")
        self.assertIn("extract.beam_extractor", record)
        self.assertIn("extract.foundation_extractor", record)
        self.assertIn("extract.foundation_extractor", load_l2_hint("review.member_against_plan"))


if __name__ == "__main__":
    unittest.main()
