"""Slab reader (WP-C): sheet notes, panels (板区格), rebar binding and marked slabs.

Synthetic sheets are drawn in paper units with plans at 1:100 (1 unit = 100 mm); their
unit factor is supplied as proven. The real-drawing checks read
``outputs/official-structure`` read-only and skip when it is absent.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import pickle
import random
import time
import types
import unittest
from collections import Counter
from pathlib import Path

from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
from cdm_ir.disciplines.structure.extractors.readers import (
    STATUS_PROVEN,
    build_sheet,
    load_sheet,
    project_unit_factors,
    split_subviews,
)
from cdm_ir.disciplines.structure.extractors.readers.entities import LAYER_ROLES_DIALECT, layer_role_source
from cdm_ir.disciplines.structure.extractors.readers.marked_slab import read_marked_slabs
from cdm_ir.disciplines.structure.extractors.readers.scale import UnitFactor
from cdm_ir.disciplines.structure.extractors.readers.slab_faces import (
    MatchFrame,
    line_loops,
    match_panels,
    panel_keys,
    polygon_area,
    slab_faces,
)
from cdm_ir.disciplines.structure.extractors.readers.slab_notes import HandleRef, note_clauses, read_slab_notes
from cdm_ir.disciplines.structure.extractors.readers.slab_rebar import (
    bind_rebar,
    parse_spec,
    read_slab_sheet,
    read_slab_view,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
REAL_SHEETS = REAL_OUTPUTS / "presenter-view" / "sheets"

FRAME_INDEX = {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": "fixture-slab"}
UNIT = UnitFactor(
    status=STATUS_PROVEN, mm_per_unit=100.0, basis=("fixture",), reasons=(), scale_text=None, paper=None, dimension_mode=100.0,
)


class Rows:
    """Presenter-view rows of a synthetic A0 sheet (1 unit = 1 paper mm)."""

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

    def text(self, value, x, y, height, layer="0", *, centred=False, rotation=0.0) -> str:
        """Left/baseline text at (x, y), or centred on (x, y); ``rotation`` 0 or 90."""

        horiz, vert = (1, 2) if centred else (0, 0)
        label = {"text": value, "origin": [x, y], "horiz": horiz, "vert": vert, "rotation": rotation, "height": height}
        if centred:
            half = height * len(value) / 2.0
            box = (x - half, y - height / 2, x + half, y + height / 2)
            if rotation == 90.0:
                box = (x - height / 2, y - half, x + height / 2, y + half)
        else:
            box = (x, y, x + height * len(value), y + height)
        return self._add("TEXT", "text", layer, box, text={"content": value, "height": height}, draw_ops=[{"op": "label", "label": label}])

    def frame(self) -> None:
        self.rect(0, 0, 1189, 841, "PUB_TITLE")
        self.rect(25, 10, 1179, 831, "PUB_TITLE")
        for y0, y1 in ((10, 226), (231, 731), (731, 831)):
            self.rect(1101, y0, 1179, y1, "图框")


def add_grid(rows: Rows, xs, ys, x_labels: str, y_labels: str) -> None:
    for x in xs:
        rows.line(x, ys[0] - 10, x, ys[-1] + 10, "AXIS")
    for y in ys:
        rows.line(xs[0] - 10, y, xs[-1] + 10, y, "AXIS")
    top, left = ys[-1] + 44, xs[0] - 44
    for x, label in zip(xs, x_labels):
        rows.circle(x, top, 4)
        rows.text(label, x, top, 4.4, "AXIS-DIM", centred=True)
        rows.line(x, top - 4, x, ys[-1] + 12, "AXIS-DIM")
    for y, label in zip(ys, y_labels):
        rows.circle(left, y, 4)
        rows.text(label, left, y, 4.4, "AXIS-DIM", centred=True)
        rows.line(left + 4, y, xs[0] - 12, y, "AXIS-DIM")


def add_notes(rows: Rows, lines, x=200.0, y=222.0) -> list[str]:
    handles = [rows.text("说明:", x, y, 4.5, "SM")]
    for position, line in enumerate(lines, start=1):
        handles.append(rows.text(line, x, y - 8 * position, 4.5, "SM"))
    return handles


XS, YS = (200.0, 260.0, 320.0, 380.0), (300.0, 360.0)
PLAN_NOTES = ("1.结构标高:7.750;平面图中未特殊注明的现浇板厚均为140", "2.3-4轴楼面结构标高7.700")
PLAN_TITLE = "标高7.750m处现浇板配筋图"
ROOF_TITLE = "主屋面现浇板配筋图"  # 24781: no level in the title
CORE_TITLE = "楼梯、电梯机房屋面现浇板配筋图"  # 25A49


def slab_plan_rows(
    notes=PLAN_NOTES,
    *,
    oblique: bool = False,
    secondary: tuple[float, ...] = (248.5, 250.5),
    rebar: bool = True,
    extra=None,
    axes: tuple[str, str] = ("1234", "AB"),
    cell: float = 212.0,
    title: str = PLAN_TITLE,
) -> tuple[list[dict], dict]:
    """Axes 1–4 / A–B (6 m bays), 500 mm columns, 300 mm beams drawn as double lines.

    Bay 1–2 holds a 200 mm secondary beam (faces at ``secondary``) leaving an 800 mm wide
    panel next to axis 2 and a 1 m cell in its lower-left corner (its right beam's faces at
    ``cell`` and ``cell + 2``); bay 2–3 is a drawn
    opening (HOLE outline and fold lines); bay 3–4 has ``h=150``. Bars and rebar texts as in
    the rebar tests unless ``rebar`` is false. ``extra(rows)`` may draw more and return
    handles to add to ``made``; ``title`` is the view title (the 7.750 m floor by default).
    """

    rows = Rows()
    rows.frame()
    add_grid(rows, XS, YS, *axes)
    made: dict = {}
    for x in XS:
        for y in YS:
            rows.rect(x - 2.5, y - 2.5, x + 2.5, y + 2.5, "COLU")
    for x in XS:
        for dx in (-1.5, 1.5):
            rows.line(x + dx, YS[0] - 1.5, x + dx, YS[-1] + 1.5, "BEAM")
    for y in YS:
        for dy in (-1.5, 1.5):
            rows.line(XS[0] - 1.5, y + dy, XS[-1] + 1.5, y + dy, "BEAM")
    made["secondary"] = tuple(rows.line(x, 301.5, x, 358.5, "BEAM") for x in secondary)
    made["cell_beams"] = (
        rows.line(cell, 301.5, cell, 314.0, "BEAM"),
        rows.line(cell + 2.0, 301.5, cell + 2.0, 314.0, "BEAM"),
        rows.line(201.5, 312.0, cell + 2.0, 312.0, "BEAM"),
        rows.line(201.5, 314.0, cell + 2.0, 314.0, "BEAM"),
    )
    if oblique:
        rows.line(330.0, 305.0, 370.0, 355.0, "BEAM")
    made["hole"] = rows.rect(262.0, 302.0, 318.0, 358.0, "HOLE")
    made["hole_folds"] = (rows.line(262.0, 302.0, 318.0, 358.0, "HOLE"), rows.line(262.0, 358.0, 318.0, 302.0, "HOLE"))
    made["h150"] = rows.text("h=150", 350.0, 315.0, 3.0, centred=True)
    if rebar:
        _plan_rebar(rows, made)
    if extra is not None:
        made.update(extra(rows) or {})
    made["title"] = rows.text(title, 200, 240, 8)
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    rows.text("1:100", 318, 240, 8)
    made["notes"] = add_notes(rows, notes)
    return rows.rows, made


def _plan_rebar(rows: Rows, made: dict) -> None:
    made["bar_main_x"] = rows.polyline([(205.0, 330.0), (246.0, 330.0)], "楼板正筋钢筋")
    made["bar_main_y"] = rows.polyline([(230.0, 318.0), (230.0, 355.0)], "楼板正筋钢筋")
    made["bar_narrow"] = rows.polyline([(255.0, 305.0), (255.0, 355.0)], "楼板正筋钢筋")
    made["bar_bay3_low"] = rows.polyline([(325.0, 328.0), (375.0, 328.0)], "楼板正筋钢筋")
    made["bar_bay3_high"] = rows.polyline([(325.0, 332.0), (375.0, 332.0)], "楼板正筋钢筋")
    made["top_short"] = rows.polyline([(240.0, 350.0), (257.0, 350.0)], "楼板负筋钢筋")
    made["top_long"] = rows.polyline([(205.0, 346.0), (378.0, 346.0)], "楼板负筋钢筋")
    made["t_main_x"] = rows.text("φ8@150", 225.5, 332.3, 2.5, "楼板正筋文字", centred=True)
    made["t_main_y"] = rows.text("φ8@200", 227.7, 336.5, 2.5, "楼板正筋文字", centred=True, rotation=90.0)
    made["t_narrow"] = rows.text("φ6@200", 257.3, 330.0, 2.5, "楼板正筋文字", centred=True, rotation=90.0)
    made["t_ambiguous"] = rows.text("φ10@150", 350.0, 330.0, 2.5, "楼板正筋文字", centred=True)
    made["t_unbound"] = rows.text("φ12@200", 290.0, 320.0, 2.5, "楼板正筋文字", centred=True)
    made["t_top"] = rows.text("φ10@200", 248.5, 352.3, 2.5, "楼板负筋文字", centred=True)
    made["t_extension"] = rows.text("800", 244.5, 348.4, 2.5, "楼板负筋标注", centred=True)


def slab_view(notes=PLAN_NOTES, *, drawing_id: str = "SLAB1", **options):
    """``options``: ``oblique``, ``secondary``, ``rebar``, ``extra``, ``axes``, ``cell``, ``title`` of ``slab_plan_rows``."""

    rows, made = slab_plan_rows(notes, **options)
    sheet = build_sheet(drawing_id, rows, index=FRAME_INDEX, formal_number="01/03", title="现浇板配筋图")
    views = [view for view in split_subviews(sheet) if view.view_type == "slab_plan"]
    assert len(views) == 1, [(view.key, view.kind, view.view_type) for view in split_subviews(sheet)]
    return sheet, views[0], made


TOP_BAR, TOP_DIM, BOTTOM_BAR, BOTTOM_TEXT = "楼板负筋钢筋", "楼板负筋标注", "楼板正筋钢筋", "楼板正筋文字"


def binding_cases(rows: Rows) -> dict:
    """Rebar binding scenarios on the plan without its own rebar (1 unit = 100 mm).

    Extension texts ``1000`` are 300 mm high (through-text limit 150 mm, window 150–400 mm,
    an end within 1100 mm):
    ``e_own``      own bar 230 mm above, a bar 120 mm away runs through the digits;
    ``e_through``  only a bar through the digits, its end 400 mm from the text;
    ``e_through_far``  only a bar through the digits, its ends 2800 mm away;
    ``e_rival``    own bar at 230 mm, another top bar ending nearby at 470 mm;
    ``e_far``      only a long bar whose ends are 2500 mm away;
    ``e_window``   only a bar 450 mm away (outside the window);
    ``e_two``      bars 200 mm above and 300 mm below, both ending nearby.
    Spec texts (bottom family) against horizontal bars 230 mm away: ``s_cross`` turned 90°,
    ``s_tilt3`` turned 3°, ``s_tilt8`` turned 8°. ``s_one`` / ``s_two``: two different specs
    whose nearest bar (with margin) is the same bar ``b_shared``.
    """

    made: dict = {}
    for name, x in (("own", 230.0), ("through", 290.0), ("rival", 350.0)):
        made[f"e_{name}"] = rows.text("1000", x, 306.0, 3.0, TOP_DIM, centred=True)
    made["b_own"] = rows.polyline([(225.0, 308.3), (245.0, 308.3)], TOP_BAR)
    made["b_own_through"] = rows.polyline([(226.0, 307.2), (250.0, 307.2)], TOP_BAR)
    made["b_through"] = rows.polyline([(286.0, 307.2), (310.0, 307.2)], TOP_BAR)
    made["b_rival_own"] = rows.polyline([(345.0, 308.3), (365.0, 308.3)], TOP_BAR)
    made["b_rival"] = rows.polyline([(346.0, 310.7), (366.0, 310.7)], TOP_BAR)
    for name, x in (("far", 230.0), ("window", 290.0), ("two", 350.0)):
        made[f"e_{name}"] = rows.text("1000", x, 322.0, 3.0, TOP_DIM, centred=True)
    made["b_far"] = rows.polyline([(205.0, 324.3), (255.0, 324.3)], TOP_BAR)
    made["b_window"] = rows.polyline([(285.0, 326.5), (305.0, 326.5)], TOP_BAR)
    made["b_two_above"] = rows.polyline([(345.0, 324.0), (365.0, 324.0)], TOP_BAR)
    made["b_two_below"] = rows.polyline([(344.0, 319.0), (364.0, 319.0)], TOP_BAR)
    for name, x, rotation in (("cross", 230.0, 90.0), ("tilt3", 290.0, 3.0), ("tilt8", 350.0, 8.0)):
        made[f"s_{name}"] = rows.text("φ8@150", x, 338.0, 2.5, BOTTOM_TEXT, centred=True, rotation=rotation)
        made[f"b_{name}"] = rows.polyline([(x - 10.0, 340.3), (x + 10.0, 340.3)], BOTTOM_BAR)
    made["b_above"] = rows.polyline([(270.0, 355.0), (310.0, 355.0)], BOTTOM_BAR)
    made["s_one"] = rows.text("φ8@150", 290.0, 351.5, 2.5, BOTTOM_TEXT, centred=True)
    made["b_shared"] = rows.polyline([(270.0, 350.0), (310.0, 350.0)], BOTTOM_BAR)
    made["s_two"] = rows.text("φ10@200", 290.0, 348.5, 2.5, BOTTOM_TEXT, centred=True)
    made["b_below"] = rows.polyline([(270.0, 345.0), (310.0, 345.0)], BOTTOM_BAR)
    made["e_through_far"] = rows.text("1000", 230.0, 354.0, 3.0, TOP_DIM, centred=True)
    made["b_through_far"] = rows.polyline([(202.0, 354.2), (258.0, 354.2)], TOP_BAR)
    return made


def extension_case(rows: Rows, made: dict, name: str, x: float, y: float, short=(-5.0, 5.0), long_reach=30.0, short_gap=2.3) -> None:
    """A ``1000`` text at (x, y), its short bar from x + ``short[0]`` to x + ``short[1]``
    ``short_gap`` above, and a long bar from x − 5 to x + ``long_reach`` 2.5 below (units)."""

    made[name] = rows.text("1000", x, y, 3.0, TOP_DIM, centred=True)
    if short is not None:
        made[f"{name}_short"] = rows.polyline([(x + short[0], y + short_gap), (x + short[1], y + short_gap)], TOP_BAR)
    if long_reach is not None:
        made[f"{name}_long"] = rows.polyline([(x - 5.0, y - 2.5), (x + long_reach, y - 2.5)], TOP_BAR)


def length_bound_cases(rows: Rows) -> dict:
    """Both sides of each ``length_matches_value`` threshold, laid out as in ``length_cases``
    (a 1000 mm short bar centred 230 mm above the text, a 3500 mm bar 250 mm below):

    ``l_len_1008`` / ``l_len_1012``  the short bar 1008 / 1012 mm (within 10 mm);
    ``l_mid_046`` / ``l_mid_044`` and ``l_mid_054`` / ``l_mid_056``  the text at 0.46 /
    0.44 and 0.54 / 0.56 of its short bar (window 0.45–0.55);
    ``l_long_3200`` / ``l_long_2800``  the long bar 3200 / 2800 mm (three times 1000);
    ``l_rival_short``  also a 1500 mm top bar 470 mm above ending near the text: a rival,
    which has to be long enough too;
    ``l_two``  a second 1000 mm bar centred 250 mm below instead of the long bar: two bars
    match, not exactly one.
    """

    made: dict = {}
    for x, name, options in (
        (210.0, "l_len_1008", {"short": (-5.04, 5.04)}),
        (255.0, "l_len_1012", {"short": (-5.06, 5.06)}),
        (300.0, "l_long_3200", {"long_reach": 27.0}),
        (345.0, "l_long_2800", {"long_reach": 23.0}),
    ):
        extension_case(rows, made, name, x, 306.0, **options)
    for x, name, start in ((210.0, "l_mid_046", -4.6), (255.0, "l_mid_044", -4.4), (300.0, "l_mid_054", -5.4), (345.0, "l_mid_056", -5.6)):
        extension_case(rows, made, name, x, 318.0, short=(start, start + 10.0))
    extension_case(rows, made, "l_rival_short", 210.0, 330.0)
    made["l_rival_short_rival"] = rows.polyline([(205.0, 334.7), (220.0, 334.7)], TOP_BAR)
    extension_case(rows, made, "l_two", 255.0, 330.0, long_reach=None)
    made["l_two_below"] = rows.polyline([(250.0, 327.5), (260.0, 327.5)], TOP_BAR)
    return made


def length_cases(rows: Rows) -> dict:
    """Extension texts ``1000`` (300 mm high). Unless said otherwise each sits at the middle
    of a 1000 mm top bar 230 mm above it (``*_short``) and 250 mm above a 3500 mm top bar
    whose end is 500 mm from the text (``*_long``), so both bars are candidates:

    ``l_match``   → ``length_matches_value``;
    ``l_short``   the long bar only 2500 mm (under 3 × 1000);
    ``l_offmid``  the text at 0.6 of its short bar;
    ``l_longer``  the short bar 1050 mm;
    ``l_taken``   its short bar is also the only candidate of ``l_owner`` (230 mm above it);
    ``l_twin_a`` / ``l_twin_b``  one short bar between two texts, each with its own long bar;
    ``l_rival``   the 1000 mm bar 450 mm above (a rival), only the long bar in the window.
    End tolerance (a single 1000 mm-text bar, 230 mm away): ``e_end_50`` its nearer end
    1050 mm from the text, ``e_end_200`` 1200 mm. Both sides of each threshold are in
    ``length_bound_cases``.
    """

    made: dict = {}

    def case(name: str, x: float, y: float, **options) -> None:
        extension_case(rows, made, name, x, y, **options)

    case("l_match", 230.0, 306.0)
    case("l_short", 330.0, 306.0, long_reach=20.0)
    case("l_offmid", 230.0, 318.0, short=(-6.0, 4.0))
    case("l_longer", 330.0, 318.0, short=(-5.25, 5.25))
    case("l_taken", 230.0, 330.0)
    case("l_owner", 230.0, 334.6, short=None, long_reach=None)
    case("l_twin_a", 330.0, 330.0)
    made["l_twin_b"] = rows.text("1000", 330.0, 334.6, 3.0, TOP_DIM, centred=True)
    made["l_twin_b_long"] = rows.polyline([(325.0, 337.1), (360.0, 337.1)], TOP_BAR)
    case("l_rival", 230.0, 346.0, short_gap=4.5)
    made["e_end_50"] = rows.text("1000", 290.0, 356.0, 3.0, TOP_DIM, centred=True)
    made["e_end_50_bar"] = rows.polyline([(279.5, 358.3), (320.0, 358.3)], TOP_BAR)
    made["e_end_200"] = rows.text("1000", 350.0, 356.0, 3.0, TOP_DIM, centred=True)
    made["e_end_200_bar"] = rows.polyline([(338.0, 358.3), (378.0, 358.3)], TOP_BAR)
    return made


def raft_sheet(
    drawing_id: str,
    title: str,
    *,
    dx: float = 0.0,
    mark: bool = True,
    notes=(),
    x_labels: str = "123",
    y_labels: str = "AB",
    grow: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    mark_text: str = "BPB01 h=600",
    leader: bool = True,
    mark_at: tuple[float, float] | None = None,
    extra=None,
    mark_layer: str = "BASE-FB-JZ",
) -> tuple:
    """Axes 1–3 / A–B and a raft outline of four LINEs (drawn in no particular order)
    reaching 950 / 950 / 1000 / 900 mm past axes 1, 3, A, B (plus ``grow`` units on the
    left / bottom / right / top). The mark sits at ``mark_at`` (default 4 m right of axis 1
    on y = 340) on ``mark_layer`` with a leader on that layer to 1 m further right on
    y = 322. Without ``mark`` the sheet holds rebar texts and a smaller distractor outline
    instead. ``extra(rows, xs, ys)`` may draw more."""

    rows = Rows()
    rows.frame()
    xs, ys = tuple(x + dx for x in (200.0, 260.0, 320.0)), (300.0, 360.0)
    add_grid(rows, xs, ys, x_labels, y_labels)
    x0, x1, y0, y1 = xs[0] - 9.5 - grow[0], xs[-1] + 9.5 + grow[2], ys[0] - 10.0 - grow[1], ys[-1] + 9.0 + grow[3]
    made: dict = {"outline": (
        rows.line(x0, y0, x1, y0, "BASE-FB"),
        rows.line(x0, y1, x1, y1, "BASE-FB"),
        rows.line(x1, y0, x1, y1, "BASE-FB"),
        rows.line(x0, y1, x0, y0, "BASE-FB"),
    ), "xs": xs, "ys": ys}
    if extra is not None:
        made.update(extra(rows, xs, ys) or {})
    if mark:
        mx, my = mark_at or (xs[0] + 40, 340.0)
        made["mark"] = rows.text(mark_text, mx, my, 3.5, mark_layer, centred=True)
        if leader:
            made["leader"] = rows.polyline([(mx, my - 2.2), (mx + 10, 322.0)], mark_layer)
        made["bottom"] = rows.text("筏板板底标高-3.100", mx, my - 6.0, 3.5, "BASE-FB-JZ", centred=True)
    else:
        made["distractor"] = rows.rect(xs[0] - 5, ys[0] - 5, xs[1] + 5, ys[1] + 5, "BASE-FB")
        made["rebar"] = (
            rows.text("φ18@100", xs[1] + 10, 340.0, 3.0, "BASE-FB-JZ", centred=True),
            rows.text("φ20@100", xs[1] + 10, 320.0, 3.0, "BASE-FB-JZ", centred=True),
        )
        made["labels"] = (
            rows.text("板顶筋", xs[1] + 30, 340.0, 3.0, "BASE-FB-JZ", centred=True),
            rows.text("板底通长筋", xs[1] + 30, 320.0, 3.0, "BASE-FB-JZ", centred=True),
        )
    made["title"] = rows.text(title, 200, 240, 8)
    rows.polyline([(198, 236), (262, 236)], "图名底线")
    made["notes"] = add_notes(rows, notes)
    sheet = build_sheet(drawing_id, rows.rows, index=FRAME_INDEX, formal_number="02/03", title=title)
    return sheet, made


def units_for(*sheets) -> dict:
    return {(view.sheet.drawing_id, view.key): UNIT for sheet in sheets for view in split_subviews(sheet)}


# --------------------------------------------------------------------------- notes


class SlabNoteTests(unittest.TestCase):
    def field(self, *lines, title=PLAN_TITLE):
        _, view, made = slab_view(lines, drawing_id="NOTES", title=title)
        return read_slab_notes(view), made["notes"]

    def test_room_colon_rest_and_unmarked_default(self) -> None:
        field, notes = self.field("1.结构标高:卫生间:7.700;其余现浇板面结构标高7.750;平面图中未特殊注明的现浇板厚均为140", "2.楼面活荷载: 12.0KN/M2;")
        self.assertEqual(field.status, "defaults_found")
        thickness, top = field.default_thickness, field.default_top_elevation
        self.assertEqual((thickness.value, thickness.rule, thickness.raw, thickness.handles), (140.0, "unmarked_default_thickness", "平面图中未特殊注明的现浇板厚均为140", (notes[1],)))
        self.assertEqual((top.value, top.elevation_kind, top.raw, top.basis), (7.75, "structural", "其余现浇板面结构标高7.750", "sheet_note_default"))
        self.assertIn("卫生间:7.700", top.source_raw)
        (exception,) = field.exceptions
        self.assertEqual((exception.scope_texts, exception.value, exception.binding, exception.raw), (("卫生间",), 7.7, "scope_unlocated", "卫生间:7.700"))
        self.assertEqual(exception.handles, (notes[1],))
        self.assertEqual((field.unparsed_clauses, field.missing, field.conflicts), ((), (), ()))

    def test_sloped_roof_range_and_room_list(self) -> None:
        field, notes = self.field("1.屋面采用结构找坡,屋面标高见22.500-23.000,图中未注明的现浇板厚均为120,配筋见平面图所示", "2.电梯机房,排烟机房板面标高22.450",
                                  title=ROOF_TITLE)
        top = field.default_top_elevation
        self.assertEqual((top.value, top.low, top.high, top.elevation_kind, top.rule), (None, 22.5, 23.0, "structural_slope", "default_top_elevation_range"))
        self.assertEqual(field.default_thickness.value, 120.0)
        (exception,) = field.exceptions
        self.assertEqual((exception.scope_texts, exception.value, exception.elevation_kind, exception.binding), (("电梯机房", "排烟机房"), 22.45, "slab_top", "scope_unlocated"))
        self.assertEqual(exception.handles, (notes[2],))
        self.assertEqual([(item.kind, item.value) for item in field.statements], [("slope_method", "结构找坡")])

    def test_axis_scoped_elevations_without_default(self) -> None:
        field, notes = self.field("1.1-2轴楼梯电梯屋面为建筑找坡标高26.200;3-4轴楼梯电梯楼面结构标高28.250;", "2.现浇板厚均为120", title=CORE_TITLE)
        self.assertEqual(field.status, "partial")
        self.assertEqual((field.default_thickness.value, field.default_thickness.rule), (120.0, "blanket_default_thickness"))
        self.assertIsNone(field.default_top_elevation)
        self.assertEqual([(item.quantity, item.reason) for item in field.missing], [("top_elevation_m", "only_scoped_clauses")])
        located = {item.axis_range.labels: item for item in field.exceptions}
        self.assertEqual(set(located), {("1", "2"), ("3", "4")})
        self.assertEqual((located[("1", "2")].value, located[("1", "2")].elevation_kind), (26.2, "architectural_slope"))
        self.assertEqual((located[("3", "4")].value, located[("3", "4")].elevation_kind), (28.25, "structural"))
        self.assertTrue(all(item.binding == "axis_range_located" for item in field.exceptions))
        self.assertEqual(located[("3", "4")].axis_range.coords, (320.0, 380.0))

    def test_header_elevation_form(self) -> None:
        field, notes = self.field("1. 结构标高:7.650;平面图中未特殊注明的现浇板厚均为120")
        top = field.default_top_elevation
        self.assertEqual((top.value, top.rule, top.raw, top.handles), (7.65, "header_top_elevation", "结构标高:7.650", (notes[1],)))
        self.assertEqual(field.default_thickness.value, 120.0)

    def test_unmatched_elevation_clause_is_kept_unparsed(self) -> None:
        field, notes = self.field("1.现浇板厚均为120", "2.卫生间降板标高比楼面低0.050")
        (clause,) = field.unparsed_clauses
        self.assertEqual(clause.text, "卫生间降板标高比楼面低0.050")
        self.assertEqual(clause.handles, (notes[2],))
        self.assertIn("标高", clause.triggers)
        self.assertIsNone(field.default_top_elevation)
        self.assertEqual(field.default_thickness.value, 120.0)

    def test_notes_without_slab_clauses(self) -> None:
        field, _ = self.field("1.楼面活荷载: 8.0KN/M2;")
        self.assertEqual(field.status, "no_slab_definition")
        self.assertIsNone(field.default_thickness)
        self.assertEqual({item.quantity for item in field.missing}, {"thickness_mm", "top_elevation_m"})

    def test_note_clauses_cite_their_entities(self) -> None:
        _, view, made = slab_view(drawing_id="CLAUSES")
        clauses = note_clauses(view)
        texts = [clause.text for clause in clauses]
        self.assertIn("结构标高:7.750", texts)
        self.assertIn("3-4轴楼面结构标高7.700", texts)
        clause = clauses[texts.index("3-4轴楼面结构标高7.700")]
        self.assertEqual((clause.item, clause.handles), ("2", (made["notes"][2],)))
        self.assertEqual(clause.handles_for(0, 4), (made["notes"][2],))

    def test_unmarked_default_wordings(self) -> None:
        for line, raw in (
            ("1.除注明外现浇板厚均为120", "除注明外现浇板厚均为120"),
            ("1.除特别注明外,板厚均为120", "除特别注明外,板厚均为120"),
            ("1.未注明处板厚为120", "未注明处板厚为120"),
            ("1.除图中注明外,现浇板厚均为120", "除图中注明外,现浇板厚均为120"),
        ):
            with self.subTest(line=line):
                field, notes = self.field(line)
                thickness = field.default_thickness
                self.assertEqual((thickness.value, thickness.rule, thickness.raw, thickness.handles), (120.0, "unmarked_default_thickness", raw, (notes[1],)))
                self.assertEqual((field.exceptions, field.unparsed_clauses), ((), ()))
        field, _ = self.field("1.除特别注明外,板顶结构标高为7.750", "2.未注明处现浇板厚为130")
        top = field.default_top_elevation
        self.assertEqual((top.value, top.rule, top.elevation_kind, top.raw), (7.75, "default_top_elevation", "structural", "除特别注明外,板顶结构标高为7.750"))
        self.assertEqual((field.default_thickness.value, field.exceptions), (130.0, ()))

    def test_implausible_thickness_is_kept_and_flagged(self) -> None:
        _, view, made = slab_view(("1.结构标高:7.750;平面图中未特殊注明的现浇板厚均为1200",), drawing_id="THICK")
        field = read_slab_notes(view)
        self.assertEqual((field.default_thickness.value, field.default_thickness.flags), (1200.0, ("implausible_thickness",)))
        self.assertEqual((field.warnings, field.confidence_class), ((f"implausible_thickness:1200:{made['notes'][1]}",), "low"))
        panel = slab_faces(view, unit=UNIT).panel_at((225.0, 340.0))
        self.assertEqual((panel.thickness.value, panel.thickness.flags, panel.confidence_class), (1200.0, ("implausible_thickness",), "low"))
        self.assertEqual(read_slab_notes(slab_view(drawing_id="THIN")[1]).default_thickness.flags, ())

    def test_room_labels_match_exactly(self) -> None:
        def rooms(rows: Rows) -> dict:
            return {
                "wc": rows.text("卫生间", 350.0, 345.0, 3.0, centred=True),
                "wc_at": rows.text("卫生间处", 255.0, 345.0, 2.0, centred=True, rotation=90.0),
                "public_wc": rows.text("公共卫生间", 225.0, 345.0, 3.0, centred=True),
            }

        _, view, made = slab_view(("1.结构标高:卫生间:7.700;其余现浇板面结构标高7.750;平面图中未特殊注明的现浇板厚均为140",), drawing_id="ROOMS", extra=rooms)
        (exception,) = read_slab_notes(view).exceptions
        self.assertEqual(exception.binding, "scope_labels_found")
        self.assertEqual((exception.label_handles, exception.partial_label_handles), ((made["wc"], made["wc_at"]), (made["public_wc"],)))
        faces = slab_faces(view, unit=UNIT)
        tops = {panel.key: (panel.top_elevation.value, panel.top_elevation.basis) for panel in faces.panels if panel.classification.value == "slab"}
        self.assertEqual(tops, {"g:1-2/A-B#1": (7.75, "sheet_note_default"), "g:1-2/A-B#2": (7.7, "sheet_note_exception"), "g:3-4/A-B#1": (7.7, "sheet_note_exception")})

    def test_label_of_the_void_above_a_room_is_only_partial(self) -> None:
        def above(rows: Rows) -> dict:
            return {"above": rows.text("电梯机房上空", 350.0, 345.0, 3.0, centred=True)}

        notes = ("1.结构标高:电梯机房:7.700;其余现浇板面结构标高7.750;平面图中未特殊注明的现浇板厚均为140",)
        _, view, made = slab_view(notes, drawing_id="ABOVE", extra=above)
        (exception,) = read_slab_notes(view).exceptions
        self.assertEqual((exception.binding, exception.label_handles, exception.partial_label_handles), ("scope_unlocated", (), (made["above"],)))
        panel = slab_faces(view, unit=UNIT).panel_at((350.0, 345.0))
        self.assertEqual((panel.top_elevation.value, panel.top_elevation.basis), (7.75, "sheet_note_default"))

    def test_non_structural_default_is_not_applied(self) -> None:
        _, view, _ = slab_view(("1.屋面采用建筑找坡,屋面标高见22.500-23.000,图中未注明的现浇板厚均为120",), drawing_id="ARCH")
        field = read_slab_notes(view)
        self.assertIsNone(field.default_top_elevation)
        self.assertEqual([(item.quantity, item.reason) for item in field.missing], [("top_elevation_m", "not_structural_elevation")])
        slabs = [panel for panel in slab_faces(view, unit=UNIT).panels if panel.classification.value == "slab"]
        self.assertEqual({(panel.top_elevation.value, panel.top_elevation.basis) for panel in slabs}, {(None, "missing")})
        self.assertEqual({(panel.thickness.value, panel.thickness.basis) for panel in slabs}, {(120.0, "sheet_note_default"), (150.0, "local_text")})


TOP, THICK = "top_elevation_m", "thickness_mm"
RANGE_TITLE = "标高7.750~15.250m处现浇板配筋图"  # several floors: no single level of its own


class NoteMisuseTests(unittest.TestCase):
    """Rewrites of the project's own clauses that the reader must not misread. A value made
    relative ("即降板50"), confined to members ("悬挑板") or to a condition ("跨度大于4.5m") is
    withdrawn into an unparsed clause naming the pieces that were not understood."""

    def read(self, lines, title=PLAN_TITLE):
        _, view, made = slab_view(lines, drawing_id="MISUSE", title=title)
        return read_slab_notes(view), made["notes"]

    def check(self, reason, cases) -> None:
        """``cases``: (note lines, clause text, pieces not understood, values still read[, title])."""

        for lines, text, pieces, kept, *title in cases:
            with self.subTest(lines=lines):
                field, _ = self.read(lines, *title)
                self.assertEqual([(clause.text, clause.reason, clause.pieces) for clause in field.unparsed_clauses], [(text, reason, pieces)])
                self.assertEqual(field.exceptions, ())
                self.assertEqual([(value.quantity, value.low) for value in field.values], kept)

    def test_relative_elevations_are_not_read_as_levels(self) -> None:
        self.check("not_fully_explained", (
            (("1.结构标高:7.750;卫生间板面标高-0.050,即降板50",), "卫生间板面标高-0.050,即降板50", ("即降板50",), [(TOP, 7.75)]),
            (("1.卫生间板面标高－0.050，即降板50",), "卫生间板面标高-0.050,即降板50", ("即降板50",), []),
            (("1.卫生间板面标高-0.050;即降板50", "2.现浇板厚均为120"), "卫生间板面标高-0.050;即降板50", ("即降板50",), [(THICK, 120.0)]),
            (("1.卫生间板面标高-0.050。即降板50",), "卫生间板面标高-0.050。即降板50", ("即降板50",), []),
            (("1.卫生间板面标高-0.050；即降板50",), "卫生间板面标高-0.050;即降板50", ("即降板50",), []),
            (("1.卫生间降板50,板面标高7.700",), "卫生间降板50,板面标高7.700", ("卫生间降板50",), []),
            (("1.卫生间板面标高7.700,相对本层楼面",), "卫生间板面标高7.700,相对本层楼面", ("相对本层楼面",), []),
            (("1.卫生间板面标高7.700,以建筑图为准",), "卫生间板面标高7.700,以建筑图为准", ("以建筑图为准",), []),
            (("1.卫生间处,板面标高7.700",), "卫生间处,板面标高7.700", ("卫生间处",), []),
            (("1.卫生间板面标高7.700;除注明外",), "卫生间板面标高7.700;除注明外", ("除注明外",), []),
        ))
        self.check("no_rule_matched", (
            (("1.降板区域板面标高7.700",), "降板区域板面标高7.700", ("降板区域板面标高7.700",), []),
            (("1.降板区板面标高7.700",), "降板区板面标高7.700", ("降板区板面标高7.700",), []),
            (("1.降板卫生间板面标高7.700",), "降板卫生间板面标高7.700", ("降板卫生间板面标高7.700",), []),
            (("1.下沉卫生间板面标高7.700",), "下沉卫生间板面标高7.700", ("下沉卫生间板面标高7.700",), []),
            (("1.下降式卫生间板面标高7.700",), "下降式卫生间板面标高7.700", ("下降式卫生间板面标高7.700",), []),
            (("1.比楼面低的卫生间板面标高7.700",), "比楼面低的卫生间板面标高7.700", ("比楼面低的卫生间板面标高7.700",), []),
            (("1.卫生间降板处板面标高7.700",), "卫生间降板处板面标高7.700", ("卫生间降板处板面标高7.700",), []),
            (("1.卫生间板面标高比楼面低0.050",), "卫生间板面标高比楼面低0.050", ("卫生间板面标高比楼面低0.050",), []),
            (("1.卫生间板面标高为H-0.050",), "卫生间板面标高为H-0.050", ("卫生间板面标高为H-0.050",), []),
        ))
        self.check("far_from_view_level", (
            (("1.卫生间板面标高-0.050",), "卫生间板面标高-0.050", ("卫生间板面标高-0.050",), []),
            (("1.卫生间板面标高6.240",), "卫生间板面标高6.240", ("卫生间板面标高6.240",), []),
            (("1.结构标高：卫生间：-0.050；其余现浇板面结构标高7.750",), "结构标高:卫生间:-0.050", ("结构标高:卫生间:-0.050",), [(TOP, 7.75)]),
            (("1.其余现浇板面结构标高-0.050",), "其余现浇板面结构标高-0.050", ("其余现浇板面结构标高-0.050",), []),
            (("1.屋面采用结构找坡,屋面标高见22.500-23.000;卫生间板面标高-0.050",), "卫生间板面标高-0.050", ("卫生间板面标高-0.050",), [(TOP, 22.5)],
             ROOF_TITLE),
            (("1.屋面采用结构找坡,屋面标高见22.500-23.000;电梯机房板面标高24.510",), "电梯机房板面标高24.510", ("电梯机房板面标高24.510",), [(TOP, 22.5)],
             ROOF_TITLE),
            (("1.结构标高:15.250;卫生间板面标高-0.050",), "卫生间板面标高-0.050", ("卫生间板面标高-0.050",), [(TOP, 15.25)], RANGE_TITLE),
        ))

    def test_member_slabs_are_not_read_as_the_range_or_the_view(self) -> None:
        self.check("not_fully_explained", (
            (("1.1-2轴悬挑板厚150",), "1-2轴悬挑板厚150", ("1-2轴悬挑板厚150",), []),
            (("1.1-2轴间悬挑板厚为150",), "1-2轴间悬挑板厚为150", ("1-2轴间悬挑板厚为150",), []),
            (("1.1-2轴悬挑板板厚150",), "1-2轴悬挑板板厚150", ("1-2轴悬挑板板厚150",), []),
            (("1.1-2轴楼梯板厚150",), "1-2轴楼梯板厚150", ("1-2轴楼梯板厚150",), []),
            (("1.1-2轴屋面板厚120",), "1-2轴屋面板厚120", ("1-2轴屋面板厚120",), []),
            (("1.1-2轴楼梯间板厚均为150.",), "1-2轴楼梯间板厚均为150", ("1-2轴楼梯间板厚均为150",), []),
            (("1.1-2轴卫生间板面标高7.700",), "1-2轴卫生间板面标高7.700", ("1-2轴卫生间板面标高7.700",), []),
            (("1.1-2轴楼梯电梯屋面结构标高7.700",), "1-2轴楼梯电梯屋面结构标高7.700", ("1-2轴楼梯电梯屋面结构标高7.700",), []),
            (("1.1-2轴范围内悬挑板,板厚150",), "1-2轴范围内悬挑板,板厚150", ("1-2轴范围内悬挑板",), []),
            (("1.1-2轴悬挑板厚150，其余板厚120",), "1-2轴悬挑板厚150,其余板厚120", ("1-2轴悬挑板厚150",), []),
            (("1.悬挑板,板厚均为150",), "悬挑板,板厚均为150", ("悬挑板",), []),
            (("1.除悬挑板外,现浇板厚均为120",), "除悬挑板外,现浇板厚均为120", ("除悬挑板外",), []),
            (("1.楼面结构标高见22.500-23.000",), "楼面结构标高见22.500-23.000", ("楼面结构标高见22.500-23.000",), [], ROOF_TITLE),
            (("1.屋面结构标高见7.700-7.800",), "屋面结构标高见7.700-7.800", ("屋面结构标高见7.700-7.800",), [], "二层现浇板配筋图"),
            (("1.楼面结构标高见22.500-23.000",), "楼面结构标高见22.500-23.000", ("楼面结构标高见22.500-23.000",), [], "屋顶现浇板配筋图"),
            # 楼梯 and 屋面 repeat this title, but 楼梯板 / 屋面板 / 梯板 before 板厚 are member slabs
            (("1.1-2轴楼梯板厚150",), "1-2轴楼梯板厚150", ("1-2轴楼梯板厚150",), [], CORE_TITLE),
            (("1.1-2轴屋面板厚120",), "1-2轴屋面板厚120", ("1-2轴屋面板厚120",), [], CORE_TITLE),
            (("1.1-2轴梯板厚150",), "1-2轴梯板厚150", ("1-2轴梯板厚150",), [], CORE_TITLE),
            # 高处 (the raised part) is no word of "标高7.750m处…", though both characters are in it
            (("1.1-2轴高处板面标高8.350",), "1-2轴高处板面标高8.350", ("1-2轴高处板面标高8.350",), []),
            (("1.1-2轴悬挑板厚150;即降板50",), "1-2轴悬挑板厚150;即降板50", ("1-2轴悬挑板厚150", "即降板50"), []),
        ))
        self.check("no_rule_matched", (
            (("1.悬挑板厚150",), "悬挑板厚150", ("悬挑板厚150",), []),
            (("1.悬挑阳台板厚100",), "悬挑阳台板厚100", ("悬挑阳台板厚100",), []),
            (("1.屋面板厚120",), "屋面板厚120", ("屋面板厚120",), []),
            (("1.空调板厚100",), "空调板厚100", ("空调板厚100",), []),
            (("1.卫生间悬挑板厚100",), "卫生间悬挑板厚100", ("卫生间悬挑板厚100",), []),
            (("1.叠合板阳台板厚130",), "叠合板阳台板厚130", ("叠合板阳台板厚130",), []),
        ))

    def test_conditional_values_are_not_read_as_defaults(self) -> None:
        self.check("not_fully_explained", (
            (("1.跨度大于4.5m的板,板厚150",), "跨度大于4.5m的板,板厚150", ("跨度大于4.5m的板",), []),
            (("1.跨度大于4.5m的板，板厚150",), "跨度大于4.5m的板,板厚150", ("跨度大于4.5m的板",), []),
            (("1.跨度大于4.5m的板；板厚150",), "跨度大于4.5m的板;板厚150", ("跨度大于4.5m的板",), []),
            (("1.跨度≥4.5m时,板厚均为150",), "跨度≥4.5m时,板厚均为150", ("跨度≥4.5m时",), []),
            (("1.大跨度板,板厚150",), "大跨度板,板厚150", ("大跨度板",), []),
            (("1.现浇板厚均为120;跨度大于4.5m时",), "现浇板厚均为120;跨度大于4.5m时", ("跨度大于4.5m时",), []),
            (("1.未注明处板厚120,跨度大于4.5m者150",), "未注明处板厚120,跨度大于4.5m者150", ("跨度大于4.5m者150",), []),
            (("1.现浇板厚均为120,跨度大于4.5m的板厚150",), "现浇板厚均为120,跨度大于4.5m的板厚150", ("跨度大于4.5m的板厚150",), []),
            (("1.除卫生间外,板面结构标高均为7.750",), "除卫生间外,板面结构标高均为7.750", ("除卫生间外",), []),
            (("1.除特别注明外,卫生间板面标高7.700",), "除特别注明外,卫生间板面标高7.700", ("除特别注明外",), []),
        ))
        self.check("no_rule_matched", (
            (("1.跨度大于4.5m的板板厚150",), "跨度大于4.5m的板板厚150", ("跨度大于4.5m的板板厚150",), []),
            (("1.板厚150(跨度大于4.5m)",), "板厚150(跨度大于4.5m)", ("板厚150(跨度大于4.5m)",), []),
            (("1.图示阴影处板厚150",), "图示阴影处板厚150", ("图示阴影处板厚150",), []),
            (("1.洞口处板厚150",), "洞口处板厚150", ("洞口处板厚150",), []),
            (("1.大跨度房间板厚150",), "大跨度房间板厚150", ("大跨度房间板厚150",), []),
            (("1.局部卫生间板面标高7.700",), "局部卫生间板面标高7.700", ("局部卫生间板面标高7.700",), []),
            (("1.部分卫生间板面标高7.700",), "部分卫生间板面标高7.700", ("部分卫生间板面标高7.700",), []),
            (("1.加厚区板厚150",), "加厚区板厚150", ("加厚区板厚150",), []),
            (("1.荷载较大房间板厚150",), "荷载较大房间板厚150", ("荷载较大房间板厚150",), []),
            (("1.荷载大的房间板厚150",), "荷载大的房间板厚150", ("荷载大的房间板厚150",), []),
        ))

    def test_explained_wordings_are_still_read(self) -> None:
        for lines, values, exceptions, *title in (
            (("1.图中未注明者,板厚均为120",), [(THICK, 120.0, "unmarked_default_thickness")], []),
            (("1.未注明者板厚均为120",), [(THICK, 120.0, "unmarked_default_thickness")], []),
            (("1.板厚均为120,除注明外",), [(THICK, 120.0, "blanket_default_thickness")], []),
            (("1.未注明的现浇板厚均为120mm,详见施工总说明.",), [(THICK, 120.0, "unmarked_default_thickness")], []),
            (("1.现浇板厚均为120,钢筋双层双向φ8@200,板混凝土C30",), [(THICK, 120.0, "blanket_default_thickness")], []),
            (("1.现浇板厚均为120。配筋见平面图所示",), [(THICK, 120.0, "blanket_default_thickness")], []),
            (("1.卫生间处板面标高7.700",), [], [(TOP, 7.7, ("卫生间处",))]),
            (("1.卫生间板面标高6.250",), [], [(TOP, 6.25, ("卫生间",))]),
            (("1.楼梯间板厚150",), [], [(THICK, 150.0, ("楼梯间",))]),
            (("1.3-4轴楼面结构标高7.700",), [], [(TOP, 7.7, ("3-4轴",))]),
            (("1.3-4轴板面结构标高7.700",), [], [(TOP, 7.7, ("3-4轴",))]),
            (("1.3-4轴为建筑找坡标高26.200",), [], [(TOP, 26.2, ("3-4轴",))]),
            (("1.楼面结构标高见7.700-7.800",), [(TOP, 7.7, "default_top_elevation_range")], [], "二层现浇板配筋图"),
            (("1.屋面采用结构找坡,屋面标高见22.500-23.000;电梯机房板面标高24.400",), [(TOP, 22.5, "default_top_elevation_range")],
             [(TOP, 24.4, ("电梯机房",))], ROOF_TITLE),
            (("1.屋面结构找坡,屋面标高见22.500-23.000",), [(TOP, 22.5, "default_top_elevation_range")], [], ROOF_TITLE),
            (("1.3-4轴楼梯电梯现浇板厚150",), [], [(THICK, 150.0, ("3-4轴",))], CORE_TITLE),
            (("1.结构标高:15.250;卫生间板面标高15.200",), [(TOP, 15.25, "header_top_elevation")], [(TOP, 15.2, ("卫生间",))], RANGE_TITLE),
            (("1.结构标高：卫生间：7.700；其余现浇板面结构标高7.750；平面图中未特殊注明的现浇板厚均为140",),
             [(TOP, 7.75, "default_top_elevation"), (THICK, 140.0, "unmarked_default_thickness")], [(TOP, 7.7, ("卫生间",))]),
        ):
            with self.subTest(lines=lines):
                field, _ = self.read(lines, *title)
                self.assertEqual(field.unparsed_clauses, ())
                self.assertEqual([(value.quantity, value.low, value.rule) for value in field.values], values)
                self.assertEqual([(item.quantity, item.value, item.scope_texts) for item in field.exceptions], exceptions)

    def test_roof_clauses_under_a_floor_title_are_not_read(self) -> None:
        """The main-roof and stair-core fixtures of ``SlabNoteTests`` under the 7.750 m floor
        title: 22.5 m is no slab top of that floor, and 楼梯电梯 does not repeat its title."""

        field, _ = self.read(("1.屋面采用结构找坡,屋面标高见22.500-23.000,图中未注明的现浇板厚均为120,配筋见平面图所示", "2.电梯机房,排烟机房板面标高22.450"))
        self.assertEqual([(clause.reason, clause.pieces) for clause in field.unparsed_clauses],
                         [("far_from_view_level", ("屋面标高见22.500-23.000",)), ("far_from_view_level", ("电梯机房,排烟机房板面标高22.450",))])
        self.assertEqual((field.values, field.exceptions, field.statements), ((), (), ()))
        field, _ = self.read(("1.1-2轴楼梯电梯屋面为建筑找坡标高26.200;3-4轴楼梯电梯楼面结构标高28.250;", "2.现浇板厚均为120"))
        self.assertEqual([(clause.text, clause.reason) for clause in field.unparsed_clauses],
                         [("1-2轴楼梯电梯屋面为建筑找坡标高26.200", "not_fully_explained"), ("3-4轴楼梯电梯楼面结构标高28.250", "not_fully_explained")])
        self.assertEqual((field.default_thickness.value, field.exceptions), (120.0, ()))

    def test_a_qualifying_sentence_takes_its_item_along(self) -> None:
        field, notes = self.read(("1.结构标高:7.750;卫生间板面标高7.700;", "即降板50", "2.现浇板厚均为120"))
        (clause,) = field.unparsed_clauses
        self.assertEqual((clause.text, clause.reason, clause.pieces, clause.item), ("结构标高:7.750;卫生间板面标高7.700;即降板50", "not_fully_explained", ("即降板50",), "1"))
        self.assertEqual(clause.handles, (notes[1], notes[2]))
        self.assertEqual(clause.triggers, ("标高",))
        self.assertEqual(([(value.quantity, value.low) for value in field.values], field.exceptions), ([(THICK, 120.0)], ()))
        self.assertEqual([(item.quantity, item.reason) for item in field.missing], [(TOP, "clause_unparsed")])

    def test_a_separate_sentence_with_its_own_number_stays_separate(self) -> None:
        """Like an unlocated room exception, a sentence of its own whose number no rule reads
        leaves the item's other values in place (pending on every panel)."""

        field, _ = self.read(("1.现浇板厚均为120;卫生间降板,标高比楼面低50",))
        self.assertEqual([(clause.text, clause.reason, clause.pieces) for clause in field.unparsed_clauses],
                         [("卫生间降板,标高比楼面低50", "no_rule_matched", ("标高比楼面低50",))])
        self.assertEqual([(value.quantity, value.low) for value in field.values], [(THICK, 120.0)])

    def test_a_withdrawn_drop_leaves_the_room_panel_pending(self) -> None:
        def room(rows: Rows) -> dict:
            return {"wc": rows.text("卫生间", 350.0, 345.0, 3.0, centred=True)}

        notes = ("1.结构标高:7.750;卫生间板面标高-0.050,即降板50;平面图中未特殊注明的现浇板厚均为140",)
        _, view, made = slab_view(notes, drawing_id="DROP", extra=room)
        field = read_slab_notes(view)
        self.assertEqual((field.default_top_elevation.value, field.exceptions), (7.75, ()))
        panel = slab_faces(view, unit=UNIT).panel_at((350.0, 345.0))
        self.assertEqual((panel.top_elevation.value, panel.top_elevation.basis), (7.75, "sheet_note_default"))
        self.assertEqual([(item.reason, item.handles) for item in panel.top_elevation.pending], [("unparsed_clauses_present", (made["notes"][1],))])

    def test_a_member_the_title_names_is_still_a_member(self) -> None:
        """A title may name the member ("…现浇板及雨篷板配筋图"). The axis wording then repeats the
        title, and only the member word before 板 keeps "1-2轴雨篷板厚100" off the range's slabs."""

        head = "1.结构标高:7.750;未注明板厚均为140"
        self.check("not_fully_explained", [
            ((head, f"2.1-2轴{word}板厚100"), f"1-2轴{word}板厚100", (f"1-2轴{word}板厚100",), [(TOP, 7.75), (THICK, 140.0)],
             f"标高7.750m处现浇板及{word}板配筋图")
            for word in ("楼梯", "梯段", "悬挑", "外挑", "雨篷", "空调", "阳台", "平台", "降", "预制", "叠合", "空心", "屋面", "楼面", "挑檐")
        ])

    def test_a_qualified_name_does_not_join_the_next_room(self) -> None:
        """A bare name joins the next piece only if it is a room. "仅卫生间,厨房板面标高7.700"
        joined would bind 厨房 alone to 7.700 and lose the qualifier, so the name is withdrawn."""

        def kitchen(rows: Rows) -> dict:
            return {"kitchen": rows.text("厨房", 350.0, 345.0, 3.0, centred=True)}

        head = "1.结构标高:7.750;未注明板厚均为140"
        for name in ("次梁间", "柱间", "隔墙间", "升高房间", "抬高房间", "低于楼面卫生间", "高于楼面卫生间", "相对卫生间", "范围内房间", "两轴之间房间",
                     "图示房间", "阴影房间", "填充房间", "三层以上房间", "三层以下房间", "面积大于房间", "面积小于房间", "面积超过房间", "仅卫生间",
                     "用于卫生间", "适用房间"):
            with self.subTest(name=name):
                _, view, _ = slab_view((head, f"2.{name},厨房板面标高7.700"), drawing_id="QUALIFIED", extra=kitchen)
                field = read_slab_notes(view)
                self.assertEqual([(clause.text, clause.reason, clause.pieces) for clause in field.unparsed_clauses],
                                 [(f"{name},厨房板面标高7.700", "not_fully_explained", (name,))])
                self.assertEqual(field.exceptions, ())
                panel = slab_faces(view, unit=UNIT).panel_at((350.0, 345.0))
                self.assertEqual((panel.top_elevation.value, [item.reason for item in panel.top_elevation.pending]),
                                 (7.75, ["unparsed_clauses_present"]))

    def test_an_item_that_only_qualifies_the_slabs_is_withdrawn(self) -> None:
        """An item of its own without 标高 / 板厚 / h= may still drop, raise or thicken the slabs
        the other items set ("2.卫生间降板50"): it is withdrawn with the pieces that do, and the
        defaults stay pending on every panel. Items about other things stay silent."""

        def room(rows: Rows) -> dict:
            return {"wc": rows.text("卫生间", 350.0, 345.0, 3.0, centred=True)}

        head = "1.结构标高:7.750;平面图中未特殊注明的现浇板厚均为140"
        for item, pieces, triggers in (
            ("卫生间降板50", ("卫生间降板50",), ("降板",)),
            ("卫生间降板50,详见建施", ("卫生间降板50",), ("降板",)),
            ("卫生间降板50;阳台降板30", ("卫生间降板50", "阳台降板30"), ("降板",)),
            ("卫生间降低50", ("卫生间降低50",), ("降低",)),
            ("卫生间下沉300", ("卫生间下沉300",), ("下沉",)),
            ("卫生间设沉箱", ("卫生间设沉箱",), ("沉箱",)),
            ("设备房升高100", ("设备房升高100",), ("升高",)),
            ("设备房抬高100", ("设备房抬高100",), ("抬高",)),
            ("跨度大于4.5m的板加厚至150", ("跨度大于4.5m的板加厚至150",), ("加厚",)),
            ("悬挑部分厚度150", ("悬挑部分厚度150",), ("厚度",)),
            ("阳台板150厚", ("阳台板150厚",), ("厚",)),
            ("卫生间结构面低于楼面50", ("卫生间结构面低于楼面50",), ("结构面",)),
            ("卫生间顶面低50", ("卫生间顶面低50",), ("顶面",)),
            ("电梯机房为7.700", ("电梯机房为7.700",), ("7.700",)),
        ):
            with self.subTest(item=item):
                _, view, made = slab_view((head, f"2.{item}"), drawing_id="QUALIFYING", extra=room)
                field = read_slab_notes(view)
                self.assertEqual([(clause.text, clause.reason, clause.pieces, clause.triggers, clause.item, clause.handles)
                                  for clause in field.unparsed_clauses], [(item, "no_rule_matched", pieces, triggers, "2", (made["notes"][2],))])
                self.assertEqual(([(value.quantity, value.low) for value in field.values], field.exceptions), ([(TOP, 7.75), (THICK, 140.0)], ()))
                slabs = [panel for panel in slab_faces(view, unit=UNIT).panels if panel.classification.value == "slab"]
                defaults = {(value.value, tuple(pending.reason for pending in value.pending))
                            for panel in slabs for value in (panel.top_elevation, panel.thickness) if value.basis == "sheet_note_default"}
                self.assertEqual(defaults, {(7.75, ("unparsed_clauses_present",)), (140.0, ("unparsed_clauses_present",))})
        field, _ = self.read(("1.结构标高:7.750", "2.楼面活荷载: 8.0KN/M2;", "3.凡120墙处未设梁时,板面板底在120墙位置均设置2 16的加强筋.",
                              "4.填充墙净高>4m,在墙高中间设置水平系梁LL-1(墙厚X300,6 14 8@200).", "5.屋面现浇女儿墙内设构造柱GZ间距4000.",
                              "6.施工前须对风井等洞口的位置尺寸进行复核.", "7.卫生间另详建施"))
        self.assertEqual((field.unparsed_clauses, [(value.quantity, value.low) for value in field.values]), ((), [(TOP, 7.75)]))

    def test_a_shared_block_with_a_qualifying_item_is_read(self) -> None:
        """Notes shared by several views are read only if they speak of slabs; "卫生间降板50"
        does, though it has no 标高 / 板厚 / h=."""

        for lines, clauses in (
            (("1.卫生间降板50",), [("卫生间降板50", "no_rule_matched", "shared")]),
            (("1.施工前须对风井等洞口的位置尺寸进行复核",), []),
        ):
            with self.subTest(lines=lines):
                _, view, _ = slab_view(lines, drawing_id="SHARED")
                field = read_slab_notes(dataclasses.replace(view, notes=(), shared_notes=view.notes))
                self.assertEqual([(clause.text, clause.reason, clause.note_scope) for clause in field.unparsed_clauses], clauses)
                self.assertEqual(field.shared_notes_read, bool(clauses))

    def test_only_a_slab_plan_reads_a_qualifying_item(self) -> None:
        """General notes, foundation plans and details use the same words for other members
        (保护层厚度为25mm, 加高至最高梁顶面, 垫层100厚): an item of its own qualifies the slabs
        only on a slab plan, in its own notes and in a shared block."""

        _, own, _ = slab_view(("1.结构标高:7.750", "2.卫生间降板50"), drawing_id="TYPES")
        _, alone, _ = slab_view(("1.卫生间降板50",), drawing_id="TYPES")
        shared = dataclasses.replace(alone, notes=(), shared_notes=alone.notes)
        for view_type, read in (("slab_plan", True), ("beam_slab_plan", True), ("general_notes", False),
                                ("foundation_plan", False), ("detail", False), ("beam_plan", False), (None, False)):
            with self.subTest(view_type=view_type):
                field = read_slab_notes(dataclasses.replace(own, view_type=view_type))
                self.assertEqual(([clause.text for clause in field.unparsed_clauses], [(value.quantity, value.low) for value in field.values]),
                                 (["卫生间降板50"] if read else [], [(TOP, 7.75)]))
                field = read_slab_notes(dataclasses.replace(shared, view_type=view_type))
                self.assertEqual(([clause.text for clause in field.unparsed_clauses], field.shared_notes_read),
                                 (["卫生间降板50"] if read else [], read))


