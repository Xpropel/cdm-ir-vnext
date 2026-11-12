"""Post-pour strips (``readers.post_pour_strip``) and their cards (``scene3d.sources.post_pour_strips``).

A synthetic slab plan at 1:100 (1 unit = 100 mm): axes 1–3 (6 m) and A–B (5 m), 300 mm edge beams
on every axis. One strip 800 wide at 4 m right of axis 1 is drawn only by its end marks (two
parallel pieces across each edge beam), each end labelled 后浇带 with a leader into the band; a
dimension writes 800 across the lower end. The plan's note gives the slab top and thickness.
"""

from __future__ import annotations

import itertools
import unittest

from cdm_ir.disciplines.structure.extractors.readers.entities import build_sheet
from cdm_ir.disciplines.structure.extractors.readers.post_pour_strip import (
    STATUS_NOTHING,
    STATUS_READ,
    STATUS_UNIT_UNRESOLVED,
    read_post_pour_strips,
)
from cdm_ir.disciplines.structure.extractors.readers.scale import STATUS_PROVEN, STATUS_UNRESOLVED, UnitFactor
from cdm_ir.disciplines.structure.extractors.readers.skeleton import skeleton_from_sheets
from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet
from cdm_ir.scene3d.sources import post_pour_strips as strip_cards

