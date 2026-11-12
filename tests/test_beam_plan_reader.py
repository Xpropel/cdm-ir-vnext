"""Beam-plan reader (``readers.beam_plan``) and the scene3d beam cards (``scene3d.sources.beams``).

One synthetic beam plan drawn in paper units at 1:100 (1 unit = 100 mm), unit factor supplied as
proven: axes 1–3 (6 m bays) and A–B (5 m), 500 mm columns at every crossing, frame beams on every
axis and one secondary beam framing into the frame beams on A and B (their edges drawn broken
where it frames in). Marks are 集中标注 stacks with leaders; the plan also writes an in-situ section,
a span bottom level note, a leader that ends off every beam and a mark with more spans than drawn.
"""

from __future__ import annotations

import itertools
import unittest

from cdm_ir.disciplines.structure.extractors.readers.beam_plan import (
    STATUS_NO_LINE_WORK,
    STATUS_READ,
    STATUS_UNIT_UNRESOLVED,
    read_beam_plan,
)
from cdm_ir.disciplines.structure.extractors.readers.entities import build_sheet
from cdm_ir.disciplines.structure.extractors.readers.scale import STATUS_PROVEN, STATUS_UNRESOLVED, UnitFactor
from cdm_ir.disciplines.structure.extractors.readers.skeleton import skeleton_from_sheets
from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet
from cdm_ir.scene3d.sources import beams as beam_cards

PROVEN = UnitFactor(STATUS_PROVEN, 100.0, ("test",), (), None, None, None)
UNPROVEN = UnitFactor(STATUS_UNRESOLVED, None, (), ("no_scale_text",), None, None, None)
OX, OY = 150.0, 330.0  # axis 1 / axis A on the sheet
XS = {"1": 0.0, "2": 60.0, "3": 120.0}
YS = {"A": 0.0, "B": 50.0}
H = 3.0  # annotation text height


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
        """Plan text with its baseline-left (or centre) at plan (x, y)."""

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
        return build_sheet(self.drawing_id, self.rows, index=self.index(), formal_number=self.formal_number, title="测试梁图")


