"""Work package H3 on synthetic data: vertical members standing on beams (the beams under them as
supports, the beam ends under them as joints, the support chain through a joint), column tops at a
view's cut continuing into the column above, slab edges on raised edge beams and along member
faces, where a floating group shows its break, how card issues are shown (member issue, drawing
issue listed once per drawing, diagnostic record), the foundation beam through the column between
two spans, post-pour strips over openings, and the stairs: landing details and marks, flat ends
and stair beams in the section, flights drawn as indicative halves with their flat ends."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers.foundation_plan import BeamSupport, FoundationBeam, FoundationBeamSpan
from cdm_ir.disciplines.structure.extractors.readers.skeleton import skeleton_from_sheets
from cdm_ir.disciplines.structure.extractors.readers.stair_section import (
    mark_landings,
    read_landing_details,
    read_stair_section,
    view_title,
)
from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet
from cdm_ir.scene3d import junctions
from cdm_ir.scene3d.assemble import assemble
from cdm_ir.scene3d.context import LANDING_INDICATIVE_BASIS
from cdm_ir.scene3d.scene import _scoped_issues, assembly_issues, display, geometry, issue_kind
from cdm_ir.scene3d.service import publish
from cdm_ir.scene3d.sources import columns as columns_source
from cdm_ir.scene3d.sources import foundations
from cdm_ir.scene3d.sources import stairs as stair_cards
from cdm_ir.scene3d.sources.post_pour_strips import over_openings
from tests.test_scene3d_assembly import column_fact, make_ctx
from tests.test_scene3d_foundation_members import chain, flight, landing
from tests.test_scene3d_junctions import VERTICAL, beam, box, by_rule, codes, column, make, raft, slab, wall
from tests.test_stair_section_reader import FRAME_X, PROVEN, FakePort, section, stair_plan

ASSEMBLY = SimpleNamespace(types={})


def frame() -> dict[str, Any]:
    """Columns c1, c2 on the raft; beams KL1, KL2 from their faces to the faces of LZ1, a column
    whose bottom is the beams' top at x 3000."""

    return {
        "raft": raft(),
        "c1": column("c1", 0, 0, -2.5, 4.15), "c2": column("c2", 6000, 0, -2.5, 4.15),
        "b1": beam("b1", (300, 0), (2700, 0), 4.15, mark="KL1"), "b2": beam("b2", (3300, 0), (5700, 0), 4.15, mark="KL2"),
        "lz": column("lz", 3000, 0, 4.15, 7.75, mark="LZ1"),
    }


def floating(card: Any) -> dict[str, Any]:
    return next(issue for issue in card.issues if issue["code"] == "floating")


class StandingOnBeamsTest(unittest.TestCase):
    def test_column_stands_on_the_beams_ending_at_its_faces(self) -> None:
        m = frame()
        records = junctions.apply(list(m.values()), VERTICAL)
        self.assertEqual(sorted(m["lz"].relations["supported_by"]), sorted([m["b1"].component_id, m["b2"].component_id]))
        record = next(r for r in by_rule(records, "column_bottom_on_support") if r["component_id"] == m["lz"].component_id)
        self.assertEqual((record["status"], record["support"]), ("ok", "beam"))
        self.assertIn("立在梁上（2 根梁：KL1、KL2", record["detail"])
        self.assertNotIn("column_bottom_unsupported", codes(m["lz"]))

    def test_beam_end_under_the_column_is_a_joint_and_the_chain_runs_through_it(self) -> None:
        m = frame()
        records = junctions.apply(list(m.values()), VERTICAL)
        ends = {(r["component_id"], r["end"]): r for r in by_rule(records, "beam_end_on_support")}
        joint = ends[(m["b1"].component_id, "end")]
        self.assertEqual((joint["status"], joint["support"], joint["joint"], joint["partners"]),
                         ("ok", "joint", m["lz"].component_id, [m["b2"].component_id]))
        self.assertEqual(ends[(m["b2"].component_id, "start")]["support"], "joint")
        self.assertIn(m["b2"].component_id, m["b1"].relations.get("frames_into", []))
        self.assertNotIn(m["lz"].component_id, m["b1"].relations.get("supported_by", []))
        self.assertNotIn("beam_end_unsupported", codes(m["b1"]))
        grounded = chain(records)
        self.assertEqual({grounded[m[key].component_id] for key in ("b1", "b2", "lz")}, {"ok"})

    def test_beam_end_under_a_column_with_no_other_beam_is_unsupported(self) -> None:
        c3 = column("c3", 0, 0, -2.5, 4.15)
        b3 = beam("b3", (300, 0), (2700, 0), 4.15, mark="L3")
        lz2 = column("lz2", 3000, 0, 4.15, 7.75, mark="LZ2")
        records = junctions.apply([raft(), c3, b3, lz2], VERTICAL)
        end = next(r for r in by_rule(records, "beam_end_on_support") if r["component_id"] == b3.component_id and r["end"] == "end")
        self.assertEqual((end["status"], end["support"], end["target"]), ("issue", "joint", lz2.component_id))
        self.assertIn("没有其它梁相接", end["detail"])
        self.assertIn("beam_end_unsupported", codes(b3))
        self.assertEqual(lz2.relations["supported_by"], [b3.component_id])
        grounded = chain(records)
        self.assertEqual((grounded[b3.component_id], grounded[lz2.component_id]), ("issue", "issue"))

    def test_wall_on_a_beam(self) -> None:
        c1, c2 = column("c1", 0, 0, -0.05, 4.15), column("c2", 6000, 0, -0.05, 4.15)
        carrier = beam("b", (300, 0), (5700, 0), 4.15, mark="KL1")
        upper = wall("w", (1000, 0), (5000, 0), 4.15, 7.75, width=200)
        records = junctions.apply([c1, c2, carrier, upper], VERTICAL)
        self.assertEqual(upper.relations["supported_by"], [carrier.component_id])
        record = next(r for r in by_rule(records, "wall_bottom_on_support") if r["component_id"] == upper.component_id)
        self.assertEqual(record["status"], "ok")
        self.assertIn("立在梁上", record["detail"])
        self.assertNotIn(upper.component_id, carrier.relations.get("supported_by", []))


