from __future__ import annotations

import gc
import itertools
import json
import math
import tempfile
import time
import unittest
import weakref
from pathlib import Path
from unittest import mock

from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort, NullSheetEntityPort, SheetDataError
from cdm_ir.disciplines.structure.extractors.readers import (
    NOTE_HEADER_RE,
    NOTE_ITEM_RE,
    STATUS_PROVEN,
    STATUS_UNRESOLVED,
    Sheet,
    SheetCorrupt,
    SheetNotFound,
    ViewTitle,
    axis_dimension_checks,
    box_contains,
    build_sheet,
    clear_sheet_cache,
    detail_unit_factor,
    find_marks,
    grid_congruence,
    handle_key,
    load_sheet,
    mark_key,
    normalize_text,
    parse_level,
    parse_level_range,
    parse_mark,
    project_unit_factor,
    project_unit_factors,
    same_mark,
    split_sheet,
    split_subviews,
    strip_mtext,
    unit_factor,
)
from cdm_ir.disciplines.structure.extractors.readers import subviews as subviews_module
from cdm_ir.disciplines.structure.extractors.readers.column_plan import parse_bars, parse_stirrup
from cdm_ir.disciplines.structure.extractors.readers.entities import SHEET_CACHE_LIMIT, grade_fields, grade_letters, rebar_grade
from cdm_ir.disciplines.structure.extractors.readers.subviews import AXIS_LABEL_RE


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
REAL_SHEETS = REAL_OUTPUTS / "presenter-view" / "sheets"