# --------------------------------------------------------------------------- panels


class SlabFaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sheet, cls.view, cls.made = slab_view()
        cls.faces = slab_faces(cls.view, unit=UNIT)

    def panel(self, x, y):
        panel = self.faces.panel_at((x, y))
        self.assertIsNotNone(panel, (x, y))
        return panel

    def test_panels_and_classes(self) -> None:
        self.assertEqual((self.faces.status, self.faces.reasons), ("panels", ()))
        self.assertEqual(dict(self.faces.counts), {"slab": 3, "void": 1, "unresolved": 1})
        self.assertEqual(len(self.faces.panels), 5)
        self.assertEqual(self.faces.faces["panel"], 5)

    def test_slab_panel_takes_sheet_defaults(self) -> None:
        panel = self.panel(225.0, 340.0)
        self.assertEqual(panel.classification.value, "slab")
        self.assertIn("bottom_bar_crossing", panel.classification.cues)
        self.assertIn(self.made["bar_main_x"], panel.classification.cue_handles)
        self.assertEqual((panel.thickness.value, panel.thickness.basis, panel.thickness.provenance), (140.0, "sheet_note_default", "sheet_default"))
        self.assertEqual(panel.thickness.handles, (self.made["notes"][1],))
        self.assertEqual((panel.top_elevation.value, panel.top_elevation.basis), (7.75, "sheet_note_default"))
        self.assertEqual((panel.geometry.bbox, panel.geometry.basis), ((201.5, 301.5, 248.5, 358.5), "beam_line_face_decomposition"))
        self.assertFalse(panel.geometry.is_rect)
        self.assertEqual((panel.grid_bay.x, panel.grid_bay.y), (("1", "2"), ("A", "B")))
        self.assertEqual(panel.key, "g:1-2/A-B#1")
        self.assertEqual(panel.grid_relative_mm, (150.0, 150.0, 4850.0, 5850.0))
        self.assertEqual((panel.identity, panel.identity_basis, panel.mark), ("slab_panel", "sheet_default", None))

    def test_keys_name_the_bay_and_reading_order(self) -> None:
        keys = {(round(panel.geometry.bbox[0], 1), round(panel.geometry.bbox[3], 1)): panel.key for panel in self.faces.panels}
        self.assertEqual(keys, {
            (201.5, 358.5): "g:1-2/A-B#1",
            (250.5, 358.5): "g:1-2/A-B#2",
            (201.5, 312.0): "g:1-2/A-B#3",
            (261.5, 358.5): "g:2-3/A-B#1",
            (321.5, 358.5): "g:3-4/A-B#1",
        })

    def test_narrow_panel_is_not_a_beam_strip(self) -> None:
        panel = self.panel(255.0, 330.0)
        self.assertEqual(panel.classification.value, "slab")
        self.assertEqual(panel.geometry.size_mm, (800.0, 5700.0))
        self.assertFalse(panel.geometry.is_rect)
        self.assertTrue(set(self.made["secondary"]) & set(panel.geometry.boundary_handles))
        self.assertEqual(panel.thickness.value, 140.0)

    def test_small_cell_without_cues_is_unresolved(self) -> None:
        panel = self.panel(206.0, 306.0)
        self.assertEqual((panel.classification.value, panel.classification.reason), ("unresolved", "no_cues"))
        self.assertEqual(panel.geometry.size_mm, (1050.0, 1050.0))
        self.assertLess(panel.geometry.area_m2, 1.2)
        self.assertEqual(panel.confidence_class, "low")

    def test_drawn_opening_is_void(self) -> None:
        panel = self.panel(270.0, 340.0)
        self.assertEqual((panel.classification.value, panel.classification.void_reasons), ("void", ("hole_symbol",)))
        self.assertIn(self.made["hole"], panel.classification.cue_handles)
        self.assertIn("top_bar_crossing", panel.classification.cues)
        self.assertEqual((panel.thickness.basis, panel.top_elevation.basis), ("not_applicable", "not_applicable"))

    def test_local_h_text_and_located_exception(self) -> None:
        panel = self.panel(350.0, 340.0)
        self.assertEqual(panel.classification.value, "slab")
        self.assertEqual((panel.thickness.value, panel.thickness.basis, panel.thickness.handles), (150.0, "local_text", (self.made["h150"],)))
        self.assertEqual([(text.kind, text.number, text.handle) for text in panel.local_texts], [("h_text", 150.0, self.made["h150"])])
        self.assertEqual((panel.top_elevation.value, panel.top_elevation.basis), (7.7, "sheet_note_exception"))
        (exception,) = self.faces.field.exceptions
        self.assertEqual(panel.top_elevation.handles, (self.made["notes"][2], *exception.axis_range.handles))
        self.assertEqual(panel.grid_bay.x, ("3", "4"))
        others = [item for item in self.faces.panels if item.classification.value == "slab" and item is not panel]
        self.assertEqual({(item.top_elevation.value, item.top_elevation.basis) for item in others}, {(7.75, "sheet_note_default")})
        self.assertEqual(self.faces.unattached_h_texts, ())

    def test_oblique_beam_degrades_to_field_only(self) -> None:
        _, view, _ = slab_view(drawing_id="OBLIQUE", oblique=True)
        faces = slab_faces(view, unit=UNIT)
        self.assertEqual((faces.status, faces.panels), ("field_only", ()))
        self.assertIn("oblique_boundary_lines", faces.reasons)
        self.assertEqual(faces.field.default_thickness.value, 140.0)

    def test_unproven_unit_degrades_to_field_only(self) -> None:
        faces = slab_faces(self.view)
        self.assertEqual((faces.status, faces.panels), ("field_only", ()))
        self.assertIn("unit_unresolved", faces.reasons)
        reading = read_slab_view(self.view)
        self.assertEqual((reading.status, reading.reasons), ("field_only", faces.reasons))
        self.assertEqual((reading.coverage.status, reading.coverage.reasons), ("field_only", faces.reasons))
        self.assertEqual(dict(reading.coverage.panel_counts), {})
        self.assertEqual(reading.field.default_thickness.value, 140.0)
        self.assertEqual((reading.rebar.status, reading.rebar.reasons), ("bars_only", ("unit_unresolved",)))

    def test_line_loops_close_rings_drawn_in_any_order(self) -> None:
        pieces = [((0.0, 0.0), (10.0, 0.0), "a"), ((0.0, 5.0), (10.0, 5.0), "c"), ((10.0, 0.0), (10.0, 5.0), "b"), ((0.0, 5.0), (0.0, 0.0), "d")]
        ((ring, handles),) = line_loops(pieces)
        self.assertEqual((len(ring), set(handles), abs(polygon_area(ring))), (4, {"a", "b", "c", "d"}, 50.0))
        self.assertEqual(line_loops(pieces[:3]), [])

    def test_strip_band_650_plus_minus_50(self) -> None:
        """Equivalent width below 600 mm: beam strip; 600–700 mm (both ends included):
        unresolved panel; above: panel."""

        for width, expected in ((560.0, None), (620.0, "near_strip_width"), (690.0, "near_strip_width"), (760.0, "slab")):
            right = 258.5 - width / 100.0
            _, view, made = slab_view(drawing_id=f"BAND{int(width)}", secondary=(right - 2.0, right))
            faces = slab_faces(view, unit=UNIT)
            panel = faces.panel_at((258.0, 330.0))
            with self.subTest(width=width):
                if expected is None:
                    self.assertIsNone(panel)
                    self.assertEqual((len(faces.panels), faces.faces["beam_or_wall"]), (4, self.faces.faces["beam_or_wall"] + 1))
                    continue
                self.assertAlmostEqual(panel.geometry.size_mm[0], width, places=6)
                if expected == "slab":
                    self.assertEqual(panel.classification.value, "slab")
                    self.assertEqual(panel.thickness.value, 140.0)
                    continue
                classification = panel.classification
                self.assertEqual((classification.value, classification.reason), ("unresolved", expected))
                (cue,) = [item for item in classification.evidence if item.cue == "near_strip_width"]
                self.assertIn(made["secondary"][1], cue.handles)
                self.assertRegex(cue.detail, r"^width=\d+mm$")
                self.assertTrue(600.0 <= float(cue.detail[6:-2]) <= 700.0, cue.detail)
                thickness, top = panel.thickness, panel.top_elevation
                self.assertEqual((thickness.value, thickness.basis, thickness.reason), (None, "missing", "classification_unresolved"))
                self.assertEqual(thickness.candidates, ((140.0, "sheet_note_default", (made["notes"][1],)),))
                self.assertEqual((thickness.candidate.value, top.candidate.value, top.value), (140.0, 7.75, None))

    def test_strip_band_edges_are_included(self) -> None:
        """Strips exactly 600 and 700 mm wide between two secondary beams in bay 1–2 (no column
        notches, so area / long side is the width) are unresolved panels."""

        for width in (600.0, 700.0):
            right = 232.0 + width / 100.0
            _, view, _ = slab_view(drawing_id=f"EDGE{int(width)}", secondary=(230.0, 232.0, right, right + 2.0))
            panel = slab_faces(view, unit=UNIT).panel_at(((232.0 + right) / 2.0, 330.0))
            with self.subTest(width=width):
                self.assertIsNotNone(panel)
                classification = panel.classification
                self.assertEqual((panel.geometry.size_mm[0], classification.value, classification.reason), (width, "unresolved", "near_strip_width"))
                (cue,) = [item for item in classification.evidence if item.cue == "near_strip_width"]
                self.assertEqual(cue.detail, f"width={int(width)}mm")

    def test_top_bar_alone_leaves_a_panel_unresolved(self) -> None:
        def top_bar(rows: Rows) -> dict:
            return {"corner_top": rows.polyline([(202.0, 307.0), (211.5, 307.0)], "楼板负筋钢筋")}

        _, view, made = slab_view(drawing_id="TOPONLY", extra=top_bar)
        cell = slab_faces(view, unit=UNIT).panel_at((206.0, 306.0))
        self.assertEqual((cell.classification.value, cell.classification.reason), ("unresolved", "top_bar_only"))
        self.assertIn(made["corner_top"], cell.classification.cue_handles)
        self.assertEqual((cell.thickness.value, cell.thickness.reason, cell.thickness.candidate.value), (None, "classification_unresolved", 140.0))

    def test_tiny_oblique_tick_does_not_degrade_the_view(self) -> None:
        def tick(rows: Rows) -> dict:
            return {"tick": rows.line(300.0, 330.0, 300.05, 330.06, "BEAM")}

        _, view, made = slab_view(drawing_id="TICK", extra=tick)
        faces = slab_faces(view, unit=UNIT)
        self.assertEqual((faces.status, len(faces.panels)), ("panels", 5))
        self.assertIn(f"oblique_piece_ignored:{made['tick']}", faces.warnings)
        touched = faces.panel_at((300.0, 330.0))
        self.assertEqual((touched.classification.value, touched.classification.reason), ("unresolved", "oblique_piece"))
        self.assertIn(made["tick"], touched.classification.cue_handles)
        others = {panel.key: panel.classification.value for panel in faces.panels if panel is not touched}
        self.assertEqual(others, {key: panel.classification.value for key, panel in ((p.key, p) for p in self.faces.panels) if key != touched.key})

    def test_h_text_belongs_to_the_panel_containing_it(self) -> None:
        def h_text(rows: Rows) -> dict:
            return {"h120": rows.text("h=120", 218.0, 306.0, 2.0, centred=True)}

        _, view, made = slab_view(drawing_id="HTEXT", extra=h_text)
        faces = slab_faces(view, unit=UNIT)
        main, cell = faces.panel_at((225.0, 340.0)), faces.panel_at((206.0, 306.0))
        self.assertEqual((main.thickness.value, main.thickness.basis, main.thickness.handles), (120.0, "local_text", (made["h120"],)))
        self.assertEqual((cell.local_texts, cell.classification.reason), ((), "no_cues"))

    def test_axis_exception_on_a_straddling_panel_stays_pending(self) -> None:
        def axis_5(rows: Rows) -> dict:
            rows.line(350.0, YS[0] - 10, 350.0, YS[-1] + 10, "AXIS")
            rows.circle(350.0, YS[-1] + 44, 4)
            rows.text("5", 350.0, YS[-1] + 44, 4.4, "AXIS-DIM", centred=True)
            return {}

        notes = ("1.结构标高:7.750;平面图中未特殊注明的现浇板厚均为140", "2.3-5轴楼面结构标高7.700")
        _, view, made = slab_view(notes, drawing_id="STRADDLE", extra=axis_5)
        (exception,) = read_slab_notes(view).exceptions
        self.assertEqual((exception.binding, exception.axis_range.coords), ("axis_range_located", (320.0, 350.0)))
        panel = slab_faces(view, unit=UNIT).panel_at((365.0, 340.0))
        self.assertEqual(panel.key, "g:3-4/A-B#1")
        self.assertEqual((panel.top_elevation.value, panel.top_elevation.basis), (7.75, "sheet_note_default"))
        self.assertEqual([(item.reason, item.handles) for item in panel.top_elevation.pending], [("partial_overlap", (made["notes"][2],))])

    def test_partial_hole_outline_is_not_a_void(self) -> None:
        """A HOLE outline over the lower fifth of bay 3–4 (coverage is sampled on the face
        grid, whose rows there end at 312 / 314) is recorded, not a void."""

        def low_hole(rows: Rows) -> dict:
            return {"low_hole": rows.rect(321.0, 301.0, 379.0, 315.0, "HOLE")}

        _, view, made = slab_view(drawing_id="LOWHOLE", extra=low_hole)
        panel = slab_faces(view, unit=UNIT).panel_at((365.0, 340.0))
        self.assertEqual(panel.classification.value, "slab")
        (cue,) = [item for item in panel.classification.evidence if item.handles == (made["low_hole"],)]
        self.assertEqual(cue.cue, "partial_hole")
        self.assertTrue(0.1 <= float(cue.detail.split("=")[1]) < 0.9, cue.detail)
        self.assertNotIn("hole_symbol", panel.classification.cues)