class ColumnTopTest(unittest.TestCase):
    def test_top_at_a_view_cut_continues_into_the_column_above(self) -> None:
        low = column("low", 0, 0, -0.05, 4.15)
        up = column("up", 0, 0, 4.15, 7.75, b=500.0, h=500.0)
        alone = column("alone", 9000, 0, -0.05, 4.15)
        records = junctions.apply([low, up, alone], VERTICAL)
        tops = {r["component_id"]: r for r in by_rule(records, "column_top_capped")}
        self.assertEqual((tops[low.component_id]["status"], tops[low.component_id].get("continuous"), tops[low.component_id]["target"]),
                         ("ok", True, up.component_id))
        self.assertIn("连续", tops[low.component_id]["detail"])
        self.assertNotIn("column_top_free", codes(low))
        self.assertEqual(tops[alone.component_id]["status"], "issue")
        self.assertIn("column_top_free", codes(alone))


class SlabEdgeTest(unittest.TestCase):
    def test_raised_edge_beam_and_a_column_face_carry_edges(self) -> None:
        posts = [column(f"c{index}", x, y, -0.05, 4.55) for index, (x, y) in enumerate(((0, 0), (6000, 0), (6000, 6000), (0, 6000)))]
        south = beam("south", (300, 0), (5700, 0), 4.15)
        east = beam("east", (6000, 300), (6000, 5700), 4.55, h=900.0)
        north = beam("north", (300, 6000), (5700, 6000), 4.8, h=500.0)
        notched = slab("s", [[300, 0], [6000, 0], [6000, 6000], [0, 6000], [0, 300], [300, 300]], 4.15)
        records = junctions.apply([*posts, south, east, north, notched], VERTICAL)
        (record,) = by_rule(records, "slab_edges_on_support")
        self.assertEqual((record["edges"], record["supported"]), (6, 4))
        held = set(notched.relations["supported_by"])
        self.assertTrue({south.component_id, east.component_id, posts[0].component_id} <= held)
        self.assertNotIn(north.component_id, held)
        issue = next(item for item in notched.issues if item["code"] == "slab_edge_unsupported")
        self.assertIn("2/6 条边下没有梁或墙", issue["detail"])

    def test_along_face_needs_the_edge_beside_and_no_longer_than_the_face(self) -> None:
        ring = [(-300.0, -300.0), (300.0, -300.0), (300.0, 300.0), (-300.0, 300.0)]
        self.assertTrue(junctions._along_face((0.0, 300.0), (300.0, 300.0), ring))
        self.assertTrue(junctions._along_face((-300.0, 340.0), (300.0, 340.0), ring))
        self.assertFalse(junctions._along_face((0.0, 300.0), (2000.0, 300.0), ring))
        self.assertFalse(junctions._along_face((0.0, 400.0), (300.0, 400.0), ring))