def beam_plan(
    title: str = "标高3.000m处梁配筋图", drawing_id: str = "BP001", formal_number: str = "05/09", *, kl2_leader: str = "straight",
    l1_edges: tuple[float, float] = (48.5, 48.5), l1_in_situ: bool = False,
) -> tuple[Draw, dict]:
    """``kl2_leader``: ``straight`` onto the beam, ``junction`` ending where L1 breaks B's edge,
    ``bracket`` drawn from a bracket beside a stack far from the beam, ``bracket_branch`` the same
    with a stray piece branching off the run. ``l1_edges``: where L1's two beam edges stop (B's
    face is at 48.5); the rest of the left edge is drawn on the axis layer. ``l1_in_situ``: a
    column of 原位标注 lines right of L1 whose last line, the section, is nearer to the beam on 2."""

    d = Draw(drawing_id, formal_number)
    made: dict = {}
    for label, x in XS.items():
        d.line(x, -10, x, 60, "AXIS")
        d.circle(x, 94, 4)
        d.text(label, x, 94, 4.4, "AXIS-DIM", centred=True)
        d.line(x, 90, x, 62, "AXIS-DIM")
    for label, y in YS.items():
        d.line(-10, y, 130, y, "AXIS")
        d.circle(-44, y, 4)
        d.text(label, -44, y, 4.4, "AXIS-DIM", centred=True)
        d.line(-40, y, -12, y, "AXIS-DIM")
    for x0, x1 in zip(XS.values(), list(XS.values())[1:]):
        d.text(f"{(x1 - x0) * 100:.0f}", (x0 + x1) / 2, -20, 3, "AXIS-DIM", centred=True)
    d.text("5000", -22, 25, 3, "AXIS-DIM", centred=True)
    for x, y in itertools.product(XS.values(), YS.values()):
        d.rect(x - 2.5, y - 2.5, x + 2.5, y + 2.5, "COLU", plan=True)

    # frame beams on A and B (300 wide); the edge facing the secondary beam is broken over x 29–31
    made["kl1_edges"] = [d.line(2.5, -1.5, 57.5, -1.5, "BEAM"), d.line(62.5, -1.5, 117.5, -1.5, "BEAM"),
                         d.line(2.5, 1.5, 29.0, 1.5, "BEAM"), d.line(31.0, 1.5, 57.5, 1.5, "BEAM"),
                         d.line(62.5, 1.5, 117.5, 1.5, "BEAM")]
    d.line(2.5, 48.5, 29.0, 48.5, "BEAM")
    d.line(31.0, 48.5, 57.5, 48.5, "BEAM")
    d.line(62.5, 48.5, 117.5, 48.5, "BEAM")
    d.line(2.5, 51.5, 57.5, 51.5, "BEAM")
    d.line(62.5, 51.5, 117.5, 51.5, "BEAM")
    # frame beams on 1 and 3 (300 wide) and on 2 (250 wide)
    for x, half in ((0.0, 1.5), (120.0, 1.5), (60.0, 1.25)):
        d.line(x - half, 2.5, x - half, 47.5, "BEAM")
        d.line(x + half, 2.5, x + half, 47.5, "BEAM")
    # secondary beam at x = 30 (200 wide) between the frame beams' faces
    made["l1_edges"] = [d.line(29.0, 1.5, 29.0, l1_edges[0], "BEAM"), d.line(31.0, 1.5, 31.0, l1_edges[1], "BEAM")]
    if l1_edges[0] < 48.5:
        d.line(29.0, l1_edges[0], 29.0, 48.5, "AXIS")

    # KL1 on A: stack with a level difference, leader down to the beam
    made["kl1"] = d.text("KL1(2) 300x600", 36.0, 12.0)
    d.text("Φ8@100/200(2)", 36.0, 8.0)
    made["kl1_level"] = d.text("(-0.050)", 36.0, 4.0)
    made["kl1_leader"] = d.line(35.5, 15.0, 35.5, 0.0, "BEAM-JZ-H")
    # KL2 on B: in-situ section over span 2, bottom level note under span 1
    kl2_x, kl2_y = {"straight": (36.0, 58.0), "junction": (32.0, 58.0)}.get(kl2_leader, (36.0, 75.0))
    made["kl2"] = d.text("KL2(2) 300x600", kl2_x, kl2_y)
    d.text("Φ8@100(2)", kl2_x, kl2_y - 4.0)
    if kl2_leader == "straight":
        made["kl2_leader"] = d.line(35.5, 61.0, 35.5, 50.0, "BEAM-JZ-H")
    elif kl2_leader == "junction":
        made["kl2_leader"] = d.line(30.0, 61.0, 30.0, 50.0, "BEAM-JZ-H")
    else:
        made["kl2_leader"] = d.line(35.0, 78.0, 35.0, 72.0, "BEAM-JZ-H")
        d.line(35.0, 72.0, 20.0, 72.0, "BEAM-JZ-H")
        d.line(20.0, 72.0, 20.0, 50.0, "BEAM-JZ-H")
        if kl2_leader == "bracket_branch":
            d.line(20.0, 72.0, 10.0, 72.0, "BEAM-JZ-H")
    made["kl2_insitu"] = d.text("300x700", 90.0, 54.0, centred=True)
    made["kl2_note"] = d.text("此跨梁底标高3.500", 8.0, 42.0)
    # KL3 on 2 (vertical text right of the beam; leader across to it)
    made["kl3"] = d.text("KL3(1) 250x500", 68.0, 10.0, rotation=90.0)
    d.text("Φ8@100(2)", 72.0, 10.0, rotation=90.0)
    made["kl3_leader"] = d.line(73.0, 9.5, 60.0, 9.5, "BEAM-JZ-H")
    # KL4 on 1 with its section, KL4 on 3 written with two spans and no section
    made["kl4"] = d.text("KL4(1) 300x600", 8.0, 20.0, rotation=90.0)
    made["kl4_leader"] = d.line(9.0, 19.5, 0.0, 19.5, "BEAM-JZ-H")
    made["kl4b"] = d.text("KL4(2)", 108.0, 20.0, rotation=90.0)
    made["kl4b_leader"] = d.line(109.0, 19.5, 120.0, 19.5, "BEAM-JZ-H")
    # L1 (vertical text right of the secondary beam)
    made["l1"] = d.text("L1(1) 200x400", 38.0, 20.0, rotation=90.0)
    made["l1_leader"] = d.line(39.0, 19.5, 30.0, 19.5, "BEAM-JZ-H")
    if l1_in_situ:
        for x, value in ((35.5, "2Φ18"), (40.5, "Φ8@150(2)"), (45.5, "G2Φ10"), (50.5, "200x450")):
            made["l1_in_situ"] = d.text(value, x, 3.0, rotation=90.0)
    # a mark whose leader ends in the middle of a bay
    made["stray"] = d.text("L9(1) 200x400", 82.0, 30.0)
    made["stray_leader"] = d.line(81.5, 33.0, 81.5, 22.0, "BEAM-JZ-H")

    made["title"] = d.text(title, 0.0, -50.0, 8.0)
    d.rect(OX - 2, OY - 54, OX + 8 * len(title) + 40, OY - 54 + 0.01, "图名底线")
    d.text("1:100", 8 * len(title) + 6, -50.0, 8.0)
    return d, made