def axis_view(x_axes, y_axes):
    """A stand-in view with nothing but axes, ``(coord, label)`` pairs (``panel_keys`` reads
    only ``view.axes``)."""

    axes = [types.SimpleNamespace(orientation="vertical", coord=coord, label=label) for coord, label in x_axes]
    axes += [types.SimpleNamespace(orientation="horizontal", coord=coord, label=label) for coord, label in y_axes]
    return types.SimpleNamespace(axes=axes)


class PanelKeyRuleTests(unittest.TestCase):
    """Boundaries of ``panel_keys``; axes 1–4 at x = 200 / 260 / 320 / 380, A–B at y = 300 /
    360 unless given, 1 unit = 100 mm."""

    X_AXES = ((200.0, "1"), (260.0, "2"), (320.0, "3"), (380.0, "4"))
    Y_AXES = ((300.0, "A"), (360.0, "B"))
    BAY = (201.5, 301.5, 258.5, 358.5)

    def keys(self, boxes, x_axes=X_AXES, y_axes=Y_AXES) -> list[str]:
        return panel_keys(axis_view(x_axes, y_axes), boxes, 100.0)

    def test_edges_move_150_mm_inward_before_bracketing(self) -> None:
        """A left edge 100 mm before axis 2 is within the inset (the bay starts at 2); 300 mm
        before it is not (it starts at 1). Likewise a right edge past axis 3."""

        self.assertEqual(self.keys([(259.0, 301.5, 318.5, 358.5)]), ["g:2-3/A-B#1"])
        self.assertEqual(self.keys([(257.0, 301.5, 318.5, 358.5)]), ["g:1-3/A-B#1"])
        self.assertEqual(self.keys([(261.5, 301.5, 321.0, 358.5)]), ["g:2-3/A-B#1"])
        self.assertEqual(self.keys([(261.5, 301.5, 323.0, 358.5)]), ["g:2-4/A-B#1"])

    def test_tops_within_100_mm_share_a_row(self) -> None:
        """Two panels of bay 1–2 with tops 50 mm apart form one row, read left to right; with
        tops 200 mm apart the higher one comes first."""

        self.assertEqual(self.keys([(230.0, 340.0, 250.0, 358.5), (205.0, 340.0, 225.0, 358.0)]), ["g:1-2/A-B#2", "g:1-2/A-B#1"])
        self.assertEqual(self.keys([(230.0, 340.0, 250.0, 358.5), (205.0, 340.0, 225.0, 356.5)]), ["g:1-2/A-B#1", "g:1-2/A-B#2"])

    def test_labels_with_separators_are_quoted(self) -> None:
        x_axes = ((200.0, "1/1"), (260.0, "2"), (320.0, "1]A"))
        boxes = [self.BAY, (261.5, 301.5, 318.5, 358.5)]
        self.assertEqual(self.keys(boxes, x_axes), ["g:[1/1]-2/A-B#1", "g:2-[1]]A]/A-B#1"])

    def test_unlabelled_axes_number_lines_merged_within_50_mm(self) -> None:
        y_axes = ((300.0, None), (360.0, None))
        merged = ((200.0, None), (200.2, None), (260.0, None), (320.0, None))
        self.assertEqual(self.keys([self.BAY], merged, y_axes), ["u:1-2/1-2#1"])
        apart = ((200.0, None), (200.6, None), (260.0, None))
        self.assertEqual(self.keys([self.BAY], apart, y_axes), ["u:2-3/1-2#1"])

    def test_g_scheme_needs_two_labelled_axes_each_way(self) -> None:
        self.assertEqual(self.keys([self.BAY], ((200.0, "1"), (260.0, None), (320.0, None))), ["u:1-2/1-2#1"])
        self.assertEqual(self.keys([self.BAY], ((200.0, "1"), (260.0, "2"))), ["g:1-2/A-B#1"])


def box_panel(template, key: str, box_mm, holes_mm=()):
    """``template`` moved to the grid-relative box ``box_mm`` (1 unit = 100 mm, grid origin
    at 0, 0) with rectangular ``holes_mm``."""

    def ring(box):
        x0, y0, x1, y1 = (value / 100.0 for value in box)
        return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))

    outline = ring(box_mm)
    geometry = dataclasses.replace(template.geometry, bbox=(*outline[0], *outline[2]), outline=outline, holes=tuple(ring(hole) for hole in holes_mm))
    return dataclasses.replace(template, key=key, geometry=geometry, grid_relative_mm=tuple(float(value) for value in box_mm))