PROVEN = UnitFactor(STATUS_PROVEN, 100.0, ("test",), (), None, None, None)
UNPROVEN = UnitFactor(STATUS_UNRESOLVED, None, (), ("no_scale_text",), None, None, None)
OX, OY = 150.0, 330.0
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

    def dimension(self, x0, x1, y, value) -> str:
        x0, x1, y = x0 + OX, x1 + OX, y + OY
        dimension = {"subtype": "linear", "measurement": x1 - x0, "dimension_text": value,
                     "definition_points": {"def_pt": [x1, y], "xline1_pt": [x0, y + 2], "xline2_pt": [x1, y + 2]}}
        return self._add("DIMENSION_LINEAR", "dimension", "DIM", (x0, y - 1, x1, y + 2), dimension=dimension)

    def index(self) -> dict:
        return {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": f"fixture-{self.drawing_id}"}

    def sheet(self):
        return build_sheet(self.drawing_id, self.rows, index=self.index(), formal_number=self.formal_number, title="测试板图")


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
        return ("test-post-pour-strip-port", self.token, drawing_id) if drawing_id in self.draws else None

    def drawing_info(self, drawing_id: str):
        return {"number": self.draws[drawing_id].formal_number, "title": "测试板图"}

    def sheet_index(self, drawing_id: str):
        return self.draws[drawing_id].index()

    def iter_entity_rows(self, drawing_id: str):
        return iter(self.draws[drawing_id].rows)

    def sheet_context(self, drawing_id: str):
        return {}


def slab_plan(drawing_id: str = "SL001", formal_number: str = "06/09", *, labels: bool = True) -> tuple[Draw, dict]:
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
    for x, y in itertools.product(XS.values(), YS.values()):
        d.rect(x - 2.5, y - 2.5, x + 2.5, y + 2.5, "COLU", plan=True)
    for y in YS.values():
        for side in (-1.5, 1.5):
            d.line(2.5, y + side, 57.5, y + side, "BEAM")
            d.line(62.5, y + side, 117.5, y + side, "BEAM")
    for x in XS.values():
        for side in (-1.5, 1.5):
            d.line(x + side, 2.5, x + side, 47.5, "BEAM")

    made["low_end"] = (d.line(36, -6, 36, 10), d.line(44, -6, 44, 10))
    made["high_end"] = (d.line(36, 40, 36, 56), d.line(44, 40, 44, 56))
    made["width"] = d.dimension(36, 44, -10, "800")
    if labels:
        made["low_label"] = d.text("后浇带", 48, -16)
        made["low_leader"] = d.line(47.5, -15.5, 40, 3)
        made["high_label"] = d.text("后浇带", 48, 62)
        made["high_leader"] = d.line(47.5, 62.5, 40, 46)
    d.text("说明:", 0, -42, 3, "SM")
    made["note"] = d.text("1. 结构标高:现浇板面结构标高4.150;平面图中未特殊注明的现浇板厚均为120", 0, -47, 3, "SM")

    title = "标高4.150m处现浇板配筋图"
    made["title"] = d.text(title, 0.0, -66.0, 8.0)
    d.rect(OX - 2, OY - 70, OX + 8 * len(title) + 40, OY - 70 + 0.01, "图名底线")
    d.text("1:100", 8 * len(title) + 6, -66.0, 8.0)
    return d, made


def plan_view(sheet):
    views = [view for view in split_sheet(sheet).views if view.view_type == "slab_plan"]
    assert len(views) == 1, [(view.key, view.view_type) for view in split_sheet(sheet).views]
    return views[0]


class ReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.draw, cls.made = slab_plan()
        cls.view = plan_view(cls.draw.sheet())
        cls.plan = read_post_pour_strips(cls.view, unit=PROVEN)

    def test_two_labelled_ends_make_one_strip(self) -> None:
        self.assertEqual(self.plan.status, STATUS_READ)
        (strip,) = self.plan.strips
        self.assertEqual(strip.extent_basis, "ends_paired")
        self.assertEqual(strip.orientation, "y")
        self.assertEqual(strip.issues, ())
        self.assertEqual({label.status for label in self.plan.labels}, {"read"})

    def test_width_from_the_end_marks_and_the_dimension(self) -> None:
        (strip,) = self.plan.strips
        self.assertEqual(strip.width_mm, 800.0)
        self.assertEqual(strip.width_basis, "dimension")
        self.assertAlmostEqual(strip.start[0], OX + 40.0)
        self.assertAlmostEqual(strip.end[0], OX + 40.0)
        low = next(end for end in strip.ends if end.label_handle == self.made["low_label"])
        self.assertEqual(set(low.edge_handles), set(self.made["low_end"]))
        self.assertEqual(low.width_handles, (self.made["width"],))

    def test_strip_stops_at_the_outer_faces_of_the_edge_beams(self) -> None:
        (strip,) = self.plan.strips
        self.assertAlmostEqual(strip.along[0], OY - 1.5)
        self.assertAlmostEqual(strip.along[1], OY + 51.5)
        self.assertEqual(strip.length_mm, 5300.0)

    def test_lone_end_is_flagged_not_extended(self) -> None:
        d, made = slab_plan("SL002", "07/09", labels=False)
        d.text("后浇带", 48, -16)
        d.line(47.5, -15.5, 40, 3)
        (strip,) = read_post_pour_strips(plan_view(d.sheet()), unit=PROVEN).strips
        self.assertEqual(strip.extent_basis, "single_end")
        self.assertIn("single_end", strip.issues)
        self.assertLess(strip.length_mm, 2000.0)

    def test_no_label_no_strip(self) -> None:
        d, _ = slab_plan("SL003", "08/09", labels=False)
        plan = read_post_pour_strips(plan_view(d.sheet()), unit=PROVEN)
        self.assertEqual((plan.status, plan.strips), (STATUS_NOTHING, ()))

    def test_without_a_proven_unit_only_labels(self) -> None:
        plan = read_post_pour_strips(self.view, unit=UNPROVEN)
        self.assertEqual(plan.status, STATUS_UNIT_UNRESOLVED)
        self.assertEqual(plan.strips, ())
        self.assertEqual(len(plan.labels), 2)


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.draw, cls.made = slab_plan()
        sheet = cls.draw.sheet()
        cls.skeleton = skeleton_from_sheets([sheet], units={(view.drawing_id, view.key): PROVEN for view in split_sheet(sheet).views})
        cls.ctx = {"sheet_port": FakePort([cls.draw]), "skeleton": cls.skeleton}
        cls.result = strip_cards.read(cls.ctx)

    def test_card_in_frame_millimetres(self) -> None:
        (card,) = self.result.instances
        self.assertEqual(card["family"], "post_pour_strip")
        self.assertEqual(card["plan"]["status"], "located")
        self.assertEqual(card["plan"]["start_mm"], [4000.0, -150.0])
        self.assertEqual(card["plan"]["end_mm"], [4000.0, 5150.0])
        self.assertEqual(card["plan"]["width_mm"], 800.0)
        self.assertEqual(card["section_mm"]["width"], 800.0)

    def test_vertical_from_the_host_slab(self) -> None:
        (card,) = self.result.instances
        vertical = card["vertical"]
        self.assertEqual(vertical["top"]["value_m"], 4.15)
        self.assertEqual(vertical["thickness_mm"], 120.0)
        self.assertEqual(vertical["bottom"]["value_m"], 4.03)
        (host,) = card["relations"]["part_of"]
        self.assertTrue(host.startswith("floor:"), host)

    def test_one_type_per_width(self) -> None:
        (kind,) = self.result.types
        self.assertEqual(card_type := kind["type_id"], self.result.instances[0]["type_id"])
        self.assertTrue(card_type.endswith(":800"))

    def test_ctx_needs_the_sheet_port(self) -> None:
        with self.assertRaises(ValueError):
            strip_cards.read({})


if __name__ == "__main__":
    unittest.main()