def plan_view(sheet):
    views = [view for view in split_sheet(sheet).views if view.view_type == "beam_plan"]
    assert len(views) == 1, [(view.key, view.view_type) for view in split_sheet(sheet).views]
    return views[0]


def by_mark(plan, handle):
    return next(beam for beam in plan.beams if beam.mark_text.handle == handle)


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
        return ("test-beam-plan-port", self.token, drawing_id) if drawing_id in self.draws else None

    def drawing_info(self, drawing_id: str):
        return {"number": self.draws[drawing_id].formal_number, "title": "测试梁图"}

    def sheet_index(self, drawing_id: str):
        return self.draws[drawing_id].index()

    def iter_entity_rows(self, drawing_id: str):
        return iter(self.draws[drawing_id].rows)

    def sheet_context(self, drawing_id: str):
        return {}


class ReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.draw, cls.made = beam_plan()
        cls.view = plan_view(cls.draw.sheet())
        cls.plan = read_beam_plan(cls.view, unit=PROVEN)

    def test_reads_every_mark(self) -> None:
        self.assertEqual(self.plan.status, STATUS_READ)
        self.assertEqual(self.plan.mm_per_unit, 100.0)
        self.assertEqual(len(self.plan.marks), 7)
        self.assertEqual({beam.mark for beam in self.plan.beams}, {"KL1", "KL2", "KL3", "KL4", "L1", "L9"})

    def test_spans_end_at_column_faces(self) -> None:
        kl1 = by_mark(self.plan, self.made["kl1"])
        self.assertEqual(kl1.status, "resolved")
        self.assertEqual([round(span.length_mm) for span in kl1.spans], [5500, 5500])
        first, second = kl1.spans
        self.assertAlmostEqual(first.start[0], OX + 2.5)
        self.assertAlmostEqual(first.end[0], OX + 57.5)
        self.assertAlmostEqual(second.start[0], OX + 62.5)
        self.assertAlmostEqual(first.start[1], OY)
        self.assertEqual({(span.start_support.kind, span.end_support.kind) for span in kl1.spans}, {("column", "column")})
        self.assertEqual(first.drawn_width_mm, 300.0)

    def test_secondary_beam_spans_between_frame_beam_faces(self) -> None:
        l1 = by_mark(self.plan, self.made["l1"])
        self.assertEqual(l1.status, "resolved")
        (span,) = l1.spans
        self.assertAlmostEqual(span.start[1], OY + 1.5)
        self.assertAlmostEqual(span.end[1], OY + 48.5)
        self.assertEqual((span.start_support.kind, span.end_support.kind), ("beam", "beam"))
        self.assertTrue(set(span.start_support.handles) & set(self.made["kl1_edges"]))
        self.assertEqual(span.section_mm, (200, 400))
        self.assertEqual(span.drawn_width_mm, 200.0)

    def test_secondary_beam_framing_in_does_not_split_the_frame_beam(self) -> None:
        kl1 = by_mark(self.plan, self.made["kl1"])
        self.assertEqual(len(kl1.spans), 2)
        self.assertEqual(kl1.segmentation, "strong")

    def test_concentrated_level_difference(self) -> None:
        kl1 = by_mark(self.plan, self.made["kl1"])
        self.assertEqual(kl1.mark_text.level_diff_m, -0.05)
        self.assertEqual({span.level_diff_m for span in kl1.spans}, {-0.05})
        self.assertEqual({span.level_basis for span in kl1.spans}, {"concentrated"})
        self.assertEqual(kl1.mark_text.anchor_basis, "leader")
        self.assertEqual(kl1.mark_text.leader_handle, self.made["kl1_leader"])

    def test_in_situ_section_overrides_its_span_only(self) -> None:
        kl2 = by_mark(self.plan, self.made["kl2"])
        sections = [(span.section_mm, span.section_basis) for span in sorted(kl2.spans, key=lambda span: span.start[0])]
        self.assertEqual(sections, [((300, 600), "concentrated"), ((300, 700), "in_situ")])
        self.assertIn(self.made["kl2_insitu"], kl2.spans[1].section_handles + kl2.spans[0].section_handles)

    def test_span_level_note_is_kept_with_its_face(self) -> None:
        kl2 = by_mark(self.plan, self.made["kl2"])
        first, second = sorted(kl2.spans, key=lambda span: span.start[0])
        self.assertEqual((first.level_abs_m, first.level_abs_face), (3.5, "bottom"))
        self.assertEqual(first.level_abs_handles, (self.made["kl2_note"],))
        self.assertIsNone(second.level_abs_m)

    def test_rotated_marks_take_the_beam_their_leader_reaches(self) -> None:
        kl3 = by_mark(self.plan, self.made["kl3"])
        self.assertEqual(kl3.status, "resolved")
        (span,) = kl3.spans
        self.assertAlmostEqual(span.start[0], OX + 60.0)
        self.assertEqual(span.section_mm, (250, 500))
        self.assertEqual(span.drawn_width_mm, 250.0)

    def test_section_from_the_same_mark_and_fewer_spans_than_written(self) -> None:
        kl4b = by_mark(self.plan, self.made["kl4b"])
        self.assertEqual(kl4b.section_mm, (300, 600))
        self.assertEqual(kl4b.section_basis, "same_mark_on_view")
        self.assertEqual(kl4b.status, "partial")
        self.assertIn("fewer_spans_than_written", kl4b.reasons)
        self.assertEqual(len(kl4b.spans), 1)

    def test_leader_off_every_beam_is_unplaced_not_guessed(self) -> None:
        stray = by_mark(self.plan, self.made["stray"])
        self.assertEqual(stray.status, "unplaced")
        self.assertEqual(stray.spans, ())
        self.assertEqual(stray.reasons, ("leader_end_not_on_paired_beam_lines",))

    def test_without_a_proven_unit_nothing_is_read(self) -> None:
        plan = read_beam_plan(self.view, unit=UNPROVEN)
        self.assertEqual(plan.status, STATUS_UNIT_UNRESOLVED)
        self.assertEqual(plan.beams, ())

    def test_view_without_beam_lines(self) -> None:
        d = Draw("BP002", "06/09")
        d.rows = [row for row in self.draw.rows if row["layer_name"] != "BEAM"]
        plan = read_beam_plan(plan_view(d.sheet()), unit=PROVEN)
        self.assertEqual(plan.status, STATUS_NO_LINE_WORK)
        self.assertEqual(plan.beams, ())

    def test_row_order_does_not_change_the_reading(self) -> None:
        d = Draw("BP003", self.draw.formal_number)
        d.rows = list(reversed(self.draw.rows))
        other = read_beam_plan(plan_view(d.sheet()), unit=PROVEN)
        key = lambda beam: beam["key"]  # noqa: E731
        self.assertEqual(sorted(other.to_dict()["beams"], key=key), sorted(self.plan.to_dict()["beams"], key=key))