class PanelMatchTests(unittest.TestCase):
    """``match_panels`` pairs panels by face overlap (IoU > 0.5), one to one, never by key."""

    @classmethod
    def setUpClass(cls) -> None:
        _, view, _ = slab_view(drawing_id="MATCH")
        cls.faces = slab_faces(view, unit=UNIT)
        cls.template = cls.faces.panels[0]

    def panel(self, key: str, box_mm, holes_mm=()):
        return box_panel(self.template, key, box_mm, holes_mm)

    @staticmethod
    def by_old(old, new, **options) -> dict:
        return {item.old_key or f"+{item.new_key}": item for item in match_panels(old, new, **options)}

    def test_moved_secondary_beam_reshapes_its_two_panels(self) -> None:
        _, view, _ = slab_view(drawing_id="MATCH2", secondary=(247.5, 249.5))
        moved = slab_faces(view, unit=UNIT)
        found = self.by_old(self.faces, moved)
        summary = {key: (item.new_key, item.status, item.edge_offsets_mm, item.iou) for key, item in found.items()}
        self.assertEqual(summary, {
            "g:1-2/A-B#1": ("g:1-2/A-B#1", "reshaped", (0.0, 0.0, -100.0, 0.0), 0.9774),
            "g:1-2/A-B#2": ("g:1-2/A-B#2", "reshaped", (-100.0, 0.0, 0.0, 0.0), 0.8885),
            "g:1-2/A-B#3": ("g:1-2/A-B#3", "same", (0.0, 0.0, 0.0, 0.0), 1.0),
            "g:2-3/A-B#1": ("g:2-3/A-B#1", "same", (0.0, 0.0, 0.0, 0.0), 1.0),
            "g:3-4/A-B#1": ("g:3-4/A-B#1", "same", (0.0, 0.0, 0.0, 0.0), 1.0),
        })
        narrow = found["g:1-2/A-B#2"]
        self.assertEqual((narrow.offset_mm, narrow.old_share, narrow.new_share, narrow.overlaps), (100.0, 1.0, 0.8885, (("g:1-2/A-B#2", 1.0),)))
        loose = self.by_old(self.faces, moved, tolerance_mm=150.0)
        self.assertEqual({item.status for item in loose.values()}, {"same"})
        self.assertEqual([item.status for item in match_panels(self.faces, self.faces)], ["same"] * 5)

    def test_revision_that_renumbers_a_bay_pairs_by_geometry(self) -> None:
        """The secondary beam of bay 1–2 is gone (the narrow panel #2 joins the main panel)
        and the cell beam moved 100 mm, so the cell is renumbered #3 → #2: the new #2 is not
        the old #2."""

        _, view, _ = slab_view(drawing_id="REVISED", secondary=(), cell=213.0)
        revised = slab_faces(view, unit=UNIT)
        found = self.by_old(self.faces, revised)
        self.assertEqual({key: (item.new_key, item.status) for key, item in found.items()}, {
            "g:1-2/A-B#1": ("g:1-2/A-B#1", "reshaped"),
            "g:1-2/A-B#2": (None, "removed"),
            "g:1-2/A-B#3": ("g:1-2/A-B#2", "reshaped"),
            "g:2-3/A-B#1": ("g:2-3/A-B#1", "same"),
            "g:3-4/A-B#1": ("g:3-4/A-B#1", "same"),
        })
        main, narrow, cell = found["g:1-2/A-B#1"], found["g:1-2/A-B#2"], found["g:1-2/A-B#3"]
        self.assertEqual((main.edge_offsets_mm, main.iou, main.old_share), ((0.0, 0.0, 1000.0, 0.0), 0.8121, 0.995))
        self.assertEqual(narrow.overlaps, (("g:1-2/A-B#1", 1.0),))
        self.assertEqual((cell.edge_offsets_mm, cell.offset_mm, cell.iou), ((0.0, 0.0, 100.0, 0.0), 100.0, 0.9123))

    def test_noise_alone_keeps_every_panel_same(self) -> None:
        rows, _ = slab_plan_rows()
        rng = random.Random("match-noise")
        moved = [_shifted(row, rng.uniform(-0.01, 0.01), rng.uniform(-0.01, 0.01)) for row in rows]
        sheet = build_sheet("NOISE", moved, index=FRAME_INDEX, formal_number="01/03", title="现浇板配筋图")
        (view,) = [view for view in split_subviews(sheet) if view.view_type == "slab_plan"]
        found = match_panels(self.faces, slab_faces(view, unit=UNIT))
        self.assertEqual([(item.old_key, item.new_key, item.status) for item in found], [(panel.key, panel.key, "same") for panel in self.faces.panels])
        self.assertLessEqual(max(item.offset_mm for item in found), 2.0)
        self.assertGreater(min(item.iou for item in found), 0.99)

    def test_renumbering_alone_is_rekeyed(self) -> None:
        keys = [panel.key for panel in self.faces.panels]
        renamed = [dataclasses.replace(panel, key=keys[position - 1]) for position, panel in enumerate(self.faces.panels)]
        found = match_panels(self.faces, renamed)
        self.assertEqual([(item.old_key, item.new_key, item.status) for item in found], [(key, keys[position - 1], "rekeyed") for position, key in enumerate(keys)])
        self.assertEqual({(item.offset_mm, item.iou) for item in found}, {(0.0, 1.0)})

    def test_equal_keys_never_pair_without_overlap(self) -> None:
        old = [self.panel("g:1-2/A-B#2", (0, 0, 2000, 3000))]
        found = self.by_old(old, [self.panel("g:1-2/A-B#2", (4000, 0, 6000, 3000))])
        self.assertEqual({key: (item.new_key, item.status, item.overlaps) for key, item in found.items()}, {
            "g:1-2/A-B#2": (None, "removed", ()),
            "+g:1-2/A-B#2": ("g:1-2/A-B#2", "added", ()),
        })
        half = self.by_old(old, [self.panel("g:1-2/A-B#2", (1000, 0, 3000, 3000))])
        self.assertEqual({key: (item.status, item.overlaps) for key, item in half.items()}, {
            "g:1-2/A-B#2": ("removed", (("g:1-2/A-B#2", 0.5),)),
            "+g:1-2/A-B#2": ("added", (("g:1-2/A-B#2", 0.5),)),
        })
        bare = dataclasses.replace(old[0], grid_relative_mm=None)
        self.assertEqual([item.status for item in match_panels([bare], [bare])], ["removed", "added"])

    def test_split_continues_in_the_larger_piece_only(self) -> None:
        whole = [self.panel("A#1", (0, 0, 6000, 6000))]
        found = self.by_old(whole, [self.panel("A#1", (0, 0, 4000, 6000)), self.panel("A#2", (4200, 0, 6000, 6000))])
        self.assertEqual((found["A#1"].new_key, found["A#1"].status, found["A#1"].iou, found["A#1"].edge_offsets_mm), ("A#1", "reshaped", 0.6667, (0.0, 0.0, -2000.0, 0.0)))
        self.assertEqual(found["A#1"].overlaps, (("A#1", 0.6667), ("A#2", 0.3)))
        self.assertEqual((found["+A#2"].status, found["+A#2"].overlaps), ("added", (("A#1", 1.0),)))
        halves = self.by_old(whole, [self.panel("A#1", (0, 0, 2900, 6000)), self.panel("A#2", (3100, 0, 6000, 6000))])
        self.assertEqual({key: (item.status, item.overlaps) for key, item in halves.items()}, {
            "A#1": ("removed", (("A#1", 0.4833), ("A#2", 0.4833))),
            "+A#1": ("added", (("A#1", 1.0),)),
            "+A#2": ("added", (("A#1", 1.0),)),
        })
        exact = self.by_old(whole, [self.panel("A#1", (0, 0, 3000, 6000)), self.panel("A#2", (3000, 0, 6000, 6000))])
        self.assertEqual({key: (item.status, item.overlaps) for key, item in exact.items()}, {
            "A#1": ("removed", (("A#1", 0.5), ("A#2", 0.5))),
            "+A#1": ("added", (("A#1", 1.0),)),
            "+A#2": ("added", (("A#1", 1.0),)),
        })

    def test_merge_continues_the_larger_part_only(self) -> None:
        parts = [self.panel("A#1", (0, 0, 4000, 6000)), self.panel("A#2", (4200, 0, 6000, 6000))]
        found = self.by_old(parts, [self.panel("A#1", (0, 0, 6000, 6000))])
        self.assertEqual({key: (item.new_key, item.status, item.overlaps) for key, item in found.items()}, {
            "A#1": ("A#1", "reshaped", (("A#1", 1.0),)),
            "A#2": (None, "removed", (("A#1", 1.0),)),
        })
        halves = [self.panel("A#1", (0, 0, 2900, 6000)), self.panel("A#2", (3100, 0, 6000, 6000))]
        joined = self.by_old(halves, [self.panel("A#1", (0, 0, 6000, 6000))])
        self.assertEqual({key: (item.status, item.overlaps) for key, item in joined.items()}, {
            "A#1": ("removed", (("A#1", 1.0),)),
            "A#2": ("removed", (("A#1", 1.0),)),
            "+A#1": ("added", (("A#1", 0.4833), ("A#2", 0.4833))),
        })
        exact = [self.panel("A#1", (0, 0, 3000, 6000)), self.panel("A#2", (3000, 0, 6000, 6000))]
        self.assertEqual([item.status for item in match_panels(exact, [self.panel("A#1", (0, 0, 6000, 6000))])], ["removed", "removed", "added"])

    def test_holes_and_notches_count_with_unchanged_edges(self) -> None:
        """Same bbox: a new 500 mm hole, or a 1 m corner notch (symmetric difference 1 m² >
        25 mm × 24 m perimeter), is ``reshaped``; a 200 mm notch (0.04 m²) is not."""

        plain = self.panel("A#1", (0, 0, 6000, 6000))
        holed = self.by_old([plain], [self.panel("A#1", (0, 0, 6000, 6000), holes_mm=((2000, 2000, 2500, 2500),))])
        self.assertEqual((holed["A#1"].status, holed["A#1"].offset_mm, holed["A#1"].iou), ("reshaped", 0.0, 0.9931))

        def notched(side: float):
            corner = 60.0 - side / 100.0
            outline = ((0.0, 0.0), (corner, 0.0), (corner, side / 100.0), (60.0, side / 100.0), (60.0, 60.0), (0.0, 60.0))
            return dataclasses.replace(plain, geometry=dataclasses.replace(plain.geometry, outline=outline))

        for side, status in ((1000.0, "reshaped"), (200.0, "same")):
            with self.subTest(notch=side):
                (item,) = match_panels([plain], [notched(side)])
                self.assertEqual((item.status, item.offset_mm, item.new_share), (status, 0.0, 1.0))


def frameless(faces) -> list:
    """The panels of ``faces`` as stand-ins without ``grid_bay``: ``match_panels`` compares
    them as given, each in its own reading's grid-relative mm (matching without a frame)."""

    return [types.SimpleNamespace(key=panel.key, geometry=panel.geometry, grid_relative_mm=panel.grid_relative_mm) for panel in faces.panels]


def misplaced(found, old, new) -> list:
    """The pairs of ``found`` joining panels with different view bboxes. When only the axes
    were edited the faces are unchanged, so these pair two different physical panels."""

    olds, news = {panel.key: panel for panel in old.panels}, {panel.key: panel for panel in new.panels}
    return [
        (item.old_key, item.new_key, item.status, item.iou) for item in found
        if item.old_key and item.new_key and olds[item.old_key].geometry.bbox != news[item.new_key].geometry.bbox
    ]


class PanelMatchFrameTests(unittest.TestCase):
    """``match_panels`` places two readings in one axis frame before pairing (``MatchFrame``).
    The plan of ``slab_view`` (axes 1–4 / A–B, 6 m bays) is read again with only its axes
    edited, so its faces are unchanged."""

    @classmethod
    def setUpClass(cls) -> None:
        _, cls.view, _ = slab_view(drawing_id="FRAME")
        cls.faces = slab_faces(cls.view, unit=UNIT)
        cls.axis_1 = next(axis for axis in cls.view.axes if axis.orientation == "vertical" and axis.label == "1")
        cls.unlabelled = tuple(dataclasses.replace(axis, label=None) for axis in cls.view.axes)

    def reread(self, axes):
        return slab_faces(dataclasses.replace(self.view, axes=tuple(axes)), unit=UNIT)

    def outer(self, label, mm: float):
        """A vertical axis ``mm`` left of axis 1."""

        return dataclasses.replace(self.axis_1, label=label, coord=self.axis_1.coord - mm / 100.0, line_handles=(), label_handles=(), bubble_handles=())

    def assert_refused(self, old, new, reason: str) -> None:
        found = match_panels(old, new)
        self.assertEqual({item.frame.reason for item in found}, {reason})
        self.assertEqual([(item.old_key, item.new_key, item.status, item.reason, item.overlaps) for item in found], [
            *((panel.key, None, "removed", "frame_mismatch", ()) for panel in old.panels),
            *((None, panel.key, "added", "frame_mismatch", ()) for panel in new.panels),
        ])

    def test_deleted_lowest_axis_aligns_on_the_next(self) -> None:
        """Axis 1 deleted: the new reading measures from axis 2, 6 m to the right. Compared as
        given, the opening of bay 2–3 would continue as the slab of bay 3–4 (``rekeyed``, IoU 1)
        and the main panel of bay 1–2 as the opening. Aligned on axis 2, bays 2–3 and 3–4 are
        ``same``; the panels of bay 1–2 now lie between ``_`` and 2, so they do not pair
        (``other_bay``) and ``overlaps`` names what each became."""

        new = self.reread(axis for axis in self.view.axes if axis is not self.axis_1)
        self.assertEqual(misplaced(match_panels(frameless(self.faces), frameless(new)), self.faces, new), [
            ("g:1-2/A-B#1", "g:2-3/A-B#1", "reshaped", 0.7771),
            ("g:2-3/A-B#1", "g:3-4/A-B#1", "rekeyed", 1.0),
        ])
        found = match_panels(self.faces, new)
        self.assertEqual({item.frame for item in found}, {MatchFrame("aligned", None, "g", "g", ("1", "A"), ("2", "A"), ("2", "A"), (-6000.0, 0.0))})
        self.assertEqual(misplaced(found, self.faces, new), [])
        self.assertEqual([(item.old_key, item.new_key, item.status, item.reason, item.overlaps) for item in found], [
            ("g:1-2/A-B#1", None, "removed", "other_bay", (("g:_-2/A-B#1", 1.0),)),
            ("g:1-2/A-B#2", None, "removed", "other_bay", (("g:_-2/A-B#2", 1.0),)),
            ("g:2-3/A-B#1", "g:2-3/A-B#1", "same", None, (("g:2-3/A-B#1", 1.0),)),
            ("g:3-4/A-B#1", "g:3-4/A-B#1", "same", None, (("g:3-4/A-B#1", 1.0),)),
            ("g:1-2/A-B#3", None, "removed", "other_bay", (("g:_-2/A-B#3", 1.0),)),
            (None, "g:_-2/A-B#1", "added", "other_bay", (("g:1-2/A-B#1", 1.0),)),
            (None, "g:_-2/A-B#2", "added", "other_bay", (("g:1-2/A-B#2", 1.0),)),
            (None, "g:_-2/A-B#3", "added", "other_bay", (("g:1-2/A-B#3", 1.0),)),
        ])

    def test_outer_axis_added_keeps_every_panel(self) -> None:
        """An axis 0 left of axis 1 becomes the new origin. One bay (6 m) away, compared as
        given, bay 3–4 would continue as bay 2–3 (``rekeyed``, IoU 1) and the opening of bay
        2–3 as the main panel of bay 1–2; aligned on axis 1 every panel is ``same``, as it
        is with the axis 1234 mm away."""

        shifted = self.reread((*self.view.axes, self.outer("0", 6000.0)))
        self.assertEqual(misplaced(match_panels(frameless(self.faces), frameless(shifted)), self.faces, shifted), [
            ("g:2-3/A-B#1", "g:1-2/A-B#1", "reshaped", 0.7771),
            ("g:3-4/A-B#1", "g:2-3/A-B#1", "rekeyed", 1.0),
        ])
        for mm in (6000.0, 1234.0):
            with self.subTest(mm=mm):
                found = match_panels(self.faces, self.reread((*self.view.axes, self.outer("0", mm))))
                self.assertEqual({item.frame for item in found}, {MatchFrame("aligned", None, "g", "g", ("1", "A"), ("0", "A"), ("1", "A"), (mm, 0.0))})
                self.assertEqual([(item.old_key, item.new_key, item.status, item.offset_mm) for item in found], [(panel.key, panel.key, "same", 0.0) for panel in self.faces.panels])

    def test_unlabelled_axes_must_keep_their_spacings(self) -> None:
        """Keys ``u:`` (no axis labels): against itself every panel is ``same``. One more line
        6 m left of the lowest renumbers the lines, and compared as given bay 3–4 would
        continue as bay 2–3 under the equal key ``u:3-4/1-2#1`` (``same``); the spacings
        differ, so nothing pairs. A line moved 20 mm keeps the frame, 30 mm does not; a line
        drawn again 20 mm from another counts once."""

        u = self.reread(self.unlabelled)
        self.assertEqual({(panel.key[:2], panel.grid_bay) for panel in u.panels}, {("u:", None)})
        found = match_panels(u, u)
        self.assertEqual({item.frame for item in found}, {MatchFrame("aligned", None, "u", "u", (None, None), (None, None), (None, None), (0.0, 0.0))})
        self.assertEqual({item.status for item in found}, {"same"})
        more = self.reread((*self.unlabelled, self.outer(None, 6000.0)))
        self.assertEqual(misplaced(match_panels(frameless(u), frameless(more)), u, more), [
            ("u:2-3/1-2#1", "u:2-3/1-2#1", "reshaped", 0.7771),
            ("u:3-4/1-2#1", "u:3-4/1-2#1", "same", 1.0),
        ])
        self.assert_refused(u, more, "axis_spacing_differs")

        def moved(mm: float):
            axis_2 = next(axis for axis in self.view.axes if axis.orientation == "vertical" and axis.label == "2")
            return self.reread(dataclasses.replace(axis, coord=axis.coord + mm / 100.0) if axis.coord == axis_2.coord and axis.orientation == "vertical" else axis for axis in self.unlabelled)

        self.assertEqual({item.status for item in match_panels(u, moved(20.0))}, {"same"})
        self.assert_refused(u, moved(30.0), "axis_spacing_differs")
        again = dataclasses.replace(self.axis_1, label=None, coord=260.2, line_handles=(), label_handles=(), bubble_handles=())
        self.assertEqual({item.status for item in match_panels(u, self.reread((*self.unlabelled, again)))}, {"same"})

    def test_a_label_on_two_axes_is_no_anchor(self) -> None:
        """Axis 1 relabelled 2: the new reading has two axes 2, 6 m apart, so label 2 places no
        axis and the frame is anchored on axis 3 (the faces did not move). The panels of bay
        1–2 now lie between 2 and 2 (``other_bay``)."""

        new = self.reread(dataclasses.replace(axis, label="2") if axis is self.axis_1 else axis for axis in self.view.axes)
        found = match_panels(self.faces, new)
        self.assertEqual({(item.frame.status, item.frame.new_origin, item.frame.anchor, item.frame.shift_mm) for item in found}, {("aligned", ("2", "A"), ("3", "A"), (0.0, 0.0))})
        self.assertEqual(misplaced(found, self.faces, new), [])
        self.assertEqual({item.old_key: (item.status, item.reason) for item in found if item.old_key}, {
            "g:1-2/A-B#1": ("removed", "other_bay"),
            "g:1-2/A-B#2": ("removed", "other_bay"),
            "g:1-2/A-B#3": ("removed", "other_bay"),
            "g:2-3/A-B#1": ("same", None),
            "g:3-4/A-B#1": ("same", None),
        })

    def test_readings_without_a_common_frame_never_pair(self) -> None:
        """``g`` keys against ``u`` keys (also with origins that list no axes), a direction
        labelled in one reading only, no vertical label in common, and a reading without grid
        all refuse; plain lists are unchecked, and stand-ins without ``grid_bay`` are not held
        to the bay of a panel."""

        u = self.reread(self.unlabelled)
        rows_only = self.reread(dataclasses.replace(axis, label=None) if axis.orientation == "vertical" else axis for axis in self.view.axes)
        relabelled = self.reread(dataclasses.replace(axis, label=str(int(axis.label) + 10)) if axis.orientation == "vertical" else axis for axis in self.view.axes)

        def no_axes(faces):
            return dataclasses.replace(faces, grid_origin=dataclasses.replace(faces.grid_origin, x_axes=(), y_axes=()))

        for old, new, reason in (
            (self.faces, u, "scheme_differs"),
            (u, self.faces, "scheme_differs"),
            (no_axes(self.faces), no_axes(u), "scheme_differs"),
            (rows_only, u, "scheme_differs"),
            (self.faces, relabelled, "no_common_axis"),
            (self.faces, dataclasses.replace(self.faces, grid_origin=None), "no_grid"),
        ):
            with self.subTest(reason=reason, new=new.panels[0].key):
                self.assert_refused(old, new, reason)
        own = match_panels(rows_only, rows_only)
        self.assertEqual((own[0].frame.status, own[0].frame.anchor, {item.status for item in own}), ("aligned", (None, "A"), {"same"}))
        plain = match_panels(self.faces.panels, self.faces.panels)
        self.assertEqual({item.frame for item in plain}, {MatchFrame("unchecked")})
        stand_ins = match_panels(self.faces.panels, frameless(self.faces))
        self.assertEqual([(item.status, item.frame.status) for item in stand_ins], [("same", "unchecked")] * len(self.faces.panels))

    def test_whole_sheet_translation_keeps_every_panel(self) -> None:
        """Every entity moved +123.456 / −789.012 mm: the frame needs no shift and every panel
        is ``same`` with unchanged edges (in the drawing's own coordinates they all moved)."""

        dx, dy = 1.23456, -7.89012
        rows, _ = slab_plan_rows()
        sheet = build_sheet("MOVED", [_shifted(row, dx, dy) for row in rows], index=_shifted(FRAME_INDEX, dx, dy), formal_number="01/03", title="现浇板配筋图")
        (view,) = [view for view in split_subviews(sheet) if view.view_type == "slab_plan"]
        found = match_panels(self.faces, slab_faces(view, unit=UNIT))
        self.assertEqual({item.frame for item in found}, {MatchFrame("aligned", None, "g", "g", ("1", "A"), ("1", "A"), ("1", "A"), (0.0, 0.0))})
        self.assertEqual([(item.old_key, item.new_key, item.status, item.offset_mm) for item in found], [(panel.key, panel.key, "same", 0.0) for panel in self.faces.panels])


# --------------------------------------------------------------------------- rebar


class SlabRebarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sheet, cls.view, cls.made = slab_view(drawing_id="REBAR")
        cls.faces = slab_faces(cls.view, unit=UNIT)
        cls.rebar = bind_rebar(cls.view, cls.faces)

    def text(self, name):
        found = self.rebar.text(self.made[name])
        self.assertIsNotNone(found, name)
        return found

    def test_parse_spec(self) -> None:
        spec = parse_spec("φ8@150")
        self.assertEqual((spec.grade_token, spec.diameter_mm, spec.spacing_mm, spec.count), ("φ", 8, 150, None))
        spec = parse_spec("4φ12")
        self.assertEqual((spec.diameter_mm, spec.spacing_mm, spec.count), (12, None, 4))
        self.assertIsNone(parse_spec("1000"))
        for implausible in ("φ8@15", "φ80@150", "φ3@150", "φ8@600"):
            with self.subTest(spec=implausible):
                self.assertIsNone(parse_spec(implausible))
        self.assertEqual((parse_spec("φ4@50").diameter_mm, parse_spec("φ50@500").spacing_mm), (4, 500))

    def test_single_candidates_bind_to_their_bars(self) -> None:
        for name, bar in (("t_main_x", "bar_main_x"), ("t_main_y", "bar_main_y"), ("t_narrow", "bar_narrow"), ("t_top", "top_short")):
            with self.subTest(text=name):
                text = self.text(name)
                self.assertEqual((text.status, text.basis, text.bar_handle), ("bound", "single_candidate", self.made[bar]))
                (candidate,) = text.candidates
                self.assertAlmostEqual(candidate.offset_mm, 230.0, places=3)
        main = self.faces.panel_at((225.0, 340.0))
        self.assertEqual(self.text("t_main_x").panels, (main.key,))
        self.assertEqual(self.text("t_main_x").spec.spacing_mm, 150)
        narrow = self.faces.panel_at((255.0, 330.0))
        self.assertEqual(set(self.text("t_top").panels), {main.key, narrow.key})

    def test_equidistant_bars_stay_ambiguous(self) -> None:
        text = self.text("t_ambiguous")
        self.assertEqual((text.status, text.bar_handle, text.reason), ("ambiguous", None, "several_bars_within_margin"))
        self.assertEqual({item.bar_handle for item in text.candidates}, {self.made["bar_bay3_low"], self.made["bar_bay3_high"]})
        bay3 = self.faces.panel_at((350.0, 340.0))
        (panel_rebar,) = [item for item in self.rebar.panels if item.panel_key == bay3.key]
        self.assertEqual([item.text_handle for item in panel_rebar.ambiguous], [self.made["t_ambiguous"]])
        self.assertEqual(panel_rebar.bottom, ())

    def test_text_without_candidate_is_unbound(self) -> None:
        text = self.text("t_unbound")
        self.assertEqual((text.status, text.bar_handle, text.candidates), ("unbound", None, ()))

    def test_extension_prefers_the_bar_ending_near_it(self) -> None:
        text = self.text("t_extension")
        self.assertEqual((text.category, text.extension_mm), ("extension", 800))
        self.assertEqual((text.status, text.basis, text.bar_handle), ("bound", "end_distance_consistent", self.made["top_short"]))
        self.assertEqual({item.bar_handle for item in text.candidates}, {self.made["top_short"], self.made["top_long"]})

    def test_bars_reach_the_panels_they_enter(self) -> None:
        long_bar = self.rebar.bar(self.made["top_long"])
        self.assertEqual((long_bar.family, long_bar.direction), ("top", "x"))
        self.assertEqual(len(long_bar.panels), 4)
        main = self.faces.panel_at((225.0, 340.0))
        (panel_rebar,) = [item for item in self.rebar.panels if item.panel_key == main.key]
        self.assertEqual({item.text_handle for item in panel_rebar.bottom}, {self.made["t_main_x"], self.made["t_main_y"]})
        self.assertEqual({item.direction for item in panel_rebar.bottom}, {"x", "y"})
        self.assertIn(self.made["top_long"], panel_rebar.bars_without_text)

    def test_coverage_summary(self) -> None:
        reading = read_slab_view(self.view, unit=UNIT)
        coverage = reading.coverage
        self.assertEqual(dict(coverage.panel_counts), {"slab": 3, "void": 1, "unresolved": 1, "total": 5})
        self.assertEqual((coverage.default_thickness_mm, coverage.default_top_elevation_m), (140.0, (7.75, 7.75)))
        self.assertEqual(coverage.defaults_found, ("thickness_mm", "top_elevation_m"))
        self.assertEqual(dict(coverage.exceptions), {"axis_range_located": 1})
        self.assertEqual(dict(coverage.h_texts), {"attached": 1, "unattached": 0})
        self.assertEqual(coverage.ambiguous_rebar, (self.made["t_ambiguous"],))
        self.assertEqual(coverage.unbound_rebar, (self.made["t_unbound"],))
        sheet_reading = read_slab_sheet(self.sheet, units=units_for(self.sheet))
        self.assertEqual([(item.view_key, item.title) for item in sheet_reading.coverage.views], [(self.view.key, PLAN_TITLE)])
        self.assertEqual(sheet_reading.coverage.marked_slabs, ())
        self.assertEqual(dict(sheet_reading.coverage.totals), {"slab": 3, "void": 1, "unresolved": 1, "total": 5})