class FloatingRootTest(unittest.TestCase):
    def test_the_break_shows_on_the_lowest_member_of_the_group(self) -> None:
        low = column("low", 0, 0, 4.15, 7.75)
        up = column("up", 0, 0, 7.75, 11.35)
        lone = slab("lone", box(20000, 0, 26000, 6000), 4.15)
        junctions.apply([low, up, lone], VERTICAL)
        self.assertIn("column_bottom_unsupported", codes(low))
        self.assertTrue(floating(low)["root"])
        self.assertIn("同组 2 件浮空，这里是组内最低处", floating(low)["detail"])
        self.assertIs(floating(up)["root"], False)
        self.assertEqual((issue_kind(low, floating(low)), issue_kind(up, floating(up))), ("member", "record"))
        self.assertTrue(floating(lone)["root"])
        self.assertNotIn("同组", floating(lone)["detail"])


class IssueKindTest(unittest.TestCase):
    def test_member_issues_shown_the_rest_kept_as_diagnostics(self) -> None:
        card = beam("b", (0, 0), (6000, 0), 4.15)
        card.add_issue("beam_end_unsupported", "start 端缝隙 100 mm 到column", end="start")
        card.add_issue("note_level_contradicts_title", "梁顶标高为4.150")
        card.add_issue("one_edge_drawn", "one_edge_drawn")
        shown = display(card, ASSEMBLY, {"T1": "01/09"})
        self.assertEqual(shown["issues"], ["beam_end_unsupported: start 端缝隙 100 mm 到column"])
        self.assertEqual(shown["diagnostics"], ["note_level_contradicts_title: 梁顶标高为4.150", "one_edge_drawn: 梁端只有一条边线画到支座面，补到支座面"])

    def test_a_reader_flag_reads_as_text_and_an_unknown_one_as_its_code(self) -> None:
        card = beam("b", (0, 0), (6000, 0), 4.15)
        card.add_issue("drawn_width_differs_from_section", "drawn_width_differs_from_section")
        card.add_issue("some_new_flag", "")
        self.assertEqual(display(card, ASSEMBLY, {})["issues"],
                         ["drawn_width_differs_from_section: 平面上两条梁边线的间距与原位标注的截面宽不一致", "some_new_flag: some_new_flag"])
        flights = [beam(name, (0, y), (6000, y), 4.15) for name, y in (("f1", 0), ("f2", 3000))]
        for card in flights:
            card.add_issue("flight_width_not_written", "flight_width_not_written")
        assembly = SimpleNamespace(instances={card.component_id: card for card in flights}, issues=[])
        out = assembly_issues(assembly, {"T1": "32/33"}, {card.component_id for card in flights})
        self.assertEqual(out[0]["detail"], "32/33 2 件：梯段宽度图上没有注写（只有剖面，没有楼梯平面），按楼梯间宽的一半示意")

    def test_an_outline_drawn_enlarged_in_place_is_a_record_a_mismatch_stays_shown(self) -> None:
        enlarged = column_fact("ground.column-instance:big", "D1", (1060.0, 1060.0), b=1000.0, h=1400.0)
        uneven = column_fact("ground.column-instance:uneven", "D1", (1060.0, 1060.0), b=1000.0, h=900.0)
        for fact in (enlarged, uneven):
            fact.value["section_mm"] = {"status": "detail_scale_outline", "b": 500.0, "h": 700.0, "diameter": None, "detail_ratio": 50.0}
        cards = columns_source.cards(make_ctx(columns_entry=lambda: SimpleNamespace(instances=[enlarged, uneven])))
        found = {card["source"]["facts"][0]: [(issue["code"], issue["detail"]) for issue in card["issues"] if issue["code"].startswith("section_")]
                 for card in cards if card["card"] == "instance"}
        self.assertEqual(found, {
            "ground.column-instance:big": [("section_drawn_enlarged", "截面注写、原位放大画法：轮廓 1000×1400 是截面 500×700 放大画的，按截面画")],
            "ground.column-instance:uneven": [("section_vs_drawn_outline", "截面 500×700 与图上轮廓 1000×900 不符（按截面画）")],
        })
        self.assertEqual((issue_kind(None, {"code": "section_drawn_enlarged"}), issue_kind(None, {"code": "section_vs_drawn_outline"})), ("record", "member"))

    def test_a_level_a_rule_has_solved_is_a_record(self) -> None:
        solved = column("solved", 0, 0, -2.5, 4.15)
        open_end = column("open", 0, 0, "基础顶面", 4.15)
        issue = {"code": "level_unresolved", "detail": "下端 level:基础顶面 标高表解不出", "end": "bottom"}
        self.assertEqual((issue_kind(solved, issue), issue_kind(open_end, issue)), ("record", "member"))

    def test_drawing_issues_listed_once_per_drawing_and_cut_to_the_shard(self) -> None:
        first, second = beam("a", (0, 0), (6000, 0), 4.15), beam("b", (0, 6000), (6000, 6000), 4.15)
        hidden = beam("c", (0, 9000), (6000, 9000), 4.15)
        for card in (first, second, hidden):
            card.add_issue("note_level_contradicts_title", "梁顶标高为4.150")
        run_issue = {"code": "slab_panel_unclassified", "detail": "T1 有 1 块板面未能判为板或洞，不进实体", "drawing_id": "T1", "count": 1}
        assembly = SimpleNamespace(instances={card.component_id: card for card in (first, second, hidden)}, issues=[run_issue])
        out = assembly_issues(assembly, {"T1": "01/09"}, {first.component_id, second.component_id})
        self.assertEqual([(entry["kind"], entry["code"]) for entry in out],
                         [("drawing", "note_level_contradicts_title"), ("assembly", "slab_panel_unclassified")])
        self.assertEqual((out[0]["count"], out[0]["detail"]), (2, "01/09 2 件：梁顶标高为4.150"))
        self.assertEqual(out[0]["component_ids"], [first.component_id, second.component_id])
        scoped = _scoped_issues(out, [SimpleNamespace(scene_object_id=first.component_id)])
        self.assertEqual((scoped[0]["component_ids"], scoped[0]["count_in_scene"], scoped[1]["kind"]), ([first.component_id], 1, "assembly"))
        self.assertEqual([entry["kind"] for entry in _scoped_issues(out, [])], ["assembly"])
        self.assertIsNone(_scoped_issues(None, []))

    def test_package_carries_the_scene_list_and_the_diagnostics(self) -> None:
        built = assemble(make_ctx(), project_ref="p")
        self.assertIsInstance(built["payload"]["assembly_issues"], list)
        self.assertEqual(set(built["summary"]["issues_by_kind"]), {"member", "drawing", "record"})
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "artifacts" / "render3d" / "scene-project-html"
            dest.parent.mkdir(parents=True)
            publish(built, "project", dest, "s1", "p")
            root = dest / "3D_Shower"
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            item = next(item for item in manifest["scenes"] if item["scope"] == "project")
            scene = json.loads((root / item["data_path"].replace("scene.data.js", "scene.json")).read_text(encoding="utf-8"))
            self.assertIn("assembly_issues", scene)
            self.assertTrue(all(isinstance(entry["display"]["diagnostics"], list) for entry in scene["objects"]))