class DrawingFormTests(unittest.TestCase):
    @staticmethod
    def kl2(kl2_leader: str):
        draw, made = beam_plan(kl2_leader=kl2_leader)
        return by_mark(read_beam_plan(plan_view(draw.sheet()), unit=PROVEN), made["kl2"]), made

    @staticmethod
    def l1_span(l1_edges: tuple[float, float]):
        draw, made = beam_plan(l1_edges=l1_edges)
        (span,) = by_mark(read_beam_plan(plan_view(draw.sheet()), unit=PROVEN), made["l1"]).spans
        return span

    def test_line_runs_on_along_its_one_drawn_edge_to_the_face(self) -> None:
        span = self.l1_span((40.0, 48.5))
        self.assertAlmostEqual(span.end[1], OY + 48.5)
        self.assertEqual(span.end_support.kind, "beam")
        self.assertIn("one_edge_drawn", span.flags)

    def test_edge_stopping_short_of_any_face_does_not_run_on(self) -> None:
        span = self.l1_span((40.0, 45.0))
        self.assertAlmostEqual(span.end[1], OY + 40.0)
        self.assertEqual(span.end_support.kind, "free")
        self.assertNotIn("one_edge_drawn", span.flags)

    def test_in_situ_column_belongs_to_the_line_it_is_written_beside(self) -> None:
        draw, made = beam_plan(l1_in_situ=True)
        plan = read_beam_plan(plan_view(draw.sheet()), unit=PROVEN)
        (l1_span,) = by_mark(plan, made["l1"]).spans
        (kl3_span,) = by_mark(plan, made["kl3"]).spans
        self.assertEqual((l1_span.section_mm, l1_span.section_basis), ((200, 450), "in_situ"))
        self.assertEqual(l1_span.section_handles, (made["l1_in_situ"],))
        self.assertEqual((kl3_span.section_mm, kl3_span.section_basis), ((250, 500), "concentrated"))

    def test_short_drafting_gap_to_the_face_is_closed(self) -> None:
        span = self.l1_span((47.5, 47.5))
        self.assertAlmostEqual(span.end[1], OY + 48.5)
        self.assertEqual(span.end_support.kind, "beam")
        self.assertIn("end_gap_closed", span.flags)

    def test_wider_gap_stays_a_free_end(self) -> None:
        span = self.l1_span((46.5, 46.5))
        self.assertAlmostEqual(span.end[1], OY + 46.5)
        self.assertEqual(span.end_support.kind, "free")
        self.assertEqual(span.flags, ())

    def test_leader_ending_where_a_framing_beam_breaks_the_edge(self) -> None:
        kl2, made = self.kl2("junction")
        self.assertEqual(kl2.status, "resolved")
        self.assertEqual((kl2.mark_text.anchor_basis, kl2.mark_text.leader_handle), ("leader", made["kl2_leader"]))
        self.assertEqual([round(span.length_mm) for span in kl2.spans], [5500, 5500])
        self.assertAlmostEqual(kl2.spans[0].start[1], OY + 50.0)

    def test_leader_run_from_a_bracket(self) -> None:
        kl2, made = self.kl2("bracket")
        self.assertEqual(kl2.status, "resolved")
        self.assertEqual((kl2.mark_text.anchor_basis, kl2.mark_text.leader_handle), ("leader", made["kl2_leader"]))
        self.assertAlmostEqual(kl2.mark_text.anchor[0], OX + 20.0)
        self.assertEqual([round(span.length_mm) for span in kl2.spans], [5500, 5500])

    def test_branching_bracket_run_is_not_followed(self) -> None:
        kl2, _ = self.kl2("bracket_branch")
        self.assertEqual(kl2.status, "unplaced")
        self.assertEqual(kl2.reasons, ("no_leader_or_adjacent_beam",))


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.draw, cls.made = beam_plan()
        sheet = cls.draw.sheet()
        cls.view = plan_view(sheet)
        cls.skeleton = skeleton_from_sheets([sheet], units={(view.drawing_id, view.key): PROVEN for view in split_sheet(sheet).views})
        cls.port = FakePort([cls.draw])
        cls.result = beam_cards.read({"sheet_port": cls.port, "skeleton": cls.skeleton})

    def card(self, handle, index=0):
        return next(card for card in self.result.instances
                    if card["source"]["mark_handle"] == handle and card["span"]["index"] == index)

    def test_view_is_registered(self) -> None:
        registration = self.skeleton.registration(self.draw.drawing_id, self.view.key)
        self.assertTrue(registration.registered, registration.status)
        self.assertEqual(registration.level.ends[0].value_m, 3.0)

    def test_one_card_per_span_with_unique_ids(self) -> None:
        cards = self.result.instances
        self.assertEqual(len(cards), sum(max(1, len(beam.spans)) for beam in read_beam_plan(self.view, unit=PROVEN).beams))
        self.assertEqual(len({card["component_id"] for card in cards}), len(cards))
        self.assertEqual({card["family"] for card in cards}, {"beam"})
        self.assertEqual(list(beam_cards.read({"sheet_port": self.port, "skeleton": self.skeleton}).instances), list(cards))

    def test_plan_in_frame_millimetres(self) -> None:
        card = self.card(self.made["kl1"], 0)
        self.assertEqual(card["plan"]["status"], "located")
        self.assertEqual(card["plan"]["frame_id"], "main")
        self.assertEqual(card["plan"]["start_mm"], [250.0, 0.0])
        self.assertEqual(card["plan"]["end_mm"], [5750.0, 0.0])
        self.assertEqual(card["plan"]["width_mm"], 300)
        self.assertEqual(card["plan"]["anchor"]["y_label"], "A")

    def test_top_is_view_level_plus_difference(self) -> None:
        vertical = self.card(self.made["kl1"], 0)["vertical"]
        self.assertEqual(vertical["status"], "resolved")
        self.assertEqual(vertical["top"]["value_m"], 2.95)
        self.assertEqual(vertical["top"]["offset_mm"], -50)
        self.assertEqual(vertical["bottom"]["value_m"], 2.35)

    def test_span_bottom_note_sets_the_top(self) -> None:
        kl2 = sorted((card for card in self.result.instances if card["source"]["mark_handle"] == self.made["kl2"]),
                     key=lambda card: card["plan"]["start_mm"][0])
        self.assertEqual(kl2[0]["vertical"]["top"]["value_m"], 4.1)
        self.assertEqual(kl2[0]["vertical"]["top"]["offset_basis"], "span_note_bottom")
        self.assertEqual(kl2[0]["vertical"]["bottom"]["value_m"], 3.5)
        self.assertEqual(kl2[1]["vertical"]["top"]["value_m"], 3.0)
        self.assertEqual(kl2[1]["section_mm"], [300, 700])
        self.assertEqual(kl2[1]["vertical"]["bottom"]["value_m"], 2.3)

    def test_secondary_beam_relations(self) -> None:
        card = self.card(self.made["l1"])
        supports = {entry["end"]: entry for entry in card["relations"]["supported_by"]}
        self.assertEqual({supports["start"]["kind"], supports["end"]["kind"]}, {"beam"})
        kl1_ids = {c["component_id"] for c in self.result.instances if c["source"]["mark_handle"] == self.made["kl1"]}
        self.assertTrue(set(card["relations"]["frames_into"]) & kl1_ids)

    def test_unplaced_mark_keeps_its_reason(self) -> None:
        (card,) = [c for c in self.result.instances if c["source"]["mark_handle"] == self.made["stray"]]
        self.assertEqual(card["plan"]["status"], "unresolved")
        self.assertEqual(card["plan"]["reason"], "leader_end_not_on_paired_beam_lines")
        self.assertEqual(card["status"], "unplaced")

    def test_type_cards_per_mark(self) -> None:
        types = {card["mark"]: card for card in self.result.types}
        self.assertEqual(types["KL4"]["section"], {"b_mm": 300, "h_mm": 600})
        self.assertEqual(types["KL4"]["instances"], 2)
        self.assertEqual(self.card(self.made["kl4"])["type_id"], types["KL4"]["type_id"])

    def test_view_rows_count_marks(self) -> None:
        (row,) = self.result.views
        self.assertEqual(row["marks"], 7)
        self.assertEqual(row["marks_with_geometry"], 6)
        self.assertEqual(row["marks_located"], 6)

    def test_unnumbered_title_level_stays_unresolved_without_the_vertical_system(self) -> None:
        draw, made = beam_plan(title="屋面梁配筋图", drawing_id="BP009", formal_number="09/09")
        sheet = draw.sheet()
        skeleton = skeleton_from_sheets([sheet], units={(view.drawing_id, view.key): PROVEN for view in split_sheet(sheet).views})
        port = FakePort([draw])
        cards = beam_cards.read({"sheet_port": port, "skeleton": skeleton}).instances
        kl1 = next(card for card in cards if card["source"]["mark_handle"] == made["kl1"])
        self.assertEqual(kl1["vertical"]["status"], "unresolved")
        self.assertIn("beam_top_unresolved", kl1["issues"])
        level_id = skeleton.registration(draw.drawing_id, plan_view(sheet).key).level.ends[0].level_id
        if level_id is not None:
            cards = beam_cards.read({"sheet_port": port, "skeleton": skeleton, "level_value": lambda _: 9.0}).instances
            kl1 = next(card for card in cards if card["source"]["mark_handle"] == made["kl1"])
            self.assertEqual(kl1["vertical"]["top"]["value_m"], 8.95)

    def test_ctx_needs_the_sheet_port(self) -> None:
        with self.assertRaises(ValueError):
            beam_cards.read({})


if __name__ == "__main__":
    unittest.main()