class BindingRuleTests(unittest.TestCase):
    """The scenarios of ``binding_cases`` (see its docstring)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.sheet, cls.view, cls.made = slab_view(drawing_id="BIND", rebar=False, extra=binding_cases)
        cls.faces = slab_faces(cls.view, unit=UNIT)
        cls.rebar = bind_rebar(cls.view, cls.faces)

    def text(self, name):
        return self.rebar.text(self.made[name])

    def outcome(self, name):
        text = self.text(name)
        return text.status, text.basis, text.bar_handle, text.reason, text.flags

    def names(self, handles):
        named = {handle: name for name, handle in self.made.items() if isinstance(handle, str)}
        return [named.get(handle, handle) for handle in handles]

    def test_bar_through_the_digits_is_never_a_candidate(self) -> None:
        self.assertEqual(self.outcome("e_own"), ("bound", "single_candidate", self.made["b_own"], None, ()))
        (candidate,) = self.text("e_own").candidates
        self.assertEqual((candidate.offset_mm, candidate.end_distance_mm), (230.0, 500.0))
        self.assertEqual(self.outcome("e_through"), ("unbound", None, None, "own_bar_through_text", ()))
        self.assertEqual([(item.bar_handle, item.failed) for item in self.text("e_through").nearby][:1], [(self.made["b_through"], "through_text")])
        self.assertEqual(self.outcome("e_through_far"), ("unbound", None, None, "no_bar_meets_conditions", ()))
        self.assertEqual([(item.bar_handle, item.failed) for item in self.text("e_through_far").nearby][:1], [(self.made["b_through_far"], "through_text")])

    def test_extensions_have_no_nearest_with_margin(self) -> None:
        for name, bars in (("e_rival", ["b_rival_own", "b_rival"]), ("e_two", ["b_two_above", "b_two_below"])):
            with self.subTest(text=name):
                self.assertEqual(self.outcome(name), ("ambiguous", None, None, "several_bars_end_near_text", ()))
                self.assertEqual(self.names(item.bar_handle for item in self.text(name).candidates), bars)
        self.assertEqual([item.offset_mm for item in self.text("e_rival").candidates], [230.0, 470.0])

    def test_extension_needs_a_bar_end_near_it(self) -> None:
        self.assertEqual(self.outcome("e_far"), ("unbound", None, None, "no_bar_end_near_text", ("far_from_bar_end",)))
        far = self.text("e_far")
        self.assertEqual((far.candidates, [(item.bar_handle, item.failed) for item in far.nearby][:1]), ((), [(self.made["b_far"], "end_distance")]))
        self.assertEqual(self.outcome("e_window"), ("unbound", None, None, "no_bar_meets_conditions", ()))
        self.assertEqual(self.text("e_window").nearby[0].failed, "offset")

    def test_panel_records_carry_only_clean_bound_texts(self) -> None:
        records = {item.panel_key: item for item in self.rebar.panels}
        own = records[self.faces.panel_at((235.0, 308.3)).key]
        self.assertEqual([(item.text_handle, item.bar_handle, item.flags) for item in own.extensions], [(self.made["e_own"], self.made["b_own"], ())])
        listed = {item.text_handle for record in records.values() for item in (*record.bottom, *record.top, *record.extensions, *record.flagged)}
        for name in ("e_through", "e_rival", "e_far", "e_window", "e_two", "s_cross", "s_tilt8", "s_one", "s_two"):
            self.assertNotIn(self.made[name], listed, name)
        ambiguous = {(item.text_handle, item.reason) for record in records.values() for item in record.ambiguous}
        self.assertLessEqual({(self.made["e_rival"], "several_bars_end_near_text"), (self.made["s_one"], "bar_spec_conflict")}, ambiguous)

    def test_bar_drawn_twice_merges_within_5_mm(self) -> None:
        """Bars of one family with every vertex within 5 mm are one bar: 1.5 mm and 4 mm apart
        (in either vertex order) they merge, 6 mm and 10 mm apart they do not. A top and a
        bottom bar drawn at the same points stay two bars."""

        def twice(rows: Rows) -> dict:
            return {
                "t_twice": rows.text("φ8@150", 225.0, 332.3, 2.5, BOTTOM_TEXT, centred=True),
                "b_first": rows.polyline([(205.0, 330.0), (246.0, 330.0)], BOTTOM_BAR),
                "b_again": rows.polyline([(246.012, 330.015), (205.015, 329.988)], BOTTOM_BAR),
                "t_apart": rows.text("φ8@150", 225.0, 342.3, 2.5, BOTTOM_TEXT, centred=True),
                "b_one": rows.polyline([(205.0, 340.0), (246.0, 340.0)], BOTTOM_BAR),
                "b_two": rows.polyline([(205.0, 340.1), (246.0, 340.1)], BOTTOM_BAR),
                "t_4mm": rows.text("φ8@150", 290.0, 332.3, 2.5, BOTTOM_TEXT, centred=True),
                "b_4mm": rows.polyline([(270.0, 330.0), (310.0, 330.0)], BOTTOM_BAR),
                "b_4mm_again": rows.polyline([(310.04, 330.04), (270.04, 329.96)], BOTTOM_BAR),
                "t_6mm": rows.text("φ8@150", 290.0, 342.3, 2.5, BOTTOM_TEXT, centred=True),
                "b_6mm": rows.polyline([(270.0, 340.0), (310.0, 340.0)], BOTTOM_BAR),
                "b_6mm_again": rows.polyline([(270.0, 340.06), (310.0, 340.06)], BOTTOM_BAR),
                "t_family": rows.text("φ8@150", 350.0, 332.3, 2.5, BOTTOM_TEXT, centred=True),
                "b_family_top": rows.polyline([(330.0, 330.0), (370.0, 330.0)], TOP_BAR),
                "b_family_bottom": rows.polyline([(330.0, 330.0), (370.0, 330.0)], BOTTOM_BAR),
            }

        _, view, made = slab_view(drawing_id="TWICE", rebar=False, extra=twice)
        rebar = bind_rebar(view, slab_faces(view, unit=UNIT))
        bars = {bar.handle: bar for bar in rebar.bars}
        self.assertEqual((bars[made["b_first"]].duplicates, made["b_again"] in bars), ((made["b_again"],), False))
        self.assertEqual((bars[made["b_4mm"]].duplicates, made["b_4mm_again"] in bars), ((made["b_4mm_again"],), False))
        for name in ("b_one", "b_two", "b_6mm", "b_6mm_again", "b_family_top", "b_family_bottom"):
            self.assertEqual(bars[made[name]].duplicates, (), name)

        def outcome(name):
            text = rebar.text(made[name])
            return text.status, text.basis, text.bar_handle, text.reason, [item.bar_handle for item in text.candidates]

        self.assertEqual(outcome("t_twice"), ("bound", "single_candidate", made["b_first"], None, [made["b_first"]]))
        self.assertEqual(outcome("t_4mm"), ("bound", "single_candidate", made["b_4mm"], None, [made["b_4mm"]]))
        self.assertEqual(outcome("t_apart"), ("ambiguous", None, None, "several_bars_within_margin", [made["b_two"], made["b_one"]]))
        self.assertEqual(outcome("t_6mm"), ("ambiguous", None, None, "several_bars_within_margin", [made["b_6mm_again"], made["b_6mm"]]))
        self.assertEqual(outcome("t_family"), ("bound", "single_candidate", made["b_family_bottom"], None, [made["b_family_bottom"]]))

    def test_length_rule_boundaries(self) -> None:
        """The scenarios of ``length_bound_cases``: each threshold is pinned on both sides."""

        _, view, made = slab_view(drawing_id="BOUNDS", rebar=False, extra=length_bound_cases)
        rebar = bind_rebar(view, slab_faces(view, unit=UNIT))
        bound = ("l_len_1008", "l_mid_046", "l_mid_054", "l_long_3200")
        ambiguous = ("l_len_1012", "l_mid_044", "l_mid_056", "l_long_2800", "l_rival_short", "l_two")
        found = {name: rebar.text(made[name]) for name in (*bound, *ambiguous)}
        self.assertEqual({name: (text.status, text.basis, text.bar_handle, text.reason) for name, text in found.items()}, {
            **{name: ("bound", "length_matches_value", made[f"{name}_short"], None) for name in bound},
            **{name: ("ambiguous", None, None, "several_bars_end_near_text") for name in ambiguous},
        })
        self.assertEqual([(item.offset_mm, item.bar_handle) for item in found["l_rival_short"].candidates], [
            (230.0, made["l_rival_short_short"]), (250.0, made["l_rival_short_long"]), (470.0, made["l_rival_short_rival"]),
        ])
        self.assertEqual([item.bar_handle for item in found["l_two"].candidates], [made["l_two_short"], made["l_two_below"]])

    def test_length_rule_and_end_tolerance(self) -> None:
        _, view, made = slab_view(drawing_id="LENGTH", rebar=False, extra=length_cases)
        rebar = bind_rebar(view, slab_faces(view, unit=UNIT))

        def outcome(name):
            text = rebar.text(made[name])
            return text.status, text.basis, text.bar_handle, text.reason

        self.assertEqual(outcome("l_match"), ("bound", "length_matches_value", made["l_match_short"], None))
        self.assertEqual([item.bar_handle for item in rebar.text(made["l_match"]).candidates], [made["l_match_short"], made["l_match_long"]])
        for name in ("l_short", "l_offmid", "l_longer", "l_taken", "l_twin_a", "l_twin_b", "l_rival"):
            with self.subTest(text=name):
                self.assertEqual(outcome(name), ("ambiguous", None, None, "several_bars_end_near_text"))
        self.assertEqual(outcome("l_owner"), ("bound", "single_candidate", made["l_taken_short"], None))
        self.assertEqual([item.offset_mm for item in rebar.text(made["l_rival"]).candidates], [250.0, 450.0])
        self.assertEqual(outcome("e_end_50"), ("bound", "single_candidate", made["e_end_50_bar"], None))
        self.assertEqual(rebar.text(made["e_end_50"]).candidates[0].end_distance_mm, 1050.0)
        far = rebar.text(made["e_end_200"])
        self.assertEqual((far.status, far.reason, far.flags), ("unbound", "no_bar_end_near_text", ("far_from_bar_end",)))
        self.assertEqual((far.nearby[0].bar_handle, far.nearby[0].failed), (made["e_end_200_bar"], "end_distance"))

    def test_text_must_run_parallel_to_its_bar(self) -> None:
        self.assertEqual(self.outcome("s_tilt3"), ("bound", "single_candidate", self.made["b_tilt3"], None, ()))
        for name, bar in (("s_cross", "b_cross"), ("s_tilt8", "b_tilt8")):
            with self.subTest(text=name):
                self.assertEqual(self.outcome(name), ("unbound", None, None, "no_bar_meets_conditions", ()))
                self.assertEqual([(item.bar_handle, item.failed) for item in self.text(name).nearby][:1], [(self.made[bar], "direction")])

    def test_one_bar_never_carries_two_specs(self) -> None:
        for name, other in (("s_one", "b_above"), ("s_two", "b_below")):
            with self.subTest(text=name):
                self.assertEqual(self.outcome(name), ("ambiguous", None, None, "bar_spec_conflict", ()))
                self.assertEqual(self.names(item.bar_handle for item in self.text(name).candidates), ["b_shared", other])

    def test_extensions_need_a_proven_unit(self) -> None:
        rebar = bind_rebar(self.view, None)
        self.assertEqual((rebar.status, rebar.reasons), ("bars_only", ("no_faces", "unit_unresolved")))
        self.assertEqual({rebar.text(self.made[name]).reason for name in ("e_own", "e_rival", "e_far")}, {"unit_unresolved"})


# --------------------------------------------------------------------------- marked slabs


class MarkedSlabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plan, cls.plan_made = raft_sheet(
            "FND01", "基础平面布置图", notes=("1.筏板混凝土等级C35,厚度为600mm", "2.基础,外墙(外围柱)等与土壤接触处混凝土抗渗等级P6"),
        )
        cls.rebar_plan, cls.rebar_made = raft_sheet("FND02", "筏板配筋图", dx=100.0, mark=False, notes=("1.筏板抗渗等级P8",))
        cls.units = units_for(cls.plan, cls.rebar_plan)
        cls.slabs = read_marked_slabs(cls.plan, related=(cls.rebar_plan,), units=cls.units)

    def test_one_raft_with_line_outline_and_leader(self) -> None:
        (slab,) = self.slabs
        self.assertEqual((slab.mark, slab.mark_key, slab.slab_kind, slab.outline_status), ("BPB01", "BPB01", "raft", "outline_found"))
        first = slab.occurrences[0]
        self.assertEqual((first.drawing_id, first.matched_by), ("FND01", "mark_leader"))
        self.assertEqual(set(first.outline_handles), set(self.plan_made["outline"]))
        self.assertEqual(first.leader_handle, self.plan_made["leader"])
        self.assertEqual(slab.size_mm, (13900.0, 7900.0))
        self.assertEqual((slab.grid.x, slab.grid.y), (("1", "3"), ("A", "B")))
        self.assertEqual(dict(slab.grid.overhang_mm), {"x_min": 950.0, "x_max": 950.0, "y_min": 1000.0, "y_max": 900.0})

    def test_values_with_corroboration_and_conflict(self) -> None:
        (slab,) = self.slabs
        notes = self.plan_made["notes"]
        self.assertEqual((slab.thickness.value, slab.thickness.status, slab.thickness.basis, slab.thickness.handles), (600.0, "corroborated", "mark_text", (self.plan_made["mark"],)))
        self.assertEqual([(item.raw, item.handles, item.agrees) for item in slab.thickness.corroboration], [("厚度为600mm", (notes[1],), True)])
        self.assertEqual((slab.bottom_elevation.value, slab.bottom_elevation.basis, slab.bottom_elevation.handles), (-3.1, "adjacent_text", (self.plan_made["bottom"],)))
        self.assertEqual((slab.top_elevation.value, slab.top_elevation.status), (-2.5, "derived"))
        self.assertEqual((slab.concrete.value, slab.concrete.basis, slab.concrete.raw, slab.concrete.handles), ("C35", "sheet_note_subject", "筏板混凝土等级C35", (notes[1],)))
        self.assertEqual(slab.impermeability.status, "conflict")
        self.assertEqual(
            {(item.drawing_id, item.value, item.handles) for item in slab.impermeability.conflicts},
            {("FND01", "P6", (notes[2],)), ("FND02", "P8", (self.rebar_made["notes"][1],))},
        )
        self.assertEqual(slab.confidence_class, "medium")

    def test_second_occurrence_by_axis_relative_position(self) -> None:
        (slab,) = self.slabs
        self.assertEqual(len(slab.occurrences), 2)
        second = slab.occurrences[1]
        self.assertEqual((second.drawing_id, second.matched_by), ("FND02", "same_axis_relative_outline"))
        self.assertEqual(set(second.outline_handles), set(self.rebar_made["outline"]))
        self.assertNotIn(self.rebar_made["distractor"], second.outline_handles)
        self.assertEqual({(item.drawing_id, item.value) for item in slab.rebar_texts}, {("FND02", "φ18@100"), ("FND02", "φ20@100")})
        self.assertEqual({item.value for item in slab.rebar_labels}, {"板顶筋", "板底通长筋"})

    def test_a_detail_of_something_else_keeps_its_own_text(self) -> None:
        """A free grade text in a detail whose title names something else (a sump) is that
        detail's; in a detail whose title names the raft it still speaks for the raft."""

        def detail(title: str):
            def draw(rows: Rows, xs, ys) -> dict:
                rows.rect(700.0, 500.0, 780.0, 560.0)
                rows.text(title, 710.0, 480.0, 8.0)
                rows.polyline([(708.0, 476.0), (770.0, 476.0)], "图名底线")
                return {"detail_text": rows.text("混凝土C35,抗渗等级P8", 705.0, 530.0, 3.0, "SM")}

            return draw

        notes = ("1.筏板混凝土等级C35,厚度为600mm", "2.基础,外墙(外围柱)等与土壤接触处混凝土抗渗等级P6")
        for name, title, foreign in (("SUMPDTL", "集水坑大样", True), ("RAFTDTL", "筏板变截面大样", False)):
            with self.subTest(title=title):
                sheet, made = raft_sheet(name, "基础平面布置图", notes=notes, extra=detail(title))
                self.assertIn(title, {view.title.text for view in split_subviews(sheet) if view.title})
                (slab,) = read_marked_slabs(sheet, units=units_for(sheet))
                if foreign:
                    self.assertEqual((slab.impermeability.status, slab.impermeability.handles), ("stated", (made["notes"][2],)))
                    self.assertNotIn(made["detail_text"], slab.handles)
                else:
                    self.assertEqual(slab.impermeability.status, "conflict")
                    self.assertIn(made["detail_text"], slab.handles)

    def test_features_drawn_in_the_raft(self) -> None:
        """A pit label with a shelf-and-drop leader, a foundation beam label beside its two
        lines (300 mm apart, on axis 2), a strip label without leader; a note-like text, a
        pit outside the raft and a beam label without lines are not placed on lines."""

        def features(rows: Rows, xs, ys) -> dict:
            made = {"pit": rows.text("600x600x500(h)集水坑", 280.0, 352.0, 2.5, "SM")}
            made["shelf"] = rows.line(279.0, 351.5, 300.0, 351.5)
            made["drop"] = rows.line(300.0, 351.5, 300.0, 345.0)
            made["beam"] = rows.text("JL1(1)300x800", 255.0, 315.0, 2.5, "BASE-JCL-BH", rotation=90.0)
            made["beam_lines"] = (rows.line(258.5, 295.0, 258.5, 365.0, "BASE-DJL"), rows.line(261.5, 295.0, 261.5, 365.0, "BASE-DJL"))
            made["strip"] = rows.text("后浇带", 300.0, 310.0, 2.5, "SM")
            made["lone_beam"] = rows.text("JCL2(2)250x500", 300.0, 330.0, 2.5, "BASE-JCL-BH")
            rows.text("集水坑做法见图集", 210.0, 310.0, 2.5, "SM")
            rows.text("600x600x500(h)集水坑", 400.0, 352.0, 2.5, "SM")
            return made

        sheet, made = raft_sheet("FEAT1", "基础平面布置图", extra=features)
        (slab,) = read_marked_slabs(sheet, units=units_for(sheet))
        found = {item.handle: item for item in slab.features}
        self.assertEqual(set(found), {made["pit"], made["beam"], made["strip"], made["lone_beam"]})
        pit = found[made["pit"]]
        self.assertEqual((pit.kind, pit.name, pit.dims_mm, pit.depth_mm), ("pit", "集水坑", (600, 600, 500), 500))
        self.assertEqual((pit.anchor, pit.anchor_basis, pit.leader_handles), ((300.0, 345.0), "leader_end", (made["shelf"], made["drop"])))
        self.assertEqual((pit.bay, pit.offset_mm), ((("2", "3"), ("A", "B")), (4000.0, 4500.0)))
        beam = found[made["beam"]]
        self.assertEqual((beam.kind, beam.name, beam.dims_mm, beam.spans), ("foundation_beam", "JL1", (300, 800), 1))
        self.assertEqual((beam.anchor_basis, beam.axis, beam.axis_range), ("beam_lines", "2", ("A", "B")))
        self.assertEqual(set(beam.line_handles), set(made["beam_lines"]))
        lone = found[made["lone_beam"]]
        self.assertEqual((lone.name, lone.anchor_basis, lone.axis, lone.axis_range, lone.line_handles), ("JCL2", "label", None, None, ()))
        strip = found[made["strip"]]
        self.assertEqual((strip.kind, strip.anchor_basis, strip.bay), ("post_cast_strip", "label", (("2", "3"), ("A", "B"))))
        self.assertEqual((slab.thickness.value, slab.size_mm), (600.0, (13900.0, 7900.0)))

    def test_rebar_roles_from_labels_and_bar_lines(self) -> None:
        """A label written just before its spec on the same line gives face and continuity; the
        bar line the spec is written on gives direction and ends. A spec with neither stays open."""

        def rebar(rows: Rows, xs, ys) -> dict:
            made = {"bar_x": rows.line(195.0, 310.0, 325.0, 310.0, "1305")}
            made["label_x"] = rows.text("板底通长筋", 230.0, 311.0, 3.5, "SM")
            made["spec_x"] = rows.text("%%13214@150", 249.0, 311.0, 2.5, "楼板负筋文字")
            made["bar_y"] = rows.line(300.0, 302.0, 300.0, 358.0, "1305")
            made["label_y"] = rows.text("板顶附加筋", 298.0, 310.0, 3.5, "SM", rotation=90.0)
            made["spec_y"] = rows.text("%%13218@100", 298.0, 329.0, 2.5, "楼板负筋文字", rotation=90.0)
            made["lone"] = rows.text("%%13220@100", 210.0, 350.0, 2.5, "楼板负筋文字")
            return made

        sheet, made = raft_sheet("ROLES1", "基础平面布置图", extra=rebar)
        (slab,) = read_marked_slabs(sheet, units=units_for(sheet))
        roles = {item.spec_handle: item for item in slab.rebar_roles}
        self.assertEqual(set(roles), {made["spec_x"], made["spec_y"], made["lone"]})
        across = roles[made["spec_x"]]
        self.assertEqual((across.label_handle, across.face, across.continuity), (made["label_x"], "bottom", "through"))
        self.assertEqual((across.direction, across.bar_handle, across.ends, across.length_mm),
                         ("X", made["bar_x"], (("1", -500.0), ("3", 500.0)), 13000.0))
        along = roles[made["spec_y"]]
        self.assertEqual((along.label_handle, along.face, along.continuity), (made["label_y"], "top", "additional"))
        self.assertEqual((along.direction, along.bar_handle, along.ends), ("Y", made["bar_y"], (("A", 200.0), ("B", -200.0))))
        lone = roles[made["lone"]]
        self.assertEqual((lone.label, lone.face, lone.continuity, lone.direction, lone.ends), (None, None, None, None, None))

    def test_sheets_without_marks(self) -> None:
        self.assertEqual(read_marked_slabs(self.rebar_plan, related=(self.plan,), units=self.units), ())
        sheet, _, _ = slab_view(drawing_id="NOMARK")
        self.assertEqual(read_marked_slabs(sheet, units=units_for(sheet)), ())

    def test_handles_are_per_drawing(self) -> None:
        (slab,) = self.slabs
        own = {*self.plan_made["outline"], self.plan_made["mark"], self.plan_made["leader"], self.plan_made["bottom"], *self.plan_made["notes"][1:]}
        self.assertEqual(set(slab.handles), own)
        self.assertEqual(slab.handles, slab.handles_by_drawing["FND01"])
        self.assertEqual(set(slab.handles_by_drawing["FND02"]), {*self.rebar_made["outline"], self.rebar_made["notes"][1]})
        self.assertEqual({ref.drawing_id for ref in slab.refs}, {"FND01", "FND02"})
        self.assertEqual({ref.drawing_id for ref in slab.occurrences[1].refs}, {"FND02"})
        conflict = slab.impermeability
        self.assertEqual((conflict.drawing_id, conflict.handles), ("FND01", (self.plan_made["notes"][2],)))
        self.assertEqual(set(conflict.refs), {HandleRef("FND01", self.plan_made["notes"][2]), HandleRef("FND02", self.rebar_made["notes"][1])})

    def test_same_place_needs_the_same_axes_and_size(self) -> None:
        """Each distractor differs from the raft in one respect only: its outline 2 m taller
        on the same axes, or the identical outline on axes labelled 4–6 / C–D."""

        taller, _ = raft_sheet("FND03", "筏板配筋图", dx=100.0, mark=False, grow=(0.0, 0.0, 0.0, 20.0))
        relabelled, _ = raft_sheet("FND04", "筏板配筋图", dx=100.0, mark=False, x_labels="456", y_labels="CD")
        (slab,) = read_marked_slabs(self.plan, related=(taller, relabelled), units=units_for(self.plan, taller, relabelled))
        self.assertEqual([item.drawing_id for item in slab.occurrences], ["FND01"])
        self.assertEqual((slab.thickness.status, slab.impermeability.status), ("corroborated", "stated"))
        same, _ = raft_sheet("FND05", "筏板配筋图", dx=100.4, mark=False)
        (slab,) = read_marked_slabs(self.plan, related=(same,), units=units_for(self.plan, same))
        self.assertEqual([(item.drawing_id, item.matched_by) for item in slab.occurrences], [("FND01", "mark_leader"), ("FND05", "same_axis_relative_outline")])

    def test_outline_drawn_twice_counts_once(self) -> None:
        def twin(rows: Rows, xs, ys) -> dict:
            return {"twin": rows.rect(xs[0] - 9.5, ys[0] - 10.0, xs[-1] + 9.5, ys[-1] + 9.0, "BASE-FB")}

        plan, made = raft_sheet("TWIN1", "基础平面布置图", extra=twin)
        other, other_made = raft_sheet("TWIN2", "筏板配筋图", dx=100.0, mark=False, extra=twin)
        (slab,) = read_marked_slabs(plan, related=(other,), units=units_for(plan, other))
        first, second = slab.occurrences
        self.assertEqual(set(first.outline_handles), {made["twin"], *made["outline"]})
        self.assertEqual((second.drawing_id, set(second.outline_handles)), ("TWIN2", {other_made["twin"], *other_made["outline"]}))
        self.assertEqual(slab.warnings, ())

    def test_outline_with_another_mark_is_not_an_occurrence(self) -> None:
        other, _ = raft_sheet("OTHER", "筏板配筋图", dx=100.0, mark_text="BPB02 h=500")
        (slab,) = read_marked_slabs(self.plan, related=(other,), units=units_for(self.plan, other))
        self.assertEqual([item.drawing_id for item in slab.occurrences], ["FND01"])
        (own,) = read_marked_slabs(other, related=(self.plan,), units=units_for(self.plan, other))
        self.assertEqual((own.mark_key, [item.drawing_id for item in own.occurrences]), ("BPB02", ["OTHER"]))

    def test_pit_at_the_leader_end_is_not_the_outline(self) -> None:
        def pit(rows: Rows, xs, ys) -> dict:
            return {"pit": rows.rect(xs[0] + 46, 318.0, xs[0] + 54, 326.0, "BASE-FB")}

        plan, made = raft_sheet("PIT", "基础平面布置图", extra=pit)
        (slab,) = read_marked_slabs(plan, units=units_for(plan))
        self.assertEqual((slab.outline_status, set(slab.occurrences[0].outline_handles)), ("outline_found", set(made["outline"])))
        self.assertEqual(slab.size_mm, (13900.0, 7900.0))

    def test_dimension_line_is_not_a_leader(self) -> None:
        def dim_line(rows: Rows, xs, ys) -> dict:
            return {"dim": rows.line(150.0, 397.0, 230.0, 330.0, "DIM")}

        def table_text_line(rows: Rows, xs, ys) -> dict:
            return {"dim": rows.line(150.0, 397.0, 230.0, 330.0, "TAB-TEXT")}

        def plain_line(rows: Rows, xs, ys) -> dict:
            return {"dim": rows.line(150.0, 397.0, 230.0, 330.0, "MISC")}

        for name, extra, role in (("DIMLINE", dim_line, "dimension"), ("TABLINE", table_text_line, "table_text"), ("PLAINLINE", plain_line, None)):
            with self.subTest(line=name):
                plan, made = raft_sheet(name, "基础平面布置图", leader=False, mark_at=(150.0, 400.0), extra=extra)
                self.assertEqual(plan.entity(made["dim"]).role, role)
                (slab,) = read_marked_slabs(plan, units=units_for(plan))
                self.assertEqual((slab.outline_status, slab.occurrences, slab.warnings), ("outline_unresolved", (), ("outline_unresolved",)))
                self.assertNotIn(made["dim"], slab.handles)

    def test_line_on_the_marks_own_plain_layer_is_a_leader(self) -> None:
        def own_line(rows: Rows, xs, ys) -> dict:
            return {"line": rows.line(150.0, 397.0, 230.0, 330.0, "MISC")}

        plan, made = raft_sheet("OWNLAYER", "基础平面布置图", leader=False, mark_at=(150.0, 400.0), mark_layer="MISC", extra=own_line)
        self.assertEqual((plan.entity(made["mark"]).role, plan.entity(made["line"]).role), (None, None))
        (slab,) = read_marked_slabs(plan, units=units_for(plan))
        (occurrence,) = slab.occurrences
        self.assertEqual((slab.outline_status, occurrence.matched_by, occurrence.leader_handle), ("outline_found", "mark_leader", made["line"]))

    def test_slab_inside_a_slab_and_ambiguous_nesting(self) -> None:
        def inner(rows: Rows, xs, ys) -> dict:
            return {
                "inner": rows.rect(xs[0] + 80, 310.0, xs[0] + 110, 340.0, "BASE-FB"),
                "mark2": rows.text("BPB02 h=500", xs[0] + 95, 345.0, 3.5, "BASE-FB-JZ", centred=True),
                "leader2": rows.polyline([(xs[0] + 95, 343.0), (xs[0] + 95, 330.0)], "BASE-FB-JZ"),
            }

        plan, made = raft_sheet("NEST", "基础平面布置图", extra=inner)
        slabs = {slab.mark_key: slab for slab in read_marked_slabs(plan, units=units_for(plan))}
        self.assertEqual(set(slabs["BPB01"].occurrences[0].outline_handles), set(made["outline"]))
        self.assertEqual((slabs["BPB02"].outline_status, slabs["BPB02"].occurrences[0].outline_handles), ("outline_found", (made["inner"],)))
        self.assertEqual(slabs["BPB02"].size_mm, (3000.0, 3000.0))

        def around_mark(rows: Rows, xs, ys) -> dict:
            return {"inner": rows.rect(xs[0] + 30, 330.0, xs[0] + 50, 350.0, "BASE-FB")}

        plan, _ = raft_sheet("NEST2", "基础平面布置图", leader=False, extra=around_mark)
        (slab,) = read_marked_slabs(plan, units=units_for(plan))
        self.assertEqual((slab.outline_status, slab.occurrences, slab.warnings), ("outline_ambiguous", (), ("outline_ambiguous:2_regions",)))
        self.assertEqual((slab.thickness.value, slab.bottom_elevation.value), (600.0, -3.1))


