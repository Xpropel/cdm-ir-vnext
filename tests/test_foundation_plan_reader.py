"""Foundation-plan reader (``readers.foundation_plan``), the foundation cards and the “基础顶面” resolver.

One synthetic foundation plan in paper units at 1:100 (1 unit = 100 mm), unit factor supplied as
proven: axes 1–3 (6 m bays) and A–B (5 m), 500 mm columns at every crossing. Three sloped footings
(DJP01 written with its heights twice, once bare; DJP02 with its own bottom statement stacked under
the mark), the plan's note on the unmarked footings' bottom, a raft BPB01 with its bottom level, a
sump drawn inside the raft and a foundation beam JL1 on axis 2 between the column faces.
"""

from __future__ import annotations

import itertools
import unittest

from cdm_ir.disciplines.structure.extractors.readers.entities import build_sheet
from cdm_ir.disciplines.structure.extractors.readers.foundation_plan import (
    STATUS_READ,
    STATUS_UNIT_UNRESOLVED,
    read_foundation_plan,
)
from cdm_ir.disciplines.structure.extractors.readers.scale import STATUS_PROVEN, STATUS_UNRESOLVED, UnitFactor
from cdm_ir.disciplines.structure.extractors.readers.skeleton import skeleton_from_sheets
from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet
from cdm_ir.scene3d.sources import footings as footing_cards
from cdm_ir.scene3d.sources import foundation_beams as beam_cards
from cdm_ir.scene3d.sources import foundations
from cdm_ir.scene3d.sources import sumps as sump_cards

PROVEN = UnitFactor(STATUS_PROVEN, 100.0, ("test",), (), None, None, None)
UNPROVEN = UnitFactor(STATUS_UNRESOLVED, None, (), ("no_scale_text",), None, None, None)
OX, OY = 150.0, 330.0  # axis 1 / axis A on the sheet
XS = {"1": 0.0, "2": 60.0, "3": 120.0}
YS = {"A": 0.0, "B": 50.0}
H = 3.0


