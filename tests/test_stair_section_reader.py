"""Stair sections (``readers.stair_section``), stairwells on plans and the stair cards (``scene3d.sources.stairs``).

A synthetic section ``楼梯1结构布置图`` at 1:100 (1 unit = 100 mm): axes 1 and 2 (6 m apart) under
it, level marks 0.000 / 1.500 / 3.000, two flights of 9 treads × 270 and 10 risers × 150 (the
first up along +x, the second back along −x from a mid landing 100 thick), the written
``150x10=1500`` beside each and ``270x9=2430`` under them, marks TB1 and TB2. A slab plan with
axes 1–2 / A–B draws the stairwell as a crossed box labelled 楼梯1, and a second label without
diagonals. Flight details (``TBn详图``) beside the section write each mark's steps: TB1 as drawn,
TB2 with 8 treads.
"""

from __future__ import annotations

import itertools
import unittest

from cdm_ir.disciplines.structure.extractors.readers.entities import build_sheet
from cdm_ir.disciplines.structure.extractors.readers.scale import STATUS_PROVEN, UnitFactor
from cdm_ir.disciplines.structure.extractors.readers.skeleton import skeleton_from_sheets
from cdm_ir.disciplines.structure.extractors.readers.stair_section import (
    read_flight_details,
    read_stair_regions,
    read_stair_section,
    stairs_in_title,
    view_title,
)
from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet
from cdm_ir.scene3d.sources import stairs as stair_cards