class RecordTests(unittest.TestCase):
    def test_records_pickle_copy_and_convert(self) -> None:
        sheet, view, _ = slab_view(drawing_id="RECORDS")
        reading = read_slab_view(view, unit=UNIT)
        plan, _ = raft_sheet("RECORDSF", "基础平面布置图")
        (marked,) = read_marked_slabs(plan, units=units_for(plan))
        records = {
            "view_reading": reading, "sheet_reading": read_slab_sheet(sheet, units=units_for(sheet)), "faces": reading.faces,
            "rebar": reading.rebar, "field": reading.field, "coverage": reading.coverage, "marked": marked,
        }
        for name, record in records.items():
            with self.subTest(record=name):
                self.assertIsInstance(dataclasses.asdict(record), dict)
                self.assertEqual(pickle.loads(pickle.dumps(record)), record)
                self.assertEqual(copy.deepcopy(record), record)
                self.assertIsInstance(json.loads(json.dumps(record.to_dict(), ensure_ascii=False)), dict)
        self.assertNotIn("locator", reading.faces.to_dict())
        self.assertIs(copy.deepcopy(reading).view, view)
        self.assertIsNone(pickle.loads(pickle.dumps(reading)).view)
        self.assertEqual((reading.status, reading.reasons), (reading.faces.status, reading.faces.reasons))
        for mapping in (reading.faces.counts, reading.rebar.counts, marked.grid.overhang_mm, marked.handles_by_drawing):
            with self.assertRaises(TypeError):
                mapping["x"] = 1


# --------------------------------------------------------------------------- real drawings


MAIN_PLANS = ("42685", "170A6", "239FD", "23D5E", "240BF", "24420", "24781")
MULTI_VIEW = ("25A49", "25D9A", "6D11D")
FOUNDATION = ("6DC25", "6D8D4")


@unittest.skipUnless((REAL_SHEETS / "170A6" / "entities.jsonl").is_file(), "official structure outputs are not present")
class RealSlabDrawingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        start = time.perf_counter()
        port = CompilerSheetEntityPort(REAL_OUTPUTS)
        ids = (*MAIN_PLANS, *MULTI_VIEW, *FOUNDATION)
        cls.sheets = {drawing_id: load_sheet(port, drawing_id) for drawing_id in ids}
        views = [view for sheet in cls.sheets.values() for view in split_subviews(sheet) if view.kind == "plan"]
        cls.units = project_unit_factors(views)
        cls.seconds: dict[str, float] = {}
        cls.readings = {}
        for drawing_id in ids:
            related = [cls.sheets[other] for other in FOUNDATION if other != drawing_id] if drawing_id in FOUNDATION else []
            tick = time.perf_counter()
            cls.readings[drawing_id] = read_slab_sheet(cls.sheets[drawing_id], units=cls.units, related=related)
            cls.seconds[drawing_id] = time.perf_counter() - tick
        cls.total_seconds = time.perf_counter() - start

    def view(self, drawing_id: str, key: str | None = None):
        views = self.readings[drawing_id].views
        return views[0] if key is None else next(item for item in views if item.coverage.view_key == key)

    def panel_with_text(self, reading, handle):
        owners = [panel for panel in reading.faces.panels if any(text.handle == handle for text in panel.local_texts)]
        self.assertEqual(len(owners), 1, handle)
        return owners[0]

    def test_gs1_16_field_and_panels(self) -> None:
        """Design §2.4 counts 24 panels (15 / 9). The 25th is the 780 x 2350 mm cell under
        HOLE ``A88F5``, which a 2A/P <= 650 mm strip rule (586 mm here) throws away. The
        26th is the 980 x 650 mm cell between the core beams: inside the 650 ± 50 mm band,
        so kept as ``unresolved`` (``near_strip_width``) instead of dropped as a beam."""

        reading = self.view("170A6")
        top, thickness = reading.field.default_top_elevation, reading.field.default_thickness
        self.assertEqual((top.value, top.handles, thickness.value, thickness.handles), (4.15, ("236AE",), 120.0, ("236AE",)))
        self.assertEqual(dict(reading.faces.counts), {"slab": 15, "void": 10, "unresolved": 1})
        narrow = reading.faces.panel("g:9-10/B-C#5")
        self.assertEqual((narrow.classification.value, narrow.classification.cue_handles, narrow.geometry.size_mm), ("void", ("A88F5",), (780.0, 2350.0)))
        band = reading.faces.panel("g:9-10/B-C#3")
        self.assertEqual((band.classification.value, band.classification.reason, band.geometry.size_mm), ("unresolved", "near_strip_width", (980.0, 650.0)))
        self.assertEqual((band.thickness.value, band.thickness.reason, band.thickness.candidate.value), (None, "classification_unresolved", 120.0))
        self.assertEqual((band.top_elevation.value, band.top_elevation.basis, band.top_elevation.candidate.value), (None, "missing", 4.15))

    def test_match_panels_follows_a_revised_16_bay(self) -> None:
        """16/33 bay 9-10/B-C revised by hand: the 980 x 650 mm cell #3 is gone and slab #4
        grows 100 mm to the left, so #4 and #5 are renumbered #3 and #4. The new #3 is the
        widened slab, not the cell."""

        faces = self.view("170A6").faces
        bay, mpu = "g:9-10/B-C#", faces.unit.mm_per_unit
        revised = []
        for panel in faces.panels:
            number = int(panel.key[len(bay):]) if panel.key.startswith(bay) else 0
            if number == 3:
                continue
            if number > 3:
                panel = dataclasses.replace(panel, key=f"{bay}{number - 1}")
            if number == 4:
                left, step = panel.geometry.bbox[0], 100.0 / mpu
                outline = tuple((x - step if x == left else x, y) for x, y in panel.geometry.outline)
                geometry = dataclasses.replace(panel.geometry, bbox=(left - step, *panel.geometry.bbox[1:]), outline=outline)
                relative = panel.grid_relative_mm
                panel = dataclasses.replace(panel, geometry=geometry, grid_relative_mm=(relative[0] - 100.0, *relative[1:]))
            revised.append(panel)
        found = {item.old_key: item for item in match_panels(faces, revised)}
        cell, slab, void = found[bay + "3"], found[bay + "4"], found[bay + "5"]
        self.assertEqual((cell.new_key, cell.status, cell.overlaps), (None, "removed", ((bay + "3", 0.102),)))
        self.assertEqual((slab.new_key, slab.status, slab.edge_offsets_mm, slab.offset_mm), (bay + "3", "reshaped", (-100.0, 0.0, 0.0, 0.0), 100.0))
        self.assertEqual((slab.iou, slab.old_share, slab.new_share), (0.9738, 1.0, 0.9738))
        self.assertEqual((void.new_key, void.status, void.iou), (bay + "4", "rekeyed", 1.0))
        rest = [item for key, item in found.items() if key not in (bay + "3", bay + "4", bay + "5")]
        self.assertEqual({(item.status, item.old_key == item.new_key) for item in rest}, {("same", True)})
        self.assertEqual((len(rest), len(found), len(match_panels(faces, revised))), (23, 26, 26))

    def edited_19(self):
        """19/33, its axis 1, and a reading of it with other axes (faces unchanged)."""

        reading = self.view("239FD")
        axis_1 = next(axis for axis in reading.view.axes if axis.orientation == "vertical" and axis.label == "1")

        def reread(axes):
            return slab_faces(dataclasses.replace(reading.view, axes=tuple(axes)), field=reading.faces.field, unit=reading.faces.unit)

        return reading, axis_1, reread

    def test_match_panels_aligns_19_when_an_outer_axis_changes(self) -> None:
        """19/33 read again with only its axes edited. Compared in each reading's own frame,
        deleting axis 1 would continue 126 panels in the neighbouring bay (all ``reshaped``)
        and an axis 0 one bay (10100 mm) left of axis 1 would continue 209 (160 ``rekeyed``).
        Aligned on a shared axis no pair joins two different panels: with axis 1 deleted the
        26 panels of bay 1–2 are ``other_bay`` (``overlaps`` names the panel each became),
        every other panel is ``same``; with an axis 0 added, 10100 or 1234 mm away, all are."""

        reading, axis_1, reread = self.edited_19()
        faces, mpu = reading.faces, float(reading.faces.unit.mm_per_unit)
        deleted = reread(axis for axis in reading.view.axes if axis is not axis_1)
        trap = misplaced(match_panels(frameless(faces), frameless(deleted)), faces, deleted)
        self.assertEqual(Counter(status for _, _, status, _ in trap), {"reshaped": 126})
        found = match_panels(faces, deleted)
        self.assertEqual({item.frame for item in found}, {MatchFrame("aligned", None, "g", "g", ("1", "A"), ("2", "A"), ("2", "A"), (-8320.0, 0.0))})
        self.assertEqual(misplaced(found, faces, deleted), [])
        self.assertEqual(Counter((item.status, item.reason) for item in found), {("same", None): 257, ("removed", "other_bay"): 26, ("added", "other_bay"): 26})
        olds, news = {panel.key: panel for panel in faces.panels}, {panel.key: panel for panel in deleted.panels}
        for item in found:
            if item.status == "removed":
                (key, share), *_ = item.overlaps
                self.assertEqual((item.old_key[:6], key[:4], share, news[key].geometry.bbox), ("g:1-2/", "g:_-", 1.0, olds[item.old_key].geometry.bbox))
        for mm, rekeyed, wrong in ((10100.0, 160, 209), (1234.0, 0, 0)):
            with self.subTest(mm=mm):
                added = reread((*reading.view.axes, dataclasses.replace(axis_1, label="0", coord=axis_1.coord - mm / mpu, line_handles=(), label_handles=(), bubble_handles=())))
                trap = misplaced(match_panels(frameless(faces), frameless(added)), faces, added)
                self.assertEqual((len(trap), sum(1 for _, _, status, _ in trap if status == "rekeyed")), (wrong, rekeyed))
                found = match_panels(faces, added)
                self.assertEqual({item.frame for item in found}, {MatchFrame("aligned", None, "g", "g", ("1", "A"), ("0", "A"), ("1", "A"), (mm, 0.0))})
                self.assertEqual([(item.old_key, item.new_key, item.status) for item in found], [(panel.key, panel.key, "same") for panel in faces.panels])

    def test_match_panels_refuses_19_without_a_common_frame(self) -> None:
        """19/33 without axis labels (keys ``u:``) is ``same`` against itself. One more line
        10100 mm left of the lowest would continue 209 panels in another bay when compared
        as given; the line spacings differ, so nothing pairs. ``g`` against ``u`` keys never
        pair either."""

        reading, axis_1, reread = self.edited_19()
        unlabelled = [dataclasses.replace(axis, label=None) for axis in reading.view.axes]
        u = reread(unlabelled)
        self.assertEqual({item.status for item in match_panels(u, u)}, {"same"})
        extra = dataclasses.replace(axis_1, label=None, coord=axis_1.coord - 10100.0 / float(u.unit.mm_per_unit), line_handles=(), label_handles=(), bubble_handles=())
        more = reread((*unlabelled, extra))
        self.assertEqual(len(misplaced(match_panels(frameless(u), frameless(more)), u, more)), 209)
        for old, new, reason in ((u, more, "axis_spacing_differs"), (reading.faces, u, "scheme_differs")):
            with self.subTest(reason=reason):
                found = match_panels(old, new)
                self.assertEqual({(item.frame.status, item.frame.reason) for item in found}, {("mismatch", reason)})
                self.assertEqual(Counter((item.status, item.reason, item.overlaps) for item in found), {
                    ("removed", "frame_mismatch", ()): len(old.panels), ("added", "frame_mismatch", ()): len(new.panels),
                })

    def test_gs2_16_hall_is_void(self) -> None:
        reading = self.view("170A6")
        hall = reading.faces.panel_at(((39467.2 + 40255.0) / 2, (144824.1 + 145382.9) / 2))
        self.assertEqual(tuple(round(value, 1) for value in hall.geometry.bbox), (39467.2, 144824.1, 40255.0, 145382.9))
        self.assertEqual(hall.classification.value, "void")
        cues = {item.cue: item.handles for item in hall.classification.evidence if item.cue == "h_zero"}
        self.assertEqual(cues, {"h_zero": ("577",)})
        self.assertIn("hole_symbol", hall.classification.cues)
        self.assertAlmostEqual(hall.geometry.area_m2, 4277.1, places=1)

    def test_gs3_16_shafts_and_stairs_are_void(self) -> None:
        reading, sheet = self.view("170A6"), self.sheets["170A6"]
        for handle in ("26467", "2654F", "26550", "26551", "26469", "26468", "2646A", "2646B"):
            with self.subTest(handle=handle):
                panel = reading.faces.panel_at(sheet.entity(handle).center)
                self.assertEqual(panel.classification.value, "void")
                self.assertTrue({"shaft_label", "stair"} & set(panel.classification.void_reasons))

    def test_gs4_19_field(self) -> None:
        field = self.view("239FD").field
        self.assertEqual((field.default_thickness.value, field.default_thickness.handles), (140.0, ("247C1",)))
        self.assertEqual((field.default_top_elevation.value, field.default_top_elevation.handles), (7.75, ("247C1",)))
        (exception,) = field.exceptions
        self.assertEqual((exception.scope_texts, exception.value, exception.binding, exception.handles), (("卫生间",), 7.7, "scope_unlocated", ("247C1",)))

    def test_gs5_19_h120(self) -> None:
        reading = self.view("239FD")
        for handle in ("6B9D", "6BB1", "38E14", "38E0A", "6BCD", "6BD1", "38E0F"):
            with self.subTest(handle=handle):
                panel = self.panel_with_text(reading, handle)
                self.assertEqual((panel.classification.value, panel.thickness.value, panel.thickness.basis), ("slab", 120.0, "local_text"))
                self.assertEqual(panel.thickness.handles, (handle,))
        self.assertEqual(reading.faces.unattached_h_texts, ())

    def test_gs6_27_h140_and_sloped_elevation(self) -> None:
        reading = self.view("24781")
        for handle in ("3B4D6", "3B4DB", "3B4E0", "3B4E5", "3B4EA", "3B4EF"):
            with self.subTest(handle=handle):
                panel = self.panel_with_text(reading, handle)
                self.assertEqual((panel.thickness.value, panel.thickness.basis, panel.thickness.handles), (140.0, "local_text", (handle,)))
                top = panel.top_elevation
                self.assertEqual((top.value, top.low, top.high, top.elevation_kind, top.handles), (None, 22.5, 23.0, "structural_slope", ("24862",)))
                self.assertEqual([item.handles for item in top.pending], [("24866",)])

    def test_gs7_14(self) -> None:
        reading = self.view("42685")
        field = reading.field
        self.assertEqual((field.default_thickness.value, field.default_top_elevation.value, field.default_thickness.handles), (250.0, -0.05, ("447CE",)))
        self.assertEqual(dict(reading.faces.counts), {"slab": 40, "void": 40, "unresolved": 0})

    def test_gs8_bpb01(self) -> None:
        (slab,) = self.readings["6DC25"].marked
        self.assertEqual((slab.mark, slab.slab_kind, slab.drawing_id, slab.outline_status), ("BPB01", "raft", "6DC25", "outline_found"))
        self.assertEqual((slab.thickness.value, slab.thickness.handles, slab.thickness.status), (600.0, ("6EE95",), "corroborated"))
        self.assertEqual([(item.drawing_id, item.handles, item.raw) for item in slab.thickness.corroboration], [("6D8D4", ("6B8DC",), "厚度为600mm")])
        self.assertEqual((slab.bottom_elevation.value, slab.bottom_elevation.handles, slab.bottom_elevation.basis), (-3.1, ("80C08",), "adjacent_text"))
        self.assertEqual({handle for item in slab.bottom_elevation.corroboration for handle in item.handles}, {"80B5F", "6B8E5", "A8257"})
        self.assertEqual((slab.top_elevation.value, slab.top_elevation.status), (-2.5, "derived"))
        self.assertEqual((slab.concrete.value, slab.concrete.handles, slab.concrete.raw), ("C35", ("6B8DC",), "筏板混凝土等级C35"))
        # 6C5AF (P8) sits in the elevator-pit detail drawn on 06/33: that detail's, not the raft's
        self.assertEqual((slab.impermeability.value, slab.impermeability.status, slab.impermeability.handles), ("P6", "stated", ("6B8DE",)))
        self.assertEqual(slab.impermeability.conflicts, ())
        first, second = slab.occurrences
        self.assertEqual((first.drawing_id, set(first.outline_handles), first.leader_handle), ("6DC25", {"80B46", "80B47", "80B48", "80B49"}, "6EE94"))
        self.assertEqual((second.drawing_id, second.matched_by, set(second.outline_handles)), ("6D8D4", "same_axis_relative_outline", {"81432", "81433", "81434", "81435"}))
        self.assertEqual((slab.grid.x, slab.grid.y), (("3", "8"), ("C", "E")))
        self.assertEqual(dict(slab.grid.overhang_mm), {"x_min": 950.0, "x_max": 950.0, "y_min": 1000.0, "y_max": 900.0})
        self.assertEqual(slab.size_mm, (52400.0, 27900.0))
        self.assertEqual((len(slab.rebar_texts), len(slab.rebar_labels)), (40, 40))
        self.assertNotIn("6BFA1", slab.handles)
        self.assertEqual(self.readings["6D8D4"].marked, ())

    def test_gs8_bpb01_cites_handles_per_drawing(self) -> None:
        (slab,) = self.readings["6DC25"].marked
        self.assertEqual([(item.drawing_id, item.handles, item.raw) for item in slab.bottom_elevation.corroboration], [
            ("6DC25", ("80B5F",), "水池筏板基础的板底标高-3.100m"),
            ("6D8D4", ("6B8E5", "A8257"), "筏板配筋见平面图水池筏板基础的板底标高-3.100m"),
        ])
        self.assertEqual(slab.handles, ("6EE95", "80B46", "80B47", "80B48", "80B49", "6EE94", "80C08", "80B5F"))
        self.assertEqual(slab.handles, slab.handles_by_drawing["6DC25"])
        self.assertEqual(set(slab.handles_by_drawing["6D8D4"]), {"81432", "81433", "81434", "81435", "6B8DC", "6B8E5", "A8257", "6B8DE"})
        self.assertEqual({(ref.drawing_id, ref.handle) for ref in slab.refs},
                         {(drawing, handle) for drawing, handles in slab.handles_by_drawing.items() for handle in handles})
        self.assertEqual(slab.thickness.refs, (HandleRef("6DC25", "6EE95"), HandleRef("6D8D4", "6B8DC")))
        self.assertEqual((slab.top_elevation.drawing_id, slab.top_elevation.handles), ("6DC25", ("80C08", "6EE95")))
        self.assertEqual((slab.impermeability.drawing_id, slab.impermeability.handles), ("6D8D4", ("6B8DE",)))
        self.assertEqual([occurrence.refs[0] for occurrence in slab.occurrences], [HandleRef("6DC25", "80B46"), HandleRef("6D8D4", "81432")])
        self.assertEqual(slab.warnings, ())

    def test_section_9_2_panel_counts(self) -> None:
        """Measured per sheet (total, slab, void, unresolved). Design §2.4 has 992 = 900 / 89 / 3.
        +9 panels are ~780 mm wide core cells (see test_narrow_core_cells), the design's three
        no-cue cells carry HOLE outlines (see test_design_no_cue_cells_are_drawn_openings) and
        +3 are the 980 x 650 mm core cells of 16/21/25-33 kept as ``unresolved`` (650 ± 50 mm)."""

        expected = {
            "42685": (80, 40, 40, 0),
            "170A6": (26, 15, 10, 1),
            "239FD": (283, 273, 10, 0),
            "23D5E": (26, 15, 9, 2),
            "240BF": (283, 273, 10, 0),
            "24420": (28, 17, 10, 1),
            "24781": (278, 270, 8, 0),
        }
        measured = {}
        for drawing_id in MAIN_PLANS:
            counts = self.view(drawing_id).coverage.panel_counts
            measured[drawing_id] = (counts["total"], counts["slab"], counts["void"], counts["unresolved"])
        self.assertEqual(measured, expected)
        self.assertEqual(sum(item[0] for item in measured.values()), 1004)
        for drawing_id in ("170A6", "23D5E", "24420"):
            with self.subTest(drawing=drawing_id):
                band = self.view(drawing_id).faces.panel("g:9-10/B-C#3")
                self.assertEqual((band.classification.reason, band.geometry.size_mm), ("near_strip_width", (980.0, 650.0)))

    def test_narrow_core_cells(self) -> None:
        cells = {
            "170A6": {"g:9-10/B-C#5": ("void", {"A88F5"})},
            "239FD": {"g:9-10/B-C#7": ("void", {"3EEA", "3EEB"}), "g:9-10/B-C#8": ("slab", {"38E0F", "6653"})},
            "23D5E": {"g:9-10/B-C#5": ("unresolved", {"A8AB5", "81B4"})},
            "240BF": {"g:9-10/B-C#7": ("void", {"BC67", "BC68"}), "g:9-10/B-C#8": ("slab", {"E3B1"})},
            "24420": {"g:9-10/B-C#5": ("void", {"A8AC7"})},
            "24781": {"g:9-10/B-C#4": ("slab", {"15AA2"}), "g:9-10/B-C#6": ("void", {"134A5", "134A6"})},
        }
        for drawing_id, panels in cells.items():
            faces = self.view(drawing_id).faces
            for key, (value, handles) in panels.items():
                with self.subTest(drawing=drawing_id, key=key):
                    panel = faces.panel(key)
                    self.assertIsNotNone(panel)
                    self.assertEqual(panel.classification.value, value)
                    self.assertLessEqual(handles, set(panel.classification.cue_handles))
                    self.assertLess(panel.geometry.size_mm[0], 800.0)
        unresolved = self.view("23D5E").faces.panel("g:9-10/B-C#5").classification
        self.assertEqual(unresolved.reason, "conflicting_cues")

    def test_design_no_cue_cells_are_drawn_openings(self) -> None:
        for drawing_id, handles in (("239FD", {"3EE4", "3EE5"}), ("240BF", {"BC61", "BC62"}), ("24781", {"134A1", "134A2"})):
            with self.subTest(drawing=drawing_id):
                panel = self.view(drawing_id).faces.panel("g:1-2/E-F#1")
                self.assertEqual((panel.classification.value, panel.classification.void_reasons), ("void", ("hole_symbol",)))
                self.assertEqual(set(panel.classification.cue_handles), handles)
                self.assertEqual(panel.geometry.size_mm, (940.0, 3055.0))
        panel = self.view("239FD").faces.panel("g:1-2/E-F#1")
        self.assertEqual(tuple(round(value, 1) for value in panel.geometry.bbox), (40803.2, 145262.0, 40812.6, 145292.5))

    def test_section_2_4_defaults(self) -> None:
        expected = {
            "42685": ("447CE", 250.0, (-0.05, -0.05)),
            "170A6": ("236AE", 120.0, (4.15, 4.15)),
            "239FD": ("247C1", 140.0, (7.75, 7.75)),
            "23D5E": ("247EB", 120.0, (11.5, 11.5)),
            "240BF": ("24815", 120.0, (15.25, 15.25)),
            "24420": ("2483F", 120.0, (18.85, 18.85)),
            "24781": ("24862", 120.0, (22.5, 23.0)),
        }
        for drawing_id, (handle, thickness, top) in expected.items():
            with self.subTest(drawing=drawing_id):
                field = self.view(drawing_id).field
                self.assertEqual((field.default_thickness.handles, field.default_thickness.value), ((handle,), thickness))
                self.assertEqual((field.default_top_elevation.handles, field.default_top_elevation.low, field.default_top_elevation.high), ((handle,), *top))
                self.assertEqual(field.unparsed_clauses, ())
        room = self.view("240BF").field.exceptions
        self.assertEqual([(item.scope_texts, item.value, item.binding) for item in room], [(("卫生间",), 15.2, "scope_unlocated")])

    def test_multi_view_sheets(self) -> None:
        stair = self.view("25A49", "楼梯、电梯机房屋面现浇板配筋图")
        self.assertEqual(dict(stair.faces.counts), {"slab": 17, "void": 2, "unresolved": 1})
        tops = [panel.top_elevation for panel in stair.faces.panels if panel.classification.value == "slab"]
        applied = [top for top in tops if top.basis == "sheet_note_exception"]
        self.assertEqual({(top.value, top.handles[0]) for top in applied}, {(28.25, "3BD3C")})
        nine_ten = next(item for item in stair.field.exceptions if item.handles == ("3BD3C",))
        self.assertEqual((nine_ten.axis_range.labels, nine_ten.binding), (("9", "10"), "axis_range_located"))
        self.assertTrue(all(top.handles[1:] == nine_ten.axis_range.handles for top in applied))
        missing = [top for top in tops if top.basis == "missing"]
        self.assertEqual(len(applied) + len(missing), 17)
        top_bar_only = stair.faces.panel("g:9-10/B-F#1")
        self.assertEqual((top_bar_only.classification.value, top_bar_only.classification.reason), ("unresolved", "top_bar_only"))
        withheld = (top_bar_only.thickness, top_bar_only.top_elevation)
        self.assertEqual([(item.value, item.basis, item.reason) for item in withheld], [(None, "missing", "classification_unresolved")] * 2)
        self.assertEqual([(item.candidate.value, item.candidate.basis) for item in withheld], [(120.0, "sheet_note_default"), (28.25, "sheet_note_exception")])
        self.assertEqual(top_bar_only.top_elevation.candidates, ((28.25, "sheet_note_exception", top_bar_only.top_elevation.candidate.handles),))
        self.assertEqual({(item.reason, item.handles) for top in missing for item in top.pending}, {("not_structural_elevation", ("3B62C",))})
        self.assertIn("untitled_views:4", self.readings["25A49"].coverage.uncovered)
        roof = self.view("25D9A")
        self.assertEqual(dict(roof.faces.counts), {"slab": 10, "void": 0, "unresolved": 0})
        self.assertTrue(all(panel.top_elevation.basis == "missing" for panel in roof.faces.panels))
        corridor = self.readings["6D11D"].views
        self.assertEqual([(item.coverage.view_key, item.field.default_top_elevation.value, item.field.default_top_elevation.handles) for item in corridor],
                         [("标高7.650m处现浇板配筋图", 7.65, ("66F2F",)), ("标高15.150m处现浇板配筋图", 15.15, ("66F3A",))])
        for item in corridor:
            self.assertEqual(dict(item.faces.counts), {"slab": 4, "void": 1, "unresolved": 0})
            self.assertIn("axis_grid_unlabelled", item.faces.warnings)
            self.assertTrue(all(panel.key.startswith("u:") and panel.grid_bay is None for panel in item.faces.panels))

    def test_rebar_on_sparse_sheets_is_all_bound(self) -> None:
        for drawing_id in ("42685", "170A6", "23D5E", "24420"):
            with self.subTest(drawing=drawing_id):
                rebar = self.view(drawing_id).rebar
                specs = [text for text in rebar.texts if text.category == "spec"]
                self.assertTrue(specs)
                self.assertEqual({text.status for text in specs}, {"bound"})

    def test_bound_texts_meet_the_binding_conditions(self) -> None:
        for drawing_id in (*MAIN_PLANS, *MULTI_VIEW):
            for reading in self.readings[drawing_id].views:
                bars = {bar.handle: bar for bar in reading.rebar.bars}
                for text in reading.rebar.texts:
                    if text.status != "bound":
                        continue
                    with self.subTest(drawing=drawing_id, text=text.handle):
                        bar = bars[text.bar_handle]
                        self.assertEqual(bar.family, text.family)
                        (candidate,) = [item for item in text.candidates if item.bar_handle == bar.handle]
                        self.assertTrue(0.0 <= candidate.projection <= 1.0)
                        self.assertTrue(100.0 <= candidate.offset_mm <= 400.0)
                        self.assertLessEqual(abs((text.rotation_deg - bar.angle_deg + 90.0) % 180.0 - 90.0), 5.0)
                        self.assertEqual(text.flags, ())
                        if text.category == "extension":
                            height = float(reading.view.sheet.entity(text.handle).text.height or 0.0) or 3.0
                            self.assertGreaterEqual(candidate.offset_units, 0.5 * height)
                            self.assertLessEqual(candidate.end_distance_mm, float(text.value) + 100.0)

    def test_tie_breaks_never_give_a_bar_two_specs(self) -> None:
        for drawing_id in (*MAIN_PLANS, *MULTI_VIEW):
            for reading in self.readings[drawing_id].views:
                by_bar: dict[str, list] = {}
                for text in reading.rebar.texts:
                    if text.status == "bound" and text.category == "spec":
                        by_bar.setdefault(text.bar_handle, []).append(text)
                for bar, texts in by_bar.items():
                    if len({text.value for text in texts}) > 1:
                        with self.subTest(drawing=drawing_id, bar=bar):
                            self.assertEqual({text.basis for text in texts}, {"single_candidate"})

    def test_27_extensions_bind_to_the_bar_beside_their_digits(self) -> None:
        """Each of these ``1000`` texts has its own bar 230 mm away; a continuous bar runs
        through the digits (13.7–144 mm from the text centre, under half the 300 mm text
        height) and is not a candidate."""

        corrected = {
            "14416": "14411", "13F25": "13F20", "14610": "1460B", "1470D": "14708", "1480A": "14805", "14907": "14902",
            "14B01": "14AFC", "14BFE": "14BF9", "14DF8": "14DF3", "14EF5": "14EF0", "14FF2": "14FED", "150EF": "150EA",
            "151EC": "151E7", "152E9": "152E4", "153E6": "153E1", "154E3": "154DE", "157DA": "157D5", "13D18": "13D0F",
            "14319": "14314",
        }
        rebar = self.view("24781").rebar
        for handle, bar in corrected.items():
            with self.subTest(text=handle):
                text = rebar.text(handle)
                self.assertEqual((text.status, text.bar_handle, text.flags), ("bound", bar, ()))
                self.assertTrue(all(150.0 <= item.offset_mm <= 400.0 for item in text.candidates))
        doubtful = rebar.text("3B4F9")
        self.assertEqual((doubtful.status, doubtful.reason, doubtful.flags), ("unbound", "own_bar_through_text", ()))
        self.assertEqual([(item.bar_handle, item.failed) for item in doubtful.nearby][:2], [("3B4F4", "through_text"), ("13D0F", "offset")])

    def test_27_length_matches_value_settles_nine_texts(self) -> None:
        """Each ``1000`` text sits at the middle of a 1000 mm bar 230 mm away; the other listed
        bar is 56.4 m long and only ends near the text. ``3B96B`` (1100) lists a 37.8 m bar
        and a 2.2 m rival, neither as long as its value: it stays ambiguous."""

        rebar = self.view("24781").rebar
        lengths = {bar.handle: bar.length_mm for bar in rebar.bars}
        settled = {
            "13D2F": "13D2A", "13E28": "13E23", "1411F": "1411A", "1421C": "14217", "14513": "1450E",
            "14A04": "149FF", "14CFB": "14CF6", "155E0": "155DB", "156DD": "156D8",
        }
        for handle, bar in settled.items():
            with self.subTest(text=handle):
                text = rebar.text(handle)
                self.assertEqual((text.status, text.basis, text.bar_handle, text.reason, text.flags), ("bound", "length_matches_value", bar, None, ()))
                (chosen,) = [item for item in text.candidates if item.bar_handle == bar]
                (other,) = [item for item in text.candidates if item.bar_handle != bar]
                self.assertEqual((lengths[bar], chosen.projection, chosen.offset_mm), (1000.0, 0.5, 230.0))
                self.assertGreaterEqual(lengths[other.bar_handle], 3 * 1000.0)
                self.assertEqual([item.handle for item in rebar.texts if item.category == "extension" and item.bar_handle == bar], [handle])
        records = {record.panel_key: record for record in rebar.panels}
        listed = {item.text_handle for record in records.values() for item in record.extensions}
        self.assertLessEqual(set(settled), listed)
        negative = rebar.text("3B96B")
        self.assertEqual((negative.status, negative.reason), ("ambiguous", "several_bars_end_near_text"))
        self.assertEqual([(item.bar_handle, lengths[item.bar_handle]) for item in negative.candidates], [("3B969", 37767.1), ("13D0F", 2200.0)])

    def test_extension_far_from_every_bar_end_stays_unbound(self) -> None:
        texts = [text for text in self.view("42685").rebar.texts if text.category == "extension"]
        self.assertEqual(len(texts), 8)
        for text in texts:
            with self.subTest(text=text.handle):
                self.assertEqual((text.status, text.reason, text.flags), ("unbound", "no_bar_end_near_text", ("far_from_bar_end",)))
                self.assertEqual((text.nearby[0].bar_handle, text.nearby[0].failed), ("44806", "end_distance"))
        records = self.view("42685").rebar.panels
        self.assertFalse({text.handle for text in texts} & {item.text_handle for record in records for item in (*record.extensions, *record.flagged)})
        nineteen = self.view("239FD").rebar
        for handle, bar in (("3912D", "39127"), ("47C8", "38F38")):
            with self.subTest(text=handle):
                text = nineteen.text(handle)
                self.assertEqual((text.status, text.reason, text.flags), ("unbound", "own_bar_through_text", ()))
                self.assertEqual((text.nearby[0].bar_handle, text.nearby[0].failed), (bar, "through_text"))

    def test_rebar_status_and_basis_counts(self) -> None:
        for (drawing_id, view_key), (statuses, bases) in REBAR_COUNTS.items():
            with self.subTest(drawing=drawing_id, view=view_key):
                texts = self.view(drawing_id, view_key).rebar.texts
                measured_statuses: dict[str, int] = {}
                measured_bases: dict[str, int] = {}
                for text in texts:
                    measured_statuses[f"{text.category}/{text.status}"] = measured_statuses.get(f"{text.category}/{text.status}", 0) + 1
                    if text.status == "bound":
                        measured_bases[f"{text.category}/{text.basis}"] = measured_bases.get(f"{text.category}/{text.basis}", 0) + 1
                self.assertEqual((measured_statuses, measured_bases), (statuses, bases))

    def test_golden_rebar_outcomes(self) -> None:
        """Every text of 19/23/27/33-33: ``text>bar`` bound, ``text?bar,bar`` ambiguous (its
        candidates), ``text!`` unbound, ``text-`` not bindable."""

        for (drawing_id, view_key), golden in GOLDEN_REBAR.items():
            with self.subTest(drawing=drawing_id, view=view_key):
                expected = dict(_split_outcome(token) for token in golden.split())
                measured = {text.handle: _outcome_code(text) for text in self.view(drawing_id, view_key).rebar.texts}
                changed = {handle: (expected.get(handle), measured.get(handle)) for handle in expected.keys() | measured.keys()
                           if expected.get(handle) != measured.get(handle)}
                self.assertEqual(changed, {})

    def test_dense_sheets_ambiguity_below_nearest_only_baseline(self) -> None:
        for drawing_id in ("239FD", "240BF", "24781"):
            with self.subTest(drawing=drawing_id):
                rebar = self.view(drawing_id).rebar
                ambiguous = sum(1 for text in rebar.ambiguous if text.category == "spec")
                self.assertLess(ambiguous, rebar.nearest_baseline["nearest_ambiguous"])
                self.assertTrue(all(len(text.candidates) >= 2 for text in rebar.ambiguous))

    def test_coverage_names_what_is_not_read(self) -> None:
        coverage = self.view("170A6").coverage
        self.assertIn("cantilever_marks:YP1,YP2,YP3", coverage.uncovered)
        self.assertTrue(coverage.uncovered_handles)

    def test_reading_is_deterministic(self) -> None:
        reading = self.view("239FD")
        again = read_slab_view(reading.view, unit=self.units[("239FD", reading.view.key)])
        self.assertEqual(again.faces.panels, reading.faces.panels)
        self.assertEqual(again.rebar.texts, reading.rebar.texts)
        self.assertEqual(again.coverage, reading.coverage)

    def test_performance(self) -> None:
        self.assertLess(max(self.seconds.values()), 2.0, self.seconds)
        self.assertLess(self.total_seconds, 20.0)