class Draw:
    """Presenter-view rows of one synthetic A0 sheet (1 unit = 1 paper mm)."""

    def __init__(self, drawing_id: str, formal_number: str) -> None:
        self.drawing_id = drawing_id
        self.formal_number = formal_number
        self.rows: list[dict] = []
        self._next = 0x200
        self.rect(0, 0, 1189, 841, "PUB_TITLE")
        self.rect(25, 10, 1179, 831, "PUB_TITLE")
        for y0, y1 in ((10, 226), (231, 731), (731, 831)):
            self.rect(1101, y0, 1179, y1, "图框")

    def _add(self, dxf: str, kind: str, layer: str, bbox, **extra) -> str:
        handle = f"{self._next:X}"
        self._next += 1
        row = {"handle": handle, "occurrence_id": f"occurrence:1F/{handle}", "dxf": dxf, "graphic_kind": kind,
               "layer_name": layer, "bbox": [float(value) for value in bbox], "nested": False}
        row.update(extra)
        self.rows.append(row)
        return handle

    def line(self, x0, y0, x1, y1, layer="0") -> str:
        x0, y0, x1, y1 = x0 + OX, y0 + OY, x1 + OX, y1 + OY
        bbox = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        return self._add("LINE", "segment", layer, bbox, geometry={"start": [x0, y0], "end": [x1, y1]})

    def rect(self, x0, y0, x1, y1, layer="0", *, plan=False) -> str:
        if plan:
            x0, y0, x1, y1 = x0 + OX, y0 + OY, x1 + OX, y1 + OY
        points = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        geometry = {"points": points, "closed": True, "bulges": [0.0] * 4}
        return self._add("LWPOLYLINE", "polyline", layer, (x0, y0, x1, y1), geometry=geometry)

    def circle(self, cx, cy, r, layer="AXIS-DIM") -> str:
        cx, cy = cx + OX, cy + OY
        return self._add("CIRCLE", "circle", layer, (cx - r, cy - r, cx + r, cy + r), geometry={"center": [cx, cy], "radius": r})

    def text(self, value, x, y, height=H, layer="0", *, rotation=0.0, centred=False) -> str:
        x, y = x + OX, y + OY
        horiz, vert = (1, 2) if centred else (0, 0)
        label = {"text": value, "origin": [x, y], "horiz": horiz, "vert": vert, "rotation": rotation, "height": height}
        length = height * len(value)
        box = (x - height, y, x, y + length) if rotation == 90.0 else (x, y, x + length, y + height)
        return self._add("TEXT", "text", layer, box, text={"content": value, "height": height},
                         draw_ops=[{"op": "label", "label": label}])

    def index(self) -> dict:
        return {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": f"fixture-{self.drawing_id}"}

    def sheet(self):
        return build_sheet(self.drawing_id, self.rows, index=self.index(), formal_number=self.formal_number, title="测试基础图")


class FakePort:
    """Serves drawn sheets as a sheet port."""

    _tokens = itertools.count(1)

    def __init__(self, draws) -> None:
        self.draws = {draw.drawing_id: draw for draw in draws}
        self.token = next(self._tokens)

    def drawing_ids(self):
        return list(self.draws)

    def resolve_drawing_id(self, drawing_id: str):
        return drawing_id if drawing_id in self.draws else None

    def cache_token(self, drawing_id: str):
        return ("test-foundation-plan-port", self.token, drawing_id) if drawing_id in self.draws else None

    def drawing_info(self, drawing_id: str):
        return {"number": self.draws[drawing_id].formal_number, "title": "测试基础图"}

    def sheet_index(self, drawing_id: str):
        return self.draws[drawing_id].index()

    def iter_entity_rows(self, drawing_id: str):
        return iter(self.draws[drawing_id].rows)

    def sheet_context(self, drawing_id: str):
        return {}


def sloped_footing(d: Draw, x0, y0, x1, y1, top) -> dict:
    """Outline, top ring and the four slope lines from corner to corner."""

    tx0, ty0, tx1, ty1 = top
    made = {"outline": d.rect(x0, y0, x1, y1, "BASE-DJ", plan=True), "top": d.rect(tx0, ty0, tx1, ty1, "BASE-DJ", plan=True)}
    made["slope"] = [d.line(x0, y0, tx0, ty0, "BASE-DJ"), d.line(x1, y0, tx1, ty0, "BASE-DJ"),
                     d.line(x1, y1, tx1, ty1, "BASE-DJ"), d.line(x0, y1, tx0, ty1, "BASE-DJ")]
    return made


def foundation_plan(drawing_id: str = "FP001", formal_number: str = "03/09") -> tuple[Draw, dict]:
    d = Draw(drawing_id, formal_number)
    made: dict = {}
    for label, x in XS.items():
        d.line(x, -20, x, 70, "AXIS")
        d.circle(x, 104, 4)
        d.text(label, x, 104, 4.4, "AXIS-DIM", centred=True)
        d.line(x, 100, x, 72, "AXIS-DIM")
    for label, y in YS.items():
        d.line(-20, y, 140, y, "AXIS")
        d.circle(-54, y, 4)
        d.text(label, -54, y, 4.4, "AXIS-DIM", centred=True)
        d.line(-50, y, -22, y, "AXIS-DIM")
    for x0, x1 in zip(XS.values(), list(XS.values())[1:]):
        d.text(f"{(x1 - x0) * 100:.0f}", (x0 + x1) / 2, -30, 3, "AXIS-DIM", centred=True)
    d.text("5000", -32, 25, 3, "AXIS-DIM", centred=True)
    made["columns"] = {}
    for (xl, x), (yl, y) in itertools.product(XS.items(), YS.items()):
        made["columns"][f"{xl}/{yl}"] = d.rect(x - 2.5, y - 2.5, x + 2.5, y + 2.5, "COLU", plan=True)

    # DJP01 at 1/A (3000 x 3000, top 900 x 700), heights written; no bottom of its own
    made["f1"] = sloped_footing(d, -15, -15, 15, 15, (-4.5, -3.5, 4.5, 3.5))
    made["f1_mark"] = d.text("DJP01,400/800", -14, 22)
    made["f1_leader"] = d.line(-13.5, 21.8, -10, 10, "BASE-JZ")
    # DJP02 at 3/A (3400 x 3000), its own bottom stacked under the mark, leader down the stack's left
    made["f2"] = sloped_footing(d, 103, -15, 137, 15, (115.5, -3.5, 124.5, 3.5))
    made["f2_mark"] = d.text("DJP02,450/450", 106, 22)
    made["f2_bottom"] = d.text("此柱基基底标高-3.000m", 106, 18.5)
    made["f2_leader"] = d.line(105.5, 22.5, 105.5, 10, "BASE-JZ")
    # DJP01 at 1/B written bare: heights from the mark written with them
    made["f3"] = sloped_footing(d, -15, 35, 15, 65, (-4.5, 46.5, 4.5, 53.5))
    made["f3_mark"] = d.text("DJP01", -14, 72)
    made["f3_leader"] = d.line(-13.5, 71.8, -10, 60, "BASE-JZ")
    made["note"] = d.text("说明:1.平面图中未特殊标注的柱下独基的基础底标高均为-2.000m(相对标高)。", 0, -40, 3, "SM")

    # raft BPB01 around axis 2, bottom written beside the mark
    made["raft"] = d.rect(48, -8, 80, 58, "BASE-FB", plan=True)
    made["raft_mark"] = d.text("BPB01 h=600", 90, 45, layer="BASE-FB-JZ")
    d.line(89.5, 45.5, 76, 45.5, "BASE-FB-JZ")
    made["raft_bottom"] = d.text("筏板板底标高-3.100m", 90, 41, layer="BASE-FB-JZ")
    # sump drawn inside the raft (800 x 800), label above the plan with a leader to the symbol's middle
    made["pit_symbol"] = [d.line(64, 5, 72, 5, "BASE-JSK"), d.line(72, 5, 72, 13, "BASE-JSK"),
                          d.line(72, 13, 64, 13, "BASE-JSK"), d.line(64, 13, 64, 5, "BASE-JSK")]
    made["pit"] = d.text("800x800x800(h)集水坑", 66, 76)
    made["pit_leader"] = d.line(65.5, 76.5, 68.2, 9.2, "BASE-JZ")
    # foundation beam JL1 on axis 2 (400 wide) between the faces of columns 2/A and 2/B
    made["jl_edges"] = [d.line(58, 2.5, 58, 47.5, "BASE-JL"), d.line(62, 2.5, 62, 47.5, "BASE-JL")]
    made["jl"] = d.text("JL1(1) 400x1100", 56, 15, rotation=90.0)

    title = "基础平面布置图"
    made["title"] = d.text(title, 0.0, -60.0, 8.0)
    d.rect(OX - 2, OY - 64, OX + 8 * len(title) + 40, OY - 64 + 0.01, "图名底线")
    d.text("1:100", 8 * len(title) + 6, -60.0, 8.0)
    return d, made


def plan_view(sheet):
    views = [view for view in split_sheet(sheet).views if view.view_type == "foundation_plan"]
    assert len(views) == 1, [(view.key, view.view_type) for view in split_sheet(sheet).views]
    return views[0]


def footing_of(plan, handle):
    return next(footing for footing in plan.footings if footing.mark_handle == handle)


class ReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.draw, cls.made = foundation_plan()
        cls.view = plan_view(cls.draw.sheet())
        cls.plan = read_foundation_plan(cls.view, unit=PROVEN)

    def test_reads_every_footing(self) -> None:
        self.assertEqual(self.plan.status, STATUS_READ)
        self.assertEqual(self.plan.mm_per_unit, 100.0)
        self.assertEqual(sorted(footing.mark for footing in self.plan.footings), ["DJP01", "DJP01", "DJP02"])

    def test_outline_and_top_sizes(self) -> None:
        f1 = footing_of(self.plan, self.made["f1_mark"])
        self.assertEqual(f1.size_mm, (3000.0, 3000.0))
        self.assertEqual(f1.top_size_mm, (900.0, 700.0))
        self.assertIn(self.made["f1"]["outline"], f1.outline_handles)
        self.assertIn(self.made["f1_leader"], f1.leader_handles)
        self.assertEqual(footing_of(self.plan, self.made["f2_mark"]).size_mm, (3400.0, 3000.0))

    def test_stacked_statement_is_the_footings_own_bottom(self) -> None:
        f2 = footing_of(self.plan, self.made["f2_mark"])
        self.assertEqual((f2.bottom.value_m, f2.bottom.basis), (-3.0, "annotation_stack"))
        self.assertIn(self.made["f2_bottom"], f2.bottom.handles)

    def test_unmarked_footings_take_the_note_default(self) -> None:
        for handle in (self.made["f1_mark"], self.made["f3_mark"]):
            bottom = footing_of(self.plan, handle).bottom
            self.assertEqual((bottom.value_m, bottom.basis), (-2.0, "note_default"))
            self.assertIn(self.made["note"], bottom.handles)

    def test_bare_mark_takes_the_written_heights(self) -> None:
        types = {item.mark: item for item in self.plan.types}
        self.assertEqual(types["DJP01"].heights_mm, (400, 800))
        self.assertEqual(types["DJP01"].instances, 2)
        self.assertEqual(types["DJP01"].form, "sloped")
        self.assertEqual(types["DJP02"].heights_mm, (450, 450))

    def test_pit_outline_from_the_drawn_symbol(self) -> None:
        (pit,) = self.plan.pits
        self.assertEqual(pit.dims_mm[:2], (800, 800))
        self.assertEqual(pit.depth_mm, 800)
        self.assertEqual(pit.outline_basis, "drawn_symbol")
        self.assertEqual(pit.size_mm, (800.0, 800.0))

    def test_foundation_beam_spans_between_column_faces(self) -> None:
        (beam,) = self.plan.beams
        self.assertEqual((beam.mark, beam.b_mm, beam.h_mm, beam.spans_written), ("JL1", 400, 1100, 1))
        self.assertIsNone(beam.level_diff_m)
        (span,) = beam.spans
        self.assertEqual(span.length_mm, 4500.0)
        self.assertEqual({span.start_support.kind, span.end_support.kind}, {"column"})
        self.assertAlmostEqual(span.start[0], OX + 60.0)

    def test_without_a_proven_unit_no_geometry(self) -> None:
        plan = read_foundation_plan(self.view, unit=UNPROVEN)
        self.assertEqual(plan.status, STATUS_UNIT_UNRESOLVED)
        self.assertTrue(all(footing.size_mm is None for footing in plan.footings))

    def test_row_order_does_not_change_the_reading(self) -> None:
        d = Draw(self.draw.drawing_id, self.draw.formal_number)
        d.rows = list(reversed(self.draw.rows))
        other = read_foundation_plan(plan_view(d.sheet()), unit=PROVEN)
        key = lambda item: item["key"]  # noqa: E731
        mine, theirs = self.plan.to_dict(), other.to_dict()
        for part in ("footings", "pits", "beams"):
            self.assertEqual(sorted(theirs[part], key=key), sorted(mine[part], key=key))


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.draw, cls.made = foundation_plan()
        sheet = cls.draw.sheet()
        cls.view = plan_view(sheet)
        cls.skeleton = skeleton_from_sheets([sheet], units={(view.drawing_id, view.key): PROVEN for view in split_sheet(sheet).views})
        cls.port = FakePort([cls.draw])
        cls.ctx = {"sheet_port": cls.port, "skeleton": cls.skeleton}
        cls.result = foundations.read(cls.ctx)

    def card(self, handle):
        return next(card for card in self.result.instances if card["source"]["mark_handle"] == handle)

    def test_view_is_registered(self) -> None:
        registration = self.skeleton.registration(self.draw.drawing_id, self.view.key)
        self.assertTrue(registration.registered, registration.status)

    def test_families_and_unique_ids(self) -> None:
        cards = self.result.instances
        self.assertEqual(sorted(card["family"] for card in cards), ["footing"] * 3 + ["foundation_beam", "sump"])
        self.assertEqual(len({card["component_id"] for card in cards}), len(cards))
        self.assertEqual([card["family"] for card in footing_cards.cards(self.ctx)], ["footing"] * 3)
        self.assertEqual([card["family"] for card in sump_cards.cards(self.ctx)], ["sump"])
        self.assertEqual([card["family"] for card in beam_cards.cards(self.ctx)], ["foundation_beam"])

    def test_footing_in_frame_millimetres_with_its_vertical(self) -> None:
        f1 = self.card(self.made["f1_mark"])
        self.assertEqual(f1["plan"]["status"], "located")
        self.assertEqual(f1["plan"]["center_mm"], [0.0, 0.0])
        self.assertEqual(f1["section_mm"]["h_mm"], [400, 800])
        self.assertEqual((f1["vertical"]["bottom"]["value_m"], f1["vertical"]["top"]["value_m"]), (-2.0, -0.8))
        f2 = self.card(self.made["f2_mark"])
        self.assertEqual(f2["plan"]["center_mm"], [12000.0, 0.0])
        self.assertEqual((f2["vertical"]["bottom"]["value_m"], f2["vertical"]["top"]["value_m"]), (-3.0, -2.1))

    def test_sump_hangs_from_the_raft_top(self) -> None:
        (sump,) = [card for card in self.result.instances if card["family"] == "sump"]
        raft_id = foundations.raft_component_id(self.draw.drawing_id, "BPB01")
        self.assertEqual(sump["relations"]["part_of"], [raft_id])
        self.assertEqual((sump["vertical"]["top"]["value_m"], sump["vertical"]["bottom"]["value_m"]), (-2.5, -3.3))
        self.assertEqual(sump["plan"]["center_mm"], [6800.0, 900.0])

    def test_foundation_beam_is_flush_with_the_raft_bottom(self) -> None:
        (beam,) = [card for card in self.result.instances if card["family"] == "foundation_beam"]
        self.assertEqual(beam["section_mm"], [400, 1100])
        self.assertEqual((beam["vertical"]["bottom"]["value_m"], beam["vertical"]["top"]["value_m"]), (-3.1, -2.0))
        self.assertEqual(beam["plan"]["start_mm"], [6000.0, 250.0])
        self.assertEqual(beam["plan"]["end_mm"], [6000.0, 4750.0])
        self.assertEqual(len(beam["relations"]["supported_by"]), 2)

    def test_type_cards(self) -> None:
        types = {card["mark"]: card for card in self.result.types if card["family"] == "footing"}
        self.assertEqual(set(types), {"DJP01", "DJP02"})
        self.assertEqual(self.card(self.made["f3_mark"])["type_id"], types["DJP01"]["type_id"])

    def test_foundation_top_under_points(self) -> None:
        top = foundations.foundation_top(self.ctx)
        on_footing = top(0.0, 0.0)
        self.assertEqual((on_footing["status"], on_footing["family"], on_footing["value_m"]), ("resolved", "footing", -0.8))
        self.assertEqual(on_footing["position"], "top_face")
        on_slope = top(1000.0, 1000.0)
        self.assertEqual((on_slope["family"], on_slope["position"]), ("footing", "slope"))
        on_beam = top(6000.0, 2500.0)
        self.assertEqual((on_beam["family"], on_beam["value_m"]), ("foundation_beam", -2.0))
        on_raft = top(7500.0, 4000.0)
        self.assertEqual((on_raft["family"], on_raft["value_m"], on_raft["component_id"]),
                         ("raft", -2.5, foundations.raft_component_id(self.draw.drawing_id, "BPB01")))
        between = top(3000.0, 2500.0)
        self.assertEqual((between["status"], between["reason"]), ("unresolved", "no_foundation_under_point"))

    def test_ctx_needs_the_sheet_port(self) -> None:
        with self.assertRaises(ValueError):
            foundations.read({})


if __name__ == "__main__":
    unittest.main()