class FoundationBeamJointTest(unittest.TestCase):
    def test_two_spans_meeting_at_one_column_get_the_beam_under_it(self) -> None:
        post = BeamSupport("column", ("C9",), 30.0)
        spans = (FoundationBeamSpan(1, (0.0, 0.0), (27.5, 0.0), 2750.0, BeamSupport("free", (), 0.0), post),
                 FoundationBeamSpan(2, (32.5, 0.0), (60.0, 0.0), 2750.0, post, BeamSupport("free", (), 60.0)))
        run = FoundationBeam("JL2@k", "JL2", "L1", "JL2(2) 500x1100", 2, 500, 1100, None, (), (), "x", 0.0, (0.0, 60.0), spans)
        place = SimpleNamespace(frame_id="main", point=lambda x, y: (x * 100.0, y * 100.0, 0), anchor=lambda x, y: {"grid": "test"})
        cards = foundations._beam_cards(None, run, SimpleNamespace(drawing_id="F1", view_key="primary"), "03/09", place, None, [])
        joints = [card for card in cards if card.get("part") == "joint"]
        self.assertEqual((len(cards), len(joints)), (3, 1))
        (joint,) = joints
        self.assertEqual((joint["plan"]["start_mm"], joint["plan"]["end_mm"], joint["plan"]["status"]),
                         ([2750.0, 0.0], [3250.0, 0.0], "located"))
        self.assertEqual(joint["joint_column_handles"], ["C9"])
        self.assertEqual(joint["joint_of"], [cards[0]["component_id"], cards[1]["component_id"]])
        self.assertEqual(joint["relations"]["frames_into"], joint["joint_of"])
        single = FoundationBeam("JL3@k", "JL3", "L2", "JL3(1) 500x1100", 1, 500, 1100, None, (), (), "x", 0.0, (0.0, 27.5), spans[:1])
        self.assertEqual([card.get("part") for card in foundations._beam_cards(None, single, SimpleNamespace(drawing_id="F1", view_key="primary"),
                                                                               "03/09", place, None, [])], [None])