_POINT_KEYS = frozenset({"start", "end", "center", "origin", "insertion", "def_pt", "xline1_pt", "xline2_pt"})
_POINTS_KEYS = frozenset({"points", "segment"})
_BOX_KEYS = frozenset({"bbox", "frame_bbox", "view_bbox"})


def _shifted(value, dx: float, dy: float):
    """A copy of a port row / index / context with every coordinate moved by (dx, dy)."""

    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _BOX_KEYS and isinstance(item, list) and len(item) == 4:
                out[key] = [item[0] + dx, item[1] + dy, item[2] + dx, item[3] + dy]
            elif key in _POINT_KEYS and isinstance(item, list) and len(item) >= 2 and not isinstance(item[0], list):
                out[key] = [item[0] + dx, item[1] + dy, *item[2:]]
            elif key in _POINTS_KEYS and isinstance(item, list):
                out[key] = [[point[0] + dx, point[1] + dy, *point[2:]] for point in item]
            elif key == "label_key" and isinstance(item, list) and len(item) >= 4:
                out[key] = [*item[:2], round(item[2] + dx, 2), round(item[3] + dy, 2), *item[4:]]
            else:
                out[key] = _shifted(item, dx, dy)
        return out
    if isinstance(value, list):
        return [_shifted(item, dx, dy) for item in value]
    return value