FRAME_INDEX = {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": "fixture-1"}


class Rows:
    """Presenter-view rows for a synthetic A0 sheet drawn at 1:1 paper units (1 unit = 1 paper mm)."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self._next = 0x100

    def _add(self, dxf: str, kind: str, layer: str, bbox, **extra) -> str:
        handle = f"{self._next:X}"
        self._next += 1
        row = {
            "handle": handle,
            "occurrence_id": f"occurrence:1F/{handle}",
            "dxf": dxf,
            "graphic_kind": kind,
            "layer_name": layer,
            "bbox": [float(value) for value in bbox],
            "nested": False,
        }
        row.update(extra)
        self.rows.append(row)
        return handle

    def line(self, x0, y0, x1, y1, layer="0") -> str:
        bbox = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        return self._add("LINE", "segment", layer, bbox, geometry={"start": [x0, y0], "end": [x1, y1]})

    def polyline(self, points, layer="0", *, closed=False) -> str:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        geometry = {"points": [list(p) for p in points], "closed": closed, "bulges": [0.0] * len(points)}
        return self._add("LWPOLYLINE", "polyline", layer, (min(xs), min(ys), max(xs), max(ys)), geometry=geometry)

    def rect(self, x0, y0, x1, y1, layer="0") -> str:
        return self.polyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer, closed=True)

    def circle(self, cx, cy, r, layer="AXIS-DIM") -> str:
        return self._add("CIRCLE", "circle", layer, (cx - r, cy - r, cx + r, cy + r), geometry={"center": [cx, cy], "radius": r})

    def tick(self, x, y, layer="AXIS-DIM") -> str:
        return self._add("INSERT", "insert", layer, (x - 0.5, y - 0.5, x + 0.5, y + 0.5), block_name="_ArchTick")

    def text(self, value, x, y, height, layer="0", *, horiz=0, vert=0, rotation=0.0, dxf="TEXT", bbox=None) -> str:
        label = {"text": value, "origin": [x, y], "horiz": horiz, "vert": vert, "rotation": rotation, "height": height}
        box = bbox or (x, y, x + height * len(value), y + height)
        return self._add(dxf, "text", layer, box, text={"content": value, "height": height}, draw_ops=[{"op": "label", "label": label}])

    def native_dimension(self, x0, x1, y, value) -> str:
        dimension = {
            "subtype": "linear",
            "measurement": x1 - x0,
            "dimension_text": value,
            "definition_points": {"def_pt": [x1, y], "xline1_pt": [x0, y - 4], "xline2_pt": [x1, y - 4]},
        }
        return self._add("DIMENSION_LINEAR", "dimension", "AXIS-DIM", (x0, y - 4, x1, y + 2), dimension=dimension)

    def frame(self) -> None:
        self.rect(0, 0, 1189, 841, "PUB_TITLE")
        self.rect(25, 10, 1179, 831, "PUB_TITLE")
        for y0, y1 in ((10, 226), (231, 731), (731, 831)):
            self.rect(1101, y0, 1179, y1, "图框")
        self.text("测试结构平面图", 1110, 100, 5, "图框")


def add_plan(
    rows: Rows,
    ox: float,
    *,
    secondary_beam: bool = True,
    native: bool = False,
    dimensions: bool = True,
    labels: tuple[str, str] = ("123", "AB"),
    bay: float = 60.0,
    values: tuple[str, ...] | None = None,
    chains: tuple[str, ...] = ("top", "bottom", "left"),
    native_value: str = "6000",
) -> dict:
    """A plan whose axes ``labels`` (vertical, horizontal) are ``bay`` units apart (6000 mm bays at 1:100 by
    default), with bubbles and PKPM-style exploded dimension chains. ``values`` replaces the chain texts in
    drawing order: top chain, bottom chain, then the left chain."""

    xs = [ox + 200 + bay * position for position in range(len(labels[0]))]
    ys = [300 + bay * position for position in range(len(labels[1]))]
    bottom, top = ys[0], ys[-1]
    texts = iter(values or ())
    default = f"{bay * 100:.0f}"
    made: dict = {"bay_texts": [], "secondary_texts": []}
    for x in xs:
        rows.line(x, bottom - 10, x, top + 10, "AXIS")
        rows.line(x, bottom, x, top, "BEAM")
    for y in ys:
        rows.line(ox + 190, y, xs[-1] + 10, y, "AXIS")
    for x, label in zip(xs, labels[0]):
        rows.circle(x, top + 44, 4)
        rows.text(label, x, top + 44, 4.4, "AXIS-DIM", horiz=1, vert=2)
        rows.line(x, top + 40, x, top + 12, "AXIS-DIM")
    for y, label in zip(ys, labels[1]):
        rows.circle(ox + 156, y, 4)
        rows.text(label, ox + 156, y, 4.4, "AXIS-DIM", horiz=1, vert=2)
        rows.line(ox + 160, y, ox + 188, y, "AXIS-DIM")
    if dimensions:
        for name, cy in (("top", top + 32), ("bottom", bottom - 18)):
            if name not in chains:
                continue
            for x0, x1 in zip(xs, xs[1:]):
                rows.line(x0 - 1, cy, x1 + 1, cy, "AXIS-DIM")
                value = next(texts, default)
                made["bay_texts"].append(rows.text(value, (x0 + x1) / 2, cy + 2.5, 3, "AXIS-DIM", horiz=1, vert=2))
            for x in xs:
                rows.tick(x, cy)
                if name == "bottom":
                    rows.line(x, bottom - 17, x, bottom - 11, "AXIS-DIM")
        if "left" in chains:
            vx = ox + 176
            rows.line(vx, bottom - 1, vx, top + 1, "AXIS-DIM")
            for y in ys:
                rows.tick(vx, y)
            for y0, y1 in zip(ys, ys[1:]):
                middle = (y0 + y1) / 2
                made["bay_texts"].append(rows.text(
                    next(texts, default), vx - 2.5, middle, 3, "AXIS-DIM", horiz=1, vert=2, rotation=90.0,
                    bbox=(vx - 4, middle - 3.6, vx - 1, middle + 3.6),
                ))
    if secondary_beam:
        sx, cy = xs[0] + bay / 2, top + 16
        rows.line(sx, bottom, sx, top, "BEAM")
        rows.line(xs[0] - 1, cy, sx + 1, cy, "AXIS-DIM")
        rows.line(sx - 1, cy, xs[1] + 1, cy, "AXIS-DIM")
        for x in (xs[0], sx, xs[1]):
            rows.tick(x, cy)
        half = f"{bay * 50:.0f}"
        made["secondary_texts"].append(rows.text(half, (xs[0] + sx) / 2, cy + 2.5, 3, "AXIS-DIM", horiz=1, vert=2))
        made["secondary_texts"].append(rows.text(half, (sx + xs[1]) / 2, cy + 2.5, 3, "AXIS-DIM", horiz=1, vert=2))
    if native:
        made["native"] = rows.native_dimension(xs[0], xs[1], top + 54, native_value)
    return made


def plan_rows(drawing_id: str, *, scale: str | None = "1:100", frame_bbox=(0.0, 0.0, 1189.0, 841.0), **plan) -> tuple[list[dict], dict, dict]:
    """One titled slab plan per sheet (``plan`` goes to :func:`add_plan`); returns rows, handles and index.json."""

    rows = Rows()
    rows.frame()
    made = add_plan(rows, 0, **plan)
    made["title"] = rows.text("标高4.150m处现浇板配筋图", 200, 240, 8)
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    if scale:
        made["scale"] = rows.text(scale, 318, 240, 8)
    index = {"frame_bbox": list(frame_bbox), "artifact_fingerprint": f"fixture-{drawing_id}"}
    return rows.rows, made, index


def plan_view(drawing_id: str, *, formal_number: str = "01/09", **options):
    rows, made, index = plan_rows(drawing_id, **options)
    sheet = build_sheet(drawing_id, rows, index=index, formal_number=formal_number, title="测试")
    views = split_subviews(sheet)
    assert len(views) == 1, views
    return views[0], made


def two_plan_rows(*, scale_one: str | None = "1:100", dimensions_one: bool = True) -> tuple[list[dict], dict]:
    """Slab plan on the left (title, same-line scale, notes, a leader label), column plan on the right
    (two-line title, scale under the underline's right end)."""

    rows = Rows()
    rows.frame()
    made = {"one": add_plan(rows, 0, dimensions=dimensions_one), "two": add_plan(rows, 400, native=True)}
    made["title_one"] = rows.text("标高4.150m处现浇板配筋图", 200, 240, 8)
    made["underline_one"] = rows.polyline([(198, 236), (335, 236)], "图名底线")
    if scale_one:
        made["scale_one"] = rows.text(scale_one, 318, 240, 8)
    made["notes"] = [
        rows.text("说明:", 200, 222, 4.5, "SM"),
        rows.text("1.现浇板厚均为120", 200, 214, 4.5, "SM"),
        rows.text("2.未注明的板面标高同楼层标高", 200, 206, 4.5, "SM"),
    ]
    made["leader_label"] = rows.text("洞口大样", 240, 320, 8)
    rows.line(239, 318, 280, 318)
    rows.line(280, 318, 290, 308)
    made["title_two_upper"] = rows.text("楼电梯屋面(标高26.20m)", 612, 258.7, 8)
    made["title_two_lower"] = rows.text("至楼电梯屋面(标高31.60m)柱平面定位图", 610, 240, 8)
    made["underline_two"] = rows.polyline([(582, 233.5), (836, 233.5)], "图名底线")
    made["scale_two"] = rows.text("1:100", 802, 222.8, 8)
    return rows.rows, made


def schedule_rows(*, bad_cell: bool = False, dimensions: bool = True) -> tuple[list[dict], dict]:
    """Column schedule: four 700x700 section details drawn at 1:25 (28 x 28 units)."""

    rows = Rows()
    rows.frame()
    rows.rect(100, 380, 700, 470, "TAB")
    made: dict = {"outlines": [], "sections": []}
    for position in range(4):
        x = 150 + 130 * position
        width = 30 if bad_cell and position == 3 else 28
        made["outlines"].append(rows.rect(x, 400, x + width, 428, "COLU-DE"))
        made["sections"].append(rows.text("700x700", x + 32, 430, 3.5, "COLU-TEXT"))
        if not dimensions:
            continue
        rows.line(x, 433, x + width, 433, "COLU-DE-DIM")
        rows.tick(x, 433, "COLU-DE-DIM")
        rows.tick(x + width, 433, "COLU-DE-DIM")
        rows.text("700", x + width / 2, 435.5, 2.5, "COLU-DE-DIM", horiz=1, vert=2)
    made["title"] = rows.text("框架柱配筋表1", 300, 350, 8, "PUB_TEXT")
    rows.line(295, 346, 420, 346)
    return rows.rows, made


def titled_parts_rows() -> tuple[list[dict], dict]:
    """A plan and parts titled in plain 5-unit text (text unit 3: title-sized, not large): a detail, a table
    titled on its top edge with an untitled drawing above it, and an untitled drawing beside the detail that
    is bigger than it. Same-sized look-alikes: a leader label, a header cell and a table-text caption."""

    rows = Rows()
    rows.frame()
    add_plan(rows, 0)
    made: dict = {"plan_title": rows.text("标高4.150m处现浇板配筋图", 200, 240, 8)}
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    rows.text("1:100", 318, 240, 8)
    made["leader_label"] = rows.text("洞口大样", 215, 330, 5)
    rows.line(214, 328, 250, 328)
    rows.line(250, 328, 258, 322)
    made["caption"] = rows.text("梁配筋补充表", 265, 335, 5, "TAB-TEXT")
    made["detail"] = [rows.rect(600, 320, 680, 380), rows.line(600, 320, 680, 380), rows.line(600, 380, 680, 320)]
    made["detail"] += [rows.text(value, 605 + 18 * position, 370, 3) for position, value in enumerate(("300", "200", "150", "100"))]
    made["detail_title"] = rows.text("节点A大样", 610, 300, 5)
    made["beside"] = [rows.line(700, 330, 700, 380)] + [rows.line(700, 330 + 2.5 * step, 760, 330 + 2.5 * step) for step in range(20)]
    made["table"] = [rows.line(850, y, 1000, y) for y in (600, 620, 640, 660, 670)]
    for x in (850, 900, 950, 1000):
        made["table"] += [rows.line(x, 600, x, 660), rows.line(x, 660, x, 670)]
    made["header_cell"] = rows.text("节点详图", 852, 662, 5)
    made["cells"] = [rows.text(value, 902 + 50 * position, 645, 3) for position, value in enumerate(("GL1", "2"))]
    made["table_title"] = rows.text("材料表", 905, 672, 5)
    made["above_table"] = [rows.rect(860, 730, 990, 800), rows.line(870, 740, 980, 790)]
    return rows.rows, made


def synthetic_sheet(rows: list[dict], drawing_id: str = "ABC12"):
    return build_sheet(drawing_id, rows, index=FRAME_INDEX, formal_number="01/02", title="测试结构平面图")


class TextNormalisationTests(unittest.TestCase):
    def test_rebar_glyph_spellings_become_one_token(self) -> None:
        for raw, source in (("%%13212@200", "percent_code"), ("\x8412@200", "control_char"), ("\ue53212@200", "private_use")):
            with self.subTest(raw=raw):
                norm = normalize_text(raw)
                self.assertEqual(norm.value, "%%13212@200")
                self.assertEqual([(symbol.token, symbol.code, symbol.source) for symbol in norm.symbols], [("%%132", 132, source)])
                self.assertTrue(norm.symbols[0].is_rebar_grade)
                self.assertEqual(norm.raw, raw)

    def test_rebar_codes_are_not_translated_to_grades(self) -> None:
        norm = normalize_text("8%%13925")
        self.assertEqual(norm.value, "8%%13925")
        self.assertNotIn("HRB", norm.value)

    def test_a_spec_is_read_from_the_written_grade_code_its_drawn_content_lost(self) -> None:
        rows = Rows()
        drawn = {}
        for name, written, content in (
            ("grade", "%%13218@100", "φ18@100"),
            ("byte", "\x8325@150", "\x8325@150"),
            ("unnamed", "4%%13922", "4%%13922"),
            ("diameter", "%%C8@200", "φ8@200"),
            ("plain", "φ10@200", "φ10@200"),
        ):
            drawn[name] = rows.text(written, 100, 100 + 10 * len(drawn), 3)
            rows.rows[-1]["text"]["content"] = content
        sheet = synthetic_sheet(rows.rows, "GRADE1")
        read = {name: sheet.entity(handle).text for name, handle in drawn.items()}
        self.assertEqual((read["grade"].raw, read["grade"].value, read["grade"].written), ("φ18@100", "φ18@100", "%%13218@100"))
        self.assertEqual(read["grade"].spec, ("%%13218@100", "%%13218@100"))
        self.assertEqual(read["byte"].spec, ("\x8325@150", "%%13125@150"))
        self.assertEqual(read["unnamed"].spec, ("4%%13922", "4%%13922"))
        self.assertEqual([read[name].written for name in ("byte", "unnamed", "diameter", "plain")], [None] * 4)
        self.assertEqual(read["diameter"].spec, ("φ8@200", "φ8@200"))
        stirrup = parse_stirrup(*read["grade"].spec, drawn["grade"])
        self.assertEqual((stirrup.grade_code, stirrup.as_dict()["grade"], stirrup.as_dict()["grade_status"]), (132, "HRB400", "named"))
        bars = parse_bars(*read["unnamed"].spec, drawn["unnamed"])
        self.assertEqual((bars.grade_code, bars.as_dict()["grade"], bars.as_dict()["grade_status"]), (139, None, "unknown"))

    def test_grade_names_only_for_the_four_drawn_grades(self) -> None:
        self.assertEqual([rebar_grade(code) for code in (130, 131, 132, 133)], ["HPB300", "HRB335", "HRB400", "HRB500"])
        self.assertEqual([rebar_grade(code) for code in (134, 139, None)], [None, None, None])
        self.assertEqual(grade_fields(133), {"grade": "HRB500", "grade_status": "named"})
        self.assertEqual(grade_fields(139), {"grade": None, "grade_status": "unknown"})
        self.assertEqual(grade_fields(None), {"grade": None, "grade_status": None})
        self.assertEqual(grade_letters("%%13218@100"), "C18@100")
        self.assertEqual(grade_letters("2%%1304+4%%13922"), "2A4+4%%13922")

    def test_other_percent_codes(self) -> None:
        self.assertEqual(normalize_text("%%c10@100").value, "Φ10@100")
        self.assertEqual(normalize_text("%%%5").value, "%5")
        self.assertEqual(normalize_text("30%%D").value, "30°")
        self.assertEqual(normalize_text("%%P0.000").value, "±0.000")
        scripts = normalize_text("2%%1411%%142")
        self.assertEqual(scripts.value, "21")
        self.assertIn("script_codes_removed", scripts.flags)
        unknown = normalize_text("%%1991")
        self.assertIn("unrecognised_symbol", unknown.flags)

    def test_width_and_punctuation_folding(self) -> None:
        self.assertEqual(normalize_text("ＫＺ－１").value, "KZ-1")
        self.assertEqual(normalize_text("700X700").value, "700x700")
        self.assertEqual(normalize_text("700×700").value, "700x700")
        self.assertEqual(normalize_text("30.400～33.700").value, "30.400~33.700")

    def test_dashes_and_tildes_that_nfkc_keeps(self) -> None:
        for raw, value in (("KZ\u20131", "KZ-1"), ("KZ\u20141", "KZ-1"), ("\u22120.050", "-0.050"), ("30.400\u301c33.700", "30.400~33.700")):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_text(raw).value, value)

    def test_carriage_returns_break_lines(self) -> None:
        self.assertEqual(normalize_text("1.现浇板\r2.未注明").value, "1.现浇板\n2.未注明")
        self.assertEqual(normalize_text("a\r\nb").value, "a\nb")
        self.assertEqual(normalize_text("a\\Pb\rc", mtext=True).value, "a\nb\nc")

    def test_stacks_keep_both_parts(self) -> None:
        self.assertEqual(normalize_text("\\S1^2;", mtext=True).value, "1/2")
        self.assertEqual(normalize_text("\\S+0.05^-0.02;", mtext=True).value, "+0.05/-0.02")
        self.assertEqual(normalize_text("{\\W0.70;DJ{\\H0.7x;\\S^P;}07}", mtext=True).value, "DJP07")
        self.assertEqual(normalize_text("m\\S2^;", mtext=True).value, "m2")

    def test_text_rotation_without_a_label_is_radians(self) -> None:
        rows = Rows()
        labelled = rows.text("COORDINATION", 100, 100, 2, rotation=90.0)
        bare = rows.text("COORDINATION", 200, 100, 2)
        for row in rows.rows:
            row["text"]["rotation_deg"] = math.pi / 2
            if row["handle"] == bare:
                del row["draw_ops"]
        sheet = synthetic_sheet(rows.rows, "ROT")
        for handle, flags in ((labelled, ()), (bare, ("rotation_in_radians",))):
            with self.subTest(handle=handle):
                info = sheet.entity(handle).text
                self.assertAlmostEqual(info.rotation_deg, 90.0)
                self.assertEqual(info.flags, flags)
                self.assertLess(info.box[2] - info.box[0], info.box[3] - info.box[1])

    def test_mtext_markup(self) -> None:
        norm = normalize_text("{\\fSimSun|b0;\\W0.7;%%13210@100/200}", mtext=True)
        self.assertEqual(norm.value, "%%13210@100/200")
        self.assertIn("mtext_codes_stripped", norm.flags)
        self.assertEqual(normalize_text("\\A1;1.现浇板\\P2.未注明", mtext=True).value, "1.现浇板\n2.未注明")
        self.assertEqual(normalize_text("\\S3/4;", mtext=True).value, "3/4")
        self.assertEqual(strip_mtext("\\U+0025"), "%")

    def test_handle_key(self) -> None:
        self.assertEqual(handle_key("0x57c41"), "57C41")
        self.assertEqual(handle_key(" 57c41 "), "57C41")
        self.assertEqual(handle_key(None), "")


class LevelParsingTests(unittest.TestCase):
    def assertEnds(self, text: str, lower, upper, *, kind: str = "range") -> None:
        parsed = parse_level_range(text)
        self.assertIsNotNone(parsed, text)
        assert parsed is not None
        self.assertEqual(parsed.kind, kind, text)
        self.assertEqual((parsed.lower.name, parsed.lower.value_m), lower, text)
        self.assertEqual((parsed.upper.name, parsed.upper.value_m), upper, text)

    def test_named_lower_end(self) -> None:
        self.assertEnds("基础顶面至标高7.750m", ("基础顶面", None), (None, 7.75))

    def test_named_upper_end_with_value(self) -> None:
        parsed = parse_level_range("标高15.250m至主屋面（标高22.50m）柱平面定位图")
        assert parsed is not None
        self.assertEqual((parsed.lower.value_m, parsed.upper.name, parsed.upper.value_m), (15.25, "主屋面", 22.5))
        self.assertEqual(parsed.raw, "标高15.250m至主屋面（标高22.50m）")
        self.assertEqual(parsed.separator, "至")

    def test_negative_in_parentheses_and_dash(self) -> None:
        self.assertEnds("(-0.050) - 7.750", (None, -0.05), (None, 7.75))
        self.assertEnds("基础顶面 - (-0.050)", ("基础顶面", None), (None, -0.05))

    def test_tilde_separator(self) -> None:
        parsed = parse_level_range("30.400~33.700")
        assert parsed is not None
        self.assertEqual((parsed.lower.value_m, parsed.upper.value_m, parsed.separator), (30.4, 33.7, "~"))

    def test_symbolic_upper_end(self) -> None:
        parsed = parse_level_range("22.450-楼梯屋面")
        assert parsed is not None
        self.assertEqual(parsed.lower.value_m, 22.45)
        self.assertTrue(parsed.upper.is_symbolic)
        self.assertEqual((parsed.upper.name, parsed.upper.value_m), ("楼梯屋面", None))
        self.assertIsNone(parsed.contains(25.0))
        self.assertFalse(parsed.contains(20.0))

    def test_single_levels(self) -> None:
        self.assertEnds("标高4.150m处现浇板配筋图", (None, 4.15), (None, 4.15), kind="at")
        self.assertEnds("主屋面现浇板配筋图", ("主屋面", None), ("主屋面", None), kind="at")
        scoped = parse_level_range("9-10轴楼梯、电梯机房屋面现浇板配筋图")
        assert scoped is not None
        self.assertEqual((scoped.kind, scoped.scope, scoped.lower.name), ("at", "9-10轴", "楼梯、电梯机房屋面"))

    def test_titles_from_multi_view_sheets(self) -> None:
        self.assertEnds("楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)柱平面定位图", ("楼电梯屋面", 26.2), ("楼电梯屋面", 31.6))
        self.assertEnds("基础顶面至标高-0.050m处地下水池墙柱平面定位图", ("基础顶面", None), (None, -0.05))
        self.assertEnds("标高-0.050m至标高7.650m柱平面定位图", (None, -0.05), (None, 7.65))

    def test_non_levels(self) -> None:
        for text in ("共4处", "1:100", "9-10轴", "22G101-1", "KZ-1", "2-2", "框架柱配筋表1"):
            with self.subTest(text=text):
                self.assertIsNone(parse_level_range(text))

    def test_parse_level_requires_whole_text(self) -> None:
        end = parse_level("(-0.050)")
        assert end is not None
        self.assertEqual(end.value_m, -0.05)
        self.assertIsNone(parse_level("标高7.750m处"))

    def test_handles_and_ranges(self) -> None:
        parsed = parse_level_range("4.150~7.750", handles=("ABC",))
        assert parsed is not None
        self.assertEqual(parsed.handles, ("ABC",))
        self.assertTrue(parsed.contains(7.75))
        self.assertTrue(parsed.contains(4.15))
        self.assertFalse(parsed.contains(7.8))
        self.assertFalse(parsed.contains(4.0))
        other = parse_level_range("7.750~11.500")
        assert other is not None
        self.assertFalse(parsed.overlaps(other))
        self.assertTrue(parsed.overlaps(other, touching=True))
        self.assertTrue(parsed.touches(other))

    def test_reversed_numeric_range(self) -> None:
        reversed_range = parse_level_range("33.700~30.400")
        assert reversed_range is not None
        self.assertTrue(reversed_range.contains(31.0))
        self.assertFalse(reversed_range.contains(30.0))
        self.assertTrue(reversed_range.overlaps(parse_level_range("31.000~32.000")))
        self.assertFalse(reversed_range.overlaps(parse_level_range("20.000~30.400")))
        self.assertTrue(reversed_range.touches(parse_level_range("20.000~30.400")))

    def test_dash_variants_fold_to_range_separator(self) -> None:
        for dash in ("\u2013", "\u2014", "\u2212", "\uff0d", "\u2010"):
            with self.subTest(dash=hex(ord(dash))):
                self.assertEnds(f"7.750{dash}15.250", (None, 7.75), (None, 15.25))
                self.assertEnds(f"(-0.050) {dash} 7.750", (None, -0.05), (None, 7.75))

    def test_plus_minus_zero(self) -> None:
        self.assertEnds("基础顶面~±0.000", ("基础顶面", None), (None, 0.0))
        self.assertEnds("基础顶面至%%p0.000", ("基础顶面", None), (None, 0.0))
        parsed = parse_level_range("±0.000~4.150")
        assert parsed is not None
        self.assertEqual((parsed.raw, parsed.lower.value_m, parsed.lower.value_raw), ("±0.000~4.150", 0.0, "±0.000"))
        self.assertIsNone(parse_level_range("±5.000"))

    def test_generic_names_are_not_levels(self) -> None:
        for text in ("梁顶标高同板顶面", "板顶面", "楼面", "顶面", "地面", "1/A-2/C轴楼面梁配筋图"):
            with self.subTest(text=text):
                self.assertIsNone(parse_level_range(text))
        scoped = parse_level_range("1/A-2/C轴主屋面梁配筋图")
        assert scoped is not None
        self.assertEqual((scoped.lower.name, scoped.scope), ("主屋面", "1/A-2/C轴"))
        self.assertEqual(parse_level_range("屋面梁配筋图").lower.name, "屋面")


class LevelOverlapTests(unittest.TestCase):
    """``overlaps`` = a shared interior point; ``touches`` = meeting only at an end; None = undecidable."""

    def check(self, a: str, b: str, overlaps, touches) -> None:
        first, second = parse_level_range(a), parse_level_range(b)
        assert first is not None and second is not None
        for x, y in ((first, second), (second, first)):
            with self.subTest(a=x.raw, b=y.raw):
                self.assertIs(x.overlaps(y), overlaps)
                self.assertIs(x.touches(y), touches)
                closed = None if overlaps is None else (overlaps or touches)
                self.assertIs(x.overlaps(y, touching=True), closed)

    def test_touching_numeric_ranges_do_not_overlap(self) -> None:
        self.check("标高7.750m至标高15.250m", "(-0.050) - 7.750", False, True)
        self.check("(-0.050) - 7.750", "7.750 - 22.450", False, True)

    def test_shared_symbolic_lower_end(self) -> None:
        self.check("基础顶面至标高7.750m", "基础顶面 - (-0.050)", True, False)

    def test_one_symbolic_end_decided_by_written_order(self) -> None:
        self.check("基础顶面至标高7.750m", "(-0.050) - 7.750", True, False)
        self.check("基础顶面至标高7.750m", "7.750 - 22.450", False, True)
        self.check("基础顶面 - (-0.050)", "(-0.050) - 7.750", False, True)
        self.check("基础顶面至标高7.750m", "15.250 - 主屋面（22.500）", False, False)

    def test_undecidable_symbolic_end(self) -> None:
        self.check("22.450-楼梯屋面", "30.400~33.700", None, None)
        self.check("主屋面现浇板配筋图", "7.750 - 22.450", None, None)

    def test_single_levels(self) -> None:
        self.check("标高5.000m处现浇板配筋图", "4.150~7.750", True, False)
        self.check("标高4.150m处现浇板配筋图", "4.150~7.750", False, True)
        self.check("标高5.000m处现浇板配筋图", "标高5.000m处", True, False)
        self.check("标高5.000m处现浇板配筋图", "标高7.750m处", False, False)
        self.check("主屋面现浇板配筋图", "15.250 - 主屋面（22.500）", False, True)

    def test_tolerance(self) -> None:
        a, b = parse_level_range("4.150~7.750"), parse_level_range("7.7496~11.500")
        self.assertFalse(a.overlaps(b))
        self.assertTrue(a.touches(b))
        self.assertTrue(a.overlaps(b, tol=0.0))
        self.assertFalse(a.touches(b, tol=0.0))

    def test_a_difference_of_exactly_the_tolerance_is_within_it(self) -> None:
        self.check("7.750~15.250", "15.2505~22.450", False, True)
        self.check("4.150~7.750", "7.7505~11.500", False, True)
        span = parse_level_range("4.150~15.250")
        self.assertEqual((span.contains(15.2505), span.contains(15.2506), span.contains(4.1495)), (True, False, True))

    def test_contradictory_facts_are_undecidable(self) -> None:
        self.check("主屋面-15.250", "15.250 - 主屋面（22.500）", None, None)

    def test_one_name_with_two_values_is_two_levels(self) -> None:
        self.check("楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)", "主屋面至楼电梯屋面(标高26.20m)", False, True)


class MarkTests(unittest.TestCase):
    def test_mark_key_forms(self) -> None:
        for text in ("KZ-1", "kz1", "ＫＺ－１", "KZ 1"):
            with self.subTest(text=text):
                self.assertEqual(mark_key(text), "KZ1")
        self.assertEqual(mark_key("KZ-10"), "KZ10")
        self.assertEqual(mark_key("KZ-01"), "KZ01")
        self.assertEqual(mark_key("KL-1"), "KL1")
        for text in ("1:100", "KZ", "KZ-1a-2", "柱KZ-1"):
            with self.subTest(text=text):
                self.assertIsNone(mark_key(text))

    def test_exact_matching(self) -> None:
        self.assertTrue(same_mark("KZ-1", "kz1"))
        self.assertFalse(same_mark("KZ-1", "KZ-10"))
        self.assertFalse(same_mark("KZ-1", "KZ-01"))
        self.assertFalse(same_mark("KZ-1", "LZ-1"))

    def test_parse_mark(self) -> None:
        mark = parse_mark("KZ-24", handles=("4DDBE",))
        assert mark is not None
        self.assertEqual((mark.raw, mark.key, mark.family, mark.category, mark.serial, mark.handles), ("KZ-24", "KZ24", "KZ", "column", "24", ("4DDBE",)))
        slab = parse_mark("BPB01")
        assert slab is not None
        self.assertEqual((slab.family, slab.category), ("BPB", "slab"))
        self.assertIsNone(parse_mark("HPB300"))
        self.assertIsNone(parse_mark("KZ-1", categories=("slab",)))

    def test_find_marks_respects_boundaries(self) -> None:
        found = find_marks("KZ-1 与 KZ-10, LZ-36; B:5 2Z1")
        self.assertEqual([mark.key for mark in found], ["KZ1", "KZ10", "LZ36"])
        self.assertEqual([mark.raw for mark in find_marks("BPB01 h=600", categories=("slab",))], ["BPB01"])

    def test_member_marks_only(self) -> None:
        for text, key in (("KZ-1", "KZ1"), ("LZ-36", "LZ36"), ("YBZ-2", "YBZ2"), ("BPB01", "BPB01"), ("YP1", "YP1"),
                          ("WKL1", "WKL1"), ("Q-1", "Q1"), ("TB1A", "TB1A"), ("DJP05", "DJP05"), ("GDL1", "GDL1"),
                          ("KL101", "KL101"), ("L1", "L1"), ("L-12", "L12")):
            with self.subTest(text=text):
                self.assertEqual(mark_key(text), key)
        for text in ("C35", "HRB400", "HPB300", "T4", "B4", "Q235", "Q345", "MU15", "A5", "As1", "P8", "E43", "B07", "Z1",
                     "L2400", "KZ1001"):
            with self.subTest(text=text):
                self.assertIsNone(mark_key(text))
                self.assertIsNone(parse_mark(text))
        self.assertEqual(find_marks("L2400 KZ1001"), ())
        self.assertEqual(find_marks("A5.0,B07"), ())
        self.assertEqual(find_marks("纵筋为T4 18;B4 18,箍筋为 8@200(2)"), ())

    def test_find_marks_agrees_with_parse_mark_on_case(self) -> None:
        for text in ("kz-3", "Kz3", "ybz-2", "bpb01"):
            with self.subTest(text=text):
                (found,) = find_marks(f"见{text}详图")
                self.assertEqual(found.key, parse_mark(text).key)
                self.assertEqual(found.raw, text)


class SyntheticSheetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows, self.made = two_plan_rows()
        self.sheet = synthetic_sheet(self.rows)
        self.views = split_subviews(self.sheet)

    def test_frame_and_title_block(self) -> None:
        self.assertEqual(self.sheet.drawing_area, (25.0, 10.0, 1101.0, 831.0))
        self.assertEqual(self.sheet.title_block, (1101.0, 10.0, 1189.0, 831.0))
        self.assertEqual(self.sheet.source_revision, "fixture-1")
        self.assertFalse(any(view.title and "测试结构平面图" in view.title.text for view in self.views))

    def test_entities_keep_handles_and_world_coordinates(self) -> None:
        title = self.sheet.entity(self.made["title_one"])
        assert title is not None and title.text is not None
        self.assertEqual(title.text.origin, (200.0, 240.0))
        self.assertEqual(title.handle, self.made["title_one"])
        found = self.sheet.query((195.0, 230.0, 340.0, 250.0), predicate=lambda entity: entity.role == "title_underline")
        self.assertEqual([entity.handle for entity in found], [self.made["underline_one"]])

    def test_split_two_plans(self) -> None:
        self.assertEqual(len(self.views), 2)
        one, two = self.views
        self.assertEqual((one.kind, one.view_type, two.kind, two.view_type), ("plan", "slab_plan", "plan", "column_plan"))
        self.assertEqual(one.key, "标高4.150m处现浇板配筋图")
        self.assertEqual(one.title.handles, (self.made["title_one"],))
        self.assertEqual(one.title.scale.handle, self.made["scale_one"])
        self.assertEqual(one.title.underline_handles, (self.made["underline_one"],))
        self.assertEqual((one.level_range.kind, one.level_range.lower.value_m), ("at", 4.15))
        self.assertEqual(two.title.text, "楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)柱平面定位图")
        self.assertEqual(two.title.handles, (self.made["title_two_upper"], self.made["title_two_lower"]))
        self.assertEqual(two.title.scale.handle, self.made["scale_two"])
        self.assertEqual((two.level_range.lower.value_m, two.level_range.upper.value_m), (26.2, 31.6))
        self.assertFalse(one.members & two.members)

    def test_each_view_has_its_own_axes(self) -> None:
        one, two = self.views
        self.assertEqual(one.axis_table("vertical"), {"1": 200.0, "2": 260.0, "3": 320.0})
        self.assertEqual(two.axis_table("vertical"), {"1": 600.0, "2": 660.0, "3": 720.0})
        self.assertEqual(one.axis_table("horizontal"), {"A": 300.0, "B": 360.0})
        axis = one.axis("2", "vertical")
        assert axis is not None
        self.assertTrue(axis.line_handles and axis.label_handles and axis.bubble_handles)

    def test_notes_belong_to_their_view(self) -> None:
        one, two = self.views
        self.assertEqual(len(one.notes), 1)
        block = one.notes[0]
        self.assertEqual(block.header, "说明")
        self.assertEqual([(item.number, item.text) for item in block.items], [("1", "现浇板厚均为120"), ("2", "未注明的板面标高同楼层标高")])
        self.assertEqual(set(block.handles), set(self.made["notes"]))
        self.assertEqual(two.notes, ())

    def test_leader_label_is_not_a_title(self) -> None:
        self.assertFalse(any(view.title and "洞口大样" in view.title.text for view in self.views))
        label = self.sheet.entity(self.made["leader_label"])
        self.assertTrue(self.views[0].contains(label))

    def test_unit_factor_proven_from_scale_text_and_axis_dimensions(self) -> None:
        for view, scale_handle, count in ((self.views[0], self.made["scale_one"], 5), (self.views[1], self.made["scale_two"], 6)):
            with self.subTest(view=view.key):
                factor = unit_factor(view)
                self.assertEqual(factor.status, STATUS_PROVEN)
                self.assertEqual(factor.mm_per_unit, 100.0)
                self.assertEqual(factor.basis, ("title_scale_text", "axis_dimension_mode"))
                self.assertEqual(len(factor.dimension_checks), count)
                self.assertEqual(factor.to_mm(60.0), 6000.0)
                self.assertIn(scale_handle, factor.handles)
                self.assertEqual(factor.as_fact()["status"], STATUS_PROVEN)
        sources = {check.source for check in unit_factor(self.views[1]).dimension_checks}
        self.assertEqual(sources, {"exploded", "native"})

    def test_secondary_beam_dimensions_are_not_matched_to_bays(self) -> None:
        factor = unit_factor(self.views[0])
        rejected = {check.text_handle: check for check in factor.rejected_checks}
        for handle in self.made["one"]["secondary_texts"]:
            self.assertEqual(rejected[handle].status, "end_not_on_axis")
            self.assertAlmostEqual(rejected[handle].span, 30.0)
        accepted = {check.text_handle for check in factor.dimension_checks}
        self.assertEqual(accepted, set(self.made["one"]["bay_texts"]))
        self.assertTrue(all(abs(check.ratio - 100.0) < 1e-9 for check in factor.dimension_checks))

    def test_missing_scale_text_is_unresolved(self) -> None:
        rows, _ = two_plan_rows(scale_one=None)
        views = split_subviews(synthetic_sheet(rows, "NOSCALE"))
        factor = unit_factor(views[0])
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIsNone(factor.mm_per_unit)
        self.assertIsNone(factor.to_mm(60.0))
        self.assertIn("no_scale_text", factor.reasons)

    def test_peer_with_congruent_grid_supplies_scale_text(self) -> None:
        rows, made = two_plan_rows(scale_one=None)
        views = split_subviews(synthetic_sheet(rows, "PEER"))
        factor = project_unit_factors(views)[(views[0].drawing_id, views[0].key)]
        self.assertEqual(factor.status, STATUS_PROVEN)
        self.assertEqual(factor.basis, ("axis_dimension_mode", "peer_grid_scale_text"))
        self.assertEqual((factor.peer.view_key, factor.peer.scale_text_handle), (views[1].key, made["scale_two"]))

    def test_disagreeing_scale_text_is_unresolved_even_with_peers(self) -> None:
        rows, _ = two_plan_rows(scale_one="1:50")
        views = split_subviews(synthetic_sheet(rows, "WRONG"))
        factor = project_unit_factors(views)[(views[0].drawing_id, views[0].key)]
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("scale_text_disagrees_with_dimensions", factor.reasons)

    def test_scale_text_alone_is_not_enough(self) -> None:
        rows, _ = two_plan_rows(dimensions_one=False)
        views = split_subviews(synthetic_sheet(rows, "NODIMS"))
        factor = unit_factor(views[0])
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertTrue({"no_axis_dimension_evidence", "too_few_axis_dimension_checks"} & set(factor.reasons))

    def test_split_is_cached_per_sheet(self) -> None:
        self.assertIs(split_subviews(self.sheet), self.views)

    def test_short_unlabelled_axis_stubs_are_not_dimension_stops(self) -> None:
        for length, accepted in ((7.0, False), (20.0, True)):
            with self.subTest(length=length):
                rows, _, index = plan_rows("STUB1")
                extra = Rows()
                extra._next = 0x9000
                for x in (215.0, 220.5):
                    extra.line(x, 320, x, 320 + length, "AXIS")
                    extra.tick(x, 324)
                extra.line(214, 324, 221.5, 324, "AXIS-DIM")
                text = extra.text("550", 217.75, 326.5, 3, "AXIS-DIM", horiz=1, vert=2)
                (view,) = split_subviews(build_sheet("STUB1", rows + extra.rows, index=index, formal_number="01/09", title="测试"))
                self.assertEqual(sum("stub" in axis.flags for axis in view.axes), 0 if accepted else 2)
                (check,) = [check for check in axis_dimension_checks(view) if check.text_handle == text]
                self.assertEqual(check.status, "accepted" if accepted else "end_not_on_axis")

    def test_axis_labels(self) -> None:
        for label in ("1", "12", "12A", "1'", "A", "AB", "A1", "1/A", "1/12", "A/1"):
            self.assertIsNotNone(AXIS_LABEL_RE.match(label), label)
        for label in ("250", "550", "100/A", "1:100", "KZ-1"):
            self.assertIsNone(AXIS_LABEL_RE.match(label), label)


def placement(split, entity):
    """Where an entity of a split went: ("view", key) or (part, reason)."""

    view = split.view_of(entity)
    if view is not None:
        return ("view", view.key)
    for part in ("shared", "unassigned", "excluded"):
        for off in getattr(split, part):
            if off.entity is entity:
                return (part, off.reason)
    return None


def assert_partition(case: unittest.TestCase, split) -> None:
    placed = [index for view in split.views for index in view.members]
    placed += [off.entity.index for part in (split.shared, split.unassigned, split.excluded) for off in part]
    case.assertEqual(sorted(placed), list(range(len(split.sheet.entities))))
    case.assertLessEqual({off.reason for off in split.shared}, {"shared_note", "separator"})
    case.assertLessEqual({off.reason for off in split.unassigned}, {"loose_note_text", "unplaced"})
    case.assertLessEqual({off.reason for off in split.excluded}, {"frame", "title_block", "outside_drawing_area"})


class SheetSplitTests(unittest.TestCase):
    def test_every_entity_is_in_one_place_with_a_reason(self) -> None:
        rows, made = two_plan_rows()
        extra = Rows()
        extra._next = 0xA000
        cases = {
            extra.text("审核", 1120, 60, 3): ("excluded", "title_block"),
            extra.line(1095, 500, 1150, 500): ("excluded", "title_block"),
            extra.line(1080, 500, 1105, 500): ("view", "untitled"),
            extra.circle(1200, 420, 2, "0"): ("excluded", "outside_drawing_area"),
            extra.line(-40, 400, -10, 400): ("excluded", "outside_drawing_area"),
            extra.line(15, 600, 30, 600): ("excluded", "outside_drawing_area"),
            extra.text("1.临时", 950, 120, 3, "SM"): ("unassigned", "loose_note_text"),
        }
        straddler = extra.line(1100.0, 300, 1101.4, 300)
        sheet = synthetic_sheet(rows + extra.rows, "PART")
        split = split_sheet(sheet)
        assert_partition(self, split)
        self.assertIs(split_sheet(sheet), split)
        self.assertEqual(split.views, split_subviews(sheet))
        for handle, expected in cases.items():
            with self.subTest(handle=handle):
                self.assertEqual(placement(split, sheet.entity(handle)), expected)
        self.assertEqual(placement(split, sheet.entity(straddler))[0], "view", "more inside the drawing area than the block")
        frame = [entity for entity in sheet.entities if entity.role == "frame"]
        self.assertTrue(frame)
        self.assertEqual({placement(split, entity) for entity in frame}, {("excluded", "frame")})
        self.assertEqual(placement(split, sheet.entity(made["title_one"])), ("view", "标高4.150m处现浇板配筋图"))

    def test_note_block_far_from_every_title_is_shared(self) -> None:
        rows, _ = two_plan_rows()
        extra = Rows()
        extra._next = 0xB000
        notes = [
            extra.text("说明:", 900, 158, 4.5, "SM"),
            extra.text("1.未注明的梁均为KL1", 900, 150, 4.5, "SM"),
            extra.text("2.未注明的板厚为120", 900, 142, 4.5, "SM"),
        ]
        sheet = synthetic_sheet(rows + extra.rows, "FAR")
        split = split_sheet(sheet)
        assert_partition(self, split)
        self.assertEqual({placement(split, sheet.entity(handle)) for handle in notes}, {("shared", "shared_note")})
        for view in split.views:
            with self.subTest(view=view.key):
                self.assertEqual([(block.header, len(block.items)) for block in view.shared_notes], [("说明", 2)])
                self.assertNotIn("说明", [block.header for block in view.notes if set(block.handles) & set(notes)])

    def test_larger_title_owns_a_blob_that_a_stray_line_links_to_a_detail(self) -> None:
        rows = Rows()
        rows.frame()
        add_plan(rows, 0)
        plan_title = rows.text("标高4.150m处现浇板配筋图", 200, 240, 8)
        rows.polyline([(198, 236), (335, 236)], "图名底线")
        rows.text("1:100", 318, 240, 8)
        detail = [rows.rect(360, 300, 420, 340), rows.line(360, 300, 420, 340)]
        detail += [rows.text(value, 364 + 14 * position, 330, 3) for position, value in enumerate(("300", "200", "150", "100"))]
        link = rows.line(330, 300, 360, 300)
        detail_title = rows.text("节点B大样", 365, 285, 5)
        sheet = synthetic_sheet(rows.rows, "LINKED")
        split = split_sheet(sheet)
        assert_partition(self, split)
        plan = split.view_of(sheet.entity(plan_title))
        self.assertEqual((plan.key, len(plan.axes)), ("primary", 5))
        self.assertEqual({split.view_of(sheet.entity(handle)).key for handle in (*detail, link)}, {"primary"})
        self.assertEqual(split.view_of(sheet.entity(detail_title)).title.cue, "standalone_text")

    def test_drawings_stay_out_of_a_title_beyond_reach_behind_a_partition_line_or_outside_a_table(self) -> None:
        rows = Rows()
        rows.frame()
        add_plan(rows, 0)
        rows.text("标高4.150m处现浇板配筋图", 200, 240, 8)
        rows.polyline([(198, 236), (335, 236)], "图名底线")
        rows.text("1:100", 318, 240, 8)
        rows.text("节点C大样", 430, 300, 5)
        rows.rect(425, 310, 475, 340)
        for position, value in enumerate(("300", "200", "150", "100")):
            rows.text(value, 428 + 11 * position, 332, 3)
        wall = rows.line(600, 600, 1101, 600)
        rows.text("节点D大样", 650, 585, 5)
        rows.rect(645, 592, 700, 597)
        grid = [rows.line(850, y, 1000, y) for y in (400, 420, 440, 460, 470)]
        grid += [rows.line(x, 400, x, 470) for x in (850, 900, 950, 1000)]
        for row in range(3):
            for column, value in enumerate(("GL1", "2")):
                rows.text(value, 902 + 50 * column, 405 + 20 * row, 3)
        rows.text("材料表", 905, 472, 5)
        label = rows.text("2-2", 940, 397, 3)
        drawings = {
            "far above its title": (430, 400, 470, 430),
            "behind the partition line": (650, 603, 690, 630),
            "on the table's last rule": (860, 370, 890, 398),
            "tied to the table by its label": (935, 365, 965, 397),
            "beside the table title": (925, 485, 960, 505),
        }
        drawn = {name: [rows.rect(*box), rows.line(*box)] for name, box in drawings.items()}
        sheet = synthetic_sheet(rows.rows, "RULES")
        split = split_sheet(sheet)
        assert_partition(self, split)
        self.assertEqual(placement(split, sheet.entity(wall)), ("shared", "separator"))
        table = split.view_of(sheet.entity(grid[0]))
        self.assertEqual((table.key, table.view_type), ("材料表", "table"))
        self.assertTrue(all(table.contains(sheet.entity(handle)) for handle in (*grid, label)))
        for name, handles in drawn.items():
            with self.subTest(drawing=name):
                view = split.view_of(sheet.entity(handles[0]))
                members = {sheet.entities[index].handle for index in view.members}
                self.assertEqual((view.kind, members), ("untitled", set(handles)))

    def test_equally_near_views_go_by_the_nearest_member_then_the_larger_view(self) -> None:
        nearest = subviews_module._nearest_group
        box, extents = (10.0, 10.0, 12.0, 12.0), [(0.0, 0.0, 100.0, 100.0), (5.0, 5.0, 50.0, 50.0)]
        far, close = [(0.0, 0.0, 100.0, 1.0)], [(5.0, 14.0, 50.0, 15.0)]
        self.assertEqual(nearest(box, extents, reach=5.0, sizes=[80, 55], members=[far, close]), 1)
        self.assertEqual(nearest(box, extents, reach=5.0, sizes=[55, 80], members=[close, close]), 1)
        rows = Rows()
        lines = [rows.line(0, 0, 0, 20), rows.line(1, 0, 1, 20), rows.line(5, 0, 5, 20), rows.line(3, 9, 3, 11)]
        sheet = synthetic_sheet(rows.rows, "TIES")
        a, b, c, blob = (sheet.entity(handle) for handle in lines)
        touched = subviews_module._touching_groups(
            sheet, [([blob], blob.bbox)], [[a.index, b.index], [c.index]], link=2.0, frames=[None, None], tol=0.0
        )
        self.assertEqual(touched, [0])

    def test_texts_on_one_row_of_a_note_read_left_to_right(self) -> None:
        rows = Rows()
        rows.frame()
        add_plan(rows, 0)
        rows.text("标高4.150m处现浇板配筋图", 200, 240, 8)
        rows.polyline([(198, 236), (335, 236)], "图名底线")
        rows.text("1:100", 318, 240, 8)
        rows.text("说明:", 200, 222, 4.5, "SM")
        numeral = rows.text("1.", 200, 214, 4.5, "SM")
        sentence = rows.text("现浇板厚均为120", 210, 214.4, 4.6, "SM")
        second = rows.text("2.未注明的板面标高同楼层标高", 200, 206, 4.5, "SM")
        (view,) = split_subviews(synthetic_sheet(rows.rows, "ROW"))
        (block,) = view.notes
        self.assertEqual([(item.number, item.text, item.handles) for item in block.items],
                         [("1", "现浇板厚均为120", (numeral, sentence)), ("2", "未注明的板面标高同楼层标高", (second,))])

    def test_a_phrase_continues_the_line_left_of_it_only_close_by_and_on_its_layer(self) -> None:
        cases = ((1.5, "SM", "为准", True), (3.5, "SM", "为准", False), (1.5, "TEXT", "为准", False), (1.5, "SM", "(二)施工要求", False))
        for gap, layer, value, joined in cases:
            with self.subTest(gap=gap, layer=layer, value=value):
                rows = Rows()
                rows.frame()
                add_plan(rows, 0)
                rows.text("标高4.150m处现浇板配筋图", 200, 240, 8)
                rows.polyline([(198, 236), (335, 236)], "图名底线")
                rows.text("1:100", 318, 240, 8)
                rows.text("说明:", 200, 222, 4.5, "SM")
                first = rows.text("1.现浇板厚均为120", 200, 214, 4.5, "SM")
                rows.text("2.未注明的板面标高同楼层标高,未注明的梁均为KL1,未注明的板厚为120", 200, 206, 4.5, "SM")
                phrase = rows.text(value, 249.5 + gap * 4.5, 214, 4.5, layer)
                (view,) = split_subviews(synthetic_sheet(rows.rows, "PHRASE"))
                (block,) = view.notes
                self.assertEqual(block.items[0].handles, (first, phrase) if joined else (first,))

    def test_a_section_heading_or_a_restart_ends_a_numbered_run(self) -> None:
        for heading, first in (("(二)施工要求", 1), (None, 1), ("(二)施工要求", 4)):
            with self.subTest(heading=heading, first=first):
                rows, made = two_plan_rows()
                extra = Rows()
                extra._next = 0xC000
                lines = ["3.梁混凝土为C30", *([heading] if heading else []), f"{first}.施工时注意安全", f"{first + 1}.其余见总说明"]
                handles = [extra.text(value, 200, 186 - 8 * position, 4.5, "SM") for position, value in enumerate(lines)]
                one = split_subviews(synthetic_sheet(rows + extra.rows, "RUN"))[0]
                blocks = {block.handles[0]: block for block in (*one.notes, *one.shared_notes)}
                self.assertEqual(set(blocks), {made["notes"][0], handles[1]})
                header = blocks[made["notes"][0]]
                self.assertEqual([item.number for item in header.items], ["1", "2", "3"])
                self.assertEqual(header.items[-1].handles, (handles[0],))
                rest = blocks[handles[1]]
                numbers = [str(first), str(first + 1)]
                self.assertEqual([item.number for item in rest.items], [None, *numbers] if heading else numbers)
                self.assertEqual(rest.handles, tuple(handles[1:]))

    def test_note_patterns_are_exported(self) -> None:
        self.assertIs(NOTE_ITEM_RE, subviews_module.NOTE_ITEM_RE)
        self.assertIs(NOTE_HEADER_RE, subviews_module.NOTE_HEADER_RE)
        self.assertEqual(NOTE_HEADER_RE.match("注:1.未注明者").groups(), ("注", "1.未注明者"))
        self.assertEqual([NOTE_ITEM_RE.match(text).group(1) for text in ("3).", "(4)", "5、", "12.")], ["3", "4", "5", "12"])
        self.assertIsNone(NOTE_ITEM_RE.match("(二)设计依据"))

    def test_a_sheet_is_split_once(self) -> None:
        sheet = synthetic_sheet(two_plan_rows()[0], "ONCE")
        with mock.patch.object(subviews_module, "_split", wraps=subviews_module._split) as split:
            first = split_sheet(sheet)
            self.assertIs(split_sheet(sheet), first)
            self.assertEqual(split_subviews(sheet), first.views)
        self.assertEqual(split.call_count, 1)


class ViewTitleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows, self.made = titled_parts_rows()
        self.sheet = synthetic_sheet(self.rows, "PARTS")
        self.views = {view.key: view for view in split_subviews(self.sheet)}

    def handles(self, key: str) -> set[str]:
        return {self.sheet.entities[index].handle for index in self.views[key].members}

    def test_plain_titles_without_scale_underline_or_size(self) -> None:
        self.assertEqual(set(self.views), {"primary", "节点A大样", "材料表", "untitled", "untitled#2"})
        self.assertEqual(self.views["primary"].title.handles, (self.made["plan_title"],))
        detail, table = self.views["节点A大样"], self.views["材料表"]
        self.assertEqual((detail.title.cue, detail.kind), ("standalone_text", "detail"))
        self.assertEqual((table.title.cue, table.kind, table.view_type), ("standalone_text", "schedule", "table"))
        self.assertLessEqual(set(self.made["detail"]) | {self.made["detail_title"]}, self.handles("节点A大样"))

    def test_labels_cells_and_table_text_are_not_titles(self) -> None:
        titles = {view.title.text for view in self.views.values() if view.title}
        self.assertEqual(titles, {"标高4.150m处现浇板配筋图", "节点A大样", "材料表"})
        self.assertLessEqual({self.made["leader_label"], self.made["caption"]}, self.handles("primary"))
        self.assertIn(self.made["header_cell"], self.handles("材料表"))

    def test_table_title_owns_the_table_under_it_and_nothing_above(self) -> None:
        table = self.handles("材料表")
        self.assertLessEqual(set(self.made["table"]) | {self.made["header_cell"], *self.made["cells"]}, table)
        self.assertFalse(set(self.made["above_table"]) & table)
        (above,) = [key for key in self.views if key.startswith("untitled") and set(self.made["above_table"]) <= self.handles(key)]
        self.assertEqual(self.handles(above), set(self.made["above_table"]))

    def test_untitled_drawing_bigger_than_its_neighbour_stays_a_view(self) -> None:
        self.assertFalse(set(self.made["beside"]) & self.handles("节点A大样"))
        (beside,) = [key for key in self.views if key.startswith("untitled") and set(self.made["beside"]) <= self.handles(key)]
        self.assertEqual(self.handles(beside), set(self.made["beside"]))

    def test_titles_ending_in_construction_or_method_are_details(self) -> None:
        for text, expected in (("基础底板阴角挑板处构造", ("detail", "detail")), ("楼面做法", ("detail", "detail")),
                               ("构造柱平面布置图", ("plan", "column_plan"))):
            with self.subTest(text=text):
                self.assertIsNotNone(subviews_module.TITLE_SUFFIX_RE.search(text))
                title = ViewTitle(text, text, (), (0.0, 0.0, 1.0, 1.0), 5.0, "standalone_text", (), None, None)
                self.assertEqual(subviews_module._classify(title), expected)


class DetailScaleTests(unittest.TestCase):
    def test_schedule_details_prove_1_to_25(self) -> None:
        rows, made = schedule_rows()
        views = split_subviews(synthetic_sheet(rows, "SCHED"))
        self.assertEqual([(view.key, view.kind, view.view_type) for view in views], [("primary", "schedule", "column_schedule")])
        factor = detail_unit_factor(views[0])
        self.assertEqual(factor.status, STATUS_PROVEN)
        self.assertEqual(factor.mm_per_unit, 25.0)
        self.assertEqual(factor.basis, ("section_text_over_outline", "detail_dimension_mode"))
        self.assertEqual({check.outline_handle for check in factor.section_checks}, set(made["outlines"]))
        self.assertEqual(factor.to_mm(28.0), 700.0)

    def test_one_inconsistent_section_blocks_the_proof(self) -> None:
        rows, _ = schedule_rows(bad_cell=True)
        factor = detail_unit_factor(split_subviews(synthetic_sheet(rows, "SCHEDBAD"))[0])
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("section_text_inconsistent", factor.reasons)
        self.assertIn("aspect_mismatch", {check.status for check in factor.section_checks})

    def test_section_texts_without_detail_dimensions_are_not_enough(self) -> None:
        rows, _ = schedule_rows(dimensions=False)
        factor = detail_unit_factor(split_subviews(synthetic_sheet(rows, "SCHEDNODIM"))[0])
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("too_few_detail_dimension_checks", factor.reasons)
        self.assertEqual(len([check for check in factor.section_checks if check.status == "accepted"]), 4)
        self.assertIsNone(factor.to_mm(28.0))


class ProjectPort:
    """Several single-plan sheets behind one port: ``{drawing_id: (rows, formal_number, index)}``."""

    def __init__(self, sheets: dict[str, tuple[list[dict], str, dict]]) -> None:
        self.sheets = dict(sheets)
        self.generation = 1
        self.reads = 0

    def drawing_ids(self) -> tuple[str, ...]:
        return tuple(self.sheets)

    def resolve_drawing_id(self, token: str) -> str | None:
        return next((key for key, value in self.sheets.items() if token in {key, value[1]}), None)

    def drawing_info(self, drawing_id: str) -> dict:
        return {"drawing_id": drawing_id, "number": self.sheets[drawing_id][1], "title": "测试", "aliases": []}

    def sheet_index(self, drawing_id: str) -> dict:
        return self.sheets[drawing_id][2]

    def iter_entity_rows(self, drawing_id: str):
        self.reads += 1
        yield from self.sheets[drawing_id][0]

    def sheet_context(self, drawing_id: str) -> dict:
        return {}

    def cache_token(self, drawing_id: str):
        return ("project", drawing_id, self.generation) if drawing_id in self.sheets else None


def project_port(*specs: tuple[str, str, dict]) -> ProjectPort:
    sheets = {}
    for drawing_id, formal_number, options in specs:
        rows, _, index = plan_rows(drawing_id, **options)
        sheets[drawing_id] = (rows, formal_number, index)
    return ProjectPort(sheets)


class PeerScaleTests(unittest.TestCase):
    """Each proof rule of ``unit_factor`` has a fixture that breaks only that rule."""

    def setUp(self) -> None:
        clear_sheet_cache()

    def tearDown(self) -> None:
        clear_sheet_cache()

    def borrowed(self, target, *peers):
        factor = project_unit_factors([target, *peers])[(target.drawing_id, target.key)]
        self.assertEqual(factor.as_fact(), unit_factor(target, peers=peers).as_fact())
        return factor

    def test_congruent_peer_lends_its_scale_text(self) -> None:
        target, _ = plan_view("TGT", scale=None)
        peer, made = plan_view("PEER", formal_number="02/09")
        self.assertIn("no_scale_text", unit_factor(target).reasons)
        factor = self.borrowed(target, peer)
        self.assertEqual((factor.status, factor.mm_per_unit), (STATUS_PROVEN, 100.0))
        self.assertEqual(factor.basis, ("axis_dimension_mode", "peer_grid_scale_text"))
        self.assertEqual((factor.peer.drawing_id, factor.peer.formal_number, factor.peer.intervals), ("PEER", "02/09", 3))
        self.assertEqual(factor.peer.scale_text_handle, made["scale"])
        self.assertEqual(factor.as_fact()["peer"]["formal_number"], "02/09")

    def test_incongruent_peer_with_the_same_labels_is_refused(self) -> None:
        target, _ = plan_view("TGT", scale=None)
        peer, _ = plan_view("WIDE", bay=66.0)
        self.assertEqual(unit_factor(peer).mm_per_unit, 100.0)
        self.assertIsNone(grid_congruence(target.axes, peer.axes))
        self.assertEqual(self.borrowed(target, peer).status, STATUS_UNRESOLVED)

    def test_two_shared_intervals_are_not_enough(self) -> None:
        target, _ = plan_view("TGT", scale=None)
        peer, _ = plan_view("OTHER", labels=("123", "CD"))
        self.assertEqual(unit_factor(peer).mm_per_unit, 100.0)
        self.assertEqual(grid_congruence(target.axes, peer.axes)[0], 2)
        self.assertEqual(self.borrowed(target, peer).status, STATUS_UNRESOLVED)

    def test_own_dimensions_must_agree_with_the_peer(self) -> None:
        target, _ = plan_view("HALF", scale=None, values=("3000",) * 5)
        own = unit_factor(target)
        self.assertEqual((own.dimension_mode, len(own.dimension_checks)), (50.0, 5))
        peer, _ = plan_view("PEER")
        self.assertEqual(grid_congruence(target.axes, peer.axes)[0], 3)
        self.assertEqual(self.borrowed(target, peer).status, STATUS_UNRESOLVED)

    def test_peer_must_be_proven_by_its_own_evidence(self) -> None:
        target, _ = plan_view("TGT", scale=None)
        unproven, _ = plan_view("NODIMS", dimensions=False)
        self.assertEqual(unit_factor(unproven).status, STATUS_UNRESOLVED)
        self.assertEqual(self.borrowed(target, unproven).status, STATUS_UNRESOLVED)

    def test_borrowed_factor_is_never_lent_on(self) -> None:
        lender, _ = plan_view("C", formal_number="03/09")
        middle, _ = plan_view("B", scale=None, labels=("1234", "AB"))
        last, _ = plan_view("A", scale=None, labels=("234", "AB"))
        self.assertEqual(grid_congruence(last.axes, lender.axes)[0], 2)
        self.assertEqual(grid_congruence(last.axes, middle.axes)[0], 3)
        for order in itertools.permutations((lender, middle, last)):
            factors = project_unit_factors(order)
            with self.subTest(order=[view.drawing_id for view in order]):
                self.assertEqual(factors[("B", "primary")].peer.drawing_id, "C")
                self.assertEqual(factors[("A", "primary")].status, STATUS_UNRESOLVED)

    def test_two_dimension_checks_are_not_enough(self) -> None:
        view, _ = plan_view("TWO", chains=("top",))
        factor = unit_factor(view)
        self.assertEqual(len(factor.dimension_checks), 2)
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("too_few_axis_dimension_checks", factor.reasons)

    def test_two_dimension_checks_cannot_borrow_either(self) -> None:
        target, _ = plan_view("TWO", scale=None, chains=("top",))
        own = unit_factor(target)
        self.assertEqual((own.dimension_mode, len(own.dimension_checks)), (100.0, 2))
        peer, _ = plan_view("PEER", formal_number="02/09")
        self.assertEqual(grid_congruence(target.axes, peer.axes)[0], 3)
        factor = self.borrowed(target, peer)
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("too_few_axis_dimension_checks", factor.reasons)

    def test_mode_needs_sixty_percent_of_the_checks(self) -> None:
        view, _ = plan_view("MIXED", native=True, values=("6000", "3000", "4200", "4800", "6000"))
        factor = unit_factor(view)
        self.assertEqual((factor.dimension_mode, len(factor.dimension_checks), len(factor.dissenting_checks)), (100.0, 3, 3))
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("axis_dimensions_inconsistent", factor.reasons)

    def test_ratio_tolerance_is_half_a_percent(self) -> None:
        near, _ = plan_view("NEAR", values=("6024",) * 5)
        self.assertEqual((unit_factor(near).status, unit_factor(near).mm_per_unit), (STATUS_PROVEN, 100.0))
        off, _ = plan_view("OFF", values=("6036",) * 5)
        factor = unit_factor(off)
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("scale_text_disagrees_with_dimensions", factor.reasons)

    def test_frame_must_be_a_standard_paper_size(self) -> None:
        view, _ = plan_view("ODD", frame_bbox=(0.0, 0.0, 1200.0, 841.0))
        factor = unit_factor(view)
        self.assertIsNone(factor.paper)
        self.assertEqual(factor.status, STATUS_UNRESOLVED)
        self.assertIn("frame_not_standard_paper", factor.reasons)

    def test_best_peer_wins_whatever_the_order(self) -> None:
        target, _ = plan_view("TGT", scale=None, labels=("1234", "AB"))
        late, _ = plan_view("LATE", formal_number="03/09")
        wide, _ = plan_view("WIDE", formal_number="05/09", labels=("1234", "AB"))
        early, _ = plan_view("EARLY", formal_number="02/09")
        for order in itertools.permutations((late, wide, early)):
            with self.subTest(order=[view.drawing_id for view in order]):
                factor = unit_factor(target, peers=order)
                self.assertEqual((factor.peer.drawing_id, factor.peer.intervals), ("WIDE", 4))
        for order in itertools.permutations((late, early)):
            with self.subTest(order=[view.drawing_id for view in order]):
                factor = unit_factor(target, peers=order)
                self.assertEqual((factor.peer.drawing_id, factor.peer.intervals), ("EARLY", 3))

    def test_project_entry_does_not_depend_on_the_callers_scope(self) -> None:
        port = project_port(
            ("TGT", "01/09", {"scale": None, "labels": ("1234", "AB")}),
            ("LATE", "03/09", {}),
            ("WIDE", "05/09", {"labels": ("1234", "AB")}),
            ("EARLY", "02/09", {}),
        )
        target = split_subviews(load_sheet(port, "TGT"))[0]
        factor = project_unit_factor(port, target)
        self.assertEqual((factor.peer.drawing_id, factor.peer.formal_number, factor.peer.intervals), ("WIDE", "05/09", 4))
        everything = [view for drawing_id in port.drawing_ids() for view in split_subviews(load_sheet(port, drawing_id))]
        self.assertEqual(factor.as_fact(), project_unit_factors(everything)[("TGT", "primary")].as_fact())
        self.assertEqual(factor.as_fact(), unit_factor(target, peers=everything).as_fact())
        early = split_subviews(load_sheet(port, "EARLY"))[0]
        self.assertEqual(unit_factor(target, peers=[early]).peer.drawing_id, "EARLY")
        self.assertEqual(project_unit_factor(port, target).as_fact(), factor.as_fact())
        reads = port.reads
        project_unit_factor(port, target)
        self.assertEqual(port.reads, reads)
        del port.sheets["WIDE"]
        port.generation += 1
        target = split_subviews(load_sheet(port, "TGT"))[0]
        self.assertEqual(project_unit_factor(port, target).peer.drawing_id, "EARLY")

    def wide_peer_loses_its_scale(self, after_change) -> None:
        port = project_port(
            ("TGT", "01/09", {"scale": None, "labels": ("1234", "AB")}),
            ("WIDE", "05/09", {"labels": ("1234", "AB")}),
            ("EARLY", "02/09", {}),
        )
        target = split_subviews(load_sheet(port, "TGT"))[0]
        self.assertEqual(project_unit_factor(port, target).peer.drawing_id, "WIDE")
        rows, _, index = plan_rows("WIDE", scale=None, labels=("1234", "AB"))
        port.sheets["WIDE"] = (rows, "05/09", index)
        after_change(port)
        target = split_subviews(load_sheet(port, "TGT"))[0]
        self.assertEqual(project_unit_factor(port, target).peer.drawing_id, "EARLY")

    def test_project_index_follows_sheet_tokens(self) -> None:
        def new_tokens(port: ProjectPort) -> None:
            port.generation += 1

        self.wide_peer_loses_its_scale(new_tokens)

    def test_clearing_the_cache_drops_the_project_index(self) -> None:
        self.wide_peer_loses_its_scale(lambda port: clear_sheet_cache())


class FakePort:
    def __init__(self, rows: list[dict], drawing_id: str = "ABC12") -> None:
        self.rows = rows
        self.drawing_id = drawing_id
        self.token = ("fake", 1)
        self.reads = 0

    def drawing_ids(self) -> tuple[str, ...]:
        return (self.drawing_id,)

    def resolve_drawing_id(self, token: str) -> str | None:
        return self.drawing_id if token in {self.drawing_id, "01/02"} else None

    def drawing_info(self, drawing_id: str) -> dict:
        return {"drawing_id": drawing_id, "number": "01/02", "title": "测试结构平面图", "aliases": [drawing_id]}

    def sheet_index(self, drawing_id: str) -> dict:
        return dict(FRAME_INDEX)

    def iter_entity_rows(self, drawing_id: str):
        self.reads += 1
        yield from self.rows

    def sheet_context(self, drawing_id: str) -> dict:
        return {"level_scope_raw": "标高4.150m"}

    def cache_token(self, drawing_id: str):
        return self.token


class LoadSheetTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_sheet_cache()

    def tearDown(self) -> None:
        clear_sheet_cache()

    def test_cached_by_port_token(self) -> None:
        rows, _ = two_plan_rows()
        port = FakePort(rows)
        sheet = load_sheet(port, "01/02")
        self.assertEqual((sheet.drawing_id, sheet.formal_number, sheet.title), ("ABC12", "01/02", "测试结构平面图"))
        self.assertEqual(sheet.context["level_scope_raw"], "标高4.150m")
        self.assertIs(load_sheet(port, "ABC12"), sheet)
        self.assertEqual(port.reads, 1)
        port.token = ("fake", 2)
        self.assertIsNot(load_sheet(port, "ABC12"), sheet)
        self.assertEqual(port.reads, 2)

    def test_sheet_and_everything_derived_from_it_is_released(self) -> None:
        rows, _ = two_plan_rows()
        port = FakePort(rows, "FREE1")
        sheet = load_sheet(port, "FREE1")
        views = split_subviews(sheet)
        for view in views:
            unit_factor(view)
            project_unit_factor(port, view)
        refs = [weakref.ref(sheet), *(weakref.ref(view) for view in views)]
        del sheet, views, view
        gc.collect()
        self.assertIsNotNone(refs[0](), "the sheet cache keeps the sheet")
        clear_sheet_cache()
        gc.collect()
        self.assertEqual([ref() is None for ref in refs], [True] * len(refs))

    def test_clearing_forgets_what_was_derived_from_a_sheet_still_held(self) -> None:
        rows, _ = two_plan_rows()
        sheet = load_sheet(FakePort(rows, "HELD1"), "HELD1")
        split = split_sheet(sheet)
        clear_sheet_cache()
        self.assertIsNot(split_sheet(sheet), split)

    def evict(self, rows: list[dict]) -> None:
        for number in range(SHEET_CACHE_LIMIT):
            other = FakePort(rows, f"OTHER{number}")
            other.token = ("fake", other.drawing_id)
            load_sheet(other, other.drawing_id)

    def test_a_sheet_still_held_is_handed_out_again_after_the_cache_let_it_go(self) -> None:
        rows, _ = two_plan_rows()
        port = FakePort(rows, "HELD2")
        port.token = ("fake", "HELD2")
        held = load_sheet(port, "HELD2")
        self.evict(rows)
        self.assertIs(load_sheet(port, "HELD2"), held)
        self.assertEqual(port.reads, 1)

    def test_clearing_also_forgets_results_on_held_sheets_the_cache_let_go(self) -> None:
        rows, _ = two_plan_rows()
        port = FakePort(rows, "HELD3")
        port.token = ("fake", "HELD3")
        held = load_sheet(port, "HELD3")
        split = split_sheet(held)
        self.evict(rows)
        clear_sheet_cache()
        self.assertIsNot(split_sheet(held), split)
        self.assertIsNot(load_sheet(port, "HELD3"), held)

    def test_reloads_with_new_tokens_keep_live_sheets_bounded(self) -> None:
        rows, _ = two_plan_rows()
        port = FakePort(rows, "RELOAD1")
        for generation in range(3 * SHEET_CACHE_LIMIT):
            port.token = ("fake", generation)
            for view in split_subviews(load_sheet(port, "RELOAD1")):
                unit_factor(view)
                project_unit_factor(port, view)
        del view
        gc.collect()
        live = [item for item in gc.get_objects() if isinstance(item, Sheet) and item.drawing_id == "RELOAD1"]
        self.assertLessEqual(len(live), SHEET_CACHE_LIMIT)
        del live
        clear_sheet_cache()
        gc.collect()
        self.assertFalse([item for item in gc.get_objects() if isinstance(item, Sheet) and item.drawing_id == "RELOAD1"])

    def test_unknown_or_missing_sheets(self) -> None:
        port = FakePort([])
        with self.assertRaises(SheetNotFound):
            load_sheet(port, "ZZZ")
        with self.assertRaises(SheetNotFound):
            load_sheet(port, "ABC12")
        port.token = None
        with self.assertRaises(SheetNotFound):
            load_sheet(port, "ABC12")
        with self.assertRaises(SheetNotFound):
            load_sheet(NullSheetEntityPort(), "ABC12")

    def test_compiler_port_reads_a_presenter_view_tree(self) -> None:
        rows, _ = two_plan_rows()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sheet_dir = root / "presenter-view" / "sheets" / "ABC12"
            sheet_dir.mkdir(parents=True)
            (root / "presenter-view" / "manifest.json").write_text(json.dumps({"sheets": [{"drawing_number": "ABC12"}]}), encoding="utf-8")
            (sheet_dir / "index.json").write_text(json.dumps(FRAME_INDEX), encoding="utf-8")
            (sheet_dir / "entities.jsonl").write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")
            (root / "documents").mkdir()
            context = {"drawing_number": "ABC12", "original_title": "测试结构平面图", "title_block_drawing_number": "1/2"}
            (root / "documents" / "sheet_contexts.jsonl").write_text(json.dumps(context, ensure_ascii=False) + "\n", encoding="utf-8")
            port = CompilerSheetEntityPort(root)
            self.assertTrue(port.available)
            self.assertEqual(port.resolve_drawing_id("01/02"), "ABC12")
            self.assertIsNone(port.resolve_drawing_id("../ABC12"))
            sheet = load_sheet(port, "01/02")
            self.assertEqual((sheet.drawing_id, sheet.formal_number, sheet.title), ("ABC12", "01/02", "测试结构平面图"))
            self.assertEqual(len(sheet.entities), len(rows))
            self.assertEqual(sheet.context["original_title"], "测试结构平面图")
            self.assertEqual(len(split_subviews(sheet)), 2)


PLAN_SHEETS = ("6DC25", "6D8D4", "57C41", "57F92", "582E3", "42685", "170A6", "239FD", "23D5E", "240BF", "24420", "24781")
PEER_PROVEN = {"6DC25", "6D8D4"}

COLUMN_PLAN_TITLES = (
    ("57C41", "基础顶面至标高7.750m柱平面定位图", ("基础顶面", None), (None, 7.75)),
    ("57F92", "标高7.750m至标高15.250m柱平面定位图", (None, 7.75), (None, 15.25)),
    ("582E3", "标高15.250m至主屋面(标高22.50m)柱平面定位图", (None, 15.25), ("主屋面", 22.5)),
    ("58634", "主屋面至楼电梯屋面(标高26.20m)柱平面定位图", ("主屋面", None), ("楼电梯屋面", 26.2)),
    ("58634", "楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)柱平面定位图", ("楼电梯屋面", 26.2), ("楼电梯屋面", 31.6)),
    ("6D11D", "基础顶面至标高-0.050m柱平面定位图", ("基础顶面", None), (None, -0.05)),
    ("6D11D", "标高-0.050m至标高7.650m柱平面定位图", (None, -0.05), (None, 7.65)),
    ("6D11D", "标高7.650m至标高15.150m柱平面定位图", (None, 7.65), (None, 15.15)),
    ("6D583", "基础顶面至标高-0.050m处地下水池墙柱平面定位图", ("基础顶面", None), (None, -0.05)),
)
SLAB_PLAN_TITLES = (
    ("42685", "标高-0.050m处现浇板配筋图", (None, -0.05)),
    ("170A6", "标高4.150m处现浇板配筋图", (None, 4.15)),
    ("239FD", "标高7.750m处现浇板配筋图", (None, 7.75)),
    ("23D5E", "标高11.500m处现浇板配筋图", (None, 11.5)),
    ("240BF", "标高15.250m处现浇板配筋图", (None, 15.25)),
    ("24420", "标高18.850m处现浇板配筋图", (None, 18.85)),
    ("24781", "主屋面现浇板配筋图", ("主屋面", None)),
    ("25A49", "楼梯、电梯机房屋面现浇板配筋图", ("楼梯、电梯机房屋面", None)),
    ("25D9A", "9-10轴楼梯、电梯机房屋面现浇板配筋图", ("楼梯、电梯机房屋面", None)),
    ("6D11D", "标高7.650m处现浇板配筋图", (None, 7.65)),
    ("6D11D", "标高15.150m处现浇板配筋图", (None, 15.15)),
)


@unittest.skipUnless((REAL_SHEETS / "57C41" / "entities.jsonl").is_file(), "official structure outputs are not present")
class RealDrawingTests(unittest.TestCase):
    port: CompilerSheetEntityPort

    @classmethod
    def setUpClass(cls) -> None:
        cls.port = CompilerSheetEntityPort(REAL_OUTPUTS)

    def views(self, drawing_id: str):
        return split_subviews(load_sheet(self.port, drawing_id))

    def view_titled(self, drawing_id: str, title: str):
        matches = [view for view in self.views(drawing_id) if view.title is not None and view.title.text == title]
        self.assertEqual(len(matches), 1, f"{drawing_id}: {title}")
        return matches[0]

    def test_plan_sheets_prove_100_mm_per_unit(self) -> None:
        plans = [view for drawing_id in PLAN_SHEETS for view in self.views(drawing_id) if view.kind == "plan"]
        for drawing_id in PLAN_SHEETS:
            with self.subTest(drawing_id=drawing_id):
                main = [view for view in plans if view.drawing_id == drawing_id]
                self.assertEqual(len(main), 1)
                factor = project_unit_factor(self.port, main[0])
                self.assertEqual((factor.status, factor.mm_per_unit), (STATUS_PROVEN, 100.0), factor.reasons)
                self.assertGreaterEqual(len(factor.dimension_checks), 3)
                self.assertTrue(factor.handles)
                if drawing_id in PEER_PROVEN:
                    self.assertEqual(factor.basis, ("axis_dimension_mode", "peer_grid_scale_text"))
                    self.assertIn("no_scale_text", unit_factor(main[0]).reasons)
                else:
                    self.assertEqual(factor.basis, ("title_scale_text", "axis_dimension_mode"))

    def test_peer_borrowing_is_pinned(self) -> None:
        expected = {"05/33": ("57C41", "08/33", "primary", 15), "06/33": ("6D583", "07/33", None, 7),
                    "18/33": ("378D2", "22/33", "primary", 14)}
        everything = [view for drawing_id in self.port.drawing_ids() for view in self.views(drawing_id)]
        bulk = project_unit_factors(everything)
        for formal, (peer_id, peer_number, peer_key, intervals) in expected.items():
            with self.subTest(sheet=formal):
                (view,) = [view for view in self.views(formal) if view.kind == "plan"]
                factor = project_unit_factor(self.port, view)
                self.assertEqual((factor.status, factor.mm_per_unit), (STATUS_PROVEN, 100.0))
                self.assertEqual(factor.basis, ("axis_dimension_mode", "peer_grid_scale_text"))
                self.assertEqual((factor.peer.drawing_id, factor.peer.formal_number, factor.peer.intervals),
                                 (peer_id, peer_number, intervals))
                if peer_key:
                    self.assertEqual(factor.peer.view_key, peer_key)
                self.assertEqual(factor.as_fact(), bulk[(view.drawing_id, view.key)].as_fact())
                self.assertEqual(factor.as_fact(), unit_factor(view, peers=everything).as_fact())
                self.assertEqual(unit_factor(view).status, STATUS_UNRESOLVED)
        (view,) = [view for view in self.views("05/33") if view.kind == "plan"]
        self.assertEqual(unit_factor(view, peers=self.views("16/33")).peer.drawing_id, "170A6")
        self.assertEqual(project_unit_factor(self.port, view).peer.drawing_id, "57C41")

    def test_stair_plans_without_evidence_stay_unresolved(self) -> None:
        plans = [view for view in self.views("32/33") if view.kind == "plan"]
        self.assertEqual(len(plans), 2)
        for view in plans:
            with self.subTest(view=view.key):
                factor = project_unit_factor(self.port, view)
                self.assertEqual(factor.status, STATUS_UNRESOLVED)
                self.assertIsNone(factor.peer)
                self.assertIn("no_scale_text", factor.reasons)
                self.assertIn("too_few_axis_dimension_checks", factor.reasons)

    def test_schedule_details_are_1_to_25(self) -> None:
        for drawing_id, title in (("38616", "框架柱配筋表1"), ("58E20", "框架柱配筋表2"), ("58634", "框架柱配筋表3")):
            with self.subTest(drawing_id=drawing_id):
                view = self.view_titled(drawing_id, title)
                self.assertEqual(view.view_type, "column_schedule")
                factor = detail_unit_factor(view)
                self.assertEqual(factor.status, STATUS_PROVEN, factor.reasons)
                self.assertAlmostEqual(factor.mm_per_unit, 25.0, places=6)
                self.assertGreaterEqual(len(factor.section_checks), 18)

    def test_wall_column_table_is_not_a_column_schedule(self) -> None:
        types = {view.title.handles[0]: (view.kind, view.view_type) for view in self.views("07/33") if view.title}
        self.assertEqual(types["811A2"], ("schedule", "wall_column_schedule"))
        self.assertNotIn("column_schedule", {view_type for _, view_type in types.values()})
        sheet = load_sheet(self.port, "07/33")
        (table,) = [view for view in self.views("07/33") if view.title and view.title.handles[0] == "811A2"]
        self.assertTrue(table.contains(sheet.entity("7FDF8")))
        self.assertGreater(len(table.members), 2000)

    def test_every_sheet_is_partitioned(self) -> None:
        for drawing_id in self.port.drawing_ids():
            with self.subTest(drawing_id=drawing_id):
                sheet = load_sheet(self.port, drawing_id)
                split = split_sheet(sheet)
                assert_partition(self, split)
                self.assertEqual(split.unassigned, ())
                block = sheet.title_block
                if block is not None:
                    members = (sheet.entities[index] for view in split.views for index in view.members)
                    self.assertFalse([entity.handle for entity in members if box_contains(block, entity.bbox)])

    def test_edge_entities_go_by_majority_and_dividers_are_shared(self) -> None:
        expected = {
            "02/33": {"942EE": ("view", "primary"), "942F0": ("view", "primary"),
                      "9421F": ("excluded", "title_block"), "967FE": ("excluded", "title_block")},
            "11/33": {"58AD3": ("shared", "separator")},
            "29/33": dict.fromkeys(("4052F", "40530", "40534"), ("view", "楼梯、电梯机房屋面梁配筋图")),
            "31/33": {"575BC": ("shared", "separator"), "5EA66": ("shared", "separator")},
        }
        for formal, handles in expected.items():
            sheet = load_sheet(self.port, formal)
            split = split_sheet(sheet)
            for handle, where in handles.items():
                with self.subTest(sheet=formal, handle=handle):
                    self.assertEqual(placement(split, sheet.entity(handle)), where)
        sheet = load_sheet(self.port, "31/33")
        split = split_sheet(sheet)
        for handle in ("55CFB", "574AC"):
            self.assertEqual(placement(split, sheet.entity(handle))[0], "view", handle)

    def test_sheet_06_notes_are_one_shared_block(self) -> None:
        sheet = load_sheet(self.port, "06/33")
        split = split_sheet(sheet)
        blocks = {id(block): block for view in split.views for block in view.shared_notes}
        (block,) = blocks.values()
        self.assertEqual((block.header, [item.number for item in block.items]), ("说明", [str(n) for n in range(1, 14)]))
        self.assertTrue(block.items[10].text.startswith("图中外围混凝土墙下均增设JAL1"))
        self.assertLessEqual({"6B8E5", "6B8EA"}, set(block.handles))
        for handle in ("6B8E5", "6B8EA", "6B8EB", "6B8EE"):
            self.assertEqual(placement(split, sheet.entity(handle)), ("shared", "shared_note"), handle)

    def test_numbering_continues_past_a_numeral_written_apart_from_its_sentence(self) -> None:
        (block,) = [block for view in self.views("01/33") for block in view.notes if block.header_handle == "93F5E"]
        self.assertEqual([item.number for item in block.items[:5]], [None, "2", "3", "4", "5"])
        self.assertEqual([item.handles[0] for item in block.items[2:5]], ["93F92", "93F71", "93F6D"])

    def test_note_sections_start_their_own_blocks(self) -> None:
        blocks = {block.handles[0]: block for view in self.views("01/33") for block in view.notes}
        expected = {
            "940A5": ("(一)工程概况", [None, "1"]),
            "9409E": ("(二)设计依据", [None, "1", "2", "3", "1", "2", "3", "4"]),
            "9406D": ("(九)钢筋混凝土工程", [None, "1", "1"]),
            "93F0A": ("(十)构造做法", [None, "1", "1", "2", "3", "4", "5", "6", "7"]),
        }
        for handle, (heading, numbers) in expected.items():
            with self.subTest(heading=heading):
                block = blocks[handle]
                self.assertEqual((block.header, block.items[0].text), (None, heading))
                self.assertEqual([item.number for item in block.items], numbers)
        self.assertEqual(blocks["940A5"].handles, ("940A5", "93EBE", "93EBF"))
        notes = blocks["93F5E"]
        self.assertEqual(([item.number for item in notes.items]), [None, "2", "3", "4", "5"])
        self.assertEqual(notes.items[4].handles, ("93F6D", "93F6C", "93F6B", "940E2"))
        self.assertFalse({"93F81", "93F76"} & set(notes.items[2].handles))
        blocks = {block.handles[0]: block for view in self.views("04/33") for block in view.notes}
        self.assertEqual([item.number for item in blocks["82BF5"].items], [None, *(str(n) for n in range(1, 9))])
        (notes,) = [block for block in blocks.values() if block.header_handle == "82BDD"]
        self.assertNotIn("82BF5", notes.handles)

    def test_numbered_lists_that_restart_stay_apart(self) -> None:
        blocks = {block.handles[0]: block for view in self.views("04/33") for block in view.notes}
        self.assertEqual([item.number for item in blocks["82B7A"].items], [None, *(str(n) for n in range(1, 16))])
        self.assertEqual([item.number for item in blocks["82B85"].items], [None, "1", "2", "3"])

    def test_stray_bubbles_are_not_axes_and_notes_read_in_order(self) -> None:
        for formal, strays in (("16/33", ("16D65", "16D6A", "16D6F")), ("19/33", ("236BC", "236C1", "236C6"))):
            with self.subTest(sheet=formal):
                (view,) = self.views(formal)
                self.assertLessEqual({"A", "C", "D"}, set(view.axis_table("horizontal")))
                self.assertFalse(any(set(strays) & {*axis.bubble_handles, *axis.label_handles} for axis in view.axes))
        (view,) = self.views("16/33")
        self.assertEqual(sorted([item.number for item in block.items] for block in view.notes),
                         [["1", "2", "3", "4"], ["5", "6", "7", "8"]])
        (block,) = [block for view in self.views("32/33") for block in view.notes if block.header_handle == "64514"]
        self.assertEqual([item.number for item in block.items], ["1", "2", "3", "4"])
        self.assertEqual(block.items[-1].handles, ("6451B", "6451A"))

    def test_previous_failure_list(self) -> None:
        views = self.views("08/33")
        self.assertEqual([(view.key, view.kind, view.view_type) for view in views], [("primary", "plan", "column_plan")])
        self.assertEqual(views[0].basis, ("single_view_sheet", "title:scale_text"))
        self.assertEqual([(view.key, view.kind, view.view_type) for view in self.views("12/33")], [
            ("primary", "schedule", "column_schedule"),
            ("框架梁端部加腋示意图", "detail", "detail"),
            ("框架梁端部水平加腋宽度对照表", "schedule", "table"),
            ("untitled", "untitled", None),
            ("窗边构造柱与框架柱相碰时大样", "detail", "detail"),
        ])
        for drawing_id in self.port.drawing_ids():
            sheet = load_sheet(self.port, drawing_id)
            for view in self.views(drawing_id):
                if view.title is None or view.title.cue == "sheet_title":
                    continue
                with self.subTest(drawing_id=drawing_id, view=view.key):
                    self.assertTrue(all(sheet.in_drawing_area(sheet.entity(handle)) for handle in view.title.handles))

    def test_plain_titles_are_found(self) -> None:
        expected = {"06/33": ("6BD7B", "6BDF7", "6BE49", "6BF09", "6C546"), "12/33": ("44EF0", "44F2E"),
                    "30/33": ("5E536", "5E53D"), "31/33": ("5D5E7", "5D5EE", "5F1C8", "A9937")}
        for formal, handles in expected.items():
            with self.subTest(sheet=formal):
                cues = {handle: view.title.cue for view in self.views(formal) if view.title for handle in view.title.handles}
                self.assertEqual({handle: cues.get(handle) for handle in handles}, dict.fromkeys(handles, "standalone_text"))
        sheet = load_sheet(self.port, "12/33")
        (schedule,) = [view for view in self.views("12/33") if view.key == "primary"]
        self.assertEqual(schedule.view_type, "column_schedule")
        self.assertFalse(any(schedule.contains(sheet.entity(handle)) for handle in ("44EF0", "44F2E", "44E7D")))

    def test_table_titles_own_the_table_under_them(self) -> None:
        sheet = load_sheet(self.port, "31/33")
        views = self.views("31/33")
        tables = {view.title.handles[0]: view for view in views if view.view_type == "table"}
        self.assertEqual(set(tables), {"55E17", "57266"})
        for handle, view in tables.items():
            with self.subTest(title=handle):
                self.assertLess(len(view.members), 300)
                self.assertEqual(view.axes, ())
        for handle in ("56FED", "55CCB", "5587D", "56B17"):
            owner = next(view for view in views if view.contains(sheet.entity(handle)))
            self.assertEqual(owner.kind, "untitled", handle)

    def test_drawings_go_to_the_drawing_they_touch_and_never_across_a_table_or_partition(self) -> None:
        expected = {
            "06/33": {
                "电梯基坑大样": ("6C5B8", "6C5B9", "6C5BA", "6C5BB", "6C5BC", "6C5BD", "6C5D5", "6C5D6", "6C5D7",
                           "6C5D8", "6C5D9", "6C5DA", "6C5EC", "6C5ED", "6C5EE", "6C624", "6C625"),
                "基础底板阴角挑板处构造": ("A8403", "A8419", "A8468"),
                "基础底板阳角挑板处构造": ("A841B", "A8433", "A8469"),
            },
            "31/33": {
                "G、A轴带吊车处KZ牛腿配筋示意图": ("5D5F0", "5D5F1", "5D5FE", "5D612"),
                "G、A轴带吊车处KZ模板图": ("5D732", "5D733", "5D738"),
                None: ("55DA8", "55DA9", "55E0E", "55E0F", "5D902", "5E296", "5D8D7"),
            },
            "12/33": {
                "窗边构造柱与框架柱相碰时大样": ("44DF0", "44DF1", "44E00"),
                "框架梁端部加腋示意图": ("44E49", "44E4A"),
                None: ("44E4E", "44E4F", "44E53", "44E57", "44ED8"),
            },
        }
        for formal, owners in expected.items():
            sheet = load_sheet(self.port, formal)
            views = self.views(formal)
            for title, handles in owners.items():
                for handle in handles:
                    with self.subTest(sheet=formal, handle=handle):
                        (owner,) = [view for view in views if view.contains(sheet.entity(handle))]
                        self.assertEqual(owner.title.text if owner.title else None, title)
        sheet = load_sheet(self.port, "12/33")
        (table,) = [view for view in self.views("12/33") if view.view_type == "table"]
        self.assertTrue(table.contains(sheet.entity("44E3F")))
        corners = [view for view in self.views("06/33") if view.title and view.title.handles[0] in {"A8416", "A8427"}]
        self.assertEqual([(view.kind, view.view_type) for view in corners], [("detail", "detail")] * 2)

    def test_axis_stubs_are_not_dimension_stops(self) -> None:
        (view,) = [view for view in self.views("29/33") if view.view_type == "slab_plan"]
        stubs = {handle for axis in view.axes if "stub" in axis.flags for handle in axis.line_handles}
        self.assertLessEqual({"4066F", "4066C"}, stubs)
        self.assertFalse(any(axis.label for axis in view.axes if "stub" in axis.flags))
        (check,) = [check for check in axis_dimension_checks(view) if check.text_handle == "4066A"]
        self.assertEqual((check.value, check.status), (550.0, "end_not_on_axis"))
        self.assertEqual(project_unit_factor(self.port, view).mm_per_unit, 100.0)

    def test_sheet_11_splits_into_two_plans_and_a_schedule(self) -> None:
        views = self.views("11/33")
        self.assertEqual([view.kind for view in views], ["plan", "plan", "schedule"])
        self.assertEqual(views[1].title.handles, ("58AD4", "58ABB"))
        for view in views[:2]:
            self.assertEqual(unit_factor(view).mm_per_unit, 100.0)
            self.assertTrue(view.axes)
        self.assertFalse(views[0].members & views[1].members)

    def test_sheet_33_splits_into_eight_views_with_own_axes(self) -> None:
        views = self.views("33/33")
        self.assertEqual(len(views), 8)
        self.assertEqual([view.view_type for view in views].count("column_plan"), 3)
        for view in views:
            with self.subTest(view=view.key):
                self.assertTrue(view.axes)
                self.assertEqual(unit_factor(view).mm_per_unit, 100.0)
        self.assertEqual(len({frozenset(axis.coord for axis in view.axes) for view in views}), 8)
        self.assertTrue(all(view.shared_notes for view in views))

    def test_mixed_axis_sets_stay_per_view(self) -> None:
        for drawing_id in ("25A49", "25D9A"):
            plans = [view for view in self.views(drawing_id) if view.kind == "plan"]
            self.assertEqual(len(plans), 2)
            for view in plans:
                with self.subTest(drawing_id=drawing_id, view=view.key):
                    self.assertEqual(unit_factor(view).mm_per_unit, 100.0)

    def test_column_plan_titles(self) -> None:
        for drawing_id, title, lower, upper in COLUMN_PLAN_TITLES:
            with self.subTest(drawing_id=drawing_id, title=title):
                view = self.view_titled(drawing_id, title)
                self.assertEqual(view.view_type, "column_plan")
                level = view.level_range
                self.assertEqual(level.kind, "range")
                self.assertEqual((level.lower.name, level.lower.value_m), lower)
                self.assertEqual((level.upper.name, level.upper.value_m), upper)
                self.assertTrue(level.handles)

    def test_slab_plan_titles(self) -> None:
        for drawing_id, title, end in SLAB_PLAN_TITLES:
            with self.subTest(drawing_id=drawing_id, title=title):
                view = self.view_titled(drawing_id, title)
                self.assertEqual(view.view_type, "slab_plan")
                level = view.level_range
                self.assertEqual(level.kind, "at")
                self.assertEqual((level.lower.name, level.lower.value_m), end)
                self.assertTrue(view.notes or view.shared_notes)
        self.assertEqual(self.view_titled("25D9A", "9-10轴楼梯、电梯机房屋面现浇板配筋图").level_range.scope, "9-10轴")

    def test_each_sheet_reads_well_under_two_seconds(self) -> None:
        clear_sheet_cache()
        slowest = 0.0
        for path in sorted(REAL_SHEETS.iterdir()):
            if not (path / "entities.jsonl").is_file():
                continue
            started = time.perf_counter()
            for view in split_subviews(load_sheet(self.port, path.name)):
                (detail_unit_factor if view.kind == "schedule" else unit_factor)(view)
            slowest = max(slowest, time.perf_counter() - started)
        self.assertLess(slowest, 2.0)


class SheetEntityPortTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_sheet_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.rows, _ = two_plan_rows()
        self.sheet_dir = self.root / "presenter-view" / "sheets" / "ABC12"
        self.sheet_dir.mkdir(parents=True)
        (self.root / "presenter-view" / "sheets" / "DEF34").mkdir()
        manifest = {"sheets": [{"drawing_number": "ABC12"}, {"drawing_number": "DEF34"}]}
        (self.root / "presenter-view" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.write_rows(self.rows)
        (self.root / "presenter-view" / "sheets" / "DEF34" / "entities.jsonl").write_text("{}\n", encoding="utf-8")
        (self.root / "documents").mkdir()
        self.write_contexts("测试结构平面图", "其他")

    def tearDown(self) -> None:
        clear_sheet_cache()
        self.tmp.cleanup()

    def write_rows(self, rows: list[dict], *, n_entities: int | None = None, tail: str = "") -> None:
        index = dict(FRAME_INDEX, n_entities=len(rows) if n_entities is None else n_entities)
        (self.sheet_dir / "index.json").write_text(json.dumps(index), encoding="utf-8")
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows) + tail
        (self.sheet_dir / "entities.jsonl").write_text(text, encoding="utf-8")

    def write_contexts(self, title: str, other_title: str, **fields) -> None:
        contexts = [
            {"drawing_number": "ABC12", "original_title": title, "title_block_drawing_number": "1/2", **fields},
            {"drawing_number": "DEF34", "original_title": other_title, "title_block_drawing_number": "2/2"},
        ]
        text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in contexts)
        (self.root / "documents" / "sheet_contexts.jsonl").write_text(text, encoding="utf-8")

    def test_null_port(self) -> None:
        port = NullSheetEntityPort()
        self.assertFalse(port.available)
        self.assertEqual(tuple(port.drawing_ids()), ())
        self.assertIsNone(port.resolve_drawing_id("ABC12"))
        self.assertIsNone(port.cache_token("ABC12"))

    def test_every_method_accepts_any_case_and_formal_numbers(self) -> None:
        port = CompilerSheetEntityPort(self.root)
        self.assertEqual(port.drawing_ids(), ("ABC12", "DEF34"))
        for token in ("ABC12", "abc12", " aBc12 ", "01/02", "1/2"):
            with self.subTest(token=token):
                self.assertEqual(port.resolve_drawing_id(token), "ABC12")
                self.assertEqual(port.drawing_info(token)["number"], "01/02")
                self.assertEqual(port.sheet_index(token)["artifact_fingerprint"], "fixture-1")
                self.assertEqual(port.sheet_context(token)["original_title"], "测试结构平面图")
                self.assertEqual(port.source_revision(token), "fixture-1")
                self.assertEqual(sum(1 for _ in port.iter_entity_rows(token)), len(self.rows))
                token_value = port.cache_token(token)
                self.assertEqual(token_value, port.cache_token("ABC12"))
                self.assertTrue(token_value[1].endswith("/ABC12"))
        for token in ("../ABC12", "ZZZ", "", "AB C12"):
            with self.subTest(token=token):
                self.assertIsNone(port.resolve_drawing_id(token))
                self.assertIsNone(port.cache_token(token))
                self.assertIsNone(port.sheet_context(token))
                self.assertEqual(list(port.iter_entity_rows(token)), [])
        self.assertIs(load_sheet(port, "abc12"), load_sheet(port, "01/02"))

    def test_cache_token_covers_index_and_own_context(self) -> None:
        port = CompilerSheetEntityPort(self.root)
        first = port.cache_token("ABC12")
        self.write_contexts("测试结构平面图", "改过的其他图")
        self.assertEqual(port.cache_token("ABC12"), first)
        self.assertNotIn("level_scope_raw", load_sheet(port, "ABC12").context)
        self.write_contexts("测试结构平面图", "改过的其他图", level_scope_raw="标高7.750m")
        scoped = port.cache_token("ABC12")
        self.assertNotEqual(scoped, first)
        self.assertEqual(load_sheet(port, "ABC12").context["level_scope_raw"], "标高7.750m")
        self.write_contexts("改过的标题", "改过的其他图", level_scope_raw="标高7.750m")
        second = port.cache_token("ABC12")
        self.assertNotEqual(second, scoped)
        index = dict(FRAME_INDEX, n_entities=len(self.rows), artifact_fingerprint="fixture-2")
        (self.sheet_dir / "index.json").write_text(json.dumps(index) + " ", encoding="utf-8")
        self.assertNotEqual(port.cache_token("ABC12"), second)
        self.assertEqual(load_sheet(port, "ABC12").source_revision, "fixture-2")

    def test_cache_token_covers_the_catalogue_entry(self) -> None:
        def write(title: str) -> None:
            contexts = [
                {"drawing_number": "ABC12", "title_block_drawing_number": "1/2"},
                {"drawing_number": "ABC12", "original_title": title},
                {"drawing_number": "DEF34", "original_title": "其他", "title_block_drawing_number": "2/2"},
            ]
            text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in contexts)
            (self.root / "documents" / "sheet_contexts.jsonl").write_text(text, encoding="utf-8")

        port = CompilerSheetEntityPort(self.root)
        write("第一版标题")
        first = load_sheet(port, "ABC12")
        self.assertEqual(first.title, "第一版标题")
        write("第二版标题")
        self.assertEqual(port.sheet_context("ABC12"), first.context)
        self.assertEqual(load_sheet(port, "ABC12").title, "第二版标题")

    def test_an_unreadable_index_is_corrupt_and_a_missing_one_is_allowed(self) -> None:
        port = CompilerSheetEntityPort(self.root)
        index = self.sheet_dir / "index.json"
        for damage in (json.dumps(FRAME_INDEX)[:20], "[1, 2]"):
            with self.subTest(damage=damage):
                clear_sheet_cache()
                index.write_text(damage, encoding="utf-8")
                with self.assertRaises(SheetCorrupt):
                    load_sheet(port, "ABC12")
                with self.assertRaises(SheetDataError):
                    port.sheet_index("ABC12")
                self.assertIsNone(port.source_revision("ABC12"))
        clear_sheet_cache()
        index.unlink()
        self.assertIsNone(port.sheet_index("ABC12"))
        self.assertEqual(len(load_sheet(port, "ABC12").entities), len(self.rows))
        fake = FakePort(self.rows)
        with mock.patch.object(fake, "sheet_index", side_effect=SheetDataError("index.json: unreadable")):
            with self.assertRaises(SheetCorrupt):
                load_sheet(fake, "ABC12")

    def test_damaged_entity_files_are_reported(self) -> None:
        port = CompilerSheetEntityPort(self.root)
        self.assertEqual(len(load_sheet(port, "ABC12").entities), len(self.rows))
        damaged = {
            "truncated_line": dict(rows=self.rows[:-1], tail=json.dumps(self.rows[-1])[:40]),
            "missing_rows": dict(rows=self.rows[:-5], n_entities=len(self.rows)),
            "not_an_object": dict(rows=self.rows, tail="[1, 2]\n", n_entities=len(self.rows) + 1),
        }
        for name, options in damaged.items():
            with self.subTest(damage=name):
                clear_sheet_cache()
                self.write_rows(options.pop("rows"), **options)
                with self.assertRaises(SheetCorrupt):
                    load_sheet(port, "ABC12")
                with self.assertRaises(SheetDataError):
                    list(port.iter_entity_rows("ABC12"))


if __name__ == "__main__":
    unittest.main()