class StripOverOpeningTest(unittest.TestCase):
    def test_strip_mostly_in_an_opening_of_its_drawing_is_not_drawn(self) -> None:
        void = SimpleNamespace(drawing_id="S1", value={
            "drawing_id": "S1", "view_key": "primary", "panel_key": "P7", "classification": {"value": "void", "void_reasons": ["h=0"]},
            "geometry": {"outline": box(0, 0, 6000, 6000)}})
        ctx = SimpleNamespace(slabs=lambda: SimpleNamespace(panels=[void]),
                              locate_ring=lambda drawing, view, points: ([list(point) for point in points], True))

        def strip(key: str, ring: list[list[float]], drawing: str = "S1") -> dict[str, Any]:
            return {"card": "instance", "family": "post_pour_strip", "component_id": key, "plan": {"kind": "polygon", "points_mm": ring},
                    "source": {"drawing_ids": [drawing]}, "issues": []}

        inside, edge, other = strip("in", box(2600, -1000, 3400, 7000)), strip("edge", box(5800, 0, 6600, 6000)), strip("other", box(2600, 0, 3400, 6000), "S2")
        over_openings([inside, edge, other], ctx)
        self.assertIsNone(inside["plan"])
        self.assertEqual(inside["issues"], [{"code": "plan_strip_over_opening", "detail": "带的 75% 落在本图洞口区 P7（h=0）内，该层此处没有板"}])
        self.assertEqual((edge["plan"]["kind"], edge["issues"]), ("polygon", []))
        self.assertEqual((other["plan"]["kind"], other["issues"]), ("polygon", []))


def stair_extras(draw: Any) -> dict[str, str]:
    """On the synthetic section: a 540 flat before flight 1's first riser (an exploded dimension),
    the stair beam TL1 at that end, the landing mark TB3 over the mid landing, and TB3's landing
    detail (thickness 120 written vertically, length 1600)."""

    made = {"flat_line": draw.line(4.6, 3.0, 10.0, 3.0, "DIM"), "flat_text": draw.text("540", 6.0, 3.3, layer="DIM"),
            "tl": draw.text("TL1", 8.0, -3.0), "tb3": draw.text("TB3", 42.0, 16.0)}
    draw.line(250.0, 0.0, 266.0, 0.0, "STAIR")
    draw.line(250.0, 1.2, 266.0, 1.2, "STAIR")
    made["detail_mark"] = draw.text("TB3", 255.0, 4.0)
    made["detail_thickness"] = draw.text("120", 248.0, 0.0, rotation=90.0)
    made["detail_length"] = draw.text("1600", 255.0, -4.0)
    made["detail_title"] = draw.title("TB3详图", 250.0, -40.0)
    return made


class StairSectionExtrasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        draw, cls.made = section()
        cls.extra = stair_extras(draw)
        views = split_sheet(draw.sheet()).views
        cls.view = next(view for view in views if view_title(view) == "楼梯1结构布置图")
        cls.details = read_landing_details(views)
        cls.section = read_stair_section(cls.view, frame_axes=FRAME_X)

    def test_landing_detail_gives_the_written_thickness_and_length(self) -> None:
        self.assertEqual(sorted(self.details), ["TB3"])
        detail = self.details["TB3"]
        self.assertEqual((detail.marks, detail.thickness_mm, detail.length_mm), (("TB3",), 120.0, 1600.0))
        self.assertIn(self.extra["detail_thickness"], detail.handles)

    def test_flat_end_from_the_dimension_and_the_stair_beam_at_that_end(self) -> None:
        first, second = self.section.flights
        self.assertEqual((first.flat_low_mm, first.flat_high_mm), (540.0, None))
        self.assertEqual(set(first.flat_handles), {self.extra["flat_line"], self.extra["flat_text"]})
        self.assertEqual((first.low_beam, first.high_beam), ("TL1", None))
        self.assertEqual((second.flat_low_mm, second.low_beam), (None, None))
        self.assertEqual(first.frame_range_mm, (1000.0, 3430.0))

    def test_marked_landing_takes_its_detail_thickness_and_keeps_the_drawn_one(self) -> None:
        marked = mark_landings(self.section, self.view, self.details)
        by_level = {landing.level_m: landing for landing in marked.landings}
        mid = by_level[1.5]
        self.assertEqual((mid.mark, mid.mark_handle, mid.thickness_mm, mid.thickness_basis, mid.drawn_thickness_mm),
                         ("TB3", self.extra["tb3"], 120.0, "written_detail", 100.0))
        self.assertIn("landing_drawn_thickness_differs", mid.issues)
        self.assertEqual((by_level[3.0].mark, by_level[3.0].thickness_basis), (None, "drawn"))
        unread = mark_landings(self.section, self.view)
        self.assertEqual((unread.landings[0].mark, unread.landings[0].thickness_mm), ("TB3", 100.0))


class StairCardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        plan, _ = stair_plan()
        draw, _ = section()
        stair_extras(draw)
        sheets = [plan.sheet(), draw.sheet()]
        units = {(view.drawing_id, view.key): PROVEN for sheet in sheets for view in split_sheet(sheet).views}
        cls.result = stair_cards.read({"sheet_port": FakePort([plan, draw]), "skeleton": skeleton_from_sheets(sheets, units=units)})
        cls.flights = {card["mark"]: card for card in cls.result.instances if card["part"] == "flight"}

    def test_flights_drawn_as_indicative_halves_with_flat_ends(self) -> None:
        first, second = self.flights["TB1"], self.flights["TB2"]
        self.assertEqual((first["plan"]["across_range_mm"], second["plan"]["across_range_mm"]), ([500.0, 1750.0], [1750.0, 3000.0]))
        self.assertEqual((first["plan"]["along_range_mm"], first["plan"]["start_mm"], first["plan"]["end_mm"]),
                         ([460.0, 3430.0], [460.0, 1125.0], [3430.0, 1125.0]))
        self.assertEqual(first["section_mm"]["flat_low"], 540.0)
        self.assertNotIn("flat_low", second["section_mm"])
        indicative = first["plan_indicative"]
        self.assertEqual((indicative["basis"], indicative["side"], indicative["width_mm"], indicative["stairwell_across_mm"]),
                         ("indicative:double_run_halves", "lower", 1250.0, [500.0, 3000.0]))
        self.assertEqual(second["plan_indicative"]["side"], "upper")
        self.assertEqual((indicative["well_mm"], indicative["well_status"]), (None, "not_written"))
        self.assertEqual(first["end_beams"], {"low": "TL1", "high": None})
        self.assertIn("flight_width_not_written", first["issues"])

    def test_landing_card_thickness_from_its_detail(self) -> None:
        mid = next(card for card in self.result.instances if card["part"] == "landing" and card["mark"] == "TB3")
        self.assertEqual((mid["section_mm"]["thickness"], mid["section_mm"]["thickness_basis"], mid["section_mm"]["drawn_thickness"]),
                         (120.0, "written_detail", 100.0))
        self.assertEqual((mid["vertical"]["bottom"]["value_m"], mid["vertical"]["bottom"]["basis"]), (1.38, "written_landing_detail"))
        self.assertIn("landing_drawn_thickness_differs:剖面画厚 100 mm，平台板详图 TB3 写 120 mm；按详图", mid["issues"])
        self.assertEqual(mid["source"]["detail"]["thickness_mm"], 120.0)