@unittest.skipUnless((REAL_SHEETS / "170A6" / "entities.jsonl").is_file(), "official structure outputs are not present")
class PanelKeyStabilityTest(unittest.TestCase):
    """The ten real slab sheets rebuilt from moved port rows (as ``load_sheet`` builds them):
    the origin moved, or every entity (with its nested parts) moved independently by a seeded
    random vector, by up to ±1 mm and ±0.2 mm (0.01 / 0.002 units at 1:100). Every view must
    keep the same panel keys with the same classes."""

    SHEETS = (*MAIN_PLANS, *MULTI_VIEW)
    SHIFTS = (
        ("origin +1/-1 mm", (0.01, -0.01), 0.0),
        ("origin -0.2/+0.2 mm", (-0.002, 0.002), 0.0),
        ("entity ±1 mm", (0.0, 0.0), 0.01),
        ("entity ±0.2 mm", (0.0, 0.0), 0.002),
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls.port = CompilerSheetEntityPort(REAL_OUTPUTS)
        cls.sheets = {drawing_id: load_sheet(cls.port, drawing_id) for drawing_id in cls.SHEETS}
        views = [view for sheet in cls.sheets.values() for view in split_subviews(sheet) if view.kind == "plan"]
        cls.units = project_unit_factors(views)

    def rebuilt(self, drawing_id: str, rows: list[dict], origin: tuple[float, float], noise: float):
        roles, source = layer_role_source()
        info = self.port.drawing_info(drawing_id) or {}
        moved = []
        for row in rows:
            ex = ey = 0.0
            if noise:
                owner = str(row.get("occurrence_id") or "").split("/")
                rng = random.Random(f"{drawing_id}:{owner[1] if len(owner) > 1 else row['handle']}")
                ex, ey = rng.uniform(-noise, noise), rng.uniform(-noise, noise)
            moved.append(_shifted(row, origin[0] + ex, origin[1] + ey))
        return build_sheet(
            drawing_id, moved,
            index=_shifted(self.port.sheet_index(drawing_id) or {}, *origin),
            formal_number=str(info.get("number") or ""), title=str(info.get("title") or ""), layer_roles=roles,
            context=_shifted(self.port.sheet_context(drawing_id) or {}, *origin),
            flags=() if source == LAYER_ROLES_DIALECT else (f"layer_roles_{source}",),
        )

    @staticmethod
    def panels(reading) -> dict[str, dict[str, str]]:
        return {view.coverage.view_key: {panel.key: panel.classification.value for panel in view.faces.panels} for view in reading.views}

    def test_keys_survive_origin_and_entity_noise(self) -> None:
        for drawing_id in self.SHEETS:
            rows = list(self.port.iter_entity_rows(drawing_id))
            before = self.panels(read_slab_sheet(self.sheets[drawing_id], units=self.units))
            self.assertTrue(all(before.values()), drawing_id)
            for name, origin, noise in self.SHIFTS:
                with self.subTest(drawing=drawing_id, shift=name):
                    after = self.panels(read_slab_sheet(self.rebuilt(drawing_id, rows, origin, noise), units=self.units))
                    self.assertEqual(after, before)

    def test_match_panels_sees_the_same_panels(self) -> None:
        drawing_id = "239FD"
        rows = list(self.port.iter_entity_rows(drawing_id))
        (before,) = read_slab_sheet(self.sheets[drawing_id], units=self.units).views
        (after,) = read_slab_sheet(self.rebuilt(drawing_id, rows, (0.0, 0.0), 0.01), units=self.units).views
        matches = match_panels(before.faces, after.faces)
        self.assertEqual({item.status for item in matches}, {"same"})
        self.assertEqual([(item.old_key, item.new_key) for item in matches], [(panel.key, panel.key) for panel in before.faces.panels])
        self.assertLessEqual(max(item.offset_mm for item in matches), 2.0)
        self.assertGreater(min(item.iou for item in matches), 0.98)

    def test_match_panels_follows_a_moved_sheet(self) -> None:
        """19/33 with the whole sheet moved (+123.456 / −789.012 mm, and +1 / −1 km): every
        panel is ``same``, in a frame aligned on axes 1 / A with no shift."""

        drawing_id = "239FD"
        rows = list(self.port.iter_entity_rows(drawing_id))
        (before,) = read_slab_sheet(self.sheets[drawing_id], units=self.units).views
        for origin in ((1.23456, -7.89012), (10000.0, -10000.0)):
            with self.subTest(origin=origin):
                (after,) = read_slab_sheet(self.rebuilt(drawing_id, rows, origin, 0.0), units=self.units).views
                matches = match_panels(before.faces, after.faces)
                self.assertEqual({item.frame for item in matches}, {MatchFrame("aligned", None, "g", "g", ("1", "A"), ("1", "A"), ("1", "A"), (0.0, 0.0))})
                self.assertEqual([(item.old_key, item.new_key, item.status) for item in matches], [(panel.key, panel.key, "same") for panel in before.faces.panels])


# --------------------------------------------------------------------------- golden rebar data


def _outcome_code(text) -> str:
    if text.status == "bound":
        return f">{text.bar_handle}"
    if text.status == "ambiguous":
        return "?" + ",".join(item.bar_handle for item in text.candidates)
    return "!" if text.status == "unbound" else "-"


def _split_outcome(token: str) -> tuple[str, str]:
    cut = min(index for index in (token.find(mark) for mark in ">?!-") if index >= 0)
    return token[:cut], token[cut:]


REBAR_COUNTS = {
    ("239FD", "primary"): (
        {"extension/bound": 90, "extension/unbound": 2, "legend/not_bindable": 2, "spec/ambiguous": 5, "spec/bound": 241, "spec/unbound": 1},
        {"extension/end_distance_consistent": 42, "extension/single_candidate": 48, "spec/nearest_with_margin": 1,
         "spec/other_candidates_labelled": 7, "spec/single_candidate": 233},
    ),
    ("240BF", "primary"): (
        {"extension/bound": 61, "extension/unbound": 3, "legend/not_bindable": 2, "spec/bound": 396, "spec/unbound": 2},
        {"extension/end_distance_consistent": 10, "extension/single_candidate": 51, "spec/other_candidates_labelled": 2,
         "spec/single_candidate": 394},
    ),
    ("24781", "primary"): (
        {"extension/ambiguous": 1, "extension/bound": 243, "extension/unbound": 7, "spec/ambiguous": 4, "spec/bound": 481, "spec/unbound": 4},
        {"extension/end_distance_consistent": 113, "extension/length_matches_value": 9, "extension/single_candidate": 121,
         "spec/nearest_with_margin": 7, "spec/other_candidates_labelled": 2, "spec/single_candidate": 472},
    ),
    ("6D11D", "标高7.650m处现浇板配筋图"): ({"spec/bound": 10}, {"spec/single_candidate": 10}),
    ("6D11D", "标高15.150m处现浇板配筋图"): ({"spec/bound": 10}, {"spec/single_candidate": 10}),
}

GOLDEN_REBAR = {
    ("239FD", "primary"): """
        247CD- 247CE- 38B60>38B77 38B66>4890 38B7D>62C4 38BE5>6764 38BE9>38BEE 38BF0>45F1 38BF5>44E5 38BF9>38BFE
        38BFF>38BFE 38C07>38C06 38C0C>6517 38C5B>64EA 38C5F>38C64 38C66>4778 38C6B>4593 38CB9>38CBE 38CC0>6618
        38CC4>38CC9 38CCA>4574 38CCF>38CD4 38D21?38D20,673C 38D26?38D25,673C 38D31>4555 38D35?4536,38D59
        38D3A>4517 38D3F?44FC,38E01 38D44>38D49 38D4A>641B 38D4E>65C3 38D54>38D59 38DF2>38DF7 38DFC>38E01
        38E02>38E07 38E19>38E1E 38E1F>46DB 38E24>62FA 38E2A>47B6 38E2F>61EA 38E33>38E38 38E3F! 38E93>6764
        38E97>38E9C 38E9D>47A8 38F39>38F38 38F3F>38F3E 38F45>38F44 38F4B>38F4A 38F51>38F50 38F57>38F56
        38F5D>38F5C 38F63>38F62 38F69>38F68 38F6F>38F6E 38F75>38F74 38F7B>38F7A 38F81>38F80 38F87>38F86
        38F8D>38F8C 38F93>38F92 38F99>38F98 38F9F>38F9E 38FA5>38FA4 38FAB>38FAA 38FB1>38FB0 38FB7>38FB6
        38FBD>38FBC 38FC3>38FC2 38FC9?38FC8,38FDA 38FCF>38FCE 38FD5>38FD4 38FDB>38FDA 390CD>390CC 390D2>390CC
        390D7>38E38 390DB>4509 390E1>4543 390E6>4470 390EB>4455 390F0>4524 390F5>4638 390FA>448B 390FF>4562
        39104>4676 39109>4581 3910E>4695 39113>44A6 39118>45A0 3911D>46B4 39122>44C1 39128>39127 3912D!
        39131>4509 39136>39135 3913B>3913A 39140>3913F 39145>39144 3914A>39149 3914F>3914E 39154>39153
        3915E>3915D 39163>39162 39168>39167 3916D>3916C 39172>39171 39186>39185 3918B>3918A 39190>3918F
        39195>39194 3919A>39199 3919F>3919E 391A4>391A3 391A9>391A8 391AE>391AD 391B3>391B2 391B8>391B7
        39207>39206 3920F>635D 39213>635D 39217>635D 3921B>6625 39220>3921F 39224>39229 3A210>390CC 4431>4430
        4448>4447 445A>4455 445E>4455 4463>4462 4475>4470 4479>4470 447E>447D 4490>448B 4494>448B 44AB>44A6
        44AF>44A6 44B4>44B3 44C6>44C1 44CA>44C1 44CF>44CE 44D3>44CE 44DC>44DB 44E1>44E0 44E6>44E5 44F8>44F7
        4501>44FC 4505>44FC 4513>4512 451C>4517 4520>4517 4529>4524 452D>4524 453B>4536 453F>4536 4548>4543
        454C>4543 455A>4555 455E>4555 4567>4562 456B>4562 4579>4574 457D>4574 4586>4581 458A>4581 458F>458E
        4598>4593 459C>4593 45A5>45A0 45A9>45A0 45AE>45AD 45B2>45AD 45BB>45BA 45D2>45D1 45D7>45D6 45F6>45F1
        45FA>45F1 4608>4607 461A>4619 4622>4619 4627>4626 463D>4638 4641>4638 4658>4657 465C>4657 4660>4657
        467B>4676 467F>4676 469A>4695 469E>4695 46A3>46A2 46B9>46B4 46BD>46B4 46CF>46CE 46D3>46CE 46E4>46DB
        470C>470B 477D>4778 4781>4778 47BB>47B6 47BF>47B6 47C8! 47EC>47EB 4895>4890 4899>4890 48EE>48ED
        49F0>49EF 4AF2>4AF1 4BF4>4BF3 4CF6>4CF5 4DF8>4DF7 4EFA>4EF9 4EFF>39158 4FFC>4FFB 50FE>50FD 5200>51FF
        5302>5301 5404>5403 5506>5505 550B>39176 5608>5607 560D>3917B 570A>5709 570F>39180 580C>580B 590E>590D
        5A10>5A0F 5B12>5B11 5C14>5C13 5D16>5D15 5E18>5E17 5F1A>5F19 601C>601B 611E>611D 61E6>391B7 61EF>61EA
        61F3>61EA 6220>621F 62C9>62C4 62CD>62C4 62F1>62F0 62F6>62F5 62FF>62FA 6303>62FA 631A>6319 631F>631E
        6339>39206 6347>6346 634C>634B 6374>6373 6379>6378 6398>6397 639D>639C 63B8>63B7 63BD>63BC 63E5>63E4
        63EA>63E9 63EF>63EE 63F3>63EE 63F7>63EE 6409>6408 640D>6408 6412>6411 6417>6416 6420>641B 6424>641B
        6436>6435 643B>643A 6440>643F 6444>643F 6448>643F 6467>6466 646C>646B 6487>6486 648C>648B 64B4>64B3
        64B9>64B8 64E1>64E0 64E6>64E5 64EF>64EA 64F3>64EA 650E>650D 6513>6512 651C>6517 6520>6517 653B>653A
        6540>653F 6545>6544 6549>6544 654D>6544 6552>6551 6556>6551 6576>6575 657B>657A 6584>6583 6589>6588
        65BA>65B9 65BF>65BE 65C8>65C3 65CC>65C3 65DE>65DD 65E3>65E2 65E8>65E7 65EC>65E7 65F0>65E7 660F>660E
        6614>6613 661D>6618 6621>6618 6645>6644 664A>6649 6654>6653 6659>6658 665E>665D 666C>666B 6671>6670
        6676>6675 667B>667A 66A3>66A2 66A8>66A7 66DD>66DC 66E2>66E1 66FD>66FC 6702>6701 6710>670F 6715>6714
        671A>6719 671F>671E 6724>6723 6729>6728 672E>672D 6733>6732 6738>6737 6742>6741 6747>6746 674C>674B
        6751>6750 6756>6755 675B>675A 6760>675F 6765>6764
    """,
    ("240BF", "primary"): """
        3980C- 3980D- 39F70>C56A 39F75>E015 39F7C>39F7A 39F82>39F80 39F8A>E268 39F8F>C339 39F96>39F94 39F9A>E369
        39FA3>39FA1 39FA9>39FA7 39FAF>39FAD 39FB5>39FB3 3A006>3A004 3A056>3A054 3A05C>3A05A 3A0AC>3A0AA
        3A0B2>3A0B0 3A0B8>3A0B6 3A0BE>3A0BC 3A0C4>3A0C2 3A0C9>C2F6 3A0CE>C2D7 3A0D3>C2B8 3A0D8>C29D 3A0DD>C495
        3A0E3! 3A0E8>E04B 3A0EF>E16C 3A0F3>E338 3A0F8>E314 3A14E>C23D 3A153>C21D 3A158>C1FD 3A15D>C1DD
        3A162>3A166 3A168>3A16C 3A16E>3A172 3A174>3A178 3A17A>3A17E 3A180>3A184 3A186>3A18A 3A18C>3A190
        3A192>3A196 3A198>3A19C 3A19E>3A1A2 3A1A4>3A1A8 3A1AA>3A1AE 3A1B0>3A1B4 3A1B6>3A1BA 3A1BC>3A1C0
        3A1C2>3A1C6 3A1C8>3A1CC 3A1CE>3A1D2 3A1D4>3A1D8 3A1DA>3A1DE 3A1E0>3A1E4 3A1E6>3A1EA 3A1EC>3A1F0
        3A1F2>3A1F6 3A1F8>3A1FC 3A1FE>3A202 3A204>3A208 3A20A>3A20E 3A214>3A208 3A218>3A20E 3A21C>3A208
        3A220>3A224 3A22A>C353 3A22F>3A22E 3A233>3A22E 3A281>3A285 3A286>3A285 3A294>3A293 3A298>3A293
        3A29E>3A29C 3A2A2>3A29D 3A2A7>3A2A6 3A2AB>3A29C 3A2AF>E1BC 3A2B3>E13A 3A2B7>E10D 3A2BB>E0ED 3A2BF>3A29C
        C1AF>C1AE C1B4>C1B3 C1CB>C1CA C1D0>C1CF C1E2>C1DD C1E6>C1DD C1EB>C1EA C1F0>C1EF C202>C1FD C206>C1FD
        C20B>C20A C210>C20F C222>C21D C226>C21D C22B>C22A C230>C22F C242>C23D C246>C23D C24B>C24A C25E>C25D
        C262>C25D C266>C25D C278>C277 C27D>C27C C299>C298 C2A2>C29D C2A6>C29D C2B4>C2B3 C2BD>C2B8 C2C1>C2B8
        C2D3>C2D2 C2DC>C2D7 C2E0>C2D7 C2F2>C2F1 C2FB>C2F6 C2FF>C2F6 C311>C310 C316>C315 C31A>C315 C31E>C315
        C330>C32F C33E>C339 C342>C339 C358>C353 C361>C360 C366>C365 C37D>C37C C382>C381 C390>C38F C39D>C39C
        C3A1>39F80 C3A5>C39C C3B8>C3B7 C3CA>C3C9 C3D2>C3C9 C3D7>C3D6 C3F6>C3F5 C415>C414 C434>C433 C453>C452
        C488>C38F C491>C490 C49A>C495 C49E>C495 C4AC>C4AB C4CB>C4CA C4EA>C4E9 C4FC>3A0FD C509>C508 C528>C527
        C547>C546 C566>C565 C58A>C589 C58F! C593>C58E C597>C58E C5A5>C5A4 C5C4>C5C3 C5E3>C5E2 C602>C601
        C621>C620 C640>C63F C65F>C65E C664>C663 C668>C663 C66C>C663 C687>C686 C6A2>C6A1 C6C1>C6C0 C6E0>C6DF
        C6FF>C6FE C71E>C71D C73D>C73C C75C>C75B C784>C783 C79F>C79E C7BE>C7BD C7DD>C7DC C7FC>C7FB C81B>C81A
        C83A>C839 C859>C858 C881>C880 C89C>C89B C8BB>C8BA C8DA>C8D9 C8F9>C8F8 C918>C917 C937>C936 C956>C955
        C97E>C97D C999>C998 C9B8>C9B7 C9D7>C9D6 C9F6>C9F5 CA15>CA14 CA34>CA33 CA53>CA52 CA7B>CA7A CA96>CA95
        CAB5>CAB4 CAD4>CAD3 CAF3>CAF2 CB12>CB11 CB31>CB30 CB50>CB4F CB78>CB77 CB93>CB92 CBB2>CBB1 CBD1>CBD0
        CBF0>CBEF CC0F>CC0E CC2E>CC2D CC4D>CC4C CC75>CC74 CC90>CC8F CCAF>CCAE CCCE>CCCD CCED>CCEC CD0C>CD0B
        CD2B>CD2A CD4A>CD49 CD72>CD71 CD8D>CD8C CDAC>CDAB CDCB>CDCA CDEA>CDE9 CE09>CE08 CE28>CE27 CE47>CE46
        CE6F>CE6E CE8A>CE89 CEA9>CEA8 CEC8>CEC7 CEE7>CEE6 CF06>CF05 CF25>CF24 CF44>CF43 CF6C>CF6B CF87>CF86
        CFA6>CFA5 CFC5>CFC4 CFE4>CFE3 D003>D002 D022>D021 D041>D040 D069>D068 D084>D083 D0A3>D0A2 D0C2>D0C1
        D0E1>D0E0 D100>D0FF D11F>D11E D13E>D13D D1A0>D19F D263>D262 D27E>D27D D29D>D29C D2BC>D2BB D2DB>D2DA
        D2FA>D2F9 D319>D318 D338>D337 D360>D35F D37B>D37A D39A>D399 D3B9>D3B8 D3D8>D3D7 D3F7>D3F6 D416>D415
        D435>D434 D45D>D45C D478>D477 D497>D496 D4B6>D4B5 D4D5>D4D4 D4F4>D4F3 D513>D512 D532>D531 D55A>D559
        D575>D574 D594>D593 D5B3>D5B2 D5D2>D5D1 D5F1>D5F0 D610>D60F D62F>D62E D657>D656 D672>D671 D691>D690
        D6B0>D6AF D6CF>D6CE D6EE>D6ED D70D>D70C D72C>D72B D754>D753 D76F>D76E D78E>D78D D7AD>D7AC D7CC>D7CB
        D7EB>D7EA D80A>D809 D829>D828 D851>D850 D86C>D86B D88B>D88A D8AA>D8A9 D8C9>D8C8 D8E8>D8E7 D907>D906
        D926>D925 D94E>D94D D969>D968 D988>D987 D9A7>D9A6 D9C6>D9C5 D9E5>D9E4 DA04>DA03 DA23>DA22 DA4B>DA4A
        DA66>DA65 DA85>DA84 DAA4>DAA3 DAC3>DAC2 DAE2>DAE1 DB01>DB00 DB20>DB1F DB48>DB47 DB63>DB62 DB82>DB81
        DBA1>DBA0 DBC0>DBBF DBDF>DBDE DBFE>DBFD DC1D>DC1C DC45>DC44 DC60>DC5F DC7F>DC7E DC9E>DC9D DCBD>DCBC
        DCDC>DCDB DCFB>DCFA DD1A>DD19 DD42>DD41 DD5D>DD5C DD7C>DD7B DD9B>DD9A DDBA>DDB9 DDD9>DDD8 DDF8>DDF7
        DE17>DE16 DE3F>DE3E DE5A>DE59 DE79>DE78 DE98>DE97 DEB7>DEB6 DED6>DED5 DEF5>DEF4 DF14>DF13 DF3C>DF3B
        DF45>DF40 DF49>DF40 DF57>DF56 DF76>DF75 DF95>DF94 DFB4>DFB3 DFD3>DFD2 DFF2>DFF1 E011>E010 E01A>E015
        E01E>E015 E042>E041 E047>E046 E050>E04B E054>E04B E06B>E06A E070>E06F E098>E097 E09D>E09C E0CA>E0C9
        E0E9>E0E8 E109>E108 E136>E135 E163>E162 E168>E167 E171>E16C E175>E16C E187>E186 E18C>E18B E191>E190
        E195>E190 E199>E190 E1B8>E1B7 E1D8>E1D7 E1DD>E1DC E205>E204 E20A>E209 E220! E224! E232>E231 E237>E236
        E25F>E25E E264>E263 E26D>E268 E271>E268 E27A! E28C>E28B E291>E290 E296>E295 E29A>E295 E29E>39F80
        E2C2>E2C1 E2C7>E2C6 E2D5>E2D4 E2DA>E2D9 E30B>E30A E310>E30F E319>E314 E31D>E314 E32F>E32E E334>E333
        E33D>E338 E341>E338 E360>E35F E365>E364 E36E>E369 E372>E369 E396>E395 E39B>E39A E3A9>E3A8 E3B2>E3B1
        E3B7>E3B6 E3BC>E3BB E3C1>E3C0 E3CF>E3CE E3D4>E3D3 E3D9>E3D8 E3DE>E3DD E406>E405 E40B>E40A E440>E43F
        E445>E444 E44A>E449 E44F>E44E E454>E453 E459>E458 E45E>E45D E463>E462 E468>E467 E46D>E46C E472>E471
        E477>E476 E47C>E47B E481>E480 E486>E485 E48B>E48A E490>E48F E495>E494 E49A>E499
    """,
    ("24781", "primary"): """
        139C2>139C1 139C7>139C6 139DE>139DD 139E7>139E6 139EC>139EB 13A03>13A02 13A08>13A07 13A16>13A15
        13A1A>13A15 13A1E>13A15 13A23>13A22 13A28>13A27 13A3A>13A35 13A3E>13A35 13A43>13A42 13A48>13A47
        13A5A>13A55 13A5E>13A55 13A63>13A62 13A68>13A67 13A7A>13A75 13A7E>13A75 13A83>13A82 13A88>13A87
        13A96>13A95 13A9A>13A95 13A9E>13A95 13AAC>13AAB 13AB1>13AB0 13AD1>13AD0 13AD6>13AD5 13AE4>13AE3
        13AFA>13AF9 13AFF>13AFE 13B08>13B03 13B0C>13B03 13B1A>13B19 13B23>13B1E 13B27>13B1E 13B30>13B2B
        13B34>13B2B 13B39>13B38 13B42>13B3D 13B46>13B3D 13B4F>13B4A 13B53>13B4A 13B58>13B57 13B61>13B5C
        13B65>13B5C 13B6E>13B69 13B72>13B69 13B77>13B76 13B7C>13B7B 13B80>13B7B 13B84>13B7B 13B8D>13B88
        13B91>13B88 13B9B>13B9A 13BA4>13B9F 13BA8>13B9F 13BAD>13BAC 13BB1>13BAC 13BB5>13BAC 13BC3>13BC2
        13BCD>13BCC 13BFA>13BF9 13C16>13C15 13C1B>13C1A 13C43>13C42 13C48>13C47 13C63>13C62 13C75>13C74
        13C79>13C74 13C7D>13C74 13C82>13C81 13C98>13C93 13C9C>13C93 13CA1>13CA0 13CB7>13CB2 13CBB>13CB2
        13CC0>13CBF 13CD6>13CD1 13CDA>13CD1 13CE4>13CE3 13CED>13CE8 13CF1>13CE8 13CFA>13CF5 13CFE>13CF5
        13D07>13D02 13D0B>13D02 13D10>13D0F 13D14>13D0F 13D18>13D0F 13D1D>13D1C 13D22>13D21 13D2B>13D2A
        13D2F>13D2A 13D34>13D33 13D53>13D52 13D72>13D71 13D91>13D90 13DB0>13DAF 13DCF>13DCE 13DEE>13DED
        13E12>13E11 13E1B>13E16 13E1F>13E16 13E24>13E23 13E28>13E23 13E2D>13E2C 13E4C>13E4B 13E6B>13E6A
        13E8A>13E89 13EA9>13EA8 13EC8>13EC7 13EE7>13EE6 13EEC>13EEB 13EF0>13EEB 13EF4>13EEB 13F0F>13F0E
        13F21>13F20 13F25>13F20 13F2A>13F29 13F49>13F48 13F68>13F67 13F87>13F86 13FA6>13FA5 13FC5>13FC4
        13FE4>13FE3 1400C>1400B 14027>14026 14046>14045 1405C>14057 14060>14057 14065>14064 1407B>14076
        1407F>14076 14084>14083 1409A>14095 1409E>14095 140A3>140A2 140B9>140B4 140BD>140B4 140E1>140E0
        14109>14108 1411B>1411A 1411F>1411A 14124>14123 14143>14142 14159>14154 1415D>14154 14162>14161
        14178>14173 1417C>14173 14181>14180 14197>14192 1419B>14192 141A0>1419F 141B6>141B1 141BA>141B1
        141BF>141BE 141D5>141D0 141D9>141D0 141DE>141DD 14206>14205 14218?3BA47,14217 1421C>14217
        14221>14220 14240>1423F 1425F>1425E 1427E>1427D 1429D>1429C 142BC>142BB 142DB>142DA 14303>14302
        14315?14314,3BA4D 14319>14314 1431E>1431D 1433D>1433C 1435C>1435B 1437B>1437A 1439A>14399 143B9>143B8
        143D8>143D7 14400>143FF 14412>14411 14416>14411 1441B>1441A 1443A>14439 14459>14458 14478>14477
        14497>14496 144B6>144B5 144D5>144D4 144FD>144FC 1450F>1450E 14513>1450E 14518>14517 14537>14536
        1454D>14548 14551>14548 14556>14555 1456C>14567 14570>14567 14575>14574 1458B>14586 1458F>14586
        14594>14593 145AA>145A5 145AE>145A5 145B3>145B2 145C9>145C4 145CD>145C4 145D2>145D1 145FA>145F9
        1460C>1460B 14610>1460B 14615>14614 14634>14633 14653>14652 14672>14671 14691>14690 146B0>146AF
        146CF>146CE 146F7>146F6 14709>14708 1470D>14708 14712>14711 14731>14730 14750>1474F 1476F>1476E
        1478E>1478D 147AD>147AC 147CC>147CB 147F4>147F3 14806>14805 1480A>14805 1480F>1480E 1482E>1482D
        1484D>1484C 1486C>1486B 1488B>1488A 148AA>148A9 148C9>148C8 148F1>148F0 14903>14902 14907>14902
        1490C>1490B 1492B>1492A 14941>1493C 14945>1493C 1494A>14949 14960>1495B 14964>1495B 14969>14968
        1497F>1497A 14983>1497A 14988>14987 1499E>14999 149A2>14999 149A7>149A6 149BD>149B8 149C1>149B8
        149C6>149C5 149EE>149ED 14A00>149FF 14A04>149FF 14A09>14A08 14A28>14A27 14A47>14A46 14A66>14A65
        14A85>14A84 14AA4>14AA3 14AC3>14AC2 14AEB>14AEA 14AFD>14AFC 14B01>14AFC 14B06>14B05 14B25>14B24
        14B44>14B43 14B63>14B62 14B82>14B81 14BA1>14BA0 14BC0>14BBF 14BE8>14BE7 14BFA>14BF9 14BFE>14BF9
        14C03>14C02 14C22>14C21 14C41>14C40 14C60>14C5F 14C7F>14C7E 14C9E>14C9D 14CBD>14CBC 14CE5>14CE4
        14CF7>14CF6 14CFB>14CF6 14D00>14CFF 14D1F>14D1E 14D35>14D30 14D39>14D30 14D3E>14D3D 14D54>14D4F
        14D58>14D4F 14D5D>14D5C 14D73>14D6E 14D77>14D6E 14D7C>14D7B 14D92>14D8D 14D96>14D8D 14D9B>14D9A
        14DB1>14DAC 14DB5>14DAC 14DBA>14DB9 14DE2>14DE1 14DF4>14DF3 14DF8>14DF3 14DFD>14DFC 14E1C>14E1B
        14E3B>14E3A 14E5A>14E59 14E79>14E78 14E98>14E97 14EB7>14EB6 14EDF>14EDE 14EF1>14EF0 14EF5>14EF0
        14EFA>14EF9 14F19>14F18 14F38>14F37 14F57>14F56 14F76>14F75 14F95>14F94 14FB4>14FB3 14FDC>14FDB
        14FEE>14FED 14FF2>14FED 14FF7>14FF6 15016>15015 15035>15034 15054>15053 15073>15072 15092>15091
        150B1>150B0 150D9>150D8 150EB>150EA 150EF>150EA 150F4>150F3 15113>15112 15129>15124 1512D>15124
        15132>15131 15148>15143 1514C>15143 15151>15150 15167>15162 1516B>15162 15170>1516F 15186>15181
        1518A>15181 1518F>1518E 151A5>151A0 151A9>151A0 151AE>151AD 151D6>151D5 151E8>151E7 151EC>151E7
        151F1>151F0 15210>1520F 1522F>1522E 1524E>1524D 1526D>1526C 1528C>1528B 152AB>152AA 152D3>152D2
        152E5>152E4 152E9>152E4 152EE>152ED 1530D>1530C 1532C>1532B 1534B>1534A 1536A>15369 15389>15388
        153A8>153A7 153D0>153CF 153E2>153E1 153E6>153E1 153EB>153EA 1540A>15409 15429>15428 15448>15447
        15467>15466 15486>15485 154A5>154A4 154CD>154CC 154DF>154DE 154E3>154DE 154E8>154E7 15507>15506
        1551D>15518 15521>15518 15526>15525 1553C>15537 15540>15537 15545>15544 1555B>15556 1555F>15556
        15564>15563 1557A>15575 1557E>15575 15583>15582 15599>15594 1559D>15594 155A2>155A1 155CA>155C9
        155DC?3BABF,155DB 155E0>155DB 155E5>155E4 15604>15603 15623>15622 15642>15641 15661>15660
        15680>1567F 1569F>1569E 156C7>156C6 156D9?156D8,3BAC5 156DD>156D8 156E2>156E1 15701>15700
        15720>1571F 1573F>1573E 1575E>1575D 1577D>1577C 1579C>1579B 157C4>157C3 157D1>157C8 157D6>157D5
        157DA>157D5 157DF>157DE 157FE>157FD 1581D>1581C 15826! 1582A! 1583C>1583B 1585B>1585A 1587A>15879
        15890>1588B 15894>1588B 15899>15898 158A2>1589D 158A6>1589D 158CA! 158CF>158CE 158F3>158F2 158F8>158F7
        15917>15916 1591C>1591B 15925>15920 15929>15920 15932>1592D 15936>1592D 1593B>1593A 1594D>1594C
        15951>1594C 15955>1594C 1595A>15959 15963! 15967! 15970>1596B 15974>1596B 15979>15978 1598F>1598A
        15993>1598A 15998>15997 159AE>159A9 159B2>159A9 159B7>159B6 159DB>159DA 159FA>159F9 15A0C>15A0B
        15A1E>15A1D 15A27! 15A2B! 15A34>15A2F 15A38>15A2F 15A3D>15A3C 15A53>15A4E 15A57>15A4E 15A5C>15A5B
        15A72>15A6D 15A76>15A6D 15A7B>15A7A 15A91>15A8C 15A95>15A8C 15AA3>15AA2 15AA8>15AA7 15AB6>15AB5
        15ABB>15ABA 15AC4>15ABF 15AC8>15ABF 15ADE>15AD5 15AE3>15AE2 15AE8>15AE7 15AED>15AEC 15B0C>15B2F
        15B1E>15B1D 15B27>15B22 15B2B>15B22 15B38>15B2F 15B4B>15B4A 15B54>15B4F 15B58>15B4F 15B5D>15B5C
        15B61>15B5C 15B65>15B5C 15B78>15B77 15B81>15B7C 15B85>15B7C 15B8E>15B89 15B92>15B89 15BA5>15BA4
        15BAE>15BA9 15BB2>15BA9 15BBB>15BB6 15BBF>15BB6 15BCD>15BCC 15BD2>15BD1 15BDB>15BD6 15BDF>15BD6
        15BE8>15BE3 15BEC>15BE3 15C03>15C02 15C08>15C07 15C0D>15C0C 15C12>15C11 15C17>15C16 15C1C>15C1B
        15C21>15C20 15C26>15C25 3B46A>159D5 3B473>1589D 3B477>1589D 3B484! 3B491>157C8 3B49E>158C9 3B4A2!
        3B4F5>3B4F4 3B4F9! 3B4FE>3B4FD 3B502>13BD9 3B550>13BC7 3B5A1>157C8 3B5F3>3B5F1 3B5F9>3B5F7 3B5FF>3B5FD
        3B605>3B603 3B60B>3B609 3B611>3B60F 3B617>3B615 3B754>140C1 3B75C! 3B762>13B5C 3B767>13B3D 3B76C>13B1E
        3B771>13B03 3B776>15BD6 3B77B>15BA9 3B780>15B7C 3B785>15B4F 3B78A>15B22 3B78F>13E16 3B794>157C8
        3B799>3B79D 3B7A1>3B79F 3B7A5>13D02 3B7AA>13CE8 3B7AF>13B9F 3B7B4>15B9F 3B7B8>15B72 3B7BC>15B45
        3B7C0>15B18 3B7C4>3B615 3B7C8>15AEC 3B7CC>15920 3B7D1>15ABF 3B872>13B2B 3B878>14057 3B87D>14154
        3B882>14548 3B887>1493C 3B88C>14D30 3B891>15124 3B896>15518 3B89C>3B89B 3B8A0>3B89B 3B8A4>3B89B
        3B8AA>3B8A9 3B8AE>3B8A9 3B8B2>3B8A9 3B8B8>3B8B7 3B8BC>3B8B7 3B8C0>3B8B7 3B8C6>3B8C5 3B8CA>3B8C5
        3B8CE>3B8C5 3B8D4>3B8D3 3B8D8>3B8D3 3B8DC>3B8D3 3B8E2>3B8E1 3B8E6>3B8E1 3B8EA>3B8E1 3B8F0>3B8EF
        3B8F4>3B8EF 3B8F8>3B8EF 3B8FE>3B8FD 3B902>3B8FD 3B906>3B8FD 3B90D>3B90C 3B911>3B90C 3B915>3B90C
        3B91A>15AD5 3B91E>13A35 3B923>13C93 3B928>13B4A 3B92D>13A55 3B932>13A75 3B937>13CB2 3B93C>13B69
        3B941>13CD1 3B946>13B88 3B94E>13CF5 3B953>3B957 3B959>3B95D 3B95F>3B963 3B965>3B969 3B96B?3B969,13D0F
        3B96F>3B973 3B975>3B979 3B97E>14076 3B983>14173 3B988>14567 3B98D>1495B 3B992>14D4F 3B997>15143
        3B99C>15537 3B9A1>1596B 3B9A6>15A2F 3B9AC>14095 3B9B1>14192 3B9B6>14586 3B9BB>1497A 3B9C0>14D6E
        3B9C5>15162 3B9CA>15556 3B9CF>1598A 3B9D4>15A4E 3B9D9>15B89 3B9DE>15BB6 3B9E3>15BE3 3B9E8>140B4
        3B9ED>141B1 3B9F2>145A5 3B9F7>14999 3B9FC>14D8D 3BA01>15181 3BA06>15575 3BA0B>159A9 3BA10>15A6D
        3BA15>15A8C 3BA1A>1588B 3BA1F>15594 3BA24>151A0 3BA29>14DAC 3BA2E>149B8 3BA33>145C4 3BA38>141D0
        3BA3D>3BA41 3BA43>3BA47 3BA49>3BA4D 3BA4F>3BA53 3BA55>3BA59 3BA5B>3BA5F 3BA61>3BA65 3BA67>3BA6B
        3BA6D>3BA71 3BA73>3BA77 3BA79>3BA7D 3BA7F>3BA83 3BA85>3BA89 3BA8B>3BA8F 3BA91>3BA95 3BA97>3BA9B
        3BA9D>3BAA1 3BAA3>3BAA7 3BAA9>3BAAD 3BAAF>3BAB3 3BAB5>3BAB9 3BABB>3BABF 3BAC1>3BAC5 3BAC7>3BACB
        3BACD>3BAD1 3BAD3>1592D 3BAD8>3BADC 3BADE>3BADC 3BAE3>3BAE2 3BAE7>3BAE2 3BAEB>3BAE2 3BAF1>3BAF0
        3BAF5>3BAF0 3BAF9>3BAF0 3BAFF>3BAFE 3BB03>3BAFE 3BB07>3BAFE 3BB0D>3BB0C 3BB11>3BB0C 3BB15>3BB0C
        3BB1B>3BB1A 3BB1F>3BB1A 3BB23>3BB1A 3BB29>3BB28 3BB2D>3BB28 3BB31>3BB28 3BB37>3BB36 3BB3B>3BB36
        3BB3F>3BB36 3BB45>3BB44 3BB49>3BB44 3BB4D>3BB44 3BB53>3BB52 3BB57>3BB52 3BB5B>3BB52 3BB61>3BB60
        3BB65>3BB60 3BB69>3BB60 3BB6F>3BB6E 3BB73>3BB6E 3BB77>3BB6E 3BB7D>3BB7C 3BB81>3BB7C 3BB85>3BB7C
    """,
    ("6D11D", "标高7.650m处现浇板配筋图"): """
        66698>66697 6669D>6669C 666A2>666A1 666A7>666A6 666E8>666E7 666ED>666EC 666F2>666F1 666F7>666F6
        666FC>666FB 66701>66700
    """,
    ("6D11D", "标高15.150m处现浇板配筋图"): """
        66731>66730 66736>66735 6673B>6673A 66740>6673F 66745>66744 6674A>66749 6674F>6674E 66754>66753
        66759>66758 6675E>6675D
    """,
}


if __name__ == "__main__":
    unittest.main()