PROVEN = UnitFactor(STATUS_PROVEN, 100.0, ("test",), (), None, None, None)
OX, OY = 150.0, 330.0
H = 2.5
TREAD, RISE, TREADS = 2.7, 1.5, 9
FRAME_X = {"1": 0.0, "2": 6000.0}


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

    def title(self, value: str, x: float, y: float) -> str:
        handle = self.text(value, x, y, 8.0)
        self.rect(OX + x - 2, OY + y - 4, OX + x + 8 * len(value) + 40, OY + y - 4 + 0.01, "图名底线")
        self.text("1:100", x + 8 * len(value) + 6, y, 8.0)
        return handle

    def index(self) -> dict:
        return {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": f"fixture-{self.drawing_id}"}

    def sheet(self):
        return build_sheet(self.drawing_id, self.rows, index=self.index(), formal_number=self.formal_number, title="测试楼梯图")


class FakePort:
    _tokens = itertools.count(1)

    def __init__(self, draws) -> None:
        self.draws = {draw.drawing_id: draw for draw in draws}
        self.token = next(self._tokens)

    def drawing_ids(self):
        return list(self.draws)

    def resolve_drawing_id(self, drawing_id: str):
        return drawing_id if drawing_id in self.draws else None

    def cache_token(self, drawing_id: str):
        return ("test-stair-section-port", self.token, drawing_id) if drawing_id in self.draws else None

    def drawing_info(self, drawing_id: str):
        return {"number": self.draws[drawing_id].formal_number, "title": "测试楼梯图"}

    def sheet_index(self, drawing_id: str):
        return self.draws[drawing_id].index()

    def iter_entity_rows(self, drawing_id: str):
        return iter(self.draws[drawing_id].rows)

    def sheet_context(self, drawing_id: str):
        return {}


def level_mark(d: Draw, value: str, x: float, y: float) -> str:
    """Level text over a triangle whose tip is at height ``y``."""

    d.line(x, y, x - 1.0, y + 1.0, "DIM_ELEV")
    d.line(x, y, x + 1.0, y + 1.0, "DIM_ELEV")
    d.line(x - 1.0, y + 1.0, x + 6.0, y + 1.0, "DIM_ELEV")
    return d.text(value, x - 1.0, y + 1.3)


def flight(d: Draw, x0: float, y0: float, sign: int, treads: int = TREADS) -> list[str]:
    """Treads and risers from (x0, y0): ``treads`` treads, one riser more."""

    handles = []
    x, y = x0, y0
    for _ in range(treads):
        handles.append(d.line(x, y, x, y + RISE, "STAIR"))
        handles.append(d.line(x, y + RISE, x + sign * TREAD, y + RISE, "STAIR"))
        x, y = x + sign * TREAD, y + RISE
    handles.append(d.line(x, y, x, y + RISE, "STAIR"))
    return handles


def detail(d: Draw, mark: str, treads: int, x0: float) -> str:
    """A flight detail titled ``<mark>详图``: the steps with ``270x<treads>`` and ``150x<risers>`` written."""

    flight(d, x0, 0.0, +1, treads)
    d.text(mark, x0 + 5.0, 5.0)
    d.text(f"270x{treads}={270 * treads}", x0 + 5.0, -2.5)
    d.text(f"150x{treads + 1}={150 * (treads + 1)}", x0 - 2.0, 2.0, rotation=90.0)
    return d.title(f"{mark}详图", x0, -40.0)


def section(
    drawing_id: str = "ST001", formal_number: str = "08/09", labels: tuple[str, str] = ("1", "2"),
    marks: dict[str, tuple[float, float]] | None = None, details: tuple[tuple[str, int], ...] = (),
) -> tuple[Draw, dict]:
    d = Draw(drawing_id, formal_number)
    made: dict = {}
    for label, x in zip(labels, (0.0, 60.0)):
        d.line(x, -5, x, 36, "AXIS")
        d.circle(x, -14, 4)
        d.text(label, x, -14, 4.4, "AXIS-DIM", centred=True)
        d.line(x, -10, x, -6, "AXIS-DIM")
    made["levels"] = [level_mark(d, "0.000", 52, 0.0), level_mark(d, "1.500", 52, 15.0), level_mark(d, "3.000", 52, 30.0)]
    made["flight1"] = flight(d, 10.0, 0.0, +1)
    end = 10.0 + TREADS * TREAD
    made["landing"] = d.line(end, 15.0, 50.0, 15.0, "STAIR")
    made["landing_below"] = d.line(end, 14.0, 50.0, 14.0, "STAIR")
    made["flight2"] = flight(d, end, 15.0, -1)
    made["floor"] = d.line(0.0, 30.0, 10.0, 30.0, "STAIR")
    d.line(0.0, 29.0, 10.0, 29.0, "STAIR")
    made["risers1"] = d.text("150x10=1500", 8.0, 2.0, rotation=90.0)
    made["risers2"] = d.text("150x10=1500", 40.0, 17.0, rotation=90.0)
    made["treads"] = d.text("270x9=2430", 15.0, -3.5)
    for mark, (x, y) in (marks or {"TB1": (20.0, 5.0), "TB2": (20.0, 21.0)}).items():
        made[mark.lower()] = d.text(mark, x, y)
    made["title"] = d.title("楼梯1结构布置图", 0.0, -40.0)
    for index, (mark, treads) in enumerate(details):
        made[f"detail{index}"] = detail(d, mark, treads, 250.0 + 100.0 * index)
    return d, made


def stair_plan(drawing_id: str = "SP001", formal_number: str = "04/09") -> tuple[Draw, dict]:
    d = Draw(drawing_id, formal_number)
    made: dict = {}
    for label, x in (("1", 0.0), ("2", 60.0), ("3", 120.0)):
        d.line(x, -10, x, 60, "AXIS")
        d.circle(x, 94, 4)
        d.text(label, x, 94, 4.4, "AXIS-DIM", centred=True)
        d.line(x, 90, x, 62, "AXIS-DIM")
    for label, y in (("A", 0.0), ("B", 50.0)):
        d.line(-10, y, 130, y, "AXIS")
        d.circle(-44, y, 4)
        d.text(label, -44, y, 4.4, "AXIS-DIM", centred=True)
        d.line(-40, y, -12, y, "AXIS-DIM")
    d.text("6000", 30, -20, 3, "AXIS-DIM", centred=True)
    d.text("6000", 90, -20, 3, "AXIS-DIM", centred=True)
    d.text("5000", -22, 25, 3, "AXIS-DIM", centred=True)
    for x, y in itertools.product((0.0, 60.0, 120.0), (0.0, 50.0)):
        d.rect(x - 2.5, y - 2.5, x + 2.5, y + 2.5, "COLU", plan=True)
    made["box"] = d.rect(5, 5, 55, 30, "0", plan=True)
    made["diagonals"] = (d.line(5, 5, 55, 30, "0"), d.line(5, 30, 55, 5, "0"))
    made["label"] = d.text("楼梯1", 28, 17, 3.0)
    made["bare_label"] = d.text("楼梯2", 88, 17, 3.0)
    made["title"] = d.title("标高3.000m处板配筋图", 0.0, -50.0)
    return d, made


def view_titled(sheet, title: str):
    views = [view for view in split_sheet(sheet).views if view_title(view) == title]
    assert len(views) == 1, [(view.key, view_title(view)) for view in split_sheet(sheet).views]
    return views[0]


class SectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.draw, cls.made = section()
        cls.view = view_titled(cls.draw.sheet(), "楼梯1结构布置图")
        cls.section = read_stair_section(cls.view, frame_axes=FRAME_X)

    def test_title_names_the_stairs(self) -> None:
        self.assertEqual(stairs_in_title("楼梯1、3结构布置图"), ("1", "3"))
        self.assertEqual(self.section.stairs, ("1",))

    def test_scale_proven_by_levels_and_axes(self) -> None:
        self.assertEqual(self.section.status, "proven")
        self.assertEqual(self.section.mm_per_unit, 100.0)
        self.assertEqual(self.section.scale_basis, ("level_marks", "axes"))
        self.assertEqual([mark.value_m for mark in self.section.levels], [0.0, 1.5, 3.0])

    def test_flights_with_written_steps(self) -> None:
        first, second = self.section.flights
        for item in (first, second):
            self.assertEqual((item.treads, item.tread_mm, item.risers, item.riser_mm), (9, 270.0, 10, 150.0))
            self.assertEqual(item.verified, ("risers_written", "treads_written"))
        self.assertEqual((first.bottom_m, first.top_m, first.ascending), (0.0, 1.5, "+x"))
        self.assertEqual((second.bottom_m, second.top_m, second.ascending), (1.5, 3.0, "-x"))
        self.assertEqual(first.frame_range_mm, (1000.0, 3430.0))
        self.assertEqual(second.frame_range_mm, (3430.0, 1000.0))

    def test_marks_are_the_nearest_tb_texts(self) -> None:
        self.assertEqual([item.mark for item in self.section.flights], ["TB1", "TB2"])

    def test_landings_with_drawn_thickness(self) -> None:
        by_level = {landing.level_m: landing for landing in self.section.landings}
        self.assertEqual(by_level[1.5].thickness_mm, 100.0)
        self.assertEqual(by_level[1.5].frame_range_mm, (3430.0, 5000.0))
        self.assertEqual(by_level[3.0].thickness_mm, 100.0)

    def test_axes_not_in_the_frame_leave_it_unplaced(self) -> None:
        draw, _ = section("ST002", "09/09", labels=("7", "8"))
        other = read_stair_section(view_titled(draw.sheet(), "楼梯1结构布置图"), frame_axes=FRAME_X)
        self.assertEqual(other.status, "unplaced")
        self.assertIn("axes_not_in_frame", other.issues)
        self.assertIsNone(other.flights[0].frame_range_mm)


class DetailTests(unittest.TestCase):
    DETAILS = (("TB1", TREADS), ("TB2", TREADS - 1))

    @staticmethod
    def read(**kwargs):
        draw, made = section(**kwargs)
        views = split_sheet(draw.sheet()).views
        details = read_flight_details(views)
        target = next(view for view in views if view_title(view) == "楼梯1结构布置图")
        return details, read_stair_section(target, frame_axes=FRAME_X, details=details), made

    def test_details_give_each_mark_its_steps(self) -> None:
        details, _, made = self.read(details=self.DETAILS)
        self.assertEqual(sorted(details), ["TB1", "TB2"])
        self.assertEqual((details["TB1"].treads, details["TB1"].tread_mm, details["TB1"].risers, details["TB1"].riser_mm),
                         (9, 270.0, 10, 150.0))
        self.assertEqual((details["TB2"].treads, details["TB2"].risers), (8, 9))
        self.assertNotIn(made["tb1"], details["TB1"].handles)

    def test_written_mark_with_other_steps_is_an_issue(self) -> None:
        _, read, _ = self.read(details=self.DETAILS)
        first, second = read.flights
        self.assertEqual((first.mark, first.mark_basis), ("TB1", "label_on_flight"))
        self.assertNotIn("mark_detail_steps_differ", first.issues)
        self.assertEqual((second.mark, second.mark_basis), ("TB2", "label_on_flight"))
        self.assertIn("mark_detail_steps_differ", second.issues)
        self.assertEqual((second.treads, second.detail.treads), (9, 8))

    def test_nearby_mark_matching_its_detail_is_preferred(self) -> None:
        marks = {"TB1": (10.0, -7.0), "TB2": (36.0, 3.0)}
        _, plain, _ = self.read(marks=marks)
        self.assertEqual((plain.flights[0].mark, plain.flights[0].mark_basis), ("TB2", "nearest_label"))
        _, checked, _ = self.read(marks=marks, details=self.DETAILS)
        first = checked.flights[0]
        self.assertEqual((first.mark, first.mark_basis), ("TB1", "nearest_label_matching_detail"))
        self.assertIn("mark_not_written_on_flight", first.issues)
        self.assertNotIn("mark_detail_steps_differ", first.issues)

    def test_mark_detailed_twice_differently_is_left_out(self) -> None:
        details, read, _ = self.read(details=(("TB1", TREADS), ("TB1", TREADS - 1)))
        self.assertNotIn("TB1", details)
        self.assertIsNone(read.flights[0].detail)


class RegionTests(unittest.TestCase):
    def test_crossed_box_with_its_label(self) -> None:
        draw, made = stair_plan()
        view = view_titled(draw.sheet(), "标高3.000m处板配筋图")
        (region,) = read_stair_regions(view)
        self.assertEqual(region.number, "1")
        self.assertEqual(region.label_handle, made["label"])
        self.assertEqual(region.box, (OX + 5, OY + 5, OX + 55, OY + 30))
        self.assertEqual(set(region.diagonal_handles), set(made["diagonals"]))


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plan, _ = stair_plan()
        cls.section, cls.made = section()
        sheets = [cls.plan.sheet(), cls.section.sheet()]
        units = {(view.drawing_id, view.key): PROVEN for sheet in sheets for view in split_sheet(sheet).views}
        cls.skeleton = skeleton_from_sheets(sheets, units=units)
        cls.ctx = {"sheet_port": FakePort([cls.plan, cls.section]), "skeleton": cls.skeleton}
        cls.result = stair_cards.read(cls.ctx)

    def test_region_from_the_registered_plan(self) -> None:
        self.assertEqual(self.result.regions["1"]["box_mm"], [500.0, 500.0, 5500.0, 3000.0])

    def test_one_card_per_flight_and_landing(self) -> None:
        parts = sorted((card["part"], card.get("mark")) for card in self.result.instances)
        self.assertEqual(parts[:2], [("flight", "TB1"), ("flight", "TB2")])
        self.assertTrue(all(part == "landing" for part, _ in parts[2:]) and len(parts) >= 3)
        self.assertEqual({card["family"] for card in self.result.instances}, {"stair"})
        self.assertEqual({tuple(card["relations"]["part_of"]) for card in self.result.instances},
                         {(f"stair-assembly:{self.section.drawing_id}:1",)})
        self.assertEqual(len({card["component_id"] for card in self.result.instances}), len(self.result.instances))

    def test_flight_plan_and_vertical(self) -> None:
        first = next(card for card in self.result.instances if card.get("mark") == "TB1")
        self.assertEqual(first["plan"]["status"], "located")
        self.assertEqual(first["plan"]["along_range_mm"], [1000.0, 3430.0])
        self.assertEqual(first["plan"]["across_range_mm"], [500.0, 1750.0])
        self.assertEqual(first["plan_indicative"]["stairwell_across_mm"], [500.0, 3000.0])
        self.assertEqual(first["plan"]["side"], "unresolved")
        self.assertIn("flight_side_unresolved", first["issues"])
        self.assertEqual((first["vertical"]["bottom"]["value_m"], first["vertical"]["top"]["value_m"]), (0.0, 1.5))
        self.assertEqual(first["section_mm"]["risers"], 10)
        self.assertEqual(first["source"]["annotation_text"], "150x10=1500")

    def test_type_cards_per_mark(self) -> None:
        self.assertEqual(sorted(card["mark"] for card in self.result.types), ["TB1", "TB2"])

    def test_detail_check_on_cards(self) -> None:
        draw, _ = section("ST003", "07/09", details=DetailTests.DETAILS)
        sheets = [self.plan.sheet(), draw.sheet()]
        units = {(view.drawing_id, view.key): PROVEN for sheet in sheets for view in split_sheet(sheet).views}
        result = stair_cards.read({"sheet_port": FakePort([self.plan, draw]), "skeleton": skeleton_from_sheets(sheets, units=units)})
        flight = next(card for card in result.instances if card.get("mark") == "TB2")
        self.assertEqual((flight["source"]["mark_basis"], flight["source"]["detail"]["treads"]), ("label_on_flight", 8))
        self.assertIn("mark_detail_steps_differ", flight["issues"])
        by_mark = {card["mark"]: card for card in result.types}
        self.assertEqual(by_mark["TB2"]["instances_differing_from_detail"], 1)
        self.assertIn("instances_differ_from_detail", by_mark["TB2"]["issues"])
        self.assertEqual((by_mark["TB1"]["instances_differing_from_detail"], by_mark["TB1"]["issues"]), (0, []))

    def test_ctx_needs_the_sheet_port(self) -> None:
        with self.assertRaises(ValueError):
            stair_cards.read({})


if __name__ == "__main__":
    unittest.main()