class IndicativeLandingTest(unittest.TestCase):
    """A landing with no mark by it and no bottom line drawn: drawn to the thickness every landing
    detail of its section writes, the bottom left unresolved; not drawn when the details disagree
    or there are none."""

    @classmethod
    def setUpClass(cls) -> None:
        draw, _ = section()
        stair_extras(draw)
        views = split_sheet(draw.sheet()).views
        view = next(view for view in views if view_title(view) == "楼梯1结构布置图")
        cls.marked = mark_landings(read_stair_section(view, frame_axes=FRAME_X), view, read_landing_details(views))
        cls.region = {"box_mm": [0.0, 500.0, 4000.0, 3000.0]}

    BARE = {"thickness_mm": None, "drawn_thickness_mm": None, "thickness_basis": None, "issues": ("landing_thickness_not_drawn",)}

    def cards(self, change: dict[float, dict[str, Any]], extra: tuple[Any, ...] = ()) -> dict[float, dict[str, Any]]:
        landings = tuple(replace(landing, **change[landing.level_m]) if landing.level_m in change else landing
                         for landing in self.marked.landings) + extra
        built = stair_cards._stair_cards(replace(self.marked, landings=landings), "32/33", "1", "x", self.region, "main")
        return {card["vertical"]["top"]["value_m"]: card for card in built if card["part"] == "landing"}

    def test_bare_landing_drawn_to_the_section_detail_thickness_and_left_unresolved(self) -> None:
        card = self.cards({3.0: self.BARE})[3.0]
        bottom = card["vertical"]["bottom"]
        self.assertEqual((bottom["status"], bottom["value_m"], bottom["bound_m"], bottom["basis"]),
                         ("unresolved", None, 2.88, LANDING_INDICATIVE_BASIS))
        self.assertEqual((card["indicative"]["basis"], card["indicative"]["thickness_mm"], card["indicative"]["value_m"]),
                         ("same_section_landing_detail", 120.0, 2.88))
        self.assertTrue(set(card["indicative"]["evidence"][0]["handles"]) & set(bottom["handles"]))
        self.assertEqual([issue.split(":", 1)[0] for issue in card["issues"]], ["landing_thickness_indicative"])
        self.assertIn("按同一剖面平台板详图（TB3）都写的 120 mm 示意，待确认", card["issues"][0])

    def test_no_indication_when_the_details_disagree_or_none_is_written(self) -> None:
        mid = next(landing for landing in self.marked.landings if landing.level_m == 1.5)
        thicker = replace(mid, level_m=4.5, x_range=(120.0, 130.0), mark="TB9", thickness_mm=150.0,
                          detail=replace(mid.detail, marks=("TB9",), thickness_mm=150.0))
        for change, extra in (({3.0: self.BARE}, (thicker,)), ({3.0: self.BARE, 1.5: {"thickness_basis": "drawn", "detail": None}}, ())):
            card = self.cards(change, extra)[3.0]
            self.assertEqual((card["vertical"]["bottom"]["status"], card["vertical"]["bottom"].get("bound_m")), ("unresolved", None))
            self.assertNotIn("indicative", card)
            self.assertIn("landing_thickness_not_drawn:剖面没画板底线，旁边也没写平台编号，板厚未定", card["issues"])


