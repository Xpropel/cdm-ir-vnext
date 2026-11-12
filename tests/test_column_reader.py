from __future__ import annotations

import json
import time
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path

from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
from cdm_ir.disciplines.structure.extractors.readers import (
    STATUS_PROVEN,
    UnitFactor,
    build_sheet,
    load_sheet,
    parse_level_range,
    project_unit_factor,
    split_subviews,
)
from cdm_ir.disciplines.structure.extractors.readers.column_bind import (
    AGREE,
    CONFLICT,
    COVERAGE_KEYS,
    MARK_ALIAS_CONFLICT,
    NO_SCHEDULE,
    NOT_COMPARED,
    PARTIAL,
    binding_summary,
    cross_bind,
    footprint_mm,
    group_column_runs,
    named_levels,
    plan_coverage,
    range_relation,
    scope_contains,
    symbol_bounds,
)
from cdm_ir.disciplines.structure.extractors.readers.column_plan import (
    annotation_kind,
    find_outlines,
    parse_bars,
    parse_section,
    parse_stirrup,
    read_column_plan,
)
from cdm_ir.disciplines.structure.extractors.readers.column_schedule import (
    GRID_TOLERANCE,
    STYLE_SECTION_ON_PLAN,
    _TableGrid,
    end_relation,
    inline_rows,
    read_column_schedule,
    schedule_continuity,
    schedule_counts,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
REAL_SHEETS = REAL_OUTPUTS / "presenter-view" / "sheets"

FRAME_INDEX = {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": "fixture-columns"}


PLAN_TITLE = "标高-0.050m至标高7.750m柱平面定位图"
H = 3.0                 # label text height of the probe plans
GLYPH = 0.6             # reader text box: 0.6 × height per ASCII character


def proven(mm_per_unit: float) -> UnitFactor:
    return UnitFactor(STATUS_PROVEN, mm_per_unit, ("test_fixture",), (), None, None, None)


UNKNOWN_UNIT = UnitFactor("unit_unresolved", None, (), ("no_scale_text",), None, None, None)


def text_right(x: float, value: str, height: float = H) -> float:
    return x + GLYPH * height * len(value)


class Rows:
    """Presenter-view rows for a synthetic sheet (1 unit = 1 paper mm)."""

    def __init__(self, start: int = 0x100) -> None:
        self.rows: list[dict] = []
        self._next = start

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

    def loop(self, x0, y0, x1, y1, layer="COLU", gap=0.0) -> list[str]:
        """Four LINEs end to end; ``gap`` leaves the last corner open by that much."""

        return [
            self.line(x0, y0, x1, y0, layer),
            self.line(x1, y0, x1, y1, layer),
            self.line(x1, y1, x0, y1, layer),
            self.line(x0, y1, x0, y0 + gap, layer),
        ]

    def circle(self, cx, cy, r, layer="AXIS-DIM") -> str:
        return self._add("CIRCLE", "circle", layer, (cx - r, cy - r, cx + r, cy + r), geometry={"center": [cx, cy], "radius": r})

    def text(self, value, x, y, height, layer="0", *, horiz=0, vert=0, rotation=0.0) -> str:
        label = {"text": value, "origin": [x, y], "horiz": horiz, "vert": vert, "rotation": rotation, "height": height}
        box = (x, y, x + height * len(value), y + height)
        return self._add("TEXT", "text", layer, box, text={"content": value, "height": height}, draw_ops=[{"op": "label", "label": label}])

    def frame(self) -> None:
        self.rect(0, 0, 1189, 841, "PUB_TITLE")
        self.rect(25, 10, 1179, 831, "PUB_TITLE")
        for y0, y1 in ((10, 226), (231, 731), (731, 831)):
            self.rect(1101, y0, 1179, y1, "图框")
        self.text("测试结构图", 1110, 100, 5, "图框")

    def title(self, text, x, y, *, width) -> str:
        handle = self.text(text, x, y, 8)
        self.polyline([(x - 2, y - 4), (x + width, y - 4)], "图名底线")
        return handle


def add_axes(rows: Rows, xs, ys, xlabels, ylabels) -> None:
    for x, label in zip(xs, xlabels):
        rows.line(x, ys[0] - 10, x, ys[-1] + 10, "AXIS")
        rows.circle(x, ys[-1] + 44, 4)
        rows.text(label, x, ys[-1] + 44, 4.4, "AXIS-DIM", horiz=1, vert=2)
        rows.line(x, ys[-1] + 40, x, ys[-1] + 12, "AXIS-DIM")
    for y, label in zip(ys, ylabels):
        rows.line(xs[0] - 10, y, xs[-1] + 10, y, "AXIS")
        rows.circle(xs[0] - 54, y, 4)
        rows.text(label, xs[0] - 54, y, 4.4, "AXIS-DIM", horiz=1, vert=2)
        rows.line(xs[0] - 50, y, xs[0] - 12, y, "AXIS-DIM")


def column_plan_rows(title: str = "标高-0.050m至标高7.750m柱平面定位图") -> tuple[list[dict], dict]:
    """Six columns on axes 1–3 / A–B (1:100): every binding case of design §4.1."""

    rows = Rows()
    rows.frame()
    add_axes(rows, (200, 300, 400), (300, 400), "123", "AB")
    made: dict = {"title": rows.title(title, 200, 240, width=200)}
    made["c1"] = rows.rect(197.6, 297.6, 204.6, 304.6, "COLU")
    made["kz1"] = rows.text("KZ-1", 205.6, 302.0, 3, "COLU-TEXT")
    made["c2"] = rows.loop(296.5, 297.0, 303.5, 303.0)
    made["kz2"] = rows.text("KZ-2", 304.5, 300.5, 3, "COLU-TEXT")
    made["c3"] = rows.rect(396.5, 296.5, 403.5, 303.5, "COLU")
    made["kz3"] = rows.text("KZ-3", 404.5, 300.0, 3, "COLU-TEXT")
    made["kz4"] = rows.text("KZ-4", 388.3, 300.0, 3, "COLU-TEXT")
    made["c4"] = rows.rect(196.5, 396.5, 203.5, 403.5, "COLU")
    made["c5"] = rows.rect(296.5, 396.5, 303.5, 403.5, "COLU")
    made["kz5"] = rows.text("KZ-5", 320.0, 425.0, 3, "COLU-TEXT")
    made["leader5"] = rows.line(319.0, 424.0, 303.5, 403.5, "COLU-TEXT")
    made["c6"] = rows.rect(398.25, 398.25, 401.75, 401.75, "COLU")
    made["lz9"] = rows.text("LZ-9", 402.75, 399.0, 3, "COLU-TEXT")
    made["note"] = rows.text("此柱箍筋全高加密", 420.0, 430.0, 3.5, "SM")
    made["shelf"] = rows.line(419.0, 429.5, 448.0, 429.5, "0")
    made["leg"] = rows.line(419.0, 429.5, 400.0, 400.0, "0")
    made["stray"] = rows.text("KZ-7", 250.0, 350.0, 3, "COLU-TEXT")
    return rows.rows, made


def schedule_rows() -> tuple[list[dict], dict]:
    """A four-column 截面大样 schedule; the grid is loose LINE pieces plus one closed cell (F3)."""

    rows = Rows(0x2000)
    rows.frame()
    xs = (80, 100, 160, 220, 280, 340)
    ys = (300, 310, 320, 390, 400, 470)
    for y in ys:
        for x0, x1 in zip(xs, xs[1:]):
            rows.line(x0, y, x1, y, "TAB")
    for x in xs:
        for y0, y1 in zip(ys, ys[1:]):
            rows.line(x, y0, x, y1, "TAB")
    rows.rect(280, 310, 340, 390, "TAB")
    rows.text("截面大样", 82, 350, 4, "TAB-TEXT")
    rows.text("标高", 85, 312, 4, "TAB-TEXT")
    rows.text("柱名", 85, 302, 4, "TAB-TEXT")
    made: dict = {}

    def cell(key, detail, x, top, lines, range_text, range_at, range_layer="SM", **range_kw):
        made[f"{key}_detail"] = rows.rect(*detail, "COLU-DE")
        handles = []
        for offset, value in enumerate(lines):
            handles.append(rows.text(value, x, top - 3.8 * offset, 3, "COLU-TEXT"))
        made[f"{key}_texts"] = handles
        made[f"{key}_range"] = rows.text(range_text, *range_at, range_kw.pop("height", 4.5), range_layer, **range_kw)

    cell("a1", (110, 330, 138, 358), 139, 378, ("KZ-1", "700x700", "16%%13925", "φ10@100"), "基础顶面 - (-0.050)", (102, 312))
    cell("a2", (110, 410, 138, 438), 139, 458, ("KZ-1", "700x700", "16%%13922", "φ10@100/200"), "(-0.050)~7.750", (130, 395),
         "TAB-TEXT", height=3, horiz=1, vert=2)
    cell("b1", (170, 334, 184, 348), 185, 378, ("KZ-9", "350x350", "8%%13920", "φ8@100"), "(-0.050)至7.750", (162, 312))
    made["b1_side_b"] = rows.text("2%%13920", 172, 349, 3, "COLU-YW")
    made["b1_side_h"] = rows.text("1%%13920", 163, 340, 3, "COLU-YW")
    cell("c1", (230, 330, 258, 358), 259, 378, ("KZ-5", "700x700", "16%%13925", "φ10@100"), "(-0.050)-4.150", (222, 312))
    cell("c2", (232, 412, 256, 436), 259, 458, ("KZ-5", "600x600", "12%%13922", "φ8@100"), "4.150-7.750", (222, 392))
    cell("d1", (290, 334, 314, 358), 315, 378, ("KZ-2", "600x600", "12%%13922", "φ8@100"), "(-0.050)-7.750", (282, 312))
    rows.text("700", 120, 360, 3, "COLU-DE-DIM")
    for key, mark, x in (("a", "KZ-1", 120), ("b", "LZ-9", 180), ("c", "KZ-5", 240), ("d", "KZ-2", 300)):
        made[f"{key}_header"] = rows.text(mark, x, 302, 3, "TAB-TEXT")
    made["title"] = rows.title("框架柱配筋表1", 150, 270, width=80)
    return rows.rows, made


def in_place_rows() -> tuple[list[dict], dict]:
    """截面注写: one enlarged section (1:50) with its stacked annotation, one plain outline (1:100)."""

    rows = Rows(0x3000)
    rows.frame()
    made: dict = {"title": rows.title("标高-0.050m至标高7.650m柱平面定位图", 480, 240, width=200)}
    made["enlarged"] = rows.rect(500, 300, 510, 314, "COLU")
    made["stack"] = [
        rows.text("KZ-1", 515, 331.0, 3, "COLU-TEXT"),
        rows.text("500x700", 515, 327.2, 3, "COLU-TEXT"),
        rows.text("4φ25", 515, 323.4, 3, "COLU-TEXT"),
        rows.text("φ10@100", 515, 319.6, 3, "COLU-TEXT"),
    ]
    made["leader"] = rows.line(514.0, 319.45, 510.0, 314.0, "COLU-TEXT")
    made["side_b"] = rows.text("3φ25", 502, 315, 3, "COLU-YW")
    made["side_h"] = rows.text("4φ25", 494, 306, 3, "COLU-YW")
    made["plain"] = rows.rect(560, 300, 565, 307, "COLU")
    made["plain_mark"] = rows.text("KZ-1", 566, 302, 3, "COLU-TEXT")
    return rows.rows, made


def sheet_of(rows: list[dict], drawing_id: str, formal: str):
    return build_sheet(drawing_id, rows, index=FRAME_INDEX, formal_number=formal, title="测试结构图")


def only_view(sheet, predicate=lambda view: True):
    views = [view for view in split_subviews(sheet) if predicate(view)]
    assert len(views) == 1, [(view.key, view.kind, view.view_type) for view in split_subviews(sheet)]
    return views[0]


def probe_plan(build, *, title: str = PLAN_TITLE, axes: str = "labelled", unit: UnitFactor | None = None,
               drawing: str = "PROBE", formal: str = "08/99"):
    """``(reading, made)`` of a one-view plan on axes 1–3 / A–B at (200, 300, 400) / (300, 400).

    ``build(rows)`` draws the probe and returns ``{name: handle(s)}``; ``axes`` is
    ``labelled``, ``single`` (only axes 1 and A), ``unlabelled`` (axis lines without
    bubbles) or ``none``.
    """

    rows = Rows()
    rows.frame()
    if axes == "labelled":
        add_axes(rows, (200, 300, 400), (300, 400), "123", "AB")
    elif axes == "single":
        add_axes(rows, (200,), (300,), "1", "A")
    elif axes == "unlabelled":
        for x in (200, 300, 400):
            rows.line(x, 290, x, 410, "AXIS")
        for y in (300, 400):
            rows.line(190, y, 410, y, "AXIS")
    made = {"title": rows.title(title, 200, 240, width=200)}
    made.update(build(rows))
    view = only_view(sheet_of(rows.rows, drawing, formal), lambda v: v.kind == "plan")
    return read_column_plan(view, unit=proven(100.0) if unit is None else unit), made


def scaled_probe(build, k: float, unit: UnitFactor):
    """``(reading, made, paper_scale)`` of a ``probe_plan``-like plan with every coordinate × ``k``
    (``k`` = 100: the same drawing in model space, millimetres at 1:100)."""

    rows = Rows()
    rows.frame()
    add_axes(rows, (200, 300, 400), (300, 400), "123", "AB")
    made = {"title": rows.title(PLAN_TITLE, 200, 240, width=200)}
    made.update(build(rows))
    for row in rows.rows:
        row["bbox"] = [v * k for v in row["bbox"]]
        geometry = row.get("geometry") or {}
        for key in ("start", "end", "center"):
            if key in geometry:
                geometry[key] = [v * k for v in geometry[key]]
        if "points" in geometry:
            geometry["points"] = [[v * k for v in point] for point in geometry["points"]]
        if "radius" in geometry:
            geometry["radius"] *= k
        if "text" in row:
            row["text"]["height"] *= k
            for op in row["draw_ops"]:
                op["label"]["origin"] = [v * k for v in op["label"]["origin"]]
                op["label"]["height"] *= k
    index = dict(FRAME_INDEX, frame_bbox=[v * k for v in FRAME_INDEX["frame_bbox"]])
    sheet = build_sheet("SCALED", rows.rows, index=index, formal_number="08/99", title="测试结构图")
    return read_column_plan(only_view(sheet, lambda v: v.kind == "plan"), unit=unit), made, sheet.paper_scale


def stack(rows: Rows, x: float, top: float, lines, height: float = H) -> list[str]:
    """A left-aligned in-place annotation stack (mark first), one line every 1.27 heights."""

    return [rows.text(value, x, top - 1.2667 * height * k, height, "COLU-TEXT") for k, value in enumerate(lines)]


def by_name(reading, made: dict) -> dict:
    """Instances keyed by the fixture name of their outline."""

    names = {}
    for name, handles in made.items():
        for handle in handles if isinstance(handles, list) else [handles]:
            names[handle] = name
    return {names.get(instance.anchor, instance.anchor): instance for instance in reading.instances}


def strays(reading) -> dict[str, str]:
    return {stray.label.raw: stray.reason for stray in reading.stray_marks}


def one_cell_schedule(detail=(110, 320, 134, 348), *, section: str = "600x700", split_below: bool = False):
    """A one-column 截面大样 table (1:25 details); ``split_below`` draws the line under the cell
    in two pieces with a 0.03 drafting gap and a 0.02 step."""

    rows = Rows(0x4000)
    rows.frame()
    for x in (80, 100, 160):
        rows.line(x, 290, x, 380, "TAB")
    for y in (290, 380):
        rows.line(80, y, 160, y, "TAB")
    if split_below:
        rows.line(80, 300, 130, 300, "TAB")
        rows.line(130.03, 300.02, 160, 300.02, "TAB")
    else:
        rows.line(80, 300, 160, 300, "TAB")
    rows.text("截面大样", 82, 340, 4, "TAB-TEXT")
    rows.text("标高", 85, 292, 4, "TAB-TEXT")
    made = {"detail": rows.rect(*detail, "COLU-DE")}
    made["texts"] = stack(rows, 136, 372, ("KZ-1", section, "12%%13222", "φ8@100"))
    made["range"] = rows.text("4.150-7.750", 105, 292, 4.5, "SM")
    rows.title("框架柱配筋表1", 100, 270, width=60)
    view = only_view(sheet_of(rows.rows, "SCH09", "13/99"), lambda v: v.view_type == "column_schedule")
    return read_column_schedule(view, detail_unit=proven(25.0)), made


# --------------------------------------------------------------------------- synthetic: plan


class ColumnPlanSyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rows, cls.made = column_plan_rows()
        cls.sheet = sheet_of(rows, "COLP1", "08/99")
        cls.view = only_view(cls.sheet, lambda view: view.view_type == "column_plan")
        cls.reading = read_column_plan(cls.view, unit=proven(100.0))
        cls.by_anchor = {instance.outline.anchor: instance for instance in cls.reading.instances}

    def instance(self, key: str):
        handle = self.made[key][0] if isinstance(self.made[key], list) else self.made[key]
        return self.by_anchor[handle]

    def test_every_outline_is_an_instance(self) -> None:
        self.assertEqual(self.reading.status, "read")
        self.assertEqual(len(self.reading.instances), 6)
        counts = self.reading.counts
        self.assertEqual((counts["bound_adjacent"], counts["bound_leader"], counts["ambiguous"], counts["unlabeled"]), (3, 1, 1, 1))

    def test_adjacent_binding_section_grid_and_range(self) -> None:
        column = self.instance("c1")
        self.assertEqual(column.mark.state, "bound_adjacent")
        self.assertEqual((column.mark.raw, column.mark.key, column.mark.text_handles), ("KZ-1", "KZ1", (self.made["kz1"],)))
        self.assertAlmostEqual(column.mark.gap, 1.0, places=6)
        self.assertEqual((column.section.status, column.section.b_mm, column.section.h_mm), ("measured", 700.0, 700.0))
        self.assertEqual(column.grid.status, "located")
        self.assertEqual(column.grid.label, "1/A")
        self.assertEqual(column.grid.offset_mm, (110.0, 110.0))
        level = column.elevation_range
        self.assertEqual((level.lower.value_m, level.upper.value_m), (-0.05, 7.75))
        self.assertIn(self.made["title"], column.view_title_handles)
        self.assertIn(self.made["c1"], column.handles)

    def test_line_loop_outline(self) -> None:
        column = self.instance("c2")
        self.assertEqual(column.outline.source, "line_loop")
        self.assertEqual(column.outline.handles, tuple(self.made["c2"]))
        self.assertEqual(column.outline.anchor, self.made["c2"][0])
        self.assertEqual((column.section.b_mm, column.section.h_mm), (700.0, 600.0))
        self.assertEqual(column.mark.raw, "KZ-2")
        self.assertEqual(column.grid.offset_mm, (0.0, 0.0))
        self.assertIn("outline_from_line_loop", column.flags)

    def test_two_equidistant_marks_are_ambiguous(self) -> None:
        column = self.instance("c3")
        self.assertEqual(column.mark.state, "ambiguous")
        self.assertIsNone(column.mark.raw)
        self.assertEqual({candidate.raw for candidate in column.mark.candidates}, {"KZ-3", "KZ-4"})
        strays = {stray.label.raw: stray.reason for stray in self.reading.stray_marks}
        self.assertEqual(strays.get("KZ-3"), "contested")
        self.assertEqual(strays.get("KZ-4"), "contested")

    def test_outline_without_mark_is_unlabeled(self) -> None:
        column = self.instance("c4")
        self.assertEqual(column.mark.state, "unlabeled")
        self.assertEqual(column.mark.candidates, ())

    def test_leader_binding(self) -> None:
        column = self.instance("c5")
        self.assertEqual(column.mark.state, "bound_leader")
        self.assertEqual(column.mark.raw, "KZ-5")
        self.assertEqual(column.mark.leader_handles, (self.made["leader5"],))

    def test_note_by_leader_and_far_mark_is_stray(self) -> None:
        column = self.instance("c6")
        self.assertEqual((column.mark.state, column.mark.raw), ("bound_adjacent", "LZ-9"))
        self.assertEqual(len(column.notes), 1)
        note = column.notes[0]
        self.assertEqual((note.text, note.basis, note.handles), ("此柱箍筋全高加密", "leader", (self.made["note"],)))
        self.assertEqual(set(note.leader_handles), {self.made["shelf"], self.made["leg"]})
        strays = {stray.label.raw: stray.reason for stray in self.reading.stray_marks}
        self.assertEqual(strays.get("KZ-7"), "no_outline_within_reach")

    def test_unproven_unit_gives_no_millimetres(self) -> None:
        unknown = UnitFactor("unit_unresolved", None, (), ("no_scale_text",), None, None, None)
        reading = read_column_plan(self.view, unit=unknown)
        column = next(i for i in reading.instances if i.outline.anchor == self.made["c1"])
        self.assertEqual(column.section.status, "unit_unresolved")
        self.assertIsNone(column.section.b_mm)
        self.assertIsNone(column.grid.offset_mm)
        self.assertEqual(column.grid.label, "1/A")

    def test_records_are_json_ready(self) -> None:
        text = json.dumps([instance.as_dict() for instance in self.reading.instances], ensure_ascii=False)
        self.assertIn("bound_leader", text)

    def test_outline_tolerance(self) -> None:
        rows = Rows()
        closed = rows.loop(0, 0, 7, 7, gap=0.01)
        open_ = rows.loop(20, 0, 27, 7, gap=0.5)
        sheet = sheet_of(rows.rows, "LOOP1", "01/99")
        outlines, open_groups, _ = find_outlines(sheet.entities, tolerance=0.02)
        self.assertEqual([outline.handles for outline in outlines], [tuple(closed)])
        self.assertEqual(open_groups, [tuple(open_)])


class BaseOutlineTests(unittest.TestCase):
    def test_slab_plan_outlines_are_not_instances(self) -> None:
        rows, _ = column_plan_rows("标高4.150m处现浇板配筋图")
        view = only_view(sheet_of(rows, "SLAB1", "16/99"), lambda v: v.kind == "plan")
        reading = read_column_plan(view, unit=proven(100.0))
        self.assertEqual(reading.status, "not_a_column_plan")
        self.assertEqual(reading.instances, ())
        self.assertEqual(len(reading.base_outlines), 6)

    def test_column_plan_without_column_marks(self) -> None:
        rows = Rows()
        rows.frame()
        rows.title("基础顶面至标高-0.050m墙柱平面定位图", 200, 240, width=200)
        rows.rect(300, 300, 304, 306, "COLU")
        rows.text("YBZ1", 305, 302, 3, "WCOL-TEXT")
        view = only_view(sheet_of(rows.rows, "YBZ01", "07/99"), lambda v: v.kind == "plan")
        reading = read_column_plan(view, unit=proven(100.0))
        self.assertEqual(reading.status, "no_column_marks")
        self.assertEqual((len(reading.instances), len(reading.base_outlines), len(reading.wall_column_marks)), (0, 1, 1))


class InPlaceSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rows, cls.made = in_place_rows()
        view = only_view(sheet_of(rows, "INPL1", "33/99"), lambda v: v.view_type == "column_plan")
        cls.reading = read_column_plan(view, unit=proven(100.0))
        cls.rows = inline_rows(cls.reading)

    def test_enlarged_outline(self) -> None:
        enlarged = next(i for i in self.reading.instances if i.outline.anchor == self.made["enlarged"])
        self.assertEqual(enlarged.mark.state, "bound_leader")
        self.assertEqual(enlarged.section.status, "detail_scale_outline")
        self.assertEqual((enlarged.section.b_mm, enlarged.section.h_mm, enlarged.placement), (500.0, 700.0, None))
        self.assertAlmostEqual(enlarged.section.detail_ratio, 50.0)
        self.assertEqual(enlarged.section.detail_scale, 50)
        self.assertEqual(enlarged.section.reasons,
                         ("outline_drawn_at_detail_scale", "detail_scale_1:50", "detail_content:side_bar_texts_beside"))
        self.assertEqual(enlarged.flags, ("enlarged_section_detail",))
        self.assertIsNone(enlarged.grid.offset_mm)
        self.assertEqual(enlarged.inline.section.value, "500x700")
        self.assertEqual(enlarged.inline.stirrup.spacing_mm, 100)
        sides = {bar.handle: bar.position for bar in enlarged.inline.side_bars}
        self.assertEqual(sides, {self.made["side_b"]: "b_side", self.made["side_h"]: "h_side"})

    def test_inline_rows_bind_within_the_view_only(self) -> None:
        self.assertEqual(len(self.rows), 1)
        row = self.rows[0]
        self.assertEqual((row.style, row.mark, row.section_mm, row.elevation.raw),
                         (STYLE_SECTION_ON_PLAN, "KZ-1", (500.0, 700.0), "标高-0.050m至标高7.650m"))
        schedule = read_column_schedule(
            only_view(sheet_of(schedule_rows()[0], "SCH01", "12/99"), lambda v: v.view_type == "column_schedule"),
            detail_unit=proven(25.0),
        )
        result = cross_bind(self.reading.instances, [*self.rows, *schedule.rows])
        plain = result.binding_for(self.made["plain"])
        self.assertEqual((plain.section_agreement, plain.source, plain.confidence_class), (AGREE, "in_place", "high"))
        self.assertEqual([link.row.style for link in plain.rows], [STYLE_SECTION_ON_PLAN])
        enlarged = result.binding_for(self.made["enlarged"])
        self.assertEqual(enlarged.section_agreement, NOT_COMPARED)

    def test_a_title_between_two_bare_names(self) -> None:
        # the rows of the view carry the view's own range: the same names in the same order (re-review n11)
        bare = parse_level_range("主屋面至屋面")
        reading = replace(self.reading, instances=tuple(replace(i, elevation_range=bare) for i in self.reading.instances))
        peer = replace(reading.instances[0], drawing_id="OTHER", formal_number="11/99", view_key="other",
                       elevation_range=parse_level_range("主屋面(22.500)至屋面(26.200)"))
        result = cross_bind([*reading.instances, peer], inline_rows(reading))
        plain = result.binding_for(self.made["plain"], "INPL1")
        self.assertEqual([(link.relation.relation, link.relation.decided_by) for link in plain.rows], [("overlap", ())])
        self.assertEqual((plain.section_agreement, plain.confidence_class, plain.reasons), (AGREE, "high", ("defined_in_place",)))


class BindingRuleTests(unittest.TestCase):
    """Mark binding rules, one probe each (design §4.1 steps 2–3)."""

    O1 = (196.5, 296.5, 203.5, 303.5)
    O_FAR = (296.5, 296.5, 303.5, 303.5)

    def test_leader_and_adjacency_disagree(self) -> None:
        right = text_right(204.5, "KZ-1")
        reading, made = probe_plan(lambda rows: {
            "o1": rows.rect(*self.O1, "COLU"), "kz1": rows.text("KZ-1", 204.5, 298.5, H, "COLU-TEXT"),
            "o2": rows.rect(226.5, 296.5, 233.5, 303.5, "COLU"),
            "leader": rows.line(right + 0.5, 300.0, 229.0, 300.0, "COLU-TEXT"),
        })
        found = by_name(reading, made)
        for name, via in (("o1", "adjacent"), ("o2", "leader")):
            mark = found[name].mark
            self.assertEqual((mark.state, mark.reasons), ("ambiguous", ("leader_and_adjacency_disagree",)), name)
            self.assertEqual([(c.raw, c.via) for c in mark.candidates], [("KZ-1", via)])
        self.assertEqual(found["o2"].mark.leader_handles, (made["leader"],))
        self.assertEqual(strays(reading), {"KZ-1": "leader_and_adjacency_disagree"})

    def test_rival_label_beside_a_leader_bound_outline(self) -> None:
        reading, made = probe_plan(lambda rows: {
            "o": rows.rect(*self.O_FAR, "COLU"), "kz1": rows.text("KZ-1", 320, 320, H, "COLU-TEXT"),
            "leader": rows.line(319.5, 320.5, 302.0, 302.0, "COLU-TEXT"),
            "kz2": rows.text("KZ-2", 304.5, 298.5, H, "COLU-TEXT"),
        })
        mark = by_name(reading, made)["o"].mark
        self.assertEqual((mark.state, mark.reasons), ("ambiguous", ("leader_and_adjacency_disagree",)))
        self.assertEqual({(c.raw, c.via) for c in mark.candidates}, {("KZ-1", "leader"), ("KZ-2", "adjacent")})
        self.assertEqual(strays(reading), {"KZ-1": "leader_target_contested", "KZ-2": "contested"})

    def test_leaders_from_different_marks(self) -> None:
        reading, made = probe_plan(lambda rows: {
            "o": rows.rect(*self.O_FAR, "COLU"),
            "kz1": rows.text("KZ-1", 320, 320, H, "COLU-TEXT"), "l1": rows.line(319.5, 320.5, 302.0, 302.0, "COLU-TEXT"),
            "kz2": rows.text("KZ-2", 272, 318, H, "COLU-TEXT"),
            "l2": rows.line(text_right(272, "KZ-2") + 0.5, 318.5, 298.0, 302.0, "COLU-TEXT"),
        })
        mark = by_name(reading, made)["o"].mark
        self.assertEqual((mark.state, mark.reasons), ("ambiguous", ("leaders_from_different_marks",)))
        self.assertEqual({c.raw for c in mark.candidates}, {"KZ-1", "KZ-2"})

    def leader_probe(self, points, layer: str = "COLU-TEXT"):
        def build(rows):
            made = {"o": rows.rect(*self.O_FAR, "COLU"), "kz1": rows.text("KZ-1", points[0][0] + 0.5, points[0][1] - 0.5, H, "COLU-TEXT")}
            made["leader"] = [rows.line(*a, *b, layer) for a, b in zip(points, points[1:])]
            return made

        reading, made = probe_plan(build)
        return by_name(reading, made)["o"].mark, reading, made

    @staticmethod
    def straight(start, end, pieces: int):
        return [(start[0] + (end[0] - start[0]) * k / pieces, start[1] + (end[1] - start[1]) * k / pieces)
                for k in range(pieces + 1)]

    def test_leader_layers(self) -> None:
        points = [(319.5, 320.5), (302.0, 302.0)]
        mark, _, made = self.leader_probe(points)
        self.assertEqual((mark.state, mark.raw, mark.leader_handles), ("bound_leader", "KZ-1", tuple(made["leader"])))
        for layer in ("梁", "0", "BEAM"):
            mark, reading, _ = self.leader_probe(points, layer)
            self.assertEqual(mark.state, "unlabeled", layer)
            self.assertEqual(strays(reading), {"KZ-1": "no_outline_within_reach"}, layer)

    def test_leader_length_and_piece_caps(self) -> None:
        start, tip = (319.5, 320.5), (302.0, 302.0)
        self.assertEqual(self.leader_probe(self.straight(start, tip, 6))[0].state, "bound_leader")
        for points in (self.straight(start, tip, 7), [(339.5, 330.5), tip]):    # 7 pieces; 47 units > 10 text heights
            mark, reading, made = self.leader_probe(points)
            self.assertEqual((mark.state, mark.reasons, [(c.raw, c.via) for c in mark.candidates]),
                             ("ambiguous", ("leader_exceeds_caps",), [("KZ-1", "leader")]))
            self.assertEqual(mark.leader_handles, tuple(made["leader"]))
            self.assertEqual(strays(reading), {"KZ-1": "leader_exceeds_caps"})
        mark, reading, _ = self.leader_probe(self.straight(start, tip, 65))      # connected linework, no leader
        self.assertEqual((mark.state, strays(reading)), ("unlabeled", {"KZ-1": "no_outline_within_reach"}))

    def test_leaders_beyond_the_caps_still_contest_other_claims(self) -> None:
        reading, made = probe_plan(lambda rows: {
            "o1": rows.rect(*self.O1, "COLU"), "kz1": rows.text("KZ-1", 204.5, 298.5, H, "COLU-TEXT"),
            "o2": rows.rect(*self.O_FAR, "COLU"),
            "leader": rows.line(text_right(204.5, "KZ-1") + 0.5, 300.0, 300.0, 300.0, "COLU-TEXT"),   # 29 text heights
        })
        found = by_name(reading, made)
        for name in ("o1", "o2"):
            self.assertEqual((found[name].mark.state, found[name].mark.reasons), ("ambiguous", ("leader_and_adjacency_disagree",)), name)
        reading, made = probe_plan(lambda rows: {
            "o": rows.rect(*self.O_FAR, "COLU"),
            "kz1": rows.text("KZ-1", 320, 320, H, "COLU-TEXT"), "l1": rows.line(319.5, 320.0, 302.0, 302.0, "COLU-TEXT"),
            "kz2": rows.text("KZ-2", 260, 320, H, "COLU-TEXT"),
            "l2": rows.line(text_right(260, "KZ-2") + 0.5, 320.0, 298.0, 302.0, "COLU-TEXT"),        # 11.7 text heights
        })
        mark = by_name(reading, made)["o"].mark
        self.assertEqual((mark.state, mark.reasons), ("ambiguous", ("leaders_from_different_marks",)))
        self.assertEqual({(c.raw, c.via) for c in mark.candidates}, {("KZ-1", "leader"), ("KZ-2", "leader")})

    def test_a_chain_within_the_caps_binds_beside_an_over_cap_chain_of_the_same_mark(self) -> None:
        reading, made = probe_plan(lambda rows: {
            "o": rows.rect(*self.O_FAR, "COLU"),
            "kz1": rows.text("KZ-1", 320, 320, H, "COLU-TEXT"), "l1": rows.line(319.5, 320.0, 302.0, 302.0, "COLU-TEXT"),
            "kz1b": rows.text("KZ-1", 250, 330, H, "COLU-TEXT"),
            "l2": rows.line(text_right(250, "KZ-1") + 0.5, 330.0, 298.0, 302.0, "COLU-TEXT"),        # beyond the caps
        })
        mark = by_name(reading, made)["o"].mark
        self.assertEqual((mark.state, mark.raw, mark.reasons, mark.text_handles), ("bound_leader", "KZ-1", (), (made["kz1"],)))
        self.assertEqual(strays(reading), {})

    def test_leader_must_start_at_the_label(self) -> None:
        mark, reading, _ = self.leader_probe([(319.5, 320.5), (302.0, 302.0)])
        self.assertEqual(mark.state, "bound_leader")

        def build(rows):
            return {"o": rows.rect(*self.O_FAR, "COLU"), "kz1": rows.text("KZ-1", 326.0, 319.0, H, "COLU-TEXT"),
                    "leader": rows.line(319.5, 320.5, 302.0, 302.0, "COLU-TEXT")}   # tail 6.5 units = 2.2 heights away

        reading, made = probe_plan(build)
        self.assertEqual(by_name(reading, made)["o"].mark.state, "unlabeled")

    def test_a_line_end_inside_an_outline_is_no_leader_tail(self) -> None:
        reading, made = probe_plan(lambda rows: {
            "o1": rows.rect(*self.O1, "COLU"), "kz1": rows.text("KZ-1", 204.5, 298.5, H, "COLU-TEXT"),
            "o2": rows.rect(226.5, 296.5, 233.5, 303.5, "COLU"),
            "line": rows.line(202.5, 297.5, 229.0, 297.5, "COLU-TEXT"),   # from inside o1, by the label, into o2
        })
        found = by_name(reading, made)
        self.assertEqual((found["o1"].mark.state, found["o1"].mark.raw), ("bound_adjacent", "KZ-1"))
        self.assertEqual(found["o2"].mark.state, "unlabeled")
        self.assertEqual(strays(reading), {})

    def near_pair(self, to_first: float, to_second: float):
        def build(rows):
            x = self.O1[2] + to_first
            top = 298.5 + H
            return {"o1": rows.rect(*self.O1, "COLU"), "kz1": rows.text("KZ-1", x, 298.5, H, "COLU-TEXT"),
                    "o2": rows.rect(x + 1, top + to_second, x + 8, top + to_second + 7, "COLU")}

        reading, made = probe_plan(build)
        return by_name(reading, made), reading

    def test_runner_up_ratio_and_floor(self) -> None:
        found, reading = self.near_pair(1.0, 1.9)          # runner-up closer than 2× the gap
        self.assertEqual(found["o1"].mark.state, "ambiguous")
        found, reading = self.near_pair(0.2, 0.5)          # ratio 2.5 but only 0.3 apart (< 0.5 heights)
        self.assertEqual((found["o1"].mark.state, found["o2"].mark.state), ("ambiguous", "ambiguous"))
        self.assertEqual(found["o1"].mark.reasons, ("no_clear_mutual_nearest",))
        self.assertEqual(strays(reading), {"KZ-1": "contested"})
        found, _ = self.near_pair(0.2, 1.8)
        self.assertEqual(found["o1"].mark.state, "bound_adjacent")
        self.assertAlmostEqual(found["o1"].mark.runner_up_gap, 1.8, places=6)

    def test_adjacent_reach_is_inclusive(self) -> None:
        found, _ = self.near_pair(1.5, 10.0)
        self.assertEqual((found["o1"].mark.state, found["o1"].mark.raw), ("bound_adjacent", "KZ-1"))
        found, reading = self.near_pair(1.6, 10.0)
        self.assertEqual((found["o1"].mark.state, found["o2"].mark.state), ("unlabeled", "unlabeled"))
        self.assertEqual(strays(reading), {"KZ-1": "no_outline_within_reach"})

    def test_mutual_nearest_decides_between_labels(self) -> None:
        # the farther label comes first in the drawing; the outline's clearly nearest label wins
        def build(rows):
            return {"o1": rows.rect(*self.O1, "COLU"),
                    "far": rows.text("KZ-8", self.O1[0] - 1.2 - GLYPH * 4, 299.5, 1.0, "COLU-TEXT"),
                    "near": rows.text("KZ-9", self.O1[2] + 0.2, 299.5, 1.0, "COLU-TEXT")}

        reading, made = probe_plan(build)
        mark = by_name(reading, made)["o1"].mark
        self.assertEqual((mark.state, mark.raw, mark.text_handles), ("bound_adjacent", "KZ-9", (made["near"],)))
        self.assertEqual(strays(reading), {"KZ-8": "contested"})

    def test_duplicate_text_handles_keep_their_own_label(self) -> None:
        def build(rows):
            made = {"o1": rows.rect(*self.O1, "COLU"), "kz1": stack(rows, 204.5, 298.5, ("KZ-1", "700x700"))}
            made["o2"] = rows.rect(*self.O_FAR, "COLU")
            made["kz2"] = stack(rows, 304.5, 298.5, ("KZ-2", "600x600"))
            for copy, original in zip(rows.rows[-2:], [r for r in rows.rows if r["handle"] in made["kz1"]]):
                copy["handle"] = original["handle"]
            return made

        reading, made = probe_plan(build)
        found = by_name(reading, made)
        self.assertEqual((found["o1"].mark.raw, found["o1"].inline.section.value, found["o1"].flags), ("KZ-1", "700x700", ()))
        self.assertEqual((found["o2"].mark.raw, found["o2"].inline.section.value), ("KZ-2", "600x600"))
        self.assertEqual(found["o2"].flags, ("inline_section_mismatch",))

    def test_note_leaders_accept_layer_0_not_unknown_layers(self) -> None:
        def build(layer):
            return lambda rows: {
                "o": rows.rect(*self.O_FAR, "COLU"), "kz1": rows.text("KZ-1", 304.5, 298.5, H, "COLU-TEXT"),
                "note": rows.text("此柱箍筋全高加密", 330, 340, 3.5, "SM"), "leg": rows.line(329.5, 339.5, 302.0, 302.0, layer),
            }

        reading, made = probe_plan(build("0"))
        notes = by_name(reading, made)["o"].notes
        self.assertEqual([(n.basis, n.leader_handles) for n in notes], [("leader", (made["leg"],))])
        reading, made = probe_plan(build("梁"))
        self.assertEqual((by_name(reading, made)["o"].notes, len(reading.unbound_notes)), ((), 1))

    def test_note_leader_length_cap(self) -> None:
        def build(height):
            return lambda rows: {
                "o": rows.rect(*self.O_FAR, "COLU"), "kz1": rows.text("KZ-1", 304.5, 298.5, H, "COLU-TEXT"),
                "note": rows.text("此柱箍筋全高加密", 330, 340, height, "SM"), "leg": rows.line(329.8, 339.8, 302.0, 302.0, "0"),
            }

        reading, made = probe_plan(build(0.8))     # leg 46.9 units = 59 note heights
        self.assertEqual(len(by_name(reading, made)["o"].notes), 1)
        reading, made = probe_plan(build(0.7))     # 67 note heights
        self.assertEqual((by_name(reading, made)["o"].notes, len(reading.unbound_notes)), ((), 1))

    def test_a_note_without_leader_goes_to_the_clearly_nearest_column(self) -> None:
        reading, made = probe_plan(lambda rows: {
            "o": rows.rect(*self.O1, "COLU"), "kz1": rows.text("KZ-1", 204.5, 298.5, H, "COLU-TEXT"),
            "note": rows.text("此柱箍筋全高加密", 196.0, 287.0, 3.5, "SM"),
        })
        notes = by_name(reading, made)["o"].notes
        self.assertEqual([(n.raw, n.basis) for n in notes], [("此柱箍筋全高加密", "nearest")])
        self.assertEqual(len(reading.unbound_notes), 0)


class SectionRuleTests(unittest.TestCase):
    """Outline size against an in-place section text (design §4.1 step 4, review M1)."""

    def section_probe(self, outline, lines, *, extra=None, circle=None):
        def build(rows):
            made = {"o": rows.circle(*circle, "COLU") if circle else rows.rect(*outline, "COLU")}
            right = circle[0] + circle[2] if circle else outline[2]
            top = (circle[1] + circle[2] if circle else outline[3]) - 2.0
            made["stack"] = stack(rows, right + 1.0, top, lines)
            if extra:
                made.update(extra(rows))
            return made

        reading, made = probe_plan(build)
        instance = by_name(reading, made)["o"]
        return instance, cross_bind(reading.instances, inline_rows(reading)).bindings[0]

    ANNOTATION = ("12%%13222", "%%13210@100/200")

    def test_square_column_with_another_section_text_is_a_conflict(self) -> None:
        for outline, text in (((196.5, 296.5, 203.5, 303.5), "600x600"), ((196.5, 296.5, 203.5, 302.5), "600x500")):
            column, binding = self.section_probe(outline, ("KZ-1", text, *self.ANNOTATION))
            self.assertEqual((column.section.status, column.section.reasons), ("measured", ("inline_section_text_differs",)))
            self.assertEqual(column.flags, ("inline_section_mismatch",))
            self.assertEqual((binding.section_agreement, binding.confidence_class), (CONFLICT, "low"))

    BARS = staticmethod(lambda rows: {"bar": rows.circle(196.0, 296.0, 0.4, "REIN-D")})

    def test_enlarged_section_needs_drawn_content(self) -> None:
        outline = (194.0, 294.0, 206.0, 306.0)              # 12 × 12 units: 1200 at 1:100, or 600 at 1:50
        plain, binding = self.section_probe(outline, ("KZ-1", "600x600", *self.ANNOTATION))
        self.assertEqual((plain.section.status, plain.section.b_mm, plain.flags), ("measured", 1200.0, ("inline_section_mismatch",)))
        self.assertEqual(plain.section.reasons, ("inline_section_text_differs", "detail_scale_1:50_fits_without_detail_content"))
        self.assertEqual(binding.section_agreement, CONFLICT)
        with_bars, binding = self.section_probe(outline, ("KZ-1", "600x600", *self.ANNOTATION), extra=self.BARS)
        self.assertEqual((with_bars.section.status, with_bars.section.detail_scale), ("detail_scale_outline", 50))
        self.assertIn("detail_content:reinforcement_drawn_inside", with_bars.section.reasons)
        self.assertEqual((binding.section_agreement, binding.confidence_class), (NOT_COMPARED, "medium"))
        # an enlarged drawing states its section and, drawn about the axes through it, its place;
        # its outline measures nothing: no footprint for runs
        self.assertIsNone(footprint_mm(with_bars))
        self.assertEqual((with_bars.section.b_mm, with_bars.section.h_mm, with_bars.placement), (600.0, 600.0, (200.0, 300.0)))
        grid = with_bars.grid
        self.assertEqual((grid.status, grid.label, grid.offset_mm, grid.reasons),
                         ("located", "1/A", (0.0, 0.0), ("detail_outline_placed_about_its_axes",)))
        self.assertEqual(footprint_mm(plain), (-600.0, -600.0, 600.0, 600.0))
        with_sides, _ = self.section_probe(outline, ("KZ-1", "600x600", *self.ANNOTATION),
                                           extra=lambda rows: {"side": rows.text("3%%13222", 196.0, 306.5, H, "COLU-YW")})
        self.assertIn("detail_content:side_bar_texts_beside", with_sides.section.reasons)

    def test_an_enlarged_drawing_places_its_column_about_its_axes(self) -> None:
        """截面注写 原位放大: the outline repeats the annotation at 1:50 on this 1:100 plan, enlarged
        about the axes through it, so its centre's offset from them is drawn twice as far."""

        def inside(outline):
            return lambda rows: {"bar": rows.circle(outline[0] + 2.0, outline[1] + 2.0, 0.4, "REIN-D")}

        cases = (
            # 600x600 standing 150 right of axis 1 and 100 below axis A: drawn 3 and 2 units off
            ("offset", (197.0, 292.0, 209.0, 304.0), "600x600", (600.0, 600.0), (201.5, 299.0), (150.0, -100.0)),
            # 500x700 drawn with h along x: the section keeps the outline's orientation
            ("turned", (193.0, 295.0, 207.0, 305.0), "500x700", (700.0, 500.0), (200.0, 300.0), (0.0, 0.0)),
        )
        for label, outline, text, sides, placed, offset in cases:
            with self.subTest(label):
                column, binding = self.section_probe(outline, ("KZ-1", text, *self.ANNOTATION), extra=inside(outline))
                self.assertEqual((column.section.status, column.section.detail_scale), ("detail_scale_outline", 50))
                self.assertEqual((column.section.b_mm, column.section.h_mm), sides)
                self.assertEqual(column.placement, placed)
                self.assertEqual(column.center, placed)
                self.assertEqual((column.grid.status, column.grid.label, column.grid.offset_mm), ("located", "1/A", offset))
                self.assertIn("detail_outline_placed_about_its_axes", column.grid.reasons)
                self.assertIsNone(footprint_mm(column))
                self.assertEqual(binding.section_agreement, NOT_COMPARED)
        self.assertIn("annotation_b_h_swapped", column.section.reasons)
        # no vertical axis crosses it: the column cannot be placed and keeps no offset
        outline = (224.0, 294.0, 236.0, 306.0)
        column, _ = self.section_probe(outline, ("KZ-1", "600x600", *self.ANNOTATION), extra=inside(outline))
        self.assertEqual((column.section.status, column.section.b_mm, column.placement), ("detail_scale_outline", 600.0, None))
        self.assertEqual(column.center, column.outline.center)
        self.assertIsNone(column.grid.offset_mm)
        self.assertEqual([reason for reason in column.grid.reasons if reason.startswith(("detail_outline", "outline_drawn"))],
                         ["detail_outline_no_vertical_axis_through_it", "outline_drawn_at_detail_scale"])

    def test_detail_scale_on_a_model_space_plan(self) -> None:
        def build(rows):
            return {"o": rows.rect(194.0, 294.0, 206.0, 306.0, "COLU"),
                    "stack": stack(rows, 207.0, 304.0, ("KZ-1", "600x600", *self.ANNOTATION)), **self.BARS(rows)}

        for k, unit in ((1.0, proven(100.0)), (100.0, proven(1.0))):
            reading, made, paper_scale = scaled_probe(build, k, unit)
            column = by_name(reading, made)["o"]
            self.assertEqual((paper_scale, column.mark.state, column.section.status, column.section.detail_scale),
                             (k, "bound_adjacent", "detail_scale_outline", 50))

    def test_an_enlarged_outline_above_the_size_range(self) -> None:
        big = (186.0, 286.0, 214.0, 314.0)          # 28 units: 2800 mm at 1:100, 700x700 at 1:25 (re-review m3)

        def build(text, bars=True, rival=False, at=(215.0, 312.0), leader=False):
            def draw(rows):
                made = {"o": rows.rect(*big, "COLU"), "stack": stack(rows, *at, ("KZ-1", text, *self.ANNOTATION))}
                if bars:
                    made["bar"] = rows.circle(188.0, 288.0, 0.4, "REIN-D")
                if rival:
                    made["kz2"] = rows.text("KZ-2", 185.0 - GLYPH * H * 4, 309.0, H, "COLU-TEXT")
                if leader:
                    made["leader"] = rows.line(at[0] - 0.5, at[1] + 0.5, 210.0, 310.0, "COLU-TEXT")
                return made

            return draw

        reading, made = probe_plan(build("700x700"))
        column = by_name(reading, made)["o"]
        self.assertEqual((column.mark.state, column.section.status, column.section.detail_scale), ("bound_adjacent", "detail_scale_outline", 25))
        self.assertEqual(reading.rejected_outlines, ())
        reading, made = probe_plan(build("700x700", at=(230.0, 330.0), leader=True))
        column = by_name(reading, made)["o"]
        self.assertEqual((column.mark.state, column.section.detail_scale), ("bound_leader", 25))
        # a label neither beside the outline nor leading into it keeps nothing out of the size filter
        reading, made = probe_plan(build("700x700", at=(230.0, 330.0)))
        self.assertEqual(([o.anchor for o, _ in reading.rejected_outlines], reading.instances), ([made["o"]], ()))
        self.assertEqual(strays(reading), {"KZ-1": "no_outline_within_reach"})
        for text, bars in (("700x700", False), ("600x600", True)):
            reading, made = probe_plan(build(text, bars))
            self.assertEqual(([o.anchor for o, _ in reading.rejected_outlines], reading.rejected_outlines[0][1]),
                             ([made["o"]], "size_out_of_range"), text)
            self.assertEqual(strays(reading), {"KZ-1": "outline_rejected_for_size"}, text)
        # kept for its label, the outline is bound to none: no millimetres, no offset
        reading, made = probe_plan(build("700x700", rival=True))
        column = by_name(reading, made)["o"]
        self.assertEqual((column.mark.state, column.section.status, column.section.b_mm, column.flags),
                         ("ambiguous", "size_out_of_range", None, ("outline_size_out_of_range",)))
        self.assertEqual((column.grid.offset_mm, column.grid.reasons), (None, ("outline_size_out_of_range",)))

    def test_enlarged_section_needs_a_standard_detail_scale(self) -> None:
        bars = lambda rows: {"bar": rows.circle(196.0, 296.0, 0.4, "REIN-D")}  # noqa: E731
        odd, _ = self.section_probe((195.5, 295.5, 204.5, 304.5), ("KZ-1", "600x600", *self.ANNOTATION), extra=bars)
        self.assertEqual((odd.section.status, odd.flags), ("measured", ("inline_section_mismatch",)))   # 1:66.7
        close, _ = self.section_probe((196.0, 296.0, 204.0, 304.0), ("KZ-1", "600x600", *self.ANNOTATION), extra=bars)
        self.assertEqual(close.section.status, "measured")   # 1:75 is no detail scale and 0.75 of the plan scale
        within, _ = self.section_probe((194.0, 294.0, 206.1, 306.1), ("KZ-1", "600x600", *self.ANNOTATION), extra=bars)
        self.assertEqual(within.section.detail_scale, 50)     # 1:49.6, within 1 %
        off, _ = self.section_probe((194.0, 294.0, 206.4, 306.4), ("KZ-1", "600x600", *self.ANNOTATION), extra=bars)
        self.assertEqual((off.section.status, off.flags), ("measured", ("inline_section_mismatch",)))   # 1:48.4

    def test_enlarged_section_needs_b_and_h_at_one_scale(self) -> None:
        column, _ = self.section_probe((194.0, 294.0, 206.0, 306.4), ("KZ-1", "600x600", *self.ANNOTATION),
                                       extra=lambda rows: {"bar": rows.circle(196.0, 296.0, 0.4, "REIN-D")})
        self.assertEqual((column.section.status, column.flags), ("measured", ("inline_section_mismatch",)))   # 1:50 by 1:48.4

    def test_inline_section_tolerance(self) -> None:
        close, binding = self.section_probe((196.5, 296.5, 203.52, 303.5), ("KZ-1", "700x700", *self.ANNOTATION))
        self.assertEqual((close.section.b_mm, close.flags, binding.section_agreement), (702.0, (), AGREE))
        off, binding = self.section_probe((196.5, 296.5, 203.6, 303.5), ("KZ-1", "700x700", *self.ANNOTATION))
        self.assertEqual((off.section.b_mm, off.flags, binding.section_agreement), (710.0, ("inline_section_mismatch",), CONFLICT))

    def test_enlarged_section_must_be_well_below_the_plan_scale(self) -> None:
        def build(rows):
            return {"o": rows.rect(188.0, 288.0, 212.0, 312.0, "COLU"),
                    "stack": stack(rows, 213.0, 310.0, ("KZ-1", "600x600", *self.ANNOTATION)),
                    "bar": rows.circle(190.0, 290.0, 0.4, "REIN-D")}

        reading, made = probe_plan(build, unit=proven(30.0))   # 24 units: 720 at the plan's 1:30, 600 at 1:25
        column = by_name(reading, made)["o"]
        self.assertEqual((column.section.status, column.section.b_mm, column.flags), ("measured", 720.0, ("inline_section_mismatch",)))
        reading, made = probe_plan(build)                      # the same drawing on a 1:100 plan: a 1:25 detail
        self.assertEqual(by_name(reading, made)["o"].section.detail_scale, 25)

    def test_enlarged_section_drawn_turned(self) -> None:
        column, _ = self.section_probe((193.0, 295.0, 207.0, 305.0), ("KZ-1", "500x700", *self.ANNOTATION),
                                       extra=lambda rows: {"bar": rows.circle(195.0, 297.0, 0.4, "REIN-D")})
        self.assertEqual(column.section.status, "detail_scale_outline")
        self.assertIn("annotation_b_h_swapped", column.section.reasons)
        self.assertEqual(column.flags, ("enlarged_section_detail", "enlarged_section_rotated"))

    def test_inline_section_turned_90_agrees_with_medium_confidence(self) -> None:
        column, binding = self.section_probe((196.5, 297.0, 203.5, 303.0), ("KZ-1", "600x700", *self.ANNOTATION))
        self.assertEqual((column.section.b_mm, column.section.h_mm, column.section.reasons), (700.0, 600.0, ("inline_section_turned_90",)))
        self.assertEqual(column.flags, ("inline_section_rotated",))
        self.assertEqual([link.section_match for link in binding.rows], ["rotated"])
        self.assertEqual((binding.section_agreement, binding.confidence_class), (AGREE, "medium"))
        self.assertIn("section_rotated_90", binding.reasons)

    def test_circle_sections(self) -> None:
        for text in ("D=700", "Φ700", "d700"):
            column, binding = self.section_probe(None, ("KZ-1", text, *self.ANNOTATION), circle=(200.0, 300.0, 3.5))
            self.assertEqual((column.outline.kind, column.section.diameter_mm, column.flags), ("circle", 700.0, ()), text)
            self.assertEqual(column.inline.section.shape, "circle")
            self.assertEqual((binding.section_agreement, binding.confidence_class), (AGREE, "high"), text)
        column, binding = self.section_probe(None, ("KZ-1", "Φ600", *self.ANNOTATION), circle=(200.0, 300.0, 3.5))
        self.assertEqual((column.flags, binding.section_agreement), (("inline_section_mismatch",), CONFLICT))
        # Φ350 fits a 1:50 drawing of the circle, but nothing is drawn inside it
        column, binding = self.section_probe(None, ("KZ-1", "Φ350", *self.ANNOTATION), circle=(200.0, 300.0, 3.5))
        self.assertEqual((column.section.status, column.section.diameter_mm, column.flags, binding.section_agreement),
                         ("measured", 700.0, ("inline_section_mismatch",), CONFLICT))
        self.assertEqual(column.section.reasons, ("inline_section_text_differs", "detail_scale_1:50_fits_without_detail_content"))
        column, binding = self.section_probe(None, ("KZ-1", "Φ350", *self.ANNOTATION), circle=(200.0, 300.0, 3.5),
                                             extra=lambda rows: {"bar": rows.circle(198.0, 300.0, 0.4, "REIN-D")})
        self.assertEqual((column.section.status, column.section.detail_scale, binding.section_agreement),
                         ("detail_scale_outline", 50, NOT_COMPARED))
        column, binding = self.section_probe(None, ("KZ-1", "700x700", *self.ANNOTATION), circle=(200.0, 300.0, 3.5))
        self.assertEqual((column.section.reasons, binding.section_agreement), (("inline_section_shape_differs",), CONFLICT))


class PlanFilterTests(unittest.TestCase):
    """Which outlines become instances, and why a view gives none (review minors)."""

    @staticmethod
    def column(rows) -> dict:
        return {"o": rows.rect(196.5, 296.5, 203.5, 303.5, "COLU"), "kz1": rows.text("KZ-1", 204.5, 298.5, H, "COLU-TEXT")}

    def test_size_filter_with_a_proven_unit(self) -> None:
        reading, made = probe_plan(lambda rows: {**self.column(rows), "big": rows.rect(100, 100, 130, 130, "COLU"),
                                                 "small": rows.rect(250, 250, 251, 251, "COLU")})
        self.assertEqual(list(by_name(reading, made)), ["o"])
        self.assertEqual({(o.anchor, why) for o, why in reading.rejected_outlines},
                         {(made["big"], "size_out_of_range"), (made["small"], "size_out_of_range")})

    def test_size_filter_on_paper_without_a_unit(self) -> None:
        reading, made = probe_plan(lambda rows: {**self.column(rows), "huge": rows.rect(100, 100, 180, 180, "COLU"),
                                                 "tiny": rows.rect(250, 250, 250.5, 250.5, "COLU")}, unit=UNKNOWN_UNIT)
        self.assertEqual(list(by_name(reading, made)), ["o"])
        self.assertEqual({why for _, why in reading.rejected_outlines}, {"size_out_of_range_on_paper"})
        self.assertEqual(len(reading.rejected_outlines), 2)

    def test_tables_are_clustered(self) -> None:
        def build(origins, extra):
            def draw(rows):
                for x0, y0 in origins:
                    for k in range(4):
                        rows.line(x0, y0 + 10 * k, x0 + 60, y0 + 10 * k, "TAB")
                        rows.line(x0 + 20 * k, y0, x0 + 20 * k, y0 + 30, "TAB")
                return {**self.column(rows), **extra(rows)}

            return draw

        reading, made = probe_plan(build(((60, 60), (900, 600)), lambda rows: {"in_table": rows.rect(62, 62, 68, 68, "COLU")}))
        self.assertEqual(list(by_name(reading, made)), ["o"])
        self.assertEqual([(o.anchor, why) for o, why in reading.rejected_outlines], [(made["in_table"], "inside_schedule_area")])
        # two tables 20 paper mm apart: an outline between them is in neither
        reading, made = probe_plan(build(((60, 60), (140, 60)), lambda rows: {"between": rows.rect(125, 70, 132, 77, "COLU")}))
        self.assertEqual(sorted(by_name(reading, made)), ["between", "o"])
        self.assertEqual(len(reading.rejected_outlines), 0)

    def test_reasons_when_nothing_is_read(self) -> None:
        reading, _ = probe_plan(lambda rows: {"o": rows.rect(196.5, 296.5, 203.5, 303.5, "S-COLS"),
                                              "kz1": rows.text("KZ-1", 204.5, 298.5, H, "S-COLS-TEXT")})
        self.assertEqual((reading.status, reading.instances), ("read", ()))
        self.assertEqual(reading.reasons, ("no_outlines_on_column_layers", "outlines_on_unmapped_layers:S-COLS"))
        self.assertEqual(strays(reading), {"KZ-1": "no_outline_within_reach"})
        reading, _ = probe_plan(lambda rows: {"o": rows.rect(150, 250, 190, 290, "COLU"),
                                              "kz1": rows.text("KZ-1", 191, 260, H, "COLU-TEXT")})
        self.assertEqual(reading.reasons, ("all_outlines_rejected",))
        reading, _ = probe_plan(lambda rows: {}, title="标高4.150m处现浇板配筋图")
        self.assertEqual((reading.status, reading.reasons), ("not_a_column_plan", ("view_type:slab_plan",)))
        reading, _ = probe_plan(lambda rows: {"o": rows.rect(296.5, 296.5, 303.5, 303.5, "COLU")})
        self.assertEqual((reading.status, reading.reasons), ("no_column_marks", ("no_column_family_marks",)))
        reading, _ = probe_plan(lambda rows: {"kz1": rows.text("KZ-1", 204.5, 298.5, H, "COLU-TEXT")})
        self.assertEqual((reading.status, reading.instances), ("read", ()))
        self.assertEqual(plan_coverage([reading])["08/99"]["views_without_instances"], 1)

    def test_grid_reach_and_unlabelled_axes(self) -> None:
        reading, _ = probe_plan(lambda rows: {"o": rows.rect(516.5, 296.5, 523.5, 303.5, "COLU"),
                                              "kz1": rows.text("KZ-1", 524.5, 298.5, H, "COLU-TEXT")})
        grid = reading.instances[0].grid
        self.assertEqual((grid.status, grid.x_axis, grid.y_axis.label, grid.offset_mm), ("partial", None, "A", (None, 0.0)))
        self.assertEqual(grid.reasons, ("nearest_vertical_axis_out_of_reach",))
        reading, _ = probe_plan(self.column, axes="unlabelled")
        grid = reading.instances[0].grid
        self.assertEqual((grid.status, grid.x_axis, grid.y_axis, grid.offset_mm), ("axes_unlabeled", None, None, None))
        self.assertEqual(grid.reasons, ("no_labelled_vertical_axis", "no_labelled_horizontal_axis"))
        reading, _ = probe_plan(self.column, axes="none")
        self.assertEqual((reading.instances[0].grid.status, reading.instances[0].grid.reasons), ("no_axes", ("view_has_no_axes",)))

    def test_grid_reach_with_one_labelled_axis(self) -> None:
        # no bay to measure: the reach is 100 paper mm
        reading, made = probe_plan(lambda rows: {
            "near": rows.rect(276.5, 296.5, 283.5, 303.5, "COLU"), "kz1": rows.text("KZ-1", 284.5, 298.5, H, "COLU-TEXT"),
            "far": rows.rect(316.5, 296.5, 323.5, 303.5, "COLU"), "kz2": rows.text("KZ-2", 324.5, 298.5, H, "COLU-TEXT"),
        }, axes="single")
        found = by_name(reading, made)
        self.assertEqual((found["near"].grid.label, found["near"].grid.offset_mm), ("1/A", (8000.0, 0.0)))
        self.assertEqual((found["far"].grid.x_axis, found["far"].grid.reasons), (None, ("nearest_vertical_axis_out_of_reach",)))

    def test_grid_reach_is_the_largest_bay(self) -> None:
        def build(rows):
            add_axes(rows, (200, 230, 400), (300, 400), "123", "AB")       # bays of 30 and 170 units
            return {"o": rows.rect(271.5, 296.5, 278.5, 303.5, "COLU"), "kz1": rows.text("KZ-1", 279.5, 298.5, H, "COLU-TEXT")}

        reading, made = probe_plan(build, axes="none")
        grid = by_name(reading, made)["o"].grid
        self.assertEqual((grid.status, grid.label, grid.offset_mm), ("located", "2/A", (4500.0, 0.0)))


# --------------------------------------------------------------------------- synthetic: schedule and binding


class ColumnScheduleSyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rows, cls.made = schedule_rows()
        cls.view = only_view(sheet_of(rows, "SCH01", "12/99"), lambda v: v.view_type == "column_schedule")
        cls.reading = read_column_schedule(cls.view, detail_unit=proven(25.0))
        cls.by_detail = {row.detail_handle: row for row in cls.reading.rows}

    def test_one_row_per_detail(self) -> None:
        self.assertEqual(self.reading.status, "read")
        self.assertEqual(len(self.reading.rows), 6)
        self.assertTrue(all(row.state == "parsed" for row in self.reading.rows), [row.issues for row in self.reading.rows])
        self.assertEqual(self.reading.unassigned_marks, ())

    def test_fields_and_handles(self) -> None:
        row = self.by_detail[self.made["a1_detail"]]
        mark, section, bars, stirrup = self.made["a1_texts"]
        self.assertEqual((row.mark, row.mark_handle, row.header_mark), ("KZ-1", mark, "KZ-1"))
        self.assertEqual((row.section.value, row.section.handle, row.section_mm), ("700x700", section, (700.0, 700.0)))
        self.assertEqual((row.longitudinal.raw, row.longitudinal.count, row.longitudinal.grade_code, row.longitudinal.diameter_mm),
                         ("16%%13925", 16, 139, 25))
        self.assertEqual(row.longitudinal.handle, bars)
        self.assertEqual((row.stirrup.diameter_mm, row.stirrup.spacing_dense_mm, row.stirrup.spacing_mm, row.stirrup.handle),
                         (10, None, 100, stirrup))
        self.assertEqual(row.elevation.raw, "基础顶面 - (-0.050)")
        self.assertEqual((row.elevation.lower.name, row.elevation.lower.value_m, row.elevation.upper.value_m), ("基础顶面", None, -0.05))
        self.assertEqual(row.elevation_text.handle, self.made["a1_range"])
        self.assertEqual((row.detail_check.status, row.detail_check.detail_mm), ("agree", (700.0, 700.0)))
        self.assertEqual(row.cell.basis, "grid_lines")
        self.assertIn(self.made["a1_detail"], row.handles)

    def test_range_text_on_any_layer_and_separator(self) -> None:
        tilde = self.by_detail[self.made["a2_detail"]]
        self.assertEqual((tilde.elevation.separator, tilde.elevation_text.layer), ("~", "TAB-TEXT"))
        self.assertEqual(tilde.stirrup.spacing_dense_mm, 100)
        self.assertEqual(tilde.stirrup.spacing_mm, 200)
        word = self.by_detail[self.made["b1_detail"]]
        self.assertEqual((word.elevation.separator, word.elevation.lower.value_m, word.elevation.upper.value_m), ("至", -0.05, 7.75))

    def test_header_alias_is_reported_not_merged(self) -> None:
        row = self.by_detail[self.made["b1_detail"]]
        self.assertEqual((row.mark, row.header_mark), ("KZ-9", "LZ-9"))
        self.assertIn("mark_alias_conflict", row.issues)
        self.assertEqual(row.header_handles, (self.made["b_header"],))
        sides = {bar.handle: bar.position for bar in row.side_bars}
        self.assertEqual(sides, {self.made["b1_side_b"]: "b_side", self.made["b1_side_h"]: "h_side"})

    def test_continuity_and_counts(self) -> None:
        continuity = {item.mark_key: item for item in schedule_continuity(self.reading.rows)}
        self.assertEqual(continuity["KZ1"].status, "continuous")
        self.assertEqual(continuity["KZ5"].status, "continuous")
        self.assertEqual(continuity["KZ1"].rows, (self.made["a1_detail"], self.made["a2_detail"]))
        counts = schedule_counts(self.reading.rows)
        self.assertEqual((counts["rows"], counts["marks"], counts["alias_conflicts"], counts["lower_named:基础顶面"]), (6, 4, 1, 1))

    def test_detail_conflict_is_flagged(self) -> None:
        unit = proven(20.0)
        reading = read_column_schedule(self.view, detail_unit=unit)
        row = next(r for r in reading.rows if r.detail_handle == self.made["a1_detail"])
        self.assertEqual(row.detail_check.status, "conflict")
        self.assertIn("detail_size_conflict", row.issues)

    def test_row_dict_keeps_composite_bars_and_side_bars(self) -> None:
        row = self.by_detail[self.made["b1_detail"]]
        sides = row.as_dict()["side_bars"]
        self.assertEqual([(s["position"], s["count"], s["diameter_mm"], s["bar_code"], s["state"]) for s in sides],
                         [("b_side", 2, 20, 139, "found"), ("h_side", 1, 20, 139, "found")])
        composite = replace(row, longitudinal=parse_bars("4%%13225+8%%13222", "4%%13225+8%%13222", "H9"))
        bars = composite.as_dict()["longitudinal"]
        self.assertEqual((bars["count"], bars["diameter_mm"]), (12, None))
        self.assertEqual([(p["count"], p["bar_code"], p["diameter_mm"]) for p in bars["parts"]], [(4, 132, 25), (8, 132, 22)])
        json.dumps([r.as_dict() for r in self.reading.rows], ensure_ascii=False)


class ScheduleGridTests(unittest.TestCase):
    """Table lines and detail checks of a one-cell schedule."""

    @staticmethod
    def rows_with_ranges(ranges) -> list:
        """Copies of the one-cell row, one per range text (distinct detail handles)."""

        row = one_cell_schedule()[0].rows[0]
        return [replace(row, elevation=parse_level_range(text), detail=replace(row.detail, anchor=f"{0x5000 + k:X}"))
                for k, text in enumerate(ranges)]

    def test_one_cell(self) -> None:
        reading, made = one_cell_schedule()
        row = reading.rows[0]
        self.assertEqual((row.mark, row.section_mm, row.elevation.raw), ("KZ-1", (600.0, 700.0), "4.150-7.750"))
        self.assertEqual((row.cell.basis, row.elevation_basis, row.issues), ("grid_lines", "range_band", ()))
        self.assertEqual((row.detail_check.status, row.detail_check.detail_mm), ("agree", (600.0, 700.0)))

    def test_table_lines_with_a_drafting_gap_are_one_line(self) -> None:
        reading, _ = one_cell_schedule(split_below=True)
        row = reading.rows[0]
        self.assertEqual((row.cell.basis, row.elevation_basis, row.issues), ("grid_lines", "range_band", ()))

    def test_table_lines_one_unit_apart_stay_apart(self) -> None:
        rows = Rows()
        for y in (200.0, 201.0, 230.0):
            rows.line(0, y, 50, y, "TAB")
        rows.line(0, 230.02, 20, 230.02, "TAB")
        rows.line(20.03, 230.0, 50, 230.0, "TAB")
        sheet = sheet_of(rows.rows, "GRID1", "13/99")
        grid = _TableGrid(sheet.entities, GRID_TOLERANCE)
        self.assertEqual([(round(run.coord, 2), run.lo, run.hi) for run in grid.h], [(200.0, 0.0, 50.0), (201.0, 0.0, 50.0), (230.01, 0.0, 50.0)])

    def test_detail_drawn_turned(self) -> None:
        reading, _ = one_cell_schedule((110, 322, 138, 346))
        row = reading.rows[0]
        self.assertEqual((row.detail_check.status, row.detail_check.reasons), ("rotated", ("detail_drawn_turned_90",)))
        self.assertIn("detail_rotated", row.issues)
        counts = schedule_counts(reading.rows)
        self.assertEqual((counts["detail_agree"], counts["detail_rotated"], counts["detail_conflict"]), (0, 1, 0))

    def test_circle_detail(self) -> None:
        reading, _ = one_cell_schedule((110, 320, 134, 344), section="D=600")
        row = reading.rows[0]
        self.assertEqual((row.section.shape, row.section.diameter_mm, row.section_mm), ("circle", 600.0, None))
        self.assertEqual((row.detail_check.status, row.detail_check.reasons), ("conflict", ("section_shape_differs",)))


class CrossBindingSyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rows, cls.plan_made = column_plan_rows()
        view = only_view(sheet_of(rows, "COLP1", "08/99"), lambda v: v.view_type == "column_plan")
        cls.plan = read_column_plan(view, unit=proven(100.0))
        rows, cls.made = schedule_rows()
        schedule_view = only_view(sheet_of(rows, "SCH01", "12/99"), lambda v: v.view_type == "column_schedule")
        cls.schedule = read_column_schedule(schedule_view, detail_unit=proven(25.0))
        cls.result = cross_bind(cls.plan.instances, cls.schedule.rows)

    def binding(self, key):
        handle = self.plan_made[key][0] if isinstance(self.plan_made[key], list) else self.plan_made[key]
        return self.result.binding_for(handle)

    def test_agree_with_touching_segment_excluded(self) -> None:
        binding = self.binding("c1")
        self.assertEqual((binding.section_agreement, binding.confidence_class), (AGREE, "high"))
        self.assertEqual([link.row.detail_handle for link in binding.rows], [self.made["a2_detail"]])

    def test_conflict_partial_and_unbound(self) -> None:
        self.assertEqual(self.binding("c2").section_agreement, CONFLICT)
        partial = self.binding("c5")
        self.assertEqual(partial.section_agreement, PARTIAL)
        self.assertEqual({link.section_match for link in partial.rows}, {"equal", "different"})
        for key in ("c3", "c4"):
            binding = self.binding(key)
            self.assertEqual((binding.section_agreement, binding.confidence_class, binding.rows), (NOT_COMPARED, "low", ()))

    def test_alias_conflict(self) -> None:
        binding = self.binding("c6")
        self.assertEqual(binding.section_agreement, MARK_ALIAS_CONFLICT)
        self.assertEqual(binding.rows, ())
        alias = binding.alias_conflicts[0]
        self.assertEqual((alias.plan_mark, alias.schedule_mark, alias.header_mark, alias.detail_handle, alias.section_match),
                         ("LZ-9", "KZ-9", "LZ-9", self.made["b1_detail"], "equal"))
        self.assertEqual(len(self.result.alias_conflicts), 1)

    def test_no_schedule_and_summary(self) -> None:
        rows = [row for row in self.schedule.rows if row.mark_key != "KZ2"]
        result = cross_bind(self.plan.instances, rows)
        self.assertEqual(result.binding_for(self.plan_made["c2"][0]).section_agreement, NO_SCHEDULE)
        summary = binding_summary(self.result.bindings)
        self.assertEqual(summary["total"]["instances"], 6)
        self.assertEqual(summary["total"]["agreement:agree"], 1)
        json.dumps([binding.as_dict() for binding in self.result.bindings], ensure_ascii=False)

    def test_excluded_rows_are_recorded(self) -> None:
        binding = self.binding("c1")
        self.assertEqual([(link.row.detail_handle, link.relation.relation) for link in binding.excluded],
                         [(self.made["a1_detail"], "disjoint")])
        self.assertEqual([row["detail_handle"] for row in binding.as_dict()["excluded_rows"]], [self.made["a1_detail"]])
        self.assertIsInstance(self.result.named_levels, type(self.result.level_scopes))
        with self.assertRaises(TypeError):
            self.result.named_levels["x"] = None


class BorrowingScopeTests(unittest.TestCase):
    """Which numbers a bare level name may borrow, and what caps the confidence (review M3, M4, M6)."""

    @classmethod
    def setUpClass(cls) -> None:
        rows, made = column_plan_rows()
        plan = read_column_plan(only_view(sheet_of(rows, "COLP1", "11/99"), lambda v: v.view_type == "column_plan"),
                                unit=proven(100.0))
        rows, _ = schedule_rows()
        schedule = read_column_schedule(only_view(sheet_of(rows, "SCH01", "12/99"), lambda v: v.view_type == "column_schedule"),
                                        detail_unit=proven(25.0))
        anchors = {instance.anchor: instance for instance in plan.instances}
        cls.column = replace(anchors[made["c1"]], elevation_range=parse_level_range("主屋面至楼电梯屋面(标高26.20m)"))
        cls.peer = replace(anchors[made["c4"]], view_key="lower",
                           elevation_range=parse_level_range("标高15.250m至主屋面(标高22.50m)"))
        kz1 = [row for row in schedule.rows if row.mark_key == "KZ1"]
        cls.below = replace(kz1[0], elevation=parse_level_range("7.750 - 22.450"))
        cls.above = replace(kz1[1], elevation=parse_level_range("22.450 - 31.600"))
        cls.other_mark = replace(kz1[0], mark="KZ-77", mark_key="KZ77")

    def bind(self, extra_instances=(), extra_rows=()):
        result = cross_bind([self.column, *extra_instances], [self.below, self.above, *extra_rows])
        return result.binding_for(self.column.anchor, "COLP1")

    def relations(self, binding):
        return {link.row.elevation.raw: (link.relation.relation, link.relation.decided_by) for link in (*binding.rows, *binding.excluded)}

    def scoped(self, text: str):
        """A peer on the column's own drawing whose title range is ``text``."""

        return replace(self.peer, elevation_range=parse_level_range(text))

    def test_without_a_number_the_relation_stays_open(self) -> None:
        binding = self.bind()
        self.assertEqual(self.relations(binding)["7.750 - 22.450"], ("undetermined", ()))
        # the open row has other bars than the proven one, so the bars here are a guess (re-review m1)
        self.assertEqual((binding.confidence_class, binding.reasons), ("medium", (
            "range_relation_undetermined", "undetermined_row_differs:longitudinal", "undetermined_row_differs:stirrup",
        )))
        same = replace(self.below, longitudinal=self.above.longitudinal, stirrup=self.above.stirrup)
        binding = cross_bind([self.column], [same, self.above]).binding_for(self.column.anchor, "COLP1")
        self.assertEqual((binding.confidence_class, binding.reasons), ("high", ("range_relation_undetermined",)))
        for change, field in ((dict(section=parse_section("650x650", "650x650", None)), None),
                              (dict(section=replace(self.below.section, state="missing", b_mm=None, h_mm=None)), "section"),
                              (dict(side_bars=(replace(self.above.longitudinal, position="b_side"),)), "side_bars")):
            binding = cross_bind([self.column], [replace(same, **change), self.above]).binding_for(self.column.anchor, "COLP1")
            if field is None:       # a section other than the outline's is a partial agreement, low
                self.assertEqual((binding.section_agreement, binding.confidence_class), (PARTIAL, "low"))
                continue
            self.assertEqual((binding.confidence_class, binding.reasons),
                             ("medium", ("range_relation_undetermined", f"undetermined_row_differs:{field}")), field)

    def test_a_number_on_the_same_drawing_is_borrowed_and_caps_confidence(self) -> None:
        binding = self.bind([self.peer])
        self.assertEqual(self.relations(binding)["7.750 - 22.450"], ("disjoint", ("named_level:主屋面",)))
        self.assertEqual([link.row.elevation.raw for link in binding.rows], ["22.450 - 31.600"])
        self.assertEqual((binding.confidence_class, binding.reasons), ("medium", ("range_decided_by_borrowed_level:主屋面",)))

    def test_numbers_of_other_drawings_are_not_borrowed(self) -> None:
        elsewhere = replace(self.peer, drawing_id="COLP9")
        on_schedule = replace(self.other_mark, elevation=parse_level_range("15.250-主屋面(22.500)"))
        for extra_instances, extra_rows in (([elsewhere], []), ([], [on_schedule])):
            binding = self.bind(extra_instances, extra_rows)
            self.assertEqual(self.relations(binding)["7.750 - 22.450"], ("undetermined", ()))
        result = cross_bind([self.column, elsewhere], [self.below, self.above])
        self.assertEqual(result.named_levels["主屋面"].value_m, 22.5)      # informational only
        self.assertNotIn("主屋面", result.level_scopes["COLP1"])

    def test_axis_scoped_numbers(self) -> None:
        self.assertEqual(self.column.grid.label, "1/A")
        self.assertTrue(scope_contains("1-2轴", self.column))
        self.assertTrue(scope_contains("A-B轴", self.column))
        self.assertFalse(scope_contains("9-10轴", self.column))
        self.assertFalse(scope_contains("1/A-B轴", self.column))
        borrowed = ("disjoint", ("named_level:主屋面",))
        # a scope on either axis counts; the only number on the drawing being out of scope, nothing is borrowed
        for scope, expected in (("1-2轴", borrowed), ("A-B轴", borrowed), ("9-10轴", ("undetermined", ()))):
            peer = self.scoped(f"{scope} 15.250-主屋面(22.500)")
            self.assertEqual(self.relations(self.bind([peer]))["7.750 - 22.450"], expected, scope)
        # a scoped number on another drawing is never borrowed (re-review n7)
        row = replace(self.other_mark, elevation=parse_level_range("1-2轴 15.250-主屋面(22.500)"))
        self.assertNotEqual(row.drawing_id, self.column.drawing_id)
        self.assertEqual(self.relations(self.bind([], [row]))["7.750 - 22.450"], ("undetermined", ()))
        elsewhere = replace(self.scoped("1-2轴 15.250-主屋面(22.500)"), drawing_id="COLP9")
        self.assertEqual(self.relations(self.bind([elsewhere]))["7.750 - 22.450"], ("undetermined", ()))

    def test_disagreeing_numbers_drop_the_name(self) -> None:
        scoped = self.scoped("1-2轴 15.250-主屋面(22.800)")
        self.assertEqual(self.relations(self.bind([self.peer, scoped]))["7.750 - 22.450"], ("undetermined", ()))
        # a name dropped for disagreeing stays dropped, whatever agrees with it later
        peers = [self.scoped(f"1-2轴 15.250-主屋面({value})") for value in ("22.500", "22.800", "22.500")]
        self.assertEqual(self.relations(self.bind(peers))["7.750 - 22.450"], ("undetermined", ()))

    def test_a_row_borrows_numbers_on_its_own_drawing(self) -> None:
        column = replace(self.column, elevation_range=parse_level_range("15.250-22.450"))
        below = replace(self.below, elevation=parse_level_range("7.750-主屋面"))
        above = replace(self.above, elevation=parse_level_range("主屋面-31.600"))
        named = replace(self.other_mark, elevation=parse_level_range("15.250-主屋面(22.500)"))
        self.assertEqual(named.drawing_id, below.drawing_id)
        binding = cross_bind([column], [below, above, named]).binding_for(column.anchor, "COLP1")
        self.assertEqual(self.relations(binding), {"7.750-主屋面": ("overlap", ("named_level:主屋面",)),
                                                   "主屋面-31.600": ("disjoint", ("named_level:主屋面",))})
        self.assertEqual((binding.confidence_class, binding.reasons), ("medium", ("range_decided_by_borrowed_level:主屋面",)))

    def test_a_joint_decision_caps_confidence(self) -> None:
        column = replace(self.column, elevation_range=parse_level_range("标高15.250m至主屋面(标高22.50m)"))
        above = replace(self.above, elevation=parse_level_range("22.450 - 26.200"))
        binding = cross_bind([column], [self.below, above]).binding_for(column.anchor, "COLP1")
        self.assertEqual(self.relations(binding)["22.450 - 26.200"], ("disjoint", ("joint_within_0.1m",)))
        self.assertEqual((binding.confidence_class, binding.reasons), ("medium", ("range_decided_by_joint_tolerance",)))
        plain = cross_bind([column], [self.below, above], joint_tolerance_m=None).binding_for(column.anchor, "COLP1")
        self.assertEqual(len(plain.rows), 2)
        self.assertEqual((plain.section_agreement, plain.confidence_class, plain.reasons), (AGREE, "high", ()))

    def test_a_row_turned_90_caps_confidence_beside_an_equal_one(self) -> None:
        column = replace(self.column, elevation_range=parse_level_range("标高15.250m至主屋面(标高22.50m)"),
                         section=replace(self.column.section, b_mm=600.0, h_mm=700.0))
        below = replace(self.below, section=parse_section("600x700", "600x700", self.below.section.handle))
        above = replace(self.above, elevation=parse_level_range("22.450 - 26.200"),
                        section=parse_section("700x600", "700x600", self.above.section.handle))
        binding = cross_bind([column], [below, above], joint_tolerance_m=None).binding_for(column.anchor, "COLP1")
        self.assertEqual([(link.relation.relation, link.section_match) for link in binding.rows],
                         [("overlap", "equal"), ("overlap", "rotated")])
        self.assertEqual((binding.section_agreement, binding.confidence_class, binding.reasons),
                         (AGREE, "medium", ("section_rotated_90",)))


class LevelRelationTests(unittest.TestCase):
    def rel(self, a: str, b: str, **kw) -> str:
        return range_relation(parse_level_range(a), parse_level_range(b), **kw).relation

    def test_numeric(self) -> None:
        self.assertEqual(self.rel("-0.050 - 7.750", "7.750 - 22.450"), "disjoint")
        self.assertEqual(self.rel("-0.050 - 7.750", "4.150 - 11.500"), "overlap")
        # two plain numbers are never joined: a real 50 mm overlap stays an overlap
        self.assertEqual(self.rel("15.250 - 22.500", "22.450 - 26.200"), "overlap")
        self.assertEqual(self.rel("4.150-7.750", "7.700-11.500"), "overlap")
        self.assertEqual(self.rel("22.450-22.500", "22.450-22.500"), "overlap")

    def test_joint_needs_a_name_with_its_number(self) -> None:
        joined = range_relation(parse_level_range("15.250 - 主屋面(22.500)"), parse_level_range("22.450 - 26.200"))
        self.assertEqual(joined.relation, "disjoint")
        self.assertIn("joint_within_0.1m", joined.basis)
        self.assertEqual(joined.decided_by, ("joint_within_0.1m",))
        self.assertEqual(joined.as_dict()["decided_by"], ["joint_within_0.1m"])
        self.assertEqual(self.rel("15.250 - 主屋面(22.500)", "22.450 - 26.200", joint_tolerance_m=None), "overlap")
        self.assertEqual(self.rel("22.500 - 26.200", "15.250 - 主屋面(22.550)"), "disjoint")

    def test_joint_does_not_hide_a_real_overlap(self) -> None:
        self.assertEqual(self.rel("15.250 - 主屋面(22.500)", "21.800 - 26.200"), "overlap")
        self.assertEqual(self.rel("15.250 - 主屋面(22.500)", "22.400 - 26.200"), "overlap")
        # 0.1 m apart is two levels, also where the float difference is 0.0999…
        self.assertEqual(self.rel("15.250 - 主屋面(26.200)", "26.100 - 30.000"), "overlap")
        # a range itself no longer than the joint is never joined away
        self.assertEqual(self.rel("22.450 - 主屋面(22.500)", "22.450 - 22.500"), "overlap")

    def test_reversed_ranges_are_swapped(self) -> None:
        relation = range_relation(parse_level_range("11.500-4.150"), parse_level_range("7.750-15.250"))
        self.assertEqual(relation.relation, "overlap")
        self.assertIn("reversed_range_swapped", relation.basis)
        self.assertEqual(self.rel("标高11.500m至标高4.150m", "15.250-18.850"), "disjoint")
        self.assertEqual(self.rel("4.150-11.500", "7.750--0.050"), "overlap")

    def test_contradictory_order_bounds(self) -> None:
        siblings = [parse_level_range(t) for t in ("楼梯屋面-26.200", "30.400-楼梯屋面")]
        bound = symbol_bounds(siblings)["楼梯屋面"]
        self.assertTrue(bound.contradictory)
        relation = range_relation(siblings[0], parse_level_range("20.000-21.000"), symbols=symbol_bounds(siblings))
        self.assertEqual(relation.relation, "undetermined")
        self.assertIn("contradictory_order:楼梯屋面", relation.basis)
        self.assertFalse(symbol_bounds(siblings[:1])["楼梯屋面"].contradictory)
        # the written order is what contradicts, so nothing that rests on it decides (re-review m2)
        relation = range_relation(parse_level_range("楼梯屋面-35.000"), parse_level_range("22.450-楼梯屋面"),
                                  symbols=symbol_bounds(siblings))
        self.assertEqual((relation.relation, relation.basis), ("undetermined", ("contradictory_order:楼梯屋面",)))
        relation = range_relation(parse_level_range("22.450 - 主屋面"), parse_level_range("主屋面 - 22.450"))
        self.assertEqual((relation.relation, relation.basis), ("undetermined", ("contradictory_order:主屋面",)))
        self.assertIsNone(parse_level_range("22.450 - 主屋面").overlaps(parse_level_range("主屋面 - 22.450")))
        named = named_levels([parse_level_range("15.250-主屋面(22.500)")])
        relation = range_relation(parse_level_range("22.450 - 主屋面"), parse_level_range("主屋面 - 22.450"), named=named)
        self.assertEqual((relation.relation, relation.evidence), ("undetermined", ()))
        self.assertEqual(self.rel("主屋面至屋面", "屋面至主屋面"), "undetermined")

    def test_a_name_with_two_numbers_is_unknown(self) -> None:
        title = "楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)"
        for other in ("楼电梯屋面 - 33.700", "22.450 - 楼电梯屋面"):
            relation = range_relation(parse_level_range(title), parse_level_range(other))
            self.assertEqual(relation.relation, "undetermined", other)
            self.assertIn("name_with_two_numbers:楼电梯屋面", relation.basis)
            self.assertNotIn("same_name", relation.basis)
        self.assertEqual(self.rel(title, "33.700 - 楼电梯屋面"), "disjoint")      # by its numbers alone
        named = named_levels([parse_level_range("30.400-楼电梯屋面(31.600)")])
        relation = range_relation(parse_level_range(title), parse_level_range("楼电梯屋面 - 33.700"), named=named)
        self.assertEqual((relation.relation, relation.decided_by), ("undetermined", ()))

    def test_equal_single_levels_overlap(self) -> None:
        for a, b, expected in (("22.500", "主屋面(22.500)", "overlap"), ("22.500", "22.500", "overlap"),
                               ("主屋面", "主屋面(22.500)", "overlap"), ("22.500", "22.450", "disjoint"),
                               ("主屋面", "屋面", "undetermined"), ("22.500", "15.250-22.500", "disjoint")):
            self.assertEqual(self.rel(a, b), expected, (a, b))
            self.assertEqual(self.rel(b, a), expected, (b, a))
            base = parse_level_range(a).overlaps(parse_level_range(b))
            self.assertEqual(expected, {True: "overlap", False: "disjoint", None: "undetermined"}[base], (a, b))

    def test_ranges_between_two_names(self) -> None:
        relation = range_relation(parse_level_range("主屋面至屋面"), parse_level_range("主屋面至屋面"))
        self.assertEqual((relation.relation, relation.basis), ("overlap", ("order_of_names",)))
        self.assertEqual(self.rel("主屋面至屋面", "屋面至楼梯屋面"), "disjoint")
        self.assertEqual(self.rel("主屋面至屋面", "楼梯屋面至机房屋面"), "undetermined")
        self.assertEqual(self.rel("主屋面至楼梯屋面", "主屋面至屋面"), "overlap")

    def test_joint_gate_after_equal_names(self) -> None:
        # by its equal name "22.450 - 主屋面" is 0.05 m long: no joint, the base's overlap (re-review n4)
        relation = range_relation(parse_level_range("15.250 - 主屋面(22.500)"), parse_level_range("22.450 - 主屋面"))
        self.assertEqual((relation.relation, relation.decided_by), ("overlap", ()))
        self.assertTrue(parse_level_range("15.250 - 主屋面(22.500)").overlaps(parse_level_range("22.450 - 主屋面")))
        self.assertEqual(self.rel("22.450 - 主屋面", "主屋面(22.500) - 26.200"), "disjoint")
        rows = ScheduleGridTests.rows_with_ranges(("15.250 - 主屋面(22.500)", "22.450 - 主屋面"))
        joint = schedule_continuity(rows)[0]
        self.assertEqual((joint.status, joint.joints[0].relation), ("broken", "overlap"))

    def test_a_borrowed_number_can_need_the_joint(self) -> None:
        named = named_levels([parse_level_range("15.250-主屋面(22.500)")])
        relation = range_relation(parse_level_range("18.850 - 主屋面"), parse_level_range("22.450 - 26.200"), named=named)
        self.assertEqual((relation.relation, relation.decided_by), ("disjoint", ("named_level:主屋面", "joint_within_0.1m")))

    def test_same_name_ends(self) -> None:
        relation = range_relation(parse_level_range("楼梯屋面-35.000"), parse_level_range("22.450-楼梯屋面"))
        self.assertEqual(relation.relation, "disjoint")
        self.assertIn("same_name", relation.basis)
        self.assertEqual(self.rel("楼梯屋面-35.000", "22.450-楼电梯屋面"), "undetermined")

    def test_symbolic_ends(self) -> None:
        self.assertEqual(self.rel("基础顶面至标高7.750m", "基础顶面 - (-0.050)"), "overlap")
        self.assertEqual(self.rel("基础顶面至标高7.750m", "22.450-楼梯屋面"), "disjoint")
        self.assertEqual(self.rel("主屋面至楼电梯屋面(标高26.20m)", "22.450-楼梯屋面"), "undetermined")
        self.assertEqual(self.rel("30.400~33.700", "22.450-楼梯屋面"), "undetermined")

    def test_named_level_borrowing_requires_agreement(self) -> None:
        sources = [parse_level_range("18.850-主屋面（22.500）"), parse_level_range("标高15.250m至主屋面(标高22.50m)")]
        named = named_levels(sources)
        self.assertEqual(named["主屋面"].value_m, 22.5)
        relation = range_relation(parse_level_range("主屋面至楼电梯屋面(标高26.20m)"), parse_level_range("7.750 - 22.450"), named=named)
        self.assertEqual(relation.relation, "disjoint")
        self.assertIn("named_level:主屋面", relation.basis)
        mixed = named_levels([parse_level_range("楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)")])
        self.assertNotIn("楼电梯屋面", mixed)

    def test_segment_joints(self) -> None:
        a, b = parse_level_range("22.450-楼梯屋面"), parse_level_range("楼梯屋面 - 30.400")
        self.assertEqual(end_relation(a.upper, b.lower), ("joined", "same_name"))
        c = parse_level_range("30.400~33.700")
        self.assertEqual(end_relation(a.upper, c.lower)[0], "undetermined")

    def test_annotation_grammar(self) -> None:
        self.assertEqual(annotation_kind("700x700"), "section")
        self.assertEqual(annotation_kind("16%%13925"), "longitudinal")
        self.assertEqual(annotation_kind("φ10@100/200"), "stirrup")
        self.assertIsNone(annotation_kind("700"))
        bars = parse_bars("4%%13925+12%%13922", "4%%13925+12%%13922", "H1")
        self.assertEqual((bars.count, bars.grade_code, bars.diameter_mm, len(bars.parts)), (16, 139, None, 2))
        legs = parse_stirrup("φ8@100(4x4)", "φ8@100(4x4)", "H2")
        self.assertEqual((legs.spacing_mm, legs.legs, legs.grade_code), (100, "4x4", None))

    def test_continuity_uses_the_cross_binding_joint(self) -> None:
        rows = ScheduleGridTests.rows_with_ranges(("15.250 - 主屋面(22.500)", "22.450 - 26.200"))
        joint = schedule_continuity(rows)[0]
        self.assertEqual((joint.status, joint.joints[0].relation, joint.joints[0].basis), ("continuous", "joined", "joint_within_0.1m"))
        self.assertEqual(schedule_continuity(rows, joint_tolerance_m=None)[0].joints[0].relation, "overlap")
        plain = schedule_continuity(ScheduleGridTests.rows_with_ranges(("15.250 - 22.500", "22.450 - 26.200")))[0]
        self.assertEqual((plain.status, plain.joints[0].relation), ("broken", "overlap"))
        reversed_ = ScheduleGridTests.rows_with_ranges(("7.750 - 4.150", "-0.050 - 4.150"))
        continuity = schedule_continuity(reversed_)[0]
        self.assertEqual((continuity.status, continuity.rows), ("continuous", tuple(r.detail_handle for r in reversed_[::-1])))
        self.assertEqual(schedule_counts(reversed_)["reversed_ranges"], 1)
        upper, lower = parse_level_range("15.250 - 主屋面(22.500)").upper, parse_level_range("22.400 - 26.200").lower
        self.assertEqual(end_relation(upper, lower), ("overlap", "numeric"))
        upper, lower = parse_level_range("15.250 - 主屋面(26.200)").upper, parse_level_range("26.100 - 30.000").lower
        self.assertEqual(end_relation(upper, lower), ("overlap", "numeric"))


class GrammarTests(unittest.TestCase):
    """In-place and schedule annotation texts (review minors)."""

    def bars(self, text: str):
        return parse_bars(text, text, "H1")

    def stirrup(self, text: str):
        return parse_stirrup(text, text, "H1")

    def test_bar_values_are_checked(self) -> None:
        for text, issue in (("2%%17720", "grade_code_unknown:177"), ("0%%13225", "bar_count_out_of_range:0"),
                            ("16%%1392", "bar_diameter_not_standard:2"), ("4%%13225+8%%13223", "bar_diameter_not_standard:23")):
            spec = self.bars(text)
            self.assertEqual((spec.state, spec.issues), ("unparsed", (issue,)), text)
            self.assertEqual(annotation_kind(text), "longitudinal", text)
        self.assertEqual(self.bars("16%%13925").state, "found")

    def test_ascii_grades_spaces_and_single_legs(self) -> None:
        ascii_bars = self.bars("4C25+8C22")
        self.assertEqual((ascii_bars.state, ascii_bars.count, ascii_bars.grade_token, ascii_bars.grade_code), ("found", 12, "C", None))
        self.assertEqual([(p.count, p.diameter_mm) for p in ascii_bars.parts], [(4, 25), (8, 22)])
        spaced = self.bars("4%%13225 + 8%%13222")
        self.assertEqual((spaced.state, spaced.count, spaced.raw), ("found", 12, "4%%13225 + 8%%13222"))
        ascii_stirrup = self.stirrup("A8@100/200")
        self.assertEqual((ascii_stirrup.grade_token, ascii_stirrup.spacing_dense_mm, ascii_stirrup.spacing_mm), ("A", 100, 200))
        self.assertEqual(self.stirrup("φ8@100 (4)").legs, "4")
        self.assertEqual(self.stirrup("φ8 @ 100/200 (4x4)").legs, "4x4")

    def test_stirrup_values_are_checked(self) -> None:
        for text, issues in (("%%13210@200/100", ("stirrup_dense_spacing_above_other",)),
                             ("%%13210@20", ("stirrup_spacing_out_of_range",)),
                             ("%%17710@100", ("grade_code_unknown:177",)),
                             ("%%1327@100", ("bar_diameter_not_standard:7",))):
            spec = self.stirrup(text)
            self.assertEqual((spec.state, spec.issues), ("unparsed", issues), text)

    def test_section_texts(self) -> None:
        small = parse_section("60x60", "60x60", "H1")
        self.assertEqual((small.state, small.issues), ("unparsed", ("section_size_out_of_range",)))
        self.assertEqual(annotation_kind("60x60"), "section")
        rect = parse_section("600 x 700", "600 x 700", "H1")
        self.assertEqual((rect.state, rect.shape, rect.b_mm, rect.h_mm), ("found", "rect", 600.0, 700.0))
        for text in ("D=600", "d600", "Φ600", "φ600"):
            circle = parse_section(text, text, "H1")
            self.assertEqual((circle.state, circle.shape, circle.diameter_mm, circle.b_mm), ("found", "circle", 600.0, None), text)
            self.assertEqual(annotation_kind(text), "section", text)
        self.assertEqual(parse_section("D=60", "D=60", "H1").state, "unparsed")
        for text in ("Φ100", "Φ200", "D=240"):       # pipes, holes and bars, not column sections (re-review n3)
            spec = parse_section(text, text, "H1")
            self.assertEqual((spec.state, spec.issues), ("unparsed", ("section_size_out_of_range",)), text)
        self.assertEqual(parse_section("Φ250", "Φ250", "H1").diameter_mm, 250.0)
        self.assertEqual(parse_section("100x100", "100x100", "H1").state, "found")


class ColumnRunTests(unittest.TestCase):
    def test_runs_follow_axis_and_offset(self) -> None:
        rows, made = column_plan_rows()
        plan = read_column_plan(only_view(sheet_of(rows, "COLP1", "08/99"), lambda v: v.view_type == "column_plan"),
                                unit=proven(100.0))
        rows_up, _ = column_plan_rows("标高7.750m至标高15.250m柱平面定位图")
        upper = read_column_plan(only_view(sheet_of(rows_up, "COLP2", "09/99"), lambda v: v.view_type == "column_plan"),
                                 unit=proven(100.0))
        runs, ungrouped = group_column_runs([*plan.instances, *upper.instances], building="b")
        self.assertEqual(len(runs), 6)
        self.assertEqual(ungrouped, ())
        first = next(run for run in runs if run.x_axis == "1" and run.y_axis == "A")
        self.assertEqual((first.run_key, first.side, first.offset_mm), ("b|1|A|0|0", "0|0", (110.0, 110.0)))
        self.assertEqual(first.footprint_mm, (-240.0, -240.0, 460.0, 460.0))
        self.assertEqual(first.drawings, ("COLP1", "COLP2"))
        self.assertEqual(footprint_mm(first.members[0]), first.footprint_mm)
        self.assertTrue(all(not run.mark_changes for run in runs))
        corner = next(run for run in runs if (run.x_axis, run.y_axis) == ("3", "B"))
        self.assertEqual(corner.run_key, "b|3|B|0|0")
        coverage = plan_coverage([plan, upper])
        self.assertEqual(coverage["08/99"]["bound"], 4)
        self.assertEqual(set(coverage["08/99"]), {"views", "views_read", "views_without_instances", *COVERAGE_KEYS})
        self.assertEqual((coverage["08/99"]["stray_marks"], coverage["08/99"]["notes_bound"]), (3, 1))

    def run_plan(self, formal: str, drawing: str, outlines) -> tuple:
        def build(rows):
            made = {}
            for k, box in enumerate(outlines):
                made[f"o{k}"] = rows.rect(*box, "COLU")
                made[f"m{k}"] = rows.text("KZ-1", box[2] + 1.0, box[1] + 0.5, 1.0, "COLU-TEXT")
            return made

        reading, _ = probe_plan(build, formal=formal, drawing=drawing)
        return reading.instances

    def test_a_column_that_shrinks_off_centre_is_one_run(self) -> None:
        lower = self.run_plan("08/99", "D1", [(196.5, 296.5, 203.5, 303.5)])
        upper = self.run_plan("09/99", "D2", [(196.5, 296.5, 201.5, 301.5)])
        runs, _ = group_column_runs([*lower, *upper], building="b")
        self.assertEqual([(run.run_key, run.drawings) for run in runs], [("b|1|A|0|0", ("D1", "D2"))])
        self.assertEqual(runs[0].footprint_mm, (-350.0, -350.0, 350.0, 350.0))
        apart = self.run_plan("09/99", "D3", [(204.0, 304.0, 209.0, 309.0)])
        runs, _ = group_column_runs([*lower, *apart], building="b")
        self.assertEqual(sorted(run.run_key for run in runs), ["b|1|A|+|+", "b|1|A|0|0"])

    def test_two_outlines_of_one_view_are_never_one_run(self) -> None:
        same = self.run_plan("08/99", "D1", [(196.5, 296.5, 203.5, 303.5), (198.0, 298.0, 202.0, 302.0)])
        other = self.run_plan("09/99", "D2", [(197.0, 297.0, 203.0, 303.0)])
        runs, _ = group_column_runs([*same, *other], building="b")
        self.assertEqual(len(runs), 2)
        self.assertEqual([run.run_key for run in runs], ["b|1|A|0|0", "b|1|A|0|0#2"])
        self.assertEqual(runs[0].drawings, ("D1", "D2"))
        self.assertTrue(all("overlaps_two_outlines_of_one_view" in run.flags for run in runs))

    def test_runs_on_one_side_are_numbered_from_the_crossing(self) -> None:
        quadrant = self.run_plan("08/99", "D1", [(210.0, 310.0, 214.0, 314.0), (201.0, 301.0, 205.0, 305.0)])
        runs, _ = group_column_runs(quadrant, building="b")
        self.assertEqual({run.run_key: run.offset_mm for run in runs}, {"b|1|A|+|+": (300.0, 300.0), "b|1|A|+|+#2": (1200.0, 1200.0)})

    def test_keys_do_not_depend_on_which_sheets_are_present(self) -> None:
        plans = [
            self.run_plan("08/99", "D1", [(196.5, 296.5, 203.5, 303.5), (296.5, 396.5, 303.5, 403.5)]),
            self.run_plan("09/99", "D2", [(196.5, 296.5, 201.5, 301.5), (297.0, 397.0, 303.0, 403.0)]),
            self.run_plan("10/99", "D3", [(196.5, 296.5, 201.5, 301.5)]),
        ]
        every = {(m.drawing_id, m.anchor): run.run_key
                 for run in group_column_runs([i for p in plans for i in p], building="b")[0] for m in run.members}
        for left_out in range(len(plans)):
            subset = [i for k, p in enumerate(plans) if k != left_out for i in p]
            for run in group_column_runs(subset, building="b")[0]:
                for member in run.members:
                    self.assertEqual(run.run_key, every[(member.drawing_id, member.anchor)], left_out)

    def test_an_outline_flush_with_the_axes_lies_on_their_plus_side(self) -> None:
        runs, _ = group_column_runs(self.run_plan("08/99", "D1", [(200.0, 300.0, 205.0, 305.0)]), building="b")
        self.assertEqual([(run.run_key, run.footprint_mm) for run in runs], [("b|1|A|+|+", (0.0, 0.0, 500.0, 500.0))])

    def test_members_on_both_sides_give_side_0(self) -> None:
        on_line = (196.5, 296.5, 203.5, 303.5)
        beside = (200.5, 300.5, 205.5, 305.5)
        plans = {name: self.run_plan(formal, name, [box]) for name, formal, box in (
            ("D1", "08/99", beside), ("D2", "09/99", on_line), ("D3", "10/99", beside), ("D4", "11/99", on_line))}
        # majority, member order and ties do not matter (re-review n6)
        for names in (("D1", "D2"), ("D2", "D1"), ("D1", "D2", "D3"), ("D1", "D3", "D4"), ("D2", "D3", "D4"), ("D3", "D4")):
            runs, _ = group_column_runs([i for name in names for i in plans[name]], building="b")
            self.assertEqual([(run.run_key, run.side, run.flags) for run in runs],
                             [("b|1|A|0|0", "0|0", ("sides_differ_between_members",))], names)
        # the documented exception: leaving out every member on the line
        runs, _ = group_column_runs([*plans["D1"], *plans["D3"]], building="b")
        self.assertEqual([(run.run_key, run.flags) for run in runs], [("b|1|A|+|+", ())])

    def test_instances_without_axes_or_unit_are_ungrouped(self) -> None:
        build = lambda rows: {"o": rows.rect(196.5, 296.5, 203.5, 303.5, "COLU"),  # noqa: E731
                              "m": rows.text("KZ-1", 204.5, 298.5, H, "COLU-TEXT")}
        no_unit, _ = probe_plan(build, unit=UNKNOWN_UNIT)
        unlabelled, _ = probe_plan(build, axes="unlabelled")
        runs, ungrouped = group_column_runs([*no_unit.instances, *unlabelled.instances], building="b")
        self.assertEqual((runs, len(ungrouped)), ((), 2))
        self.assertIsNone(footprint_mm(no_unit.instances[0]))


# --------------------------------------------------------------------------- real drawings (read-only)


PLAN_IDS = ("57C41", "57F92", "582E3", "58634", "6D11D")
SCHEDULE_IDS = ("38616", "58E20", "58634")


class SubsetPort:
    """The real port showing only some drawings (a small project behind one port)."""

    def __init__(self, port, drawing_ids) -> None:
        self.port, self.ids = port, tuple(drawing_ids)

    def drawing_ids(self) -> tuple[str, ...]:
        return self.ids

    def __getattr__(self, name):
        return getattr(self.port, name)


class NoPort:
    """A port that must not be used."""

    def __getattr__(self, name):
        raise AssertionError(f"port.{name} used")


@unittest.skipUnless((REAL_SHEETS / "57C41" / "entities.jsonl").is_file(), "official-structure outputs not present")
class RealColumnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.port = CompilerSheetEntityPort(REAL_OUTPUTS)
        cls.timings: dict[str, float] = {}
        cls.plans: dict[str, list] = {}
        cls.schedules: dict[str, list] = {}
        for drawing in dict.fromkeys((*PLAN_IDS, *SCHEDULE_IDS, "6D583")):
            start = time.perf_counter()
            views = split_subviews(load_sheet(cls.port, drawing))
            cls.plans[drawing] = [read_column_plan(view) for view in views if view.view_type != "column_schedule"]
            cls.schedules[drawing] = [read_column_schedule(view) for view in views if view.view_type == "column_schedule"]
            cls.timings[drawing] = time.perf_counter() - start
        cls.instances = [i for d in PLAN_IDS for r in cls.plans[d] for i in r.instances]
        cls.rows = [row for d in SCHEDULE_IDS for s in cls.schedules[d] for row in s.rows]
        inline = [row for r in cls.plans["6D11D"] for row in inline_rows(r)]
        cls.result = cross_bind(cls.instances, [*cls.rows, *inline])

    def instance(self, drawing: str, *, anchor: str | None = None, mark_handle: str | None = None):
        for reading in self.plans[drawing]:
            for instance in reading.instances:
                if anchor in instance.outline.handles or mark_handle in instance.mark.text_handles:
                    return instance
        self.fail(f"no instance {anchor or mark_handle} on {drawing}")

    def row(self, detail: str):
        return next(row for row in self.rows if row.detail_handle == detail)

    def test_gc1(self) -> None:
        column = self.instance("57C41", anchor="4B496")
        self.assertEqual((column.mark.raw, column.mark.text_handles), ("KZ-1", ("4B4F0",)))
        self.assertEqual((column.section.b_mm, column.section.h_mm), (700.0, 700.0))
        self.assertEqual((column.grid.label, column.grid.offset_mm), ("1/A", (110.0, 110.0)))
        level = column.elevation_range
        self.assertEqual((level.lower.name, level.upper.value_m), ("基础顶面", 7.75))
        binding = self.result.binding_for("4B496", "57C41")
        self.assertEqual((binding.section_agreement, binding.confidence_class), (AGREE, "high"))
        self.assertEqual({link.row.detail_handle for link in binding.rows}, {"4DDBC", "4DE05"})

    def test_gc2(self) -> None:
        column = self.instance("57C41", anchor="4B497")
        for got, want in zip(column.outline.bbox, (38072.3, 148112.5, 38078.3, 148118.5)):
            self.assertAlmostEqual(got, want, places=1)
        self.assertEqual((column.mark.raw, column.section.b_mm, column.section.h_mm), ("KZ-2", 600.0, 600.0))
        self.assertEqual((column.grid.label, column.grid.offset_mm), ("1/A", (60.0, 3500.0)))

    def test_gc3(self) -> None:
        column = self.instance("582E3", mark_handle="4CD14")
        self.assertEqual(column.mark.raw, "KZ-18")
        self.assertEqual((column.outline.source, column.outline.handles), ("line_loop", ("4C9DB", "4C9DC", "4C9DD", "4C9DE")))
        self.assertEqual((column.section.b_mm, column.section.h_mm), (700.0, 600.0))
        neighbour = self.instance("582E3", anchor="4C9E3")
        self.assertEqual(neighbour.mark.text_handles, ("4CD48",))
        self.assertEqual(self.result.binding_for("4C9DB", "582E3").section_agreement, AGREE)

    def test_gc4(self) -> None:
        column = self.instance("58634", anchor="4D4FE")
        self.assertEqual((column.mark.raw, column.mark.text_handles), ("LZ-36", ("4D7FB",)))
        self.assertEqual((column.section.b_mm, column.section.h_mm), (350.0, 350.0))
        self.assertEqual((column.grid.label, column.grid.offset_mm), ("1/F", (-65.0, -3300.0)))
        binding = self.result.binding_for("4D4FE", "58634")
        self.assertEqual(binding.section_agreement, MARK_ALIAS_CONFLICT)
        self.assertEqual([(a.detail_handle, a.schedule_mark, a.header_mark) for a in binding.alias_conflicts],
                         [("5A9F0", "KZ-36", "LZ-36")])

    def test_gc5(self) -> None:
        # stirrups are written %%132 (HRB400); presenter-view's content draws them as φ
        expected = [
            ("4DDBC", "4DDBE", "基础顶面 - (-0.050)", "5AE17", "700x700", "16%%13925", "%%13210@100"),
            ("4DE05", "4DE07", "(-0.050) - 7.750", "58AEB", "700x700", "16%%13922", "%%13210@100/200"),
            ("4DE46", "4DE48", "7.750 - 22.450", "5AE19", "700x700", "16%%13920", "%%13210@100"),
            ("4DE87", "4DE89", "22.450-楼梯屋面", "58AED", "500x500", "12%%13918", "%%13210@100/200"),
        ]
        rows = sorted((row for row in self.rows if row.mark_key == "KZ1"), key=lambda row: row.detail.bbox[1])
        got = [
            (r.detail_handle, r.mark_handle, r.elevation.raw, r.elevation_text.handle, r.section.value, r.longitudinal.raw, r.stirrup.raw)
            for r in rows
        ]
        self.assertEqual(got, expected)
        self.assertEqual({(row.stirrup.grade_code, row.longitudinal.grade_code) for row in rows}, {(132, 139)})
        self.assertEqual(self.row("4DDBC").section.handle, "4DDC2")
        self.assertEqual(self.row("4DDBC").longitudinal.handle, "4DDC6")
        self.assertEqual(self.row("4DDBC").stirrup.handle, "4DDCA")

    def test_gc6(self) -> None:
        continuity = next(item for item in schedule_continuity(self.rows) if item.mark_key == "KZ4")
        self.assertEqual(continuity.rows, ("5B051", "5B013", "5AFD9", "4E265", "4E2A4", "4E2E2"))
        self.assertEqual(continuity.status, "continuous")

    def test_gc7(self) -> None:
        row = self.row("505BB")
        self.assertEqual((row.mark, row.section.value), ("KZ-24", "500x500"))
        self.assertEqual((row.elevation.raw, row.elevation_text.handle, row.elevation_text.layer), ("30.400~33.700", "505F2", "TAB-TEXT"))

    def test_plan_counts(self) -> None:
        coverage = plan_coverage([r for d in PLAN_IDS for r in self.plans[d]])
        for formal in ("08/33", "09/33", "10/33"):
            self.assertEqual((coverage[formal]["outlines"], coverage[formal]["bound"]), (66, 66), formal)
        families = Counter(i.mark.family for r in self.plans["58634"] for i in r.instances)
        self.assertEqual(dict(families), {"KZ": 36, "LZ": 10})
        self.assertEqual(Counter(i.mark.raw for r in self.plans["58634"] for i in r.instances if i.mark.family == "LZ"), {"LZ-36": 10})
        views = self.plans["6D11D"]
        outlines = sum(len(r.instances) + len(r.base_outlines) for r in views)
        leader = sum(r.counts["bound_leader"] for r in views)
        self.assertEqual((outlines, leader, sum(len(r.instances) for r in views)), (48, 18, 18))
        self.assertEqual(sum(len(r.instances) for r in self.plans["6D583"]), 0)

    def test_notes_on_0833(self) -> None:
        notes = {}
        for instance in self.plans["57C41"][0].instances:
            for note in instance.notes:
                notes.setdefault(note.handles[0], set()).add(instance.mark.raw)
        self.assertEqual(set(notes), {"A8761", "A876E", "A8775", "A877C", "A87FC", "A8800", "A8804"})
        self.assertEqual(sorted(len(v) for v in notes.values()), [1, 1, 1, 4, 4, 4, 4])

    def test_schedule_counts(self) -> None:
        per = {d: sum(len(s.rows) for s in self.schedules[d]) for d in SCHEDULE_IDS}
        self.assertEqual(per, {"38616": 98, "58E20": 95, "58634": 18})
        counts = schedule_counts(self.rows)
        self.assertEqual((counts["rows"], counts["parsed"], counts["marks"]), (211, 211, 36))
        self.assertEqual((counts["numeric_ends"], counts["lower_named:基础顶面"], counts["upper_named:楼梯屋面"]), (155, 35, 21))
        self.assertEqual(counts["detail_agree"], 211)
        self.assertEqual((counts["detail_rotated"], counts["reversed_ranges"], counts["unparsed_rebar_texts"],
                          counts["attached_number_ends"]), (0, 0, 0, 15))
        statuses = Counter(item.status for item in schedule_continuity(self.rows))
        self.assertEqual(statuses, Counter({"continuous": 35, "undetermined": 1}))

    def test_cross_binding_counts(self) -> None:
        main = [b for b in self.result.bindings if b.instance.formal_number in {"08/33", "09/33", "10/33", "11/33"}]
        agreement = Counter(b.section_agreement for b in main)
        self.assertEqual(len(main), 244)
        self.assertEqual(agreement, Counter({AGREE: 234, MARK_ALIAS_CONFLICT: 10}))
        alias = self.result.alias_conflicts
        self.assertEqual([(a.plan_mark, a.detail_handle, len(a.instance_anchors)) for a in alias], [("LZ-36", "5A9F0", 10)])
        annex = Counter(b.section_agreement for b in self.result.bindings if b.instance.formal_number == "33/33")
        self.assertEqual(annex, Counter({AGREE: 9, NOT_COMPARED: 9}))

    def test_confidence_distribution(self) -> None:
        main = [b for b in self.result.bindings if b.instance.formal_number in {"08/33", "09/33", "10/33", "11/33"}]
        self.assertEqual(Counter(b.confidence_class for b in main), Counter({"high": 183, "medium": 51, "low": 10}))
        medium = Counter((b.instance.formal_number, b.reasons) for b in main if b.confidence_class == "medium")
        differs = tuple(f"undetermined_row_differs:{field}" for field in ("longitudinal", "stirrup", "side_bars"))
        self.assertEqual(medium, Counter({
            ("10/33", ("range_decided_by_joint_tolerance",)): 22,
            ("11/33", ("range_decided_by_borrowed_level:主屋面",)): 7,
            ("11/33", ("range_relation_undetermined", "range_decided_by_borrowed_level:主屋面")): 17,
            ("11/33", ("range_relation_undetermined",)): 3,
            ("11/33", ("range_relation_undetermined", *differs)): 2,
        }))
        # KZ-24 on 11/33: the open row 50585 has other bars than the proven 505BB (re-review m1)
        for anchor in ("4DAD7", "4DADF"):
            binding = self.result.binding_for(anchor, "58634")
            self.assertEqual(sorted((link.row.detail_handle, link.relation.relation) for link in binding.rows),
                             [("50585", "undetermined"), ("505BB", "overlap")], anchor)
        annex = Counter((b.section_agreement, b.confidence_class, b.reasons) for b in self.result.bindings
                        if b.instance.formal_number == "33/33")
        self.assertEqual(annex, Counter({
            (AGREE, "high", ("defined_in_place",)): 9,
            (NOT_COMPARED, "medium", ("defined_in_place", "detail_scale_outline")): 9,
        }))
        self.assertEqual(len(self.result.unused_rows), 0)

    def test_joint_and_borrowed_decisions(self) -> None:
        joint = self.result.binding_for("4C9B1", "582E3")
        self.assertEqual((joint.section_agreement, joint.confidence_class), (AGREE, "medium"))
        self.assertEqual([link.row.detail_handle for link in joint.rows], ["4DE46"])
        excluded = {link.row.detail_handle: link.relation for link in joint.excluded}
        self.assertEqual(set(excluded), {"4DDBC", "4DE05", "4DE87"})
        self.assertEqual(excluded["4DE87"].decided_by, ("joint_within_0.1m",))
        self.assertEqual(excluded["4DE05"].decided_by, ())
        borrowed = self.result.binding_for("4D511", "58634")
        self.assertEqual(borrowed.confidence_class, "medium")
        self.assertEqual(borrowed.reasons, ("range_decided_by_borrowed_level:主屋面",))
        decided = {link.row.detail_handle: link.relation.decided_by for link in borrowed.excluded}
        self.assertEqual(decided, {"5C273": ("named_level:主屋面",), "5C240": ("named_level:主屋面",),
                                   "50C09": ("named_level:主屋面",), "50C93": ()})
        self.assertEqual(dict(self.result.level_scopes["58634"])["主屋面"].value_m, 22.5)
        self.assertNotIn("楼电梯屋面", self.result.level_scopes["58634"])
        rules = Counter(rule for b in self.result.bindings for link in b.excluded for rule in link.relation.decided_by)
        self.assertEqual(rules, Counter({"named_level:主屋面": 126, "joint_within_0.1m": 22}))
        self.assertEqual(sum(len(link.relation.decided_by) for b in self.result.bindings for link in b.rows), 0)

    def test_positions(self) -> None:
        main = [i for i in self.instances if i.formal_number != "33/33"]
        runs, ungrouped = group_column_runs(main, building="main")
        self.assertEqual(ungrouped, ())
        self.assertEqual(sum(run.mark_changes for run in runs), 0)
        self.assertEqual(len(runs), 74)
        self.assertEqual(len({run.run_key for run in runs}), 74)
        self.assertEqual([run.flags for run in runs if run.flags], [])
        self.assertEqual(Counter(run.side for run in runs),
                         Counter({"0|0": 58, "0|+": 5, "0|-": 5, "-|0": 2, "+|0": 2, "-|-": 1, "+|+": 1}))
        self.assertEqual(Counter(len(run.drawings) for run in runs), Counter({3: 42, 4: 24, 1: 8}))
        gc1 = next(run for run in runs if any((m.drawing_id, m.anchor) == ("57C41", "4B496") for m in run.members))
        self.assertEqual((gc1.run_key, gc1.offset_mm, gc1.footprint_mm),
                         ("main|1|A|0|0", (110.0, 110.0), (-240.0, -240.0, 460.0, 460.0)))
        self.assertEqual([(m.formal_number, m.section.b_mm) for m in gc1.members],
                         [("08/33", 700.0), ("09/33", 700.0), ("10/33", 700.0), ("11/33", 500.0)])
        gc2 = next(run for run in runs if any((m.drawing_id, m.anchor) == ("57C41", "4B497") for m in run.members))
        self.assertEqual(gc2.run_key, "main|1|A|0|+")

        def spread(run) -> float:
            offsets = [m.grid.offset_mm for m in run.members]
            return max(max(abs(a[0] - b[0]), abs(a[1] - b[1])) for a in offsets for b in offsets)

        pairs = {(run.x_axis, run.y_axis) for run in runs if spread(run) >= 75.0}
        self.assertEqual(pairs, {("1", "A"), ("1", "D"), ("1", "G"), ("10", "A"), ("10", "C"), ("10", "D"),
                                 ("10", "E"), ("10", "G")})
        key_of = {(m.drawing_id, m.anchor): run.run_key for run in runs for m in run.members}
        for left_out in ("08/33", "09/33", "10/33", "11/33"):
            subset, _ = group_column_runs([i for i in main if i.formal_number != left_out], building="main")
            moved = [m.anchor for run in subset for m in run.members if key_of[(m.drawing_id, m.anchor)] != run.run_key]
            self.assertEqual(moved, [], left_out)

    def test_annex_views(self) -> None:
        annex = [i for r in self.plans["6D11D"] for i in r.instances]
        self.assertEqual(Counter((i.section.status, i.grid.status, i.grid.offset_mm) for i in annex),
                         Counter({("detail_scale_outline", "axes_unlabeled", None): 9, ("measured", "axes_unlabeled", None): 9}))
        enlarged = [i.section for i in annex if i.section.status == "detail_scale_outline"]
        self.assertTrue(all(s.detail_scale == 50 and "detail_content:reinforcement_drawn_inside" in s.reasons for s in enlarged))
        self.assertEqual(sum("detail_content:side_bar_texts_beside" in s.reasons for s in enlarged), 8)
        self.assertEqual(group_column_runs(annex, building="annex")[0], ())
        coverage = plan_coverage(self.plans["6D11D"])["33/33"]
        self.assertEqual((coverage["views"], coverage["views_read"], coverage["base_outlines"]), (8, 3, 30))

    def test_reasons_for_views_without_instances(self) -> None:
        reasons = Counter((r.status, r.reasons) for d in PLAN_IDS for r in self.plans[d] if not r.instances)
        self.assertEqual(reasons, Counter({("not_a_column_plan", ("view_type:beam_plan",)): 3,
                                           ("not_a_column_plan", ("view_type:slab_plan",)): 2}))
        wall = [r for r in self.plans["6D583"] if r.status == "no_column_marks"]
        self.assertEqual([(r.reasons, len(r.wall_column_marks)) for r in wall],
                         [(("no_column_family_marks", "only_wall_column_marks"), 45)])

    def test_project_unit_by_default_with_a_port(self) -> None:
        for view in split_subviews(load_sheet(self.port, "57C41")):
            reading = read_column_plan(view, port=self.port)
            self.assertEqual(reading.unit, project_unit_factor(self.port, view))
            self.assertEqual(reading.unit.mm_per_unit, 100.0)
        view = split_subviews(load_sheet(self.port, "57C41"))[0]
        self.assertEqual(read_column_plan(view, unit=proven(25.0), port=self.port).unit.mm_per_unit, 25.0)
        # 18/33 has no scale text of its own; with a port it borrows 22/33's (378D2), without one it stays unresolved
        port = SubsetPort(self.port, ("548DB", "378D2"))
        view = split_subviews(load_sheet(port, "548DB"))[0]
        as_column_plan = replace(view, view_type="column_plan")
        unit = read_column_plan(as_column_plan, port=port).unit
        self.assertEqual((unit.mm_per_unit, unit.basis, unit.peer.drawing_id), (100.0, ("axis_dimension_mode", "peer_grid_scale_text"), "378D2"))
        self.assertEqual(read_column_plan(as_column_plan).unit.status, "unit_unresolved")
        # being a beam plan, it returns before any project scan (re-review n10)
        self.assertEqual(view.view_type, "beam_plan")
        reading = read_column_plan(view, port=NoPort())
        self.assertEqual((reading.status, reading.unit.status), ("not_a_column_plan", "unit_unresolved"))

    def test_no_instances_on_slab_and_beam_plans(self) -> None:
        for drawing in ("170A6", "37230"):
            views = split_subviews(load_sheet(self.port, drawing))
            self.assertEqual(sum(len(read_column_plan(view).instances) for view in views), 0, drawing)

    def test_speed(self) -> None:
        self.assertLess(max(self.timings.values()), 2.0, self.timings)


if __name__ == "__main__":
    unittest.main()