class FlightSceneTest(unittest.TestCase):
    def test_flat_end_is_one_block_at_the_end_level_and_the_steps_share_the_rest(self) -> None:
        card = flight("f", (0, 0), (3780, 0), -0.05, 2.05, treads=12)
        card.params["section_mm"]["flat_low"] = 540.0
        drawn = geometry(card)
        rise = 2.1 / 13
        flat, first_step = drawn["representations"][0], drawn["representations"][1]
        self.assertEqual((flat["role"], flat["axis"]), ("stair_flat", {"start": [0.0, 0.0], "end": [0.54, 0.0]}))
        self.assertEqual((flat["z_bottom_m"], flat["z_top_m"]), (round(-0.05 - rise, 4), -0.05))
        self.assertEqual((first_step["role"], first_step["axis"]), ("stair_step", {"start": [0.54, 0.0], "end": [0.81, 0.0]}))
        self.assertEqual(len(drawn["representations"]), 13)
        self.assertEqual(drawn["axis"], {"start": [0.54, 0.0], "end": [3.78, 0.0]})
        self.assertEqual((drawn["stair_flight"]["low_end"], drawn["stair_flight"]["flat_low_m"]), ([0.0, 0.0], 0.54))
        self.assertNotIn("flat_high_m", drawn["stair_flight"])
        card.params["section_mm"]["flat_low"] = 5000.0
        self.assertEqual(geometry(card)["axis"], {"start": [0.0, 0.0], "end": [3.78, 0.0]})

    def test_end_on_a_stair_beam_with_no_plan_position_is_undetermined_and_a_drawing_issue(self) -> None:
        card = flight("f", (0, 0), (3240, 0), -0.05, 2.05)
        card.params["plan_indicative"] = {"label": "示意", "basis": "indicative:double_run_halves", "side": "lower"}
        card.params["end_beams"] = {"low": "TL1", "high": None}
        self.assertEqual(display(card, ASSEMBLY, {})["plan_indicative"]["basis"], "indicative:double_run_halves")
        records = junctions.apply([card], VERTICAL)
        low = next(r for r in by_rule(records, "stair_flight_end") if r["end"] == "low")
        self.assertEqual((low["status"], low["support"], low["beam"]), ("issue", "stair_beam_unlocated", "TL1"))
        self.assertTrue(low["detail"].startswith("低端 -0.050 按剖面落在梯梁 TL1 上；结构图没有楼梯平面，梯梁只有剖面与截面详图，平面位置未定"))
        self.assertEqual([issue["end"] for issue in card.issues if issue["code"] == "stair_flight_end_on_unlocated_beam"], ["low"])
        high = next(r for r in by_rule(records, "stair_flight_end") if r["end"] == "high")
        self.assertNotIn("梯梁", high["detail"])
        shown = display(card, ASSEMBLY, {})
        self.assertFalse(any(text.startswith("stair_flight_end_on_unlocated_beam") for text in shown["issues"]))
        self.assertTrue(any(text.startswith("stair_flight_end_on_unlocated_beam") for text in shown["diagnostics"]))
        listed = assembly_issues(SimpleNamespace(instances={card.component_id: card}, issues=[]), {"T1": "32/33"}, {card.component_id})
        self.assertEqual([(item["code"], item["count"]) for item in listed if item["code"] == "stair_flight_end_on_unlocated_beam"],
                         [("stair_flight_end_on_unlocated_beam", 1)])

    def test_a_floor_at_the_level_near_the_end_keeps_it_a_member_problem_naming_the_beam(self) -> None:
        card = flight("f", (0, 0), (3240, 0), -0.05, 2.05)
        card.params["end_beams"] = {"low": "TL1", "high": None}
        floor = slab("s", box(-3000, -600, -400, 600), -0.05)
        records = junctions.apply([card, floor], VERTICAL)
        low = next(r for r in by_rule(records, "stair_flight_end") if r["end"] == "low")
        self.assertEqual((low["status"], low["support"], low["target"]), ("issue", "", floor.component_id))
        self.assertIn("同标高的平台或楼面没接上", low["detail"])
        self.assertIn("剖面上这一端写着梯梁 TL1（梯梁只有剖面与截面详图，没有平面位置，未建模）", low["detail"])
        self.assertEqual(issue_kind(card, {"code": "stair_flight_end_unsupported"}), "member")

    def test_end_on_a_landing_with_no_thickness_shows_on_the_flight(self) -> None:
        card = flight("f", (0, 0), (3240, 0), -0.05, 2.05)
        top = make("stair", "l-top", {"kind": "polygon", "points_mm": box(3240, -600, 4700, 600)}, 2.05, 2.05, params={"part": "landing"})
        foot = landing("l-foot", box(-1460, -600, 0, 600), -0.05)
        records = junctions.apply([card, top, foot], VERTICAL)
        ends = {r["end"]: (r["status"], r["target"]) for r in by_rule(records, "stair_flight_end")}
        self.assertEqual(ends, {"low": ("ok", foot.component_id), "high": ("ok", top.component_id)})
        self.assertEqual([(issue["end"], issue["detail"]) for issue in card.issues if issue["code"] == "stair_flight_end_on_undrawn_landing"],
                         [("high", "高端 +2.050 落在平台上；这块平台图上只有顶面标高，没有板厚，未画（见未画出清单）")])
        self.assertEqual(issue_kind(card, {"code": "stair_flight_end_on_undrawn_landing"}), "member")

    def test_end_on_an_indicative_landing_lands_and_the_landing_shows_why(self) -> None:
        card = flight("f", (0, 0), (3240, 0), -0.05, 2.05)
        top = make("stair", "l-top", {"kind": "polygon", "points_mm": box(3240, -600, 4700, 600)}, "top-t@1.93", 2.05,
                   params={"part": "landing", "indicative": {"label": "按同一剖面平台板详图示意", "basis": "same_section_landing_detail",
                                                             "value_m": 1.93}})
        top.bottom = replace(top.bottom, basis=LANDING_INDICATIVE_BASIS)
        foot = landing("l-foot", box(-1460, -600, 0, 600), -0.05)
        records = junctions.apply([card, top, foot], VERTICAL)
        ends = {r["end"]: (r["status"], r["target"]) for r in by_rule(records, "stair_flight_end")}
        self.assertEqual(ends, {"low": ("ok", foot.component_id), "high": ("ok", top.component_id)})
        self.assertNotIn("stair_flight_end_on_undrawn_landing", codes(card))
        shown = display(top, ASSEMBLY, {})
        self.assertEqual((shown["indicative"]["basis"], shown["vertical"]["bottom"]["drawn_to_m"], shown["vertical"]["bottom"]["indicative"]),
                         ("same_section_landing_detail", 1.93, True))
        self.assertTrue(shown["vertical"]["bottom"]["note"].startswith("板底未定；示意：按同一剖面平台板详图的板厚画到 +1.930"))
        self.assertEqual(issue_kind(top, {"code": "landing_thickness_indicative"}), "drawing")


if __name__ == "__main__":
    unittest.main()
