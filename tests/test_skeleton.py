"""Project skeleton (K1, design §11): synthetic sheets for every rule, then the 33-sheet acceptance
(GK-1 … GK-10, §11.2) when ``outputs/official-structure`` is present."""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import statistics
import subprocess
import sys
import time
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from cdm_ir.disciplines.structure.extractors.readers import skeleton as skeleton_module
from cdm_ir.disciplines.structure.extractors.readers.entities import build_sheet, clear_sheet_cache, layer_role_table, load_sheet
from cdm_ir.disciplines.structure.extractors.readers.scale import STATUS_PROVEN, STATUS_UNRESOLVED, UnitFactor
from cdm_ir.disciplines.structure.extractors.readers.skeleton import (
    FLAG_BREAK_LINE,
    FLAG_BREAK_SYMBOL_IGNORED,
    FLAG_BREAK_SYMBOL_MISSING,
    FLAG_LABEL_CONFLICT,
    LEVEL_BORROWED,
    LEVEL_CONTRADICTS_TITLE,
    LEVEL_STATED,
    LEVEL_UNRESOLVED,
    MAIN_FRAME,
    ROLE_FLOOR,
    ROLE_FOUNDATION,
    ROLE_MEMBER,
    ROLE_ROOF,
    STATUS_LABEL_CONFLICT,
    STATUS_OWN_FRAME,
    STATUS_PATCHED,
    STATUS_REGISTERED,
    STATUS_UNREGISTERED,
    LevelStatement,
    ProjectSkeleton,
    build_skeleton,
    skeleton_cache_key,
    skeleton_from_sheets,
)
from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"

MM = 100.0  # mm per drawing unit: 1:100 on a sheet drawn 1:1 in paper millimetres
PROVEN = UnitFactor(STATUS_PROVEN, MM, ("test",), (), None, None, None)
UNPROVEN = UnitFactor(STATUS_UNRESOLVED, None, (), ("no_scale_text",), None, None, None)

# The test building: bays 6000, 6000, 8000, 6000, 5000 (6000 repeats, so short partial grids have
# several spacing fits) and 6000, 9000, 9000.
X_MM = {"1": 0.0, "2": 6000.0, "3": 12000.0, "4": 20000.0, "5": 26000.0, "6": 31000.0}
Y_MM = {"A": 0.0, "B": 6000.0, "C": 15000.0, "D": 24000.0}


def full_x() -> list[tuple[str | None, float]]:
    return [(label, mm / MM) for label, mm in X_MM.items()]


def full_y() -> list[tuple[str | None, float]]:
    return [(label, mm / MM) for label, mm in Y_MM.items()]


class Draw:
    """Presenter-view rows of one synthetic A0 sheet (1 unit = 1 paper mm)."""

    def __init__(self, drawing_id: str, formal_number: str, sheet_title: str = "测试结构平面图") -> None:
        self.drawing_id = drawing_id
        self.formal_number = formal_number
        self.sheet_title = sheet_title
        self.rows: list[dict] = []
        self._next = 0x100
        self.rect(0, 0, 1189, 841, "PUB_TITLE")
        self.rect(25, 10, 1179, 831, "PUB_TITLE")
        for y0, y1 in ((10, 226), (231, 731), (731, 831)):
            self.rect(1101, y0, 1179, y1, "图框")
        self.text(sheet_title, 1110, 100, 5, "图框")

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

    def text(self, value, x, y, height, layer="0", *, horiz=0, vert=0) -> str:
        label = {"text": value, "origin": [x, y], "horiz": horiz, "vert": vert, "rotation": 0.0, "height": height}
        box = (x, y, x + height * len(value), y + height)
        return self._add("TEXT", "text", layer, box, text={"content": value, "height": height}, draw_ops=[{"op": "label", "label": label}])

    def sheet(self, revision: str | None = None):
        index = {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": revision or f"fixture-{self.drawing_id}"}
        return build_sheet(self.drawing_id, self.rows, index=index, formal_number=self.formal_number, title=self.sheet_title)

    def unrevised_sheet(self):
        """The sheet without a source revision (its content stands in for it)."""

        index = {"frame_bbox": [0.0, 0.0, 1189.0, 841.0]}
        return build_sheet(self.drawing_id, self.rows, index=index, formal_number=self.formal_number, title=self.sheet_title)


def plan(
    d: Draw,
    title: str,
    *,
    ox: float = 150.0,
    oy: float = 330.0,
    xs: list[tuple[str | None, float]] | None = None,
    ys: list[tuple[str | None, float]] | None = None,
    notes: tuple[str, ...] = (),
    breaks: tuple[tuple[str, float], ...] = (),
) -> dict:
    """One titled plan: axis lines at ``ox + x`` / ``oy + y`` (labels None = no bubble), bubbles above
    and left, bay texts under the grid, the title, underline and scale under it, ``notes`` under the
    title, and a zigzag break symbol (two parallel lines) at each ``("x" | "y", drawn coordinate)``
    in ``breaks``."""

    xs = full_x() if xs is None else xs
    ys = full_y() if ys is None else ys
    made: dict = {"x": {}, "y": {}, "bubbles": {}, "lines_x": {}, "lines_y": {}, "breaks": []}
    left, right = ox + min(x for _, x in xs), ox + max(x for _, x in xs)
    bottom, top = oy + min(y for _, y in ys), oy + max(y for _, y in ys)
    drawn = sorted(x for _, x in xs)
    for x0, x1 in zip(drawn, drawn[1:]):
        d.text(f"{(x1 - x0) * MM:.0f}", ox + (x0 + x1) / 2, bottom - 20, 3, "AXIS-DIM", horiz=1, vert=2)
    drawn = sorted(y for _, y in ys)
    for y0, y1 in zip(drawn, drawn[1:]):
        d.text(f"{(y1 - y0) * MM:.0f}", left - 22, oy + (y0 + y1) / 2, 3, "AXIS-DIM", horiz=1, vert=2)
    for label, x in xs:
        made["lines_x"][x] = d.line(ox + x, bottom - 10, ox + x, top + 10, "AXIS")
        if label is not None:
            made["bubbles"][("x", label)] = d.circle(ox + x, top + 44, 4)
            made["x"][label] = d.text(label, ox + x, top + 44, 4.4, "AXIS-DIM", horiz=1, vert=2)
            d.line(ox + x, top + 40, ox + x, top + 12, "AXIS-DIM")
    for label, y in ys:
        made["lines_y"][y] = d.line(left - 10, oy + y, right + 10, oy + y, "AXIS")
        if label is not None:
            made["bubbles"][("y", label)] = d.circle(left - 44, oy + y, 4)
            made["y"][label] = d.text(label, left - 44, oy + y, 4.4, "AXIS-DIM", horiz=1, vert=2)
            d.line(left - 40, oy + y, left - 12, oy + y, "AXIS-DIM")
    for orientation, at in breaks:
        for shift in (0.0, 1.0):
            if orientation == "x":
                c, mid = ox + at + shift, (bottom + top) / 2
                points = [(c, bottom - 6), (c, mid - 3), (c + 2, mid - 1), (c - 2, mid + 1), (c, mid + 3), (c, top + 6)]
            else:
                c, mid = oy + at + shift, (left + right) / 2
                points = [(left - 6, c), (mid - 3, c), (mid - 1, c + 2), (mid + 1, c - 2), (mid + 3, c), (right + 6, c)]
            made["breaks"].append(d.polyline(points))
    made["title"] = d.text(title, ox, oy - 50, 8)
    d.polyline([(ox - 2, oy - 54), (ox + 8 * len(title) + 40, oy - 54)], "图名底线")
    d.text("1:100", ox + 8 * len(title) + 6, oy - 50, 8)
    made["notes"] = []
    if notes:
        made["notes"].append(d.text("说明:", ox, oy - 72, 4.5, "SM"))
        for position, value in enumerate(notes):
            made["notes"].append(d.text(value, ox, oy - 80 - 8 * position, 4.5, "SM"))
    made["origin"] = (ox, oy)
    return made


def units_for(sheets, overrides: dict[str, UnitFactor] | None = None) -> dict:
    overrides = overrides or {}
    return {
        (view.drawing_id, view.key): overrides.get(view.drawing_id, PROVEN)
        for sheet in sheets
        for view in split_sheet(sheet).views
    }


def build(sheets, overrides: dict[str, UnitFactor] | None = None, **options) -> ProjectSkeleton:
    sheets = list(sheets)
    return skeleton_from_sheets(sheets, units=units_for(sheets, overrides), **options)


FULL_ORIGINS = ((150.0, 330.0), (187.0, 341.0), (224.0, 352.0))
FULL_TITLES = ("标高4.150m处现浇板配筋图", "标高7.750m处现浇板配筋图", "标高11.350m处现浇板配筋图")


def full_plans() -> list[tuple]:
    """Three complete plans of the test building (01/40 … 03/40), each at its own place on its sheet."""

    out = []
    for position, ((ox, oy), title) in enumerate(zip(FULL_ORIGINS, FULL_TITLES)):
        d = Draw(f"F{position:04d}", f"{position + 1:02d}/40")
        made = plan(d, title, ox=ox, oy=oy)
        out.append((d.sheet(), made))
    return out


def full_sheets() -> list:
    return [sheet for sheet, _ in full_plans()]


def one_plan(drawing_id: str, formal_number: str, title: str, **options) -> tuple:
    d = Draw(drawing_id, formal_number)
    made = plan(d, title, **options)
    return d.sheet(), made


def plan_view(skeleton: ProjectSkeleton, formal_number: str):
    found = [item for item in skeleton.registrations if item.formal_number == formal_number and item.kind == "plan"]
    assert len(found) == 1, [(item.view_key, item.kind) for item in skeleton.registrations if item.formal_number == formal_number]
    return found[0]


def annex_sheets() -> list:
    """Unlabelled plans: two congruent ones on 20/40 (one draws only the outer Y lines) and an
    incongruent one on 21/40."""

    grid_x = [(None, 0.0), (None, 36.0), (None, 72.0)]
    d = Draw("A0001", "20/40")
    plan(d, "标高7.650m处现浇板配筋图", ox=100, oy=330, xs=grid_x, ys=[(None, value) for value in (0.0, 28.2, 56.4, 84.6, 112.8)])
    plan(d, "标高7.650m至主屋面(标高15.150m)柱平面定位图", ox=600, oy=360, xs=grid_x, ys=[(None, 0.0), (None, 112.8)])
    first = d.sheet()
    d = Draw("A0002", "21/40")
    plan(d, "标高-0.050m处楼面梁配筋图", ox=200, oy=330, xs=[(None, 0.0), (None, 50.0), (None, 100.0)], ys=[(None, 0.0), (None, 50.0)])
    return [first, d.sheet()]


def synthetic_sheets() -> list:
    """A mixed project: full plans, a break-line view, a label conflict, a partial plan and annexes."""

    sheets = full_sheets()
    xs = [("1", 0.0), ("2", 60.0), ("5", 100.0), ("6", 150.0)]
    sheets.append(one_plan("B0001", "10/40", "标高7.750m至主屋面(标高22.50m)柱平面定位图", xs=xs, breaks=(("x", 80.0),))[0])
    sheets.append(one_plan("C0001", "11/40", "主屋面现浇板配筋图", xs=[("1", 0.0), ("2", 60.0), ("3", 120.0), ("5", 200.0), ("6", 260.0)])[0])
    sheets.append(one_plan("P0001", "12/40", "楼梯间现浇板配筋图", xs=[("1", 0.0), ("2", 60.0)])[0])
    sheets.extend(annex_sheets())
    return sheets


def synthetic_digest() -> str:
    """sha256 of the mixed project's skeleton JSON (also run under other hash seeds)."""

    return hashlib.sha256(build(synthetic_sheets()).to_json().encode("utf-8")).hexdigest()


def statement(drawing_id: str, formal_number: str, **fields) -> LevelStatement:
    values = dict(kind="level", view_key=None, source_kind="slab_note", text="", handles=("EXT1",), nature="structural")
    values.update(fields)
    return LevelStatement(drawing_id=drawing_id, formal_number=formal_number, **values)


class FrameTests(unittest.TestCase):
    def test_frame_from_labels_and_spacing(self) -> None:
        plans = full_plans()
        skeleton = build([sheet for sheet, _ in plans])
        frame = skeleton.frame(MAIN_FRAME)
        self.assertEqual([(axis.label, axis.coord_mm) for axis in frame.axes_x], list(X_MM.items()))
        self.assertEqual([(axis.label, axis.coord_mm) for axis in frame.axes_y], list(Y_MM.items()))
        self.assertEqual(frame.origin, ("1", "A"))
        self.assertEqual((frame.basis, frame.flags, frame.located_in), ("labelled_axes", (), None))
        self.assertEqual({axis.views for axis in frame.axes_x + frame.axes_y}, {3})
        source = frame.axis("3", "x").sources[0]
        self.assertEqual((source.drawing_id, source.drawn_label, source.handles), ("F0000", "3", (plans[0][1]["x"]["3"],)))
        for (sheet, made), (ox, oy) in zip(plans, FULL_ORIGINS):
            registration = plan_view(skeleton, sheet.formal_number)
            self.assertEqual((registration.status, registration.frame_id, registration.reason), (STATUS_REGISTERED, MAIN_FRAME, None))
            (patch,) = registration.patches
            self.assertEqual((patch.basis, patch.matched_x, patch.matched_y), ("labels_and_spacing", tuple(X_MM), tuple(Y_MM)))
            self.assertAlmostEqual(patch.tx_mm, -ox * MM, places=6)
            self.assertAlmostEqual(patch.ty_mm, -oy * MM, places=6)
            self.assertLess(registration.residual_mm, 1e-6)
            point = skeleton.to_frame(sheet.drawing_id, registration.view_key, ox + 120, oy + 150)
            self.assertEqual((point.frame_id, round(point.x_mm, 6), round(point.y_mm, 6), point.patch_index), (MAIN_FRAME, 12000.0, 15000.0, 0))
            self.assertEqual(registration.extent.x_range, ("1", "6"))
            self.assertEqual(registration.zone_ids, ("zone:main",))

    def test_secondary_axes_leave_out_lines_on_labelled_axes(self) -> None:
        sheets = [
            one_plan(f"S{position:04d}", f"0{position + 1}/40", "标高4.150m处现浇板配筋图", ox=150 + 20 * position,
                     xs=full_x() + [(None, 30.0)], ys=full_y() + [(None, 105.0)])[0]
            for position in range(2)
        ]
        bubbled_left = [("1", 0.0), ("2", 60.0), ("3", 120.0), (None, 200.0), (None, 260.0), (None, 310.0)]
        sheets.append(one_plan("S0002", "03/40", "标高7.750m处现浇板配筋图", xs=bubbled_left)[0])
        skeleton = build(sheets)
        frame = skeleton.frame(MAIN_FRAME)
        self.assertEqual([(axis.label, axis.coord_mm) for axis in frame.axes_x], list(X_MM.items()))
        self.assertEqual([(axis.coord_mm, axis.views) for axis in frame.secondary_x], [(3000.0, 2)])
        self.assertEqual([(axis.coord_mm, axis.views) for axis in frame.secondary_y], [(10500.0, 2)])
        self.assertEqual(frame.axis("4", "x").views, 2)
        registration = plan_view(skeleton, "03/40")
        (patch,) = registration.patches
        self.assertEqual((patch.matched_x, patch.drawn_x), (("1", "2", "3"), tuple(X_MM)))
        self.assertEqual(registration.extent.x_range, ("1", "6"))
        self.assertEqual(registration.zone_ids, ("zone:main",))


class RegistrationTests(unittest.TestCase):
    def test_partial_grid_with_several_spacing_fits_registers_by_labels(self) -> None:
        sheet, _ = one_plan("P0001", "10/40", "楼梯间现浇板配筋图", xs=[("1", 0.0), ("2", 60.0)])
        skeleton = build(full_sheets() + [sheet])
        self.assertEqual(len(skeleton_module._spacing_fits([15000.0, 21000.0], sorted(X_MM.values()))), 3)
        registration = plan_view(skeleton, "10/40")
        self.assertEqual(registration.status, STATUS_REGISTERED)
        (patch,) = registration.patches
        self.assertEqual((patch.matched_x, patch.basis_x, patch.basis), (("1", "2"), "labels_and_spacing", "labels_and_spacing"))
        self.assertEqual(registration.zone_ids, ("zone:main:1-2/A-D",))
        zone = skeleton.zone("zone:main:1-2/A-D")
        self.assertEqual((zone.kind, zone.x_range, zone.y_range, zone.bbox_mm), ("axis_rectangle", ("1", "2"), ("A", "D"), (0.0, 0.0, 6000.0, 24000.0)))
        self.assertEqual([item[0] for item in zone.derived_from], ["partial_plan"])

    def test_one_bay_label_shift_registers_by_spacing_and_keeps_drawn_labels(self) -> None:
        sheet, made = one_plan("C0001", "10/40", "标高4.150m处楼面梁配筋图", xs=[("1", 0.0), ("2", 60.0), ("3", 120.0), ("5", 200.0), ("6", 260.0)])
        skeleton = build(full_sheets() + [sheet])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual(registration.status, STATUS_LABEL_CONFLICT)
        self.assertIn(FLAG_LABEL_CONFLICT, registration.flags)
        self.assertEqual(
            [(item.orientation, item.drawn_label, item.frame_label, item.coord_mm) for item in registration.label_conflicts],
            [("x", "5", "4", 20000.0), ("x", "6", "5", 26000.0)],
        )
        self.assertEqual(registration.label_conflicts[0].handles, (made["x"]["5"], made["bubbles"][("x", "5")]))
        (patch,) = registration.patches
        self.assertEqual((patch.basis_x, patch.matched_x), ("spacing_unique", ("1", "2", "3", "4", "5")))
        self.assertLess(patch.residual_mm, 1e-6)
        point = skeleton.to_frame("C0001", registration.view_key, 150 + 200, 400)
        self.assertAlmostEqual(point.x_mm, 20000.0, places=6)
        frame = skeleton.frame(MAIN_FRAME)
        self.assertEqual(frame.coord("5", "x"), 26000.0)
        self.assertNotIn("C0001", {source.drawing_id for source in frame.axis("5", "x").sources})
        self.assertIn("C0001", {source.drawing_id for source in frame.axis("1", "x").sources})

    def test_labels_contradicting_spacing_leave_the_view_unregistered(self) -> None:
        cases = {
            "10/40": ([("1", 0.0), ("2", 140.0)], "labels_contradict_spacing_ambiguous"),
            "11/40": ([("1", 0.0), ("2", 95.0)], "labels_contradict_spacing_no_fit"),
            "12/40": ([("3", 0.0), ("4", 60.0)], "break_or_label_conflict_undecided"),
            "13/40": ([("3", 0.0), ("4", 60.0)], "break_or_label_conflict_undecided"),
        }
        sheets = full_sheets() + [
            one_plan(f"X{position:04d}", number, "标高4.150m处现浇板配筋图", xs=xs, breaks=(("x", 30.0),) if number == "13/40" else ())[0]
            for position, (number, (xs, _)) in enumerate(cases.items())
        ]
        skeleton = build(sheets)
        self.assertEqual([(axis.label, axis.coord_mm) for axis in skeleton.frame(MAIN_FRAME).axes_x], list(X_MM.items()))
        for number, (_, reason) in cases.items():
            registration = plan_view(skeleton, number)
            self.assertEqual((registration.status, registration.reason, registration.frame_id, registration.patches), (STATUS_UNREGISTERED, reason, None, ()))
            self.assertIsNone(skeleton.to_frame(registration.drawing_id, registration.view_key, 160, 400))

    def test_break_line_with_symbol_gives_two_patches_and_a_gap(self) -> None:
        xs = [("1", 0.0), ("2", 60.0), ("5", 100.0), ("6", 150.0)]
        sheet, made = one_plan("B0001", "10/40", "标高4.150m处现浇板配筋图", xs=xs, breaks=(("x", 80.0),))
        skeleton = build(full_sheets() + [sheet])
        self.assertEqual([(axis.label, axis.coord_mm) for axis in skeleton.frame(MAIN_FRAME).axes_x], list(X_MM.items()))
        registration = plan_view(skeleton, "10/40")
        self.assertEqual(registration.status, STATUS_PATCHED)
        self.assertIn(FLAG_BREAK_LINE, registration.flags)
        self.assertNotIn(FLAG_BREAK_SYMBOL_MISSING, registration.flags)
        (line,) = registration.breaks
        self.assertEqual(
            (line.orientation, line.between, line.drawn_gap, line.band, line.omitted_mm, line.basis, line.handles),
            ("x", ("2", "5"), (210.0, 250.0), (230.0, 231.0), 16000.0, "break_symbol", tuple(sorted(made["breaks"]))),
        )
        self.assertEqual([(patch.matched_x, patch.tx_mm) for patch in registration.patches], [(("1", "2"), -15000.0), (("5", "6"), 1000.0)])
        self.assertEqual({patch.residual_mm for patch in registration.patches}, {0.0})
        key = registration.view_key
        self.assertIsNone(skeleton.to_frame("B0001", key, 230.5, 400))
        left, right = skeleton.to_frame("B0001", key, 220, 400), skeleton.to_frame("B0001", key, 240, 400)
        self.assertEqual((left.x_mm, left.y_mm, left.patch_index), (7000.0, 7000.0, 0))
        self.assertEqual((right.x_mm, right.patch_index), (25000.0, 1))
        self.assertIsNone(skeleton.from_frame(MAIN_FRAME, 15000.0, 7000.0, "B0001", key))
        self.assertEqual(skeleton.from_frame(MAIN_FRAME, 3000.0, 7000.0, "B0001", key), (180.0, 400.0))
        self.assertEqual(registration.zone_ids, ("zone:main:1-2/A-D", "zone:main:5-6/A-D"))
        self.assertEqual({item[0] for item in skeleton.zone("zone:main:5-6/A-D").derived_from}, {"break_patch"})

    def test_break_line_without_symbol_maps_the_whole_drawn_gap_nowhere(self) -> None:
        sheet, _ = one_plan("B0002", "10/40", "标高4.150m处现浇板配筋图", xs=[("1", 0.0), ("2", 60.0), ("5", 100.0), ("6", 150.0)])
        skeleton = build(full_sheets() + [sheet])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual(registration.status, STATUS_PATCHED)
        self.assertTrue({FLAG_BREAK_LINE, FLAG_BREAK_SYMBOL_MISSING} <= set(registration.flags))
        (line,) = registration.breaks
        self.assertEqual((line.basis, line.band, line.drawn_gap, line.handles), ("axis_gap", (210.0, 250.0), (210.0, 250.0), ()))
        key = registration.view_key
        self.assertIsNone(skeleton.to_frame("B0002", key, 230, 400))
        self.assertEqual(skeleton.to_frame("B0002", key, 210, 400).x_mm, 6000.0)
        self.assertEqual(skeleton.to_frame("B0002", key, 250, 400).x_mm, 26000.0)

    def test_break_symbol_decides_between_break_and_label_conflict(self) -> None:
        """A unique spacing fit outranks a break symbol: the view registers by spacing and the
        symbol is reported, never used."""

        xs = [("1", 0.0), ("2", 60.0), ("4", 120.0)]
        shifted, _ = one_plan("D0001", "10/40", "标高4.150m处现浇板配筋图", xs=xs)
        broken, _ = one_plan("D0002", "11/40", "标高4.150m处现浇板配筋图", xs=xs, breaks=(("x", 90.0),))
        skeleton = build(full_sheets() + [shifted, broken])
        for number in ("10/40", "11/40"):
            registration = plan_view(skeleton, number)
            self.assertEqual((registration.status, registration.breaks), (STATUS_LABEL_CONFLICT, ()), number)
            self.assertEqual([(item.drawn_label, item.frame_label) for item in registration.label_conflicts], [("4", "3")])
            (patch,) = registration.patches
            self.assertEqual((patch.basis_x, patch.matched_x), ("spacing_unique", ("1", "2", "3")))
            self.assertEqual(round(skeleton.to_frame(registration.drawing_id, registration.view_key, 150 + 120, 400).x_mm, 6), 12000.0)
        self.assertNotIn(FLAG_BREAK_SYMBOL_IGNORED, plan_view(skeleton, "10/40").flags)
        flags = plan_view(skeleton, "11/40").flags
        self.assertIn(FLAG_BREAK_SYMBOL_IGNORED, flags)
        self.assertIn("break_symbol_ignored_x:2-4", flags)

    def test_only_a_doubled_zigzag_joined_to_its_line_is_a_break_symbol(self) -> None:
        xs = [("1", 0.0), ("2", 60.0), ("4", 120.0)]
        single = Draw("Z0001", "10/40")
        plan(single, "标高4.150m处现浇板配筋图", xs=xs)
        single.polyline([(240, 324), (240, 447), (242, 449), (238, 451), (240, 453), (240, 576)])
        crossed = Draw("Z0002", "11/40")
        plan(crossed, "标高4.150m处现浇板配筋图", xs=xs)
        crossed.line(240, 324, 240, 576)
        crossed.line(241, 324, 241, 576)
        crossed.line(236, 446, 245, 455)
        doubled, _ = one_plan("Z0003", "12/40", "标高4.150m处现浇板配筋图", xs=xs, breaks=(("x", 90.0),))
        skeleton = build(full_sheets() + [single.sheet(), crossed.sheet(), doubled])
        for number, found in (("10/40", False), ("11/40", False), ("12/40", True)):
            registration = plan_view(skeleton, number)
            self.assertEqual(registration.status, STATUS_LABEL_CONFLICT, number)
            self.assertEqual("break_symbol_ignored_x:2-4" in registration.flags, found, number)

    def test_symbol_less_breaks_need_two_labels_per_piece_a_full_bay_and_stay_alone(self) -> None:
        """The omission floor is the frame's smallest bay (5000 mm here), at least 1 m."""

        cases = {
            "10/40": ([("1", 0.0), ("2", 60.0), ("4", 90.0), ("6", 120.0)], (),
                      "break_rejected_x:breaks_without_symbol:2;single_label_piece:4;single_label_piece:6"),
            "11/40": ([("1", 0.0), ("2", 60.0), ("3", 120.0), ("6", 150.0)], (), "break_rejected_x:single_label_piece:6"),
            "12/40": ([("1", 0.0), ("2", 60.0), ("3", 90.0), ("4", 170.0)], (), "break_rejected_x:omitted_too_small:2-3:3000.0mm<5000.0mm"),
            "13/40": ([("1", 0.0), ("2", 60.0), ("3", 70.0), ("4", 150.0), ("5", 160.0), ("6", 210.0)], (), "break_rejected_x:breaks_without_symbol:2"),
            "14/40": ([("1", 0.0), ("2", 60.0), ("3", 70.0), ("4", 150.0), ("5", 160.0), ("6", 210.0)], (("x", 65.0),), None),
            "15/40": ([("1", 0.0), ("2", 60.0), ("6", 150.0)], (("x", 80.0),), "single_label_unconfirmed_x:6"),
            "16/40": ([("1", 0.0), ("2", 60.0), (None, 100.0), ("6", 150.0)], (("x", 80.0),), None),
            "17/40": ([("1", 0.0), ("2", 10.0), ("3", 70.0), ("4", 150.0), ("5", 210.0), ("6", 260.0)], (), "break_rejected_x:single_label_piece:1"),
        }
        sheets = full_sheets() + [
            one_plan(f"E{position:04d}", number, "标高4.150m处现浇板配筋图", xs=xs, breaks=breaks)[0]
            for position, (number, (xs, breaks, _)) in enumerate(cases.items())
        ]
        skeleton = build(sheets)
        self.assertEqual([(axis.label, axis.coord_mm) for axis in skeleton.frame(MAIN_FRAME).axes_x], list(X_MM.items()))
        for number, (_, _, reason) in cases.items():
            registration = plan_view(skeleton, number)
            if reason is not None:
                self.assertEqual((registration.status, registration.reason, registration.breaks), (STATUS_UNREGISTERED, reason, ()), number)
        two = plan_view(skeleton, "14/40")
        self.assertEqual(two.status, STATUS_PATCHED)
        self.assertEqual([(line.between, line.omitted_mm, line.basis) for line in two.breaks], [
            (("2", "3"), 5000.0, "break_symbol"), (("4", "5"), 5000.0, "axis_gap"),
        ])
        self.assertIn(FLAG_BREAK_SYMBOL_MISSING, two.flags)
        confirmed = plan_view(skeleton, "16/40")
        self.assertEqual(confirmed.status, STATUS_PATCHED)
        self.assertEqual([patch.basis_x for patch in confirmed.patches], ["labels_and_spacing", "label_only"])
        self.assertIn("single_label_x", confirmed.flags)
        self.assertEqual(round(skeleton.to_frame("E0006", confirmed.view_key, 150 + 100, 400).x_mm, 6), 26000.0)

    def test_an_axis_off_its_frame_position_is_reported_not_broken(self) -> None:
        """``AXIS_TOL_MM`` (1 mm) is the line between registering and a precise refusal. On 18/40
        axis 6 lands 1 mm from axis 5: two drawn axes never share a frame axis, so no spacing fit
        turns it into a label conflict."""

        shifted = {
            "10/40": ("6", -2.0), "11/40": ("6", -5.0), "12/40": ("6", -50.0), "13/40": ("6", -500.0), "14/40": ("6", -1500.0),
            "15/40": ("6", 2.0), "16/40": ("3", 2.0), "18/40": ("6", -4999.0),
        }
        sheets = full_sheets()
        for position, (number, (label, offset)) in enumerate(shifted.items()):
            xs = [(name, (mm + (offset if name == label else 0.0)) / MM) for name, mm in X_MM.items()]
            sheets.append(one_plan(f"O{position:04d}", number, "标高4.150m处现浇板配筋图", xs=xs)[0])
        near = [(name, (mm - (0.9 if name == "6" else 0.0)) / MM) for name, mm in X_MM.items()]
        sheets.append(one_plan("O0099", "17/40", "标高4.150m处现浇板配筋图", xs=near)[0])
        skeleton = build(sheets)
        self.assertEqual([(axis.label, axis.coord_mm) for axis in skeleton.frame(MAIN_FRAME).axes_x], list(X_MM.items()))
        for number, (label, offset) in shifted.items():
            registration = plan_view(skeleton, number)
            self.assertEqual(
                (registration.status, registration.reason, registration.patches, registration.breaks),
                (STATUS_UNREGISTERED, f"axis_offset_exceeds_tolerance:{label}:{offset:+.1f}mm", (), ()),
                number,
            )
        close = plan_view(skeleton, "17/40")
        self.assertEqual(close.status, STATUS_REGISTERED)
        (patch,) = close.patches
        self.assertEqual(patch.basis_x, "labels_and_spacing")
        self.assertLessEqual(patch.residual_x_mm, skeleton_module.AXIS_TOL_MM)
        self.assertEqual(skeleton_module._spacing_fits([0.0, 26000.0, 26001.0], sorted(X_MM.values())), [])

    def test_a_break_symbol_hiding_less_than_a_metre_is_refused(self) -> None:
        """The refusal names the symbol, not the axis offsets it accounts for; 1 m is the line."""

        hidden = {"10/40": 50.0, "11/40": 999.0, "12/40": 1001.0, "13/40": 1500.0, "14/40": 1000.0}

        def broken(number: str, position: int):
            xs = [(label, (mm - (hidden[number] if label in {"3", "4", "5", "6"} else 0.0)) / MM) for label, mm in X_MM.items()]
            return one_plan(f"N{position:04d}", number, "标高4.150m处现浇板配筋图", xs=xs, breaks=(("x", 90.0),))[0]

        # 999, 1000 and 1001 mm in one build tie the 6000 mm bay 2-3 (their 5001/5000/4999 chain within 1 mm).
        skeleton = build(full_sheets() + [broken(number, position) for position, number in enumerate(("10/40", "11/40", "12/40", "13/40"))])
        exact = build(full_sheets() + [broken("14/40", 4)])
        for found in (skeleton, exact):
            self.assertEqual([(axis.label, axis.coord_mm) for axis in found.frame(MAIN_FRAME).axes_x], list(X_MM.items()))
        for number in ("10/40", "11/40"):
            refused = plan_view(skeleton, number)
            self.assertEqual(
                (refused.status, refused.reason, refused.breaks),
                (STATUS_UNREGISTERED, f"break_rejected_x:break_symbol_omitted_too_small:2-3:{hidden[number]:.1f}mm<1000.0mm", ()),
                number,
            )
        for found, number in ((skeleton, "12/40"), (skeleton, "13/40"), (exact, "14/40")):
            accepted = plan_view(found, number)
            self.assertEqual(accepted.status, STATUS_PATCHED, number)
            self.assertEqual([(line.between, round(line.omitted_mm, 6), line.basis) for line in accepted.breaks], [(("2", "3"), hidden[number], "break_symbol")])

    def test_offsets_drifting_in_steps_under_a_millimetre_still_exceed_the_tolerance(self) -> None:
        """Offsets 0, 0.8 and 1.6 mm chain into one run of 1.2 mm spread: refused, not registered."""

        drift = {"5": 0.8, "6": 1.6}
        xs = [(label, (mm + drift.get(label, 0.0)) / MM) for label, mm in X_MM.items()]
        sheet, _ = one_plan("O0001", "10/40", "标高4.150m处现浇板配筋图", xs=xs)
        registration = plan_view(build(full_sheets() + [sheet]), "10/40")
        self.assertEqual(
            (registration.status, registration.reason, registration.patches),
            (STATUS_UNREGISTERED, "axis_offset_exceeds_tolerance:6:+1.6mm", ()),
        )

    def test_a_view_drawn_to_another_scale_than_its_unit_factor(self) -> None:
        half = [(label, mm / MM / 2) for label, mm in X_MM.items()]
        sheet, _ = one_plan("H0001", "10/40", "标高4.150m处现浇板配筋图", xs=half)
        skeleton = build(full_sheets() + [sheet])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual((registration.status, registration.reason, registration.breaks), (STATUS_UNREGISTERED, "scale_inconsistent_with_frame:x:2.000", ()))

    def test_single_label_registration_needs_a_confirming_line(self) -> None:
        cases = {
            "10/40": [("3", 120.0), (None, 200.0)],
            "11/40": [("3", 120.0), (None, 170.0)],
            "12/40": [("1", 0.0), (None, 30.0)],
        }
        sheets = [
            one_plan(f"S{position:04d}", f"0{position + 1}/40", FULL_TITLES[position], ox=150 + 20 * position, xs=full_x() + [(None, 30.0)])[0]
            for position in range(3)
        ]
        sheets += [one_plan(f"T{position:04d}", number, "楼梯间现浇板配筋图", xs=xs)[0] for position, (number, xs) in enumerate(cases.items())]
        skeleton = build(sheets)
        for number in ("10/40", "12/40"):
            confirmed = plan_view(skeleton, number)
            self.assertEqual((confirmed.status, confirmed.reason), (STATUS_REGISTERED, None), number)
            self.assertIn("single_label_x", confirmed.flags)
            self.assertEqual([patch.basis_x for patch in confirmed.patches], ["label_only"])
        self.assertEqual(round(skeleton.to_frame("T0000", "primary", 150 + 200, 400).x_mm, 6), 20000.0)
        lone = plan_view(skeleton, "11/40")
        self.assertEqual((lone.status, lone.reason, lone.patches), (STATUS_UNREGISTERED, "single_label_unconfirmed_x:3", ()))

    def test_single_label_registration_in_y_needs_a_confirming_line(self) -> None:
        confirmed, _ = one_plan("T0001", "10/40", "楼梯间现浇板配筋图", ys=[("B", 60.0), (None, 150.0)])
        lone, _ = one_plan("T0002", "11/40", "楼梯间现浇板配筋图", ys=[("B", 60.0), (None, 100.0)])
        skeleton = build(full_sheets() + [confirmed, lone])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual((registration.status, registration.reason), (STATUS_REGISTERED, None))
        self.assertIn("single_label_y", registration.flags)
        self.assertEqual([(patch.basis_x, patch.basis_y) for patch in registration.patches], [("labels_and_spacing", "label_only")])
        self.assertEqual(round(skeleton.to_frame("T0001", registration.view_key, 300, 330 + 150).y_mm, 6), 15000.0)
        refused = plan_view(skeleton, "11/40")
        self.assertEqual((refused.status, refused.reason, refused.patches), (STATUS_UNREGISTERED, "single_label_unconfirmed_y:B", ()))

    def test_a_mirrored_view_is_not_registered_by_translation(self) -> None:
        xs = [("1", 0.0), ("2", 60.0), ("3", 120.0)]
        sheets = [one_plan(f"R{position:04d}", f"0{position + 1}/40", FULL_TITLES[position], ox=150 + 20 * position, xs=xs)[0] for position in range(3)]
        sheets.append(one_plan("R0009", "10/40", "楼梯间现浇板配筋图", xs=[("3", 0.0), ("2", 60.0), ("1", 120.0)])[0])
        registration = plan_view(build(sheets), "10/40")
        self.assertEqual((registration.status, registration.reason), (STATUS_UNREGISTERED, "view_reversed_against_frame_x"))

    def test_a_duplicated_label_is_flagged(self) -> None:
        xs = [("1", 0.0), ("2", 60.0), ("3", 120.0), ("3", 200.0), ("5", 260.0), ("6", 310.0)]
        sheet, _ = one_plan("U0002", "10/40", "标高4.150m处现浇板配筋图", xs=xs)
        registration = plan_view(build(full_sheets() + [sheet]), "10/40")
        self.assertIn("duplicate_labels_x:3", registration.flags)
        (patch,) = registration.patches
        self.assertEqual(patch.matched_x, ("1", "2", "5", "6"))

    def test_two_buildings_with_the_same_labels_make_no_breaks(self) -> None:
        second = [(label, mm / MM) for label, mm in {"1": 0.0, "2": 7000.0, "3": 14000.0, "4": 21000.0, "5": 28000.0, "6": 35000.0}.items()]
        for count in (2, 3):
            sheets = full_sheets() + [
                one_plan(f"W{position:04d}", f"{position + 10}/40", "标高4.150m处现浇板配筋图", ox=150 + 10 * position, xs=second)[0]
                for position in range(count)
            ]
            skeleton = build(sheets)
            self.assertFalse(any(item.breaks for item in skeleton.registrations), count)
            others = [item for item in skeleton.registrations if item.drawing_id.startswith("W")]
            self.assertEqual({item.status for item in others}, {STATUS_UNREGISTERED})
            if count == 2:
                self.assertEqual([(axis.label, axis.coord_mm) for axis in skeleton.frame(MAIN_FRAME).axes_x], list(X_MM.items()))
                self.assertEqual({item.reason for item in others}, {"labels_contradict_spacing_no_fit"})
            else:
                flags = skeleton.frame(MAIN_FRAME).flags
                self.assertIn("tied_labels_x:2,3,4,5,6", flags)
                self.assertTrue(any(flag.startswith("tied_distance_x:1-2,") for flag in flags), flags)
                self.assertEqual({item.status for item in skeleton.registrations if item.is_plan}, {STATUS_UNREGISTERED})

    def test_break_across_the_y_direction(self) -> None:
        ys = [("A", 0.0), ("B", 60.0), ("C", 100.0), ("D", 190.0)]
        sheet, _ = one_plan("Y0001", "10/40", "标高4.150m处现浇板配筋图", ys=ys, breaks=(("y", 80.0),))
        skeleton = build(full_sheets() + [sheet])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual(registration.status, STATUS_PATCHED)
        (line,) = registration.breaks
        self.assertEqual((line.orientation, line.between, line.band, line.omitted_mm), ("y", ("B", "C"), (410.0, 411.0), 5000.0))
        self.assertEqual([patch.matched_y for patch in registration.patches], [("A", "B"), ("C", "D")])
        self.assertIsNone(skeleton.to_frame("Y0001", registration.view_key, 300, 410.5))
        self.assertEqual(skeleton.to_frame("Y0001", registration.view_key, 300, 430).y_mm, 15000.0)
        self.assertEqual(registration.zone_ids, ("zone:main:1-6/A-B", "zone:main:1-6/C-D"))

    def test_unlabelled_lines_past_a_break_beyond_the_last_label_are_not_placed(self) -> None:
        """29/33 with labels 9 and 10 erased, in miniature: no label says what the break omits, so
        the piece ends at the symbol. Without a symbol the same lines are taken as secondary axes
        (a one-sided unlabelled line cannot be told from one)."""

        xs = [("1", 0.0), ("2", 60.0), (None, 75.0), (None, 130.0), (None, 175.0)]
        broken, _ = one_plan("G0001", "10/40", "标高4.150m处现浇板配筋图", xs=xs, breaks=(("x", 90.0),))
        plain, _ = one_plan("G0002", "11/40", "标高4.150m处现浇板配筋图", xs=xs)
        skeleton = build(full_sheets() + [broken, plain])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual((registration.status, registration.reason, registration.breaks), (STATUS_REGISTERED, None, ()))
        self.assertIn("break_beyond_labels_x:2+", registration.flags)
        (patch,) = registration.patches
        self.assertEqual((patch.matched_x, patch.region[2]), (("1", "2"), 240.0))
        self.assertEqual(skeleton.to_frame("G0001", registration.view_key, 230, 400).x_mm, 8000.0)
        self.assertIsNone(skeleton.to_frame("G0001", registration.view_key, 280, 400))
        unbroken = plan_view(skeleton, "11/40")
        self.assertEqual((unbroken.status, [flag for flag in unbroken.flags if flag.startswith("break_beyond_labels")]), (STATUS_REGISTERED, []))
        secondary = {(axis.coord_mm, source.drawing_id) for axis in skeleton.frame(MAIN_FRAME).secondary_x for source in axis.sources}
        self.assertEqual(secondary, {(7500.0, "G0001"), (7500.0, "G0002"), (13000.0, "G0002"), (17500.0, "G0002")})

    def test_unlabelled_lines_before_a_break_ahead_of_the_first_label_are_not_placed(self) -> None:
        """11/33 with labels 1 and 2 erased, in miniature."""

        xs = [(None, 5.0), (None, 55.0), (None, 105.0), ("5", 120.0), ("6", 170.0)]
        sheet, _ = one_plan("G0003", "10/40", "标高4.150m处现浇板配筋图", xs=xs, breaks=(("x", 90.0),))
        skeleton = build(full_sheets() + [sheet])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual((registration.status, registration.reason, registration.breaks), (STATUS_REGISTERED, None, ()))
        self.assertIn("break_beyond_labels_x:5-", registration.flags)
        (patch,) = registration.patches
        self.assertEqual((patch.matched_x, patch.region[0]), (("5", "6"), 241.0))
        self.assertEqual(skeleton.to_frame("G0003", registration.view_key, 280, 400).x_mm, 27000.0)
        self.assertIsNone(skeleton.to_frame("G0003", registration.view_key, 180, 400))
        self.assertEqual([(axis.coord_mm, axis.views) for axis in skeleton.frame(MAIN_FRAME).secondary_x], [(24500.0, 1)])

    def test_unlabelled_lines_past_a_break_in_y_are_not_placed(self) -> None:
        """30/33 with labels F and G erased, in miniature."""

        ys = [("A", 0.0), ("B", 60.0), (None, 130.0), (None, 175.0)]
        sheet, _ = one_plan("G0004", "10/40", "标高4.150m处现浇板配筋图", ys=ys, breaks=(("y", 90.0),))
        skeleton = build(full_sheets() + [sheet])
        registration = plan_view(skeleton, "10/40")
        self.assertEqual((registration.status, registration.reason, registration.breaks), (STATUS_REGISTERED, None, ()))
        self.assertIn("break_beyond_labels_y:B+", registration.flags)
        (patch,) = registration.patches
        self.assertEqual((patch.matched_y, patch.region[3]), (("A", "B"), 420.0))
        self.assertEqual(skeleton.to_frame("G0004", registration.view_key, 300, 410).y_mm, 8000.0)
        self.assertIsNone(skeleton.to_frame("G0004", registration.view_key, 300, 460))
        self.assertEqual(skeleton.frame(MAIN_FRAME).secondary_y, ())

    def test_breaks_beyond_the_labels_also_end_spacing_and_break_pieces(self) -> None:
        relabelled, _ = one_plan(
            "G0005", "10/40", "标高4.150m处现浇板配筋图",
            xs=[("1", 0.0), ("2", 60.0), ("4", 120.0), (None, 190.0), (None, 235.0)], breaks=(("x", 90.0), ("x", 150.0)),
        )
        broken, _ = one_plan(
            "G0006", "11/40", "标高4.150m处现浇板配筋图",
            xs=[("1", 0.0), ("2", 60.0), ("5", 100.0), ("6", 150.0), (None, 200.0), (None, 245.0)], breaks=(("x", 80.0), ("x", 175.0)),
        )
        skeleton = build(full_sheets() + [relabelled, broken])
        conflict = plan_view(skeleton, "10/40")
        self.assertEqual(conflict.status, STATUS_LABEL_CONFLICT)
        self.assertIn("break_beyond_labels_x:3+", conflict.flags)
        self.assertEqual([patch.region[2] for patch in conflict.patches], [300.0])
        patched = plan_view(skeleton, "11/40")
        self.assertEqual(patched.status, STATUS_PATCHED)
        self.assertIn("break_beyond_labels_x:6+", patched.flags)
        self.assertEqual([(patch.matched_x, patch.region[2]) for patch in patched.patches], [(("1", "2"), 230.0), (("5", "6"), 325.0)])
        self.assertEqual(skeleton.frame(MAIN_FRAME).secondary_x, ())

    def test_break_symbol_thresholds(self) -> None:
        """Each threshold alone, on two lines (240 and 241) in the gap between axes 2 and 4: strokes
        cross the line by ``BREAK_CROSS_PAPER_MM`` (0.5), meet the straight pieces within
        ``BREAK_JOIN_PAPER_MM`` (2.0) and each other within ``BREAK_MARGIN_PAPER_MM`` (0.5); the lines
        lie ``BREAK_MIN_BAND_PAPER_MM`` (0.5) apart and cover ``BREAK_COVER_SHARE`` (0.75) of the
        labelled Y span 330-570."""

        sheets = iter(range(100))

        def found(*lines):
            d = Draw(f"Q{next(sheets):04d}", "10/40")
            plan(d, "标高4.150m处现浇板配筋图", xs=[("1", 0.0), ("2", 60.0), ("4", 120.0)])
            for parts in lines:
                for points in parts:
                    if len(points) == 2:
                        d.line(*points[0], *points[1])
                    else:
                        d.polyline(points)
            (view,) = [view for view in split_sheet(d.sheet()).views if view.kind == "plan"]
            symbol = skeleton_module._break_symbol(view, "x", 210.0, 270.0)
            return None if symbol is None else symbol.band

        def zigzag(c, mid, cross=0.6, join=0.0, low=324.0, high=576.0):
            return [
                [(c, low), (c, mid - 0.5 - join)],
                [(c, mid - 0.5), (c + cross, mid - 0.25), (c - cross, mid + 0.25), (c, mid + 0.5)],
                [(c, mid + 0.5 + join), (c, high)],
            ]

        def stepped(c, mid, apart):
            return [
                [(c, 324.0), (c, mid - 1.0)],
                [(c, mid - 1.0), (c + 0.6, mid - 0.75)],
                [(c + 0.6, mid - 0.75), (c, mid - 0.5)],
                [(c, mid - 0.5 + apart), (c - 0.6, mid - 0.25 + apart)],
                [(c - 0.6, mid - 0.25 + apart), (c, mid + apart)],
                [(c, mid + apart), (c, 576.0)],
            ]

        self.assertEqual(found(zigzag(240.0, 440.0), zigzag(241.0, 460.0)), (240.0, 241.0))
        self.assertIsNone(found(zigzag(240.0, 440.0, cross=0.4), zigzag(241.0, 460.0, cross=0.4)))
        self.assertEqual(found(zigzag(240.0, 440.0, join=1.9), zigzag(241.0, 460.0, join=1.9)), (240.0, 241.0))
        self.assertIsNone(found(zigzag(240.0, 440.0, join=2.1), zigzag(241.0, 460.0, join=2.1)))
        self.assertEqual(found(stepped(240.0, 440.0, 0.4), stepped(241.0, 460.0, 0.4)), (240.0, 241.0))
        self.assertIsNone(found(stepped(240.0, 440.0, 0.6), stepped(241.0, 460.0, 0.6)))
        self.assertEqual(found(zigzag(240.0, 440.0), zigzag(240.6, 460.0)), (240.0, 240.6))
        self.assertIsNone(found(zigzag(240.0, 440.0), zigzag(240.4, 460.0)))
        self.assertIsNone(found(zigzag(240.0, 440.0)))
        self.assertEqual(found(zigzag(240.0, 370.0, low=330.0, high=522.0), zigzag(241.0, 410.0, low=330.0, high=522.0)), (240.0, 241.0))
        self.assertIsNone(found(zigzag(240.0, 370.0, low=330.0, high=498.0), zigzag(241.0, 410.0, low=330.0, high=498.0)))

    def test_an_index_sketch_beside_the_grid_gives_no_secondary_axes(self) -> None:
        """29/33 draws a small key plan on the axis layer beside its grid: short lines reaching
        neither labelled span are no axes. A line across the grid still is one, and so are short
        lines ending within ``GRID_MARGIN_PAPER_MM`` of axis A or D."""

        d = Draw("I0001", "10/40")
        plan(d, "标高4.150m处现浇板配筋图", xs=full_x() + [(None, 30.0)])
        for x in (120.0, 131.0):
            d.line(x, 300.0, x, 307.0, "AXIS")
        d.line(120.0, 303.5, 131.0, 303.5, "AXIS")
        d.line(195.0, 320.0, 195.0, 329.5, "AXIS")
        d.line(205.0, 570.5, 205.0, 580.0, "AXIS")
        sheet = d.sheet()
        (view,) = [view for view in split_sheet(sheet).views if view.kind == "plan"]
        self.assertEqual(sum("stub" in axis.flags for axis in view.axes), 5)
        frame = build(full_sheets() + [sheet]).frame(MAIN_FRAME)
        self.assertEqual([(axis.coord_mm, axis.views) for axis in frame.secondary_x], [(3000.0, 1), (4500.0, 1), (5500.0, 1)])
        self.assertEqual(frame.secondary_y, ())

    def test_unlabelled_congruent_views_get_their_own_frame(self) -> None:
        roof, _ = one_plan("M0001", "11/40", "主屋面现浇板配筋图")
        skeleton = build(full_sheets() + annex_sheets() + [roof])
        self.assertEqual([frame.frame_id for frame in skeleton.frames], [MAIN_FRAME, "annex:A0001", "annex:A0002"])
        annex = skeleton.frame("annex:A0001")
        self.assertEqual((annex.origin, annex.located_in, annex.basis, annex.flags), (None, None, "congruent_views", ()))
        self.assertEqual([(axis.label, axis.coord_mm, axis.views) for axis in annex.axes_x], [(None, 0.0, 2), (None, 3600.0, 2), (None, 7200.0, 2)])
        self.assertEqual(
            [(round(axis.coord_mm, 6), axis.views) for axis in annex.axes_y],
            [(0.0, 2), (2820.0, 1), (5640.0, 1), (8460.0, 1), (11280.0, 2)],
        )
        views = [item for item in skeleton.registrations if item.drawing_id == "A0001"]
        self.assertEqual([(item.status, item.frame_id) for item in views], [(STATUS_OWN_FRAME, "annex:A0001")] * 2)
        first = skeleton.to_frame("A0001", views[0].view_key, 100, 330)
        second = skeleton.to_frame("A0001", views[1].view_key, 672, 472.8)
        self.assertEqual((first.frame_id, round(first.x_mm, 6), round(first.y_mm, 6)), ("annex:A0001", 0.0, 0.0))
        self.assertEqual((second.frame_id, round(second.x_mm, 6), round(second.y_mm, 6)), ("annex:A0001", 7200.0, 11280.0))
        lone = skeleton.frame("annex:A0002")
        self.assertEqual(lone.flags, ("single_view_frame",))
        self.assertIn("single_view_frame", plan_view(skeleton, "21/40").flags)
        self.assertEqual(skeleton.zones_at("annex:A0001", 100.0, 100.0), ("zone:annex:A0001",))
        self.assertEqual(skeleton.grid_ref("annex:A0001", 3700.0, 2800.0).text, "@3600+100/@2820-20")
        self.assertEqual(skeleton.level("lv:annex:A0001:15.150").names, ("主屋面",))
        name_only = skeleton.level("lv:main:name:主屋面")
        self.assertEqual((name_only.status, name_only.value_m, name_only.reason), (LEVEL_UNRESOLVED, None, "identical_name_valued_in_other_frame_only"))
        self.assertEqual([level.level_id for level in skeleton.levels_named("主屋面")], ["lv:main:name:主屋面", "lv:annex:A0001:15.150"])

    def test_views_that_cannot_be_registered_say_why(self) -> None:
        unproven, _ = one_plan("U0001", "10/40", "标高4.150m处现浇板配筋图")
        d = Draw("S0001", "11/40", "柱配筋表")
        d.rect(100, 380, 700, 470, "TAB")
        d.text("KZ1", 120, 440, 3.5, "TAB-TEXT")
        d.text("框架柱配筋表1", 300, 350, 8, "PUB_TEXT")
        d.line(295, 346, 420, 346)
        schedule = d.sheet()
        d = Draw("N0001", "12/40")
        for y in (400, 460, 520):
            d.line(200, y, 500, y, "BEAM")
            d.text("KL1", 250, y + 2, 3, "BEAM-TEXT")
        d.text("标高7.750m处现浇板配筋图", 200, 330, 8)
        d.polyline([(198, 326), (350, 326)], "图名底线")
        skeleton = build(full_sheets() + [unproven, schedule, d.sheet()], overrides={"U0001": UNPROVEN})
        reasons = {
            item.formal_number: (item.kind, item.status, item.reason)
            for item in skeleton.registrations
            if item.drawing_id in {"U0001", "S0001", "N0001"}
        }
        self.assertEqual(reasons, {
            "10/40": ("plan", STATUS_UNREGISTERED, "unit_unresolved:no_scale_text"),
            "11/40": ("schedule", STATUS_UNREGISTERED, "not_a_plan_view"),
            "12/40": ("plan", STATUS_UNREGISTERED, "no_axes"),
        })
        for item in skeleton.registrations:
            if item.drawing_id in {"U0001", "S0001", "N0001"}:
                self.assertIsNone(skeleton.to_frame(item.drawing_id, item.view_key, 300, 400))
                self.assertEqual((item.patches, item.extent, item.zone_ids), ((), None, ()))
        self.assertIs(skeleton.registration("10/40", "primary"), skeleton.registration("U0001", "primary"))
        with self.assertRaises(KeyError):
            skeleton.registration("ZZZZZ", "primary")
        self.assertEqual(plan_view(skeleton, "10/40").level.ends[0].level_id, "lv:unplaced:4.150")
        self.assertEqual(skeleton.level("lv:main:4.150").sources[0].drawing_id, "F0000")
        self.assertEqual(len(skeleton.level("lv:main:4.150").sources), 1)


LEVEL_TITLES = {
    "10/40": "标高7.750m至主屋面(标高22.50m)柱平面定位图",
    "11/40": "主屋面现浇板配筋图",
    "12/40": "主屋面至楼电梯屋面(标高26.20m)柱平面定位图",
    "13/40": "楼梯屋面现浇板配筋图",
    "14/40": "标高12.000m处吊车梁布置图",
    "15/40": "基础顶面至标高4.150m柱平面定位图",
    "16/40": "标高18.850m至屋面(标高22.50m)柱平面定位图",
    "17/40": "标高22.500m至屋面(标高26.20m)柱平面定位图",
    "18/40": "屋面梁配筋图",
    "19/40": "标高4.150m处楼面梁配筋图",
}
DATUM_NOTES = (
    "1.本工程标高采用相对标高:设计±0.000相当于85国家高程4.70米",
    "2.筏板板底标高-3.100m,此标高相当于85国家高程约1.60m",
    "3.独立基础底标高-2.000m,此标高相当于85国家高程约2.00m",
    "4.室外地坪标高为4.50m(85高程)",
)


def level_plans() -> dict[str, tuple]:
    """``{formal number: (sheet, made)}``: the three full plans plus one titled plan per ``LEVEL_TITLES``
    entry (drawing id ``L00<nn>``); 10/40 carries ``DATUM_NOTES``."""

    out = {sheet.formal_number: (sheet, made) for sheet, made in full_plans()}
    for number, title in LEVEL_TITLES.items():
        notes = DATUM_NOTES if number == "10/40" else ()
        out[number] = one_plan(f"L00{number[:2]}", number, title, notes=notes)
    return out


class LevelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plans = level_plans()
        cls.skeleton = build([sheet for sheet, _ in cls.plans.values()])

    def title_handle(self, number: str) -> str:
        return self.plans[number][1]["title"]

    def view_level(self, number: str):
        return plan_view(self.skeleton, number).level

    def test_numbers_in_titles_are_stated_levels(self) -> None:
        level = self.skeleton.level("lv:main:4.150")
        self.assertEqual((level.value_m, level.nature, level.role, level.status, level.zone_id), (4.15, "structural", ROLE_FLOOR, LEVEL_STATED, "zone:main"))
        self.assertEqual([(source.formal_number, source.source_kind, source.handles, source.end) for source in level.sources], [
            ("01/40", "view_title", (self.title_handle("01/40"),), "at"),
            ("15/40", "view_title", (self.title_handle("15/40"),), "upper"),
            ("19/40", "view_title", (self.title_handle("19/40"),), "at"),
        ])
        self.assertEqual((level.support, level.support_kinds), (3, ("view_title",)))
        view = self.view_level("10/40")
        self.assertEqual((view.kind, view.status, view.title_handles), ("range", LEVEL_STATED, (self.title_handle("10/40"),)))
        self.assertEqual([(end.end, end.value_m, end.level_id, end.status) for end in view.ends], [
            ("lower", 7.75, "lv:main:7.750", LEVEL_STATED),
            ("upper", 22.5, "lv:main:22.500", LEVEL_STATED),
        ])
        self.assertEqual(self.skeleton.level("lv:main:12.000").role, ROLE_MEMBER)
        self.assertEqual(self.skeleton.level("lv:main:26.200").role, ROLE_ROOF)

    def test_a_name_borrows_a_number_only_when_written_exactly_so(self) -> None:
        roof = self.skeleton.level("lv:main:22.500")
        self.assertEqual((roof.names, roof.role, roof.status), (("主屋面", "屋面"), ROLE_ROOF, LEVEL_STATED))
        self.assertEqual([(source.formal_number, source.status) for source in roof.sources], [
            ("10/40", LEVEL_STATED), ("11/40", LEVEL_BORROWED), ("12/40", LEVEL_BORROWED), ("16/40", LEVEL_STATED), ("17/40", LEVEL_STATED),
        ])
        self.assertEqual((roof.support, roof.support_kinds), (3, ("view_title",)))
        view = self.view_level("11/40")
        (end,) = view.ends
        self.assertEqual((view.kind, view.status), ("single", LEVEL_BORROWED))
        self.assertEqual((end.name, end.value_m, end.level_id, end.status), ("主屋面", 22.5, "lv:main:22.500", LEVEL_BORROWED))
        self.assertEqual(end.borrowed_from, (("L0010", (self.title_handle("10/40"),)),))
        view = self.view_level("12/40")
        self.assertEqual(view.status, LEVEL_BORROWED)
        self.assertEqual([(end.status, end.value_m) for end in view.ends], [(LEVEL_BORROWED, 22.5), (LEVEL_STATED, 26.2)])

    def test_near_names_several_values_and_missing_numbers_stay_unresolved(self) -> None:
        stair = self.skeleton.level("lv:main:name:楼梯屋面")
        self.assertEqual((stair.value_m, stair.status, stair.reason, stair.role), (None, LEVEL_UNRESOLVED, "no_identical_name_with_value", ROLE_ROOF))
        self.assertEqual([level.level_id for level in self.skeleton.levels_named("楼梯屋面")], ["lv:main:name:楼梯屋面"])
        self.assertEqual([level.level_id for level in self.skeleton.levels_named("楼电梯屋面")], ["lv:main:26.200"])
        roof = self.skeleton.level("lv:main:name:屋面")
        self.assertEqual((roof.value_m, roof.reason), (None, "identical_name_with_several_values"))
        self.assertEqual(
            [level.level_id for level in self.skeleton.levels_named("屋面")],
            ["lv:main:22.500", "lv:main:26.200", "lv:main:name:屋面"],
        )
        base = self.skeleton.level("lv:main:name:基础顶面")
        self.assertEqual((base.value_m, base.role, base.reason), (None, ROLE_FOUNDATION, "no_identical_name_with_value"))
        view = self.view_level("15/40")
        self.assertEqual(view.status, LEVEL_UNRESOLVED)
        self.assertEqual([(end.status, end.value_m) for end in view.ends], [(LEVEL_UNRESOLVED, None), (LEVEL_STATED, 4.15)])
        for level in self.skeleton.levels:
            if level.status == LEVEL_UNRESOLVED:
                self.assertEqual((level.value_m, level.value_range_m), (None, None), level.level_id)
            else:
                self.assertTrue(any(source.status == LEVEL_STATED and source.value_m is not None for source in level.sources), level.level_id)
        for registration in self.skeleton.registrations:
            for end in registration.level.ends:
                if end.status == LEVEL_UNRESOLVED:
                    self.assertIsNone(end.value_m)

    def test_datum_bottoms_and_absolute_checks_from_notes(self) -> None:
        notes = self.plans["10/40"][1]["notes"]
        datum = self.skeleton.datum
        self.assertEqual((datum.absolute_m, datum.system, datum.status, datum.relative_m), (4.7, "85国家高程", "stated", 0.0))
        self.assertEqual([(source[0], source[2]) for source in datum.sources], [("L0010", (notes[1],))])
        self.assertEqual(
            [(check.handles, check.relative_m, check.stated_absolute_m, check.computed_absolute_m, check.approximate, check.agrees) for check in datum.checks],
            [((notes[2],), -3.1, 1.6, 1.6, True, True), ((notes[3],), -2.0, 2.0, 2.7, True, False)],
        )
        (outdoor,) = datum.absolute_statements
        self.assertEqual(
            (outdoor.subject, outdoor.absolute_m, outdoor.system, outdoor.relative_m, outdoor.handles),
            ("室外地坪", 4.5, "85高程", -0.2, (notes[4],)),
        )
        raft = self.skeleton.level("lv:main:-3.100:bottom")
        self.assertEqual(
            (raft.nature, raft.role, raft.sources[0].source_kind, raft.sources[0].handles),
            ("bottom", ROLE_FOUNDATION, "foundation_note", (notes[2],)),
        )
        self.assertIsNotNone(self.skeleton.level("lv:main:-2.000:bottom"))

    def test_levels_and_views_by_query(self) -> None:
        self.assertEqual([item.formal_number for item in self.skeleton.views_at(level_id="lv:main:22.500")], ["10/40", "11/40", "12/40", "16/40", "17/40"])
        self.assertEqual([item.formal_number for item in self.skeleton.views_at(level_id="lv:main:4.150", view_type="beam_plan")], ["19/40"])
        self.assertEqual([level.level_id for level in self.skeleton.levels_named("主屋面", zone_id="zone:main")], ["lv:main:22.500"])
        self.assertEqual(self.skeleton.levels_named("主屋面", zone_id="zone:elsewhere"), ())
        self.assertEqual(self.skeleton.levels_named("地下室"), ())

    def test_injected_statements_replace_the_own_note_collection(self) -> None:
        partial, _ = one_plan("P0001", "20/40", "楼梯间现浇板配筋图", xs=[("1", 0.0), ("2", 60.0)])
        sheets = [sheet for sheet, _ in self.plans.values()] + [partial]
        statements = [
            statement("L0011", "11/40", view_key="primary", text="屋面标高见22.500-23.000", written="22.500-23.000",
                      value_range_m=(22.5, 23.0), role_hint="roof"),
            statement("P0001", "20/40", source_kind="external_note", text="1-2轴楼面结构标高28.250", written="28.250", value_m=28.25,
                      role_hint="floor", scope_kind="axis_range", scope_labels=("1", "2"), scope_orientation="x", handles=("EXT2",)),
        ]
        own = build(sheets)
        injected = build(sheets, level_statements=statements)
        self.assertIsNotNone(own.datum)
        self.assertIsNone(injected.datum)
        self.assertIsNone(injected.level("lv:main:-3.100:bottom"))
        self.assertEqual(own.flags, ())
        self.assertEqual(injected.flags, tuple(
            f"injected_statements_missing:{category}" for category in ("absolute_elevation", "bottom_elevation", "datum", "datum_check")
        ))
        roof = injected.level("lv:main:22.500")
        self.assertEqual(roof.value_range_m, (22.5, 23.0))
        self.assertIn(
            ("slab_note", ("EXT1",), (22.5, 23.0), LEVEL_STATED),
            [(item.source_kind, item.handles, item.value_range_m, item.status) for item in roof.sources],
        )
        scoped = injected.level("lv:main:28.250")
        self.assertEqual((scoped.zone_ids, scoped.zone_id, scoped.role), (("zone:main:1-2/A-D",), "zone:main:1-2/A-D", ROLE_FLOOR))
        self.assertEqual([(item.source_kind, item.handles, item.scope_kind) for item in scoped.sources], [("external_note", ("EXT2",), "axis_range")])
        self.assertNotEqual(own.fingerprint, injected.fingerprint)
        self.assertEqual(injected.fingerprint, build(sheets, level_statements=statements).fingerprint)

    def test_a_default_note_contradicting_its_title_counts_nowhere(self) -> None:
        contradicting, _ = one_plan("K0001", "10/40", "标高11.500m处楼面梁配筋图", notes=("1.未特殊说明的梁顶标高为4.150",))
        plain, _ = one_plan("K0002", "11/40", "标高11.500m处楼面梁配筋图", notes=("1.KL1梁顶标高为4.150",))
        alone, _ = one_plan("K0003", "12/40", "标高11.500m处楼面梁配筋图", notes=("1.未注明的梁顶标高为3.900",))
        skeleton = build(full_sheets() + [contradicting, plain, alone])
        level = skeleton.level("lv:main:4.150")
        notes = {source.formal_number: source for source in level.sources if source.source_kind == "beam_note"}
        self.assertEqual((notes["10/40"].status, notes["10/40"].flags), (LEVEL_CONTRADICTS_TITLE, ("view_title_states:11.500",)))
        self.assertEqual((notes["11/40"].status, notes["11/40"].flags), (LEVEL_STATED, ()))
        self.assertEqual((level.status, level.support, level.support_kinds), (LEVEL_STATED, 2, ("beam_note", "view_title")))
        only = skeleton.level("lv:main:3.900")
        self.assertEqual((only.status, only.support, only.support_kinds, only.role), (LEVEL_CONTRADICTS_TITLE, 0, (), None))
        self.assertEqual((only.zone_ids, only.zone_status, only.zone_id), ((), "none", None))

    def test_room_scoped_levels_have_no_zone_and_no_role(self) -> None:
        statements = [
            statement("F0001", "02/40", view_key="primary", text="卫生间板顶标高7.700", written="7.700", value_m=7.7, role_hint="floor",
                      scope_kind="room", scope_text="卫生间"),
            statement("F0001", "02/40", view_key="primary", text="现浇板面结构标高7.750", written="7.750", value_m=7.75, role_hint="floor",
                      handles=("EXT2",)),
            statement("Z9999", "99/40", text="楼面结构标高9.900", written="9.900", value_m=9.9, role_hint="floor", handles=("EXT3",)),
            statement("F0001", "02/40", view_key="primary", text="卫生间板顶标高8.800", written="8.800", value_m=8.8, role_hint="floor",
                      scope_kind="room", scope_text="卫生间", handles=("EXT4",)),
            statement("F0002", "03/40", view_key="primary", source_kind="external_note", text="楼面结构标高8.800", written="8.800",
                      value_m=8.8, role_hint="floor", handles=("EXT5",)),
        ]
        skeleton = build(full_sheets(), level_statements=statements)
        room = skeleton.level("lv:main:7.700")
        self.assertEqual((room.zone_status, room.zone_id, room.zone_ids, room.role, room.support), ("room_only", None, ("zone:main",), None, 1))
        floor = skeleton.level("lv:main:7.750")
        self.assertEqual((floor.zone_status, floor.zone_id, floor.role), ("one", "zone:main", ROLE_FLOOR))
        mixed = skeleton.level("lv:main:8.800")
        self.assertEqual([source.scope_kind for source in mixed.sources], ["room", None])
        self.assertEqual((mixed.zone_status, mixed.zone_id, mixed.role), ("one", "zone:main", ROLE_FLOOR))
        nowhere = skeleton.level("lv:unplaced:9.900")
        self.assertEqual((nowhere.zone_status, nowhere.zone_id, nowhere.zone_ids), ("none", None, ()))

    def test_axis_scoped_notes_name_the_bays_between_their_axes(self) -> None:
        partial, _ = one_plan("P0001", "10/40", "楼梯间现浇板配筋图", xs=[("1", 0.0), ("2", 60.0)])
        scope = dict(view_key="primary", role_hint="floor", scope_kind="axis_range", scope_orientation="x")
        statements = [
            statement("F0000", "01/40", text="1-2轴楼面结构标高4.200", written="4.200", value_m=4.2, scope_text="1-2轴", scope_labels=("1", "2"), **scope),
            statement("F0000", "01/40", text="7-8轴楼面结构标高4.300", written="4.300", value_m=4.3, scope_text="7-8轴", scope_labels=("7", "8"),
                      handles=("EXT2",), **scope),
            statement("P0001", "10/40", text="5-6轴楼面结构标高4.400", written="4.400", value_m=4.4, scope_text="5-6轴", scope_labels=("5", "6"),
                      handles=("EXT3",), **scope),
            statement("F0000", "01/40", text="3轴梁顶标高4.500", written="4.500", value_m=4.5, scope_text="3轴", scope_labels=("3",),
                      handles=("EXT4",), **scope),
        ]
        skeleton = build(full_sheets() + [partial], level_statements=statements)
        scoped = skeleton.level("lv:main:4.200")
        self.assertEqual((scoped.zone_id, scoped.zone_status), ("zone:main:1-2/A-D", "one"))
        zone = skeleton.zone("zone:main:1-2/A-D")
        self.assertEqual((zone.bbox_mm, sorted({item[0] for item in zone.derived_from})), ((0.0, 0.0, 6000.0, 24000.0), ["axis_scoped_note", "partial_plan"]))
        unknown = skeleton.level("lv:main:4.300")
        self.assertEqual((unknown.zone_ids, unknown.sources[0].flags), (("zone:main",), ("axis_scope_unknown_labels:7,8",)))
        outside = skeleton.level("lv:main:4.400")
        self.assertEqual((outside.zone_id, outside.sources[0].flags), ("zone:main:5-6/A-D", ("axis_scope_outside_view:5-6",)))
        self.assertEqual((skeleton.zone("zone:main:5-6/A-D").bbox_mm, skeleton.zone("zone:main:5-6/A-D").views), ((26000.0, 0.0, 31000.0, 24000.0), ()))
        line = skeleton.level("lv:main:4.500")
        self.assertEqual((line.zone_ids, line.zone_status, line.sources[0].flags), (("zone:main",), "one", ("axis_scope_single_axis:3",)))
        self.assertEqual([zone.zone_id for zone in skeleton.zones if "3-3" in zone.zone_id], [])

    def test_a_name_valued_only_in_another_frame_is_not_borrowed(self) -> None:
        beam, _ = one_plan("V0001", "10/40", "标高15.150m处楼面梁配筋图")
        roof, _ = one_plan("V0002", "11/40", "主屋面现浇板配筋图")
        skeleton = build(full_sheets() + annex_sheets() + [beam, roof])
        self.assertIsNotNone(skeleton.level("lv:main:15.150"))
        self.assertEqual(skeleton.level("lv:annex:A0001:15.150").names, ("主屋面",))
        name_only = skeleton.level("lv:main:name:主屋面")
        self.assertEqual((name_only.status, name_only.value_m, name_only.reason), (LEVEL_UNRESOLVED, None, "identical_name_valued_in_other_frame_only"))
        self.assertEqual(plan_view(skeleton, "11/40").level.status, LEVEL_UNRESOLVED)
        column, made = one_plan("V0003", "12/40", "标高7.750m至主屋面(标高22.50m)柱平面定位图")
        skeleton = build(full_sheets() + annex_sheets() + [beam, roof, column])
        (end,) = plan_view(skeleton, "11/40").level.ends
        self.assertEqual((end.status, end.value_m, end.level_id, end.borrowed_from), (LEVEL_BORROWED, 22.5, "lv:main:22.500", (("V0003", (made["title"],)),)))

    def test_a_name_borrows_from_views_on_no_frame_only_a_level_its_frame_states(self) -> None:
        """No source of the main frame writes 主屋面 with a number; a view on no frame does (22.50).
        The name takes 22.500 only while the main frame states that level itself."""

        roof, _ = one_plan("V0002", "11/40", "主屋面现浇板配筋图")
        unplaced, made = one_plan("U0001", "12/40", "标高7.750m至主屋面(标高22.50m)柱平面定位图")
        stated, _ = one_plan("V0004", "13/40", "标高22.500m处楼面梁配筋图")
        skeleton = build(full_sheets() + [roof, unplaced, stated], overrides={"U0001": UNPROVEN})
        self.assertEqual(plan_view(skeleton, "12/40").frame_id, None)
        self.assertEqual(skeleton.level("lv:unplaced:22.500").names, ("主屋面",))
        (end,) = plan_view(skeleton, "11/40").level.ends
        self.assertEqual((end.status, end.value_m, end.level_id, end.borrowed_from), (LEVEL_BORROWED, 22.5, "lv:main:22.500", (("U0001", (made["title"],)),)))
        skeleton = build(full_sheets() + [roof, unplaced], overrides={"U0001": UNPROVEN})
        name_only = skeleton.level("lv:main:name:主屋面")
        self.assertEqual((name_only.status, name_only.value_m, name_only.reason), (LEVEL_UNRESOLVED, None, "identical_name_valued_in_other_frame_only"))
        self.assertEqual(plan_view(skeleton, "11/40").level.status, LEVEL_UNRESOLVED)

    def test_range_ends_and_natures_keep_levels_apart(self) -> None:
        statements = [
            statement("F0000", "01/40", view_key="primary", text="板顶标高4.110~4.500", written="4.110~4.500", value_range_m=(4.11, 4.5)),
            statement("F0000", "01/40", view_key="primary", text="板顶标高4.1504~4.600", written="4.1504~4.600", value_range_m=(4.1504, 4.6),
                      handles=("EXT2",)),
            statement("F0000", "01/40", view_key="primary", text="建筑标高4.150", written="4.150", value_m=4.15, nature="architectural",
                      handles=("EXT3",)),
        ]
        skeleton = build(full_sheets(), level_statements=statements)
        self.assertEqual(skeleton.level("lv:main:4.110~4.500").value_range_m, (4.11, 4.5))
        structural = skeleton.level("lv:main:4.150")
        self.assertEqual((structural.value_range_m, {source.nature for source in structural.sources}), ((4.1504, 4.6), {"structural"}))
        self.assertEqual([source.handles for source in skeleton.level("lv:main:4.150:architectural").sources], [("EXT3",)])

    def test_datum_checks_need_a_datum_and_the_same_elevation_system(self) -> None:
        check = dict(kind="absolute_check", source_kind="datum_check", value_m=-3.1, absolute_m=1.6, approximate=True)
        alone = [statement("F0000", "01/40", text="此标高相当于85高程约1.600m", system="85高程", **check)]
        datum = build(full_sheets(), level_statements=alone).datum
        self.assertEqual((datum.status, datum.absolute_m, datum.system, datum.sources), ("not_stated", None, None, ()))
        (only,) = datum.checks
        self.assertEqual((only.computed_absolute_m, only.agrees, only.system_matches), (None, None, None))
        mixed = [
            statement("F0000", "01/40", kind="datum", source_kind="datum_note", text="±0.000相当于85国家高程4.70米", value_m=0.0, absolute_m=4.7,
                      system="85国家高程"),
            statement("F0000", "01/40", text="此标高相当于黄海高程约1.600m", system="黄海高程", handles=("EXT2",), **check),
            statement("F0000", "01/40", text="此标高相当于85高程约1.600m", system="85高程", handles=("EXT3",), **check),
            statement("F0000", "01/40", kind="absolute", source_kind="absolute_note", text="室外地坪标高为4.50m(黄海高程)", absolute_m=4.5,
                      system="黄海高程", subject="室外地坪", handles=("EXT4",)),
        ]
        datum = build(full_sheets(), level_statements=mixed).datum
        self.assertEqual((datum.status, datum.absolute_m), ("stated", 4.7))
        yellow, national = datum.checks
        self.assertEqual((yellow.system_matches, yellow.computed_absolute_m, yellow.agrees), (False, None, None))
        self.assertEqual((national.system_matches, national.computed_absolute_m, national.agrees), (True, 1.6, True))
        (outdoor,) = datum.absolute_statements
        self.assertEqual((outdoor.system_matches, outdoor.relative_m), (False, None))


class QueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        partial, _ = one_plan("P0001", "10/40", "楼梯间现浇板配筋图", xs=[("1", 0.0), ("2", 60.0)])
        cls.skeleton = build(full_sheets() + [partial])

    def test_grid_ref_names_the_nearest_axes_and_the_bay(self) -> None:
        ref = self.skeleton.grid_ref(MAIN_FRAME, 13200.0, 14000.0)
        self.assertEqual(
            (ref.frame_id, ref.x_label, ref.x_offset_mm, ref.y_label, ref.y_offset_mm, ref.bay_x, ref.bay_y, ref.text),
            (MAIN_FRAME, "3", 1200.0, "C", -1000.0, ("3", "4"), ("B", "C"), "3+1200/C-1000"),
        )
        self.assertEqual(self.skeleton.grid_ref(MAIN_FRAME, 12000.0, 15000.0).text, "3/C")
        self.assertEqual(self.skeleton.grid_ref(MAIN_FRAME, 6000.0, 0.0).bay_x, ("2", "3"))
        outside = self.skeleton.grid_ref(MAIN_FRAME, -500.0, 30000.0)
        self.assertEqual((outside.text, outside.bay_x, outside.bay_y), ("1-500/D+6000", None, None))
        with self.assertRaises(KeyError):
            self.skeleton.grid_ref("nowhere", 0.0, 0.0)

    def test_to_frame_and_from_frame_never_extrapolate(self) -> None:
        registration = plan_view(self.skeleton, "01/40")
        x, y = self.skeleton.from_frame(MAIN_FRAME, 13200.0, 14000.0, "F0000", registration.view_key)
        self.assertEqual((round(x, 6), round(y, 6)), (282.0, 470.0))
        back = self.skeleton.to_frame("F0000", registration.view_key, x, y)
        self.assertEqual((round(back.x_mm, 6), round(back.y_mm, 6)), (13200.0, 14000.0))
        self.assertIsNone(self.skeleton.to_frame("F0000", registration.view_key, 5000.0, 5000.0))
        partial = plan_view(self.skeleton, "10/40")
        self.assertIsNone(self.skeleton.from_frame(MAIN_FRAME, 20000.0, 3000.0, "P0001", partial.view_key))
        self.assertIsNone(self.skeleton.from_frame("annex:none", 0.0, 0.0, "F0000", registration.view_key))
        self.assertIsNone(self.skeleton.to_frame("F0000", "no such view", 200.0, 400.0))

    def test_zones_at_and_views_at(self) -> None:
        self.assertEqual(self.skeleton.zones_at(MAIN_FRAME, 3000.0, 3000.0), ("zone:main:1-2/A-D", "zone:main"))
        self.assertEqual(self.skeleton.zones_at(MAIN_FRAME, 20000.0, 3000.0), ("zone:main",))
        self.assertEqual(self.skeleton.zones_at("annex:none", 0.0, 0.0), ())
        self.assertEqual([item.formal_number for item in self.skeleton.views_at(zone_id="zone:main:1-2/A-D")], ["01/40", "02/40", "03/40", "10/40"])
        self.assertEqual([item.formal_number for item in self.skeleton.views_at(zone_id="zone:main")], ["01/40", "02/40", "03/40", "10/40"])
        self.assertEqual([item.formal_number for item in self.skeleton.views_at(level_id="lv:main:7.750", zone_id="zone:main:1-2/A-D")], ["02/40"])
        self.assertEqual(self.skeleton.views_at(view_type="column_plan"), ())
        self.assertEqual(self.skeleton.zone("zone:main:1-2/A-D").views, (("P0001", "primary"),))
        self.assertEqual(self.skeleton.zone("zone:main").views, (("F0000", "primary"), ("F0001", "primary"), ("F0002", "primary")))

    def test_region_corners_map_both_ways_and_nothing_beyond(self) -> None:
        for registration in self.skeleton.registrations:
            for patch in registration.patches:
                x0, y0, x1, y1 = patch.region
                for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                    point = self.skeleton.to_frame(registration.drawing_id, registration.view_key, x, y)
                    self.assertIsNotNone(point, (registration.formal_number, x, y))
                    back = self.skeleton.from_frame(point.frame_id, point.x_mm, point.y_mm, registration.drawing_id, registration.view_key)
                    self.assertIsNotNone(back, (registration.formal_number, x, y))
                    self.assertAlmostEqual(back[0], x, delta=1e-6)
                    self.assertAlmostEqual(back[1], y, delta=1e-6)
                for x, y in ((x0 - 1e-3, y0), (x1 + 1e-3, y1), (x0, y0 - 1e-3), (x1, y1 + 1e-3)):
                    self.assertIsNone(self.skeleton.to_frame(registration.drawing_id, registration.view_key, x, y), (registration.formal_number, x, y))

    def test_titles_lie_outside_the_grid_and_members_widen_the_frame_zone(self) -> None:
        d = Draw("G0001", "10/40")
        plan(d, "标高4.150m处现浇板配筋图")
        d.rect(137, 317, 147, 327, "BASE-FB")
        d.rect(269, 389, 271, 391, "COLU")
        skeleton = build(full_sheets() + [d.sheet()])
        registration = plan_view(skeleton, "10/40")
        (patch,) = registration.patches
        self.assertIsNotNone(patch.grid_box)
        title = skeleton.to_frame("G0001", registration.view_key, 170.0, 282.0)
        self.assertEqual((title.inside_grid, skeleton.zones_at(MAIN_FRAME, title.x_mm, title.y_mm)), (False, ()))
        raft = skeleton.to_frame("G0001", registration.view_key, 142.0, 322.0)
        self.assertEqual((round(raft.x_mm, 6), round(raft.y_mm, 6), raft.inside_grid), (-800.0, -800.0, True))
        self.assertEqual(skeleton.zones_at(MAIN_FRAME, raft.x_mm, raft.y_mm), ("zone:main",))
        self.assertEqual(skeleton.zone("zone:main").bbox_mm, (-1300.0, -1300.0, 31000.0, 24000.0))
        self.assertEqual(self.skeleton.zone("zone:main").bbox_mm, (0.0, 0.0, 31000.0, 24000.0))


class MemoryPort:
    """Synthetic sheets behind the sheet-entity port; a drawing whose rows are None is missing."""

    def __init__(self, drawings: dict[str, tuple[str, list[dict] | None]]) -> None:
        self.drawings = dict(drawings)

    def drawing_ids(self) -> tuple[str, ...]:
        return tuple(self.drawings)

    def resolve_drawing_id(self, token: str) -> str | None:
        return next((key for key, (number, _) in self.drawings.items() if token in {key, number}), None)

    def drawing_info(self, drawing_id: str) -> dict:
        return {"drawing_id": drawing_id, "number": self.drawings[drawing_id][0], "title": "测试结构平面图", "aliases": []}

    def sheet_index(self, drawing_id: str) -> dict:
        return {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": f"fixture-{drawing_id}"}

    def iter_entity_rows(self, drawing_id: str):
        yield from self.drawings[drawing_id][1] or ()

    def sheet_context(self, drawing_id: str) -> dict:
        return {}

    def cache_token(self, drawing_id: str):
        return ("memory", id(self), drawing_id) if self.drawings[drawing_id][1] is not None else None


class RelabelPort:
    """``inner`` with the texts of some handles of one drawing rewritten (None: the text removed)."""

    def __init__(self, inner, drawing_id: str, edits: dict[str, str | None]) -> None:
        self.inner, self.drawing_id, self.edits = inner, drawing_id, edits

    def __getattr__(self, name: str):
        return getattr(self.inner, name)

    def _rows(self) -> list[dict]:
        out = []
        for row in self.inner.iter_entity_rows(self.drawing_id):
            handle = str(row.get("handle", "")).upper()
            if handle not in self.edits:
                out.append(row)
                continue
            new = self.edits[handle]
            if new is None:
                continue
            row = json.loads(json.dumps(row))
            old = row["text"]["content"]
            row["text"]["content"] = new
            for op in row.get("draw_ops") or []:
                label = op.get("label") if isinstance(op, dict) else None
                if isinstance(label, dict) and label.get("text") == old:
                    label["text"] = new
            out.append(row)
        return out

    def iter_entity_rows(self, drawing_id: str):
        return iter(self._rows()) if drawing_id == self.drawing_id else self.inner.iter_entity_rows(drawing_id)

    def sheet_index(self, drawing_id: str) -> dict:
        index = dict(self.inner.sheet_index(drawing_id) or {})
        if drawing_id == self.drawing_id:
            rows = json.dumps(self._rows(), sort_keys=True, ensure_ascii=False)
            index["artifact_fingerprint"] = "relabel:" + hashlib.sha256(rows.encode("utf-8")).hexdigest()
        return index

    def cache_token(self, drawing_id: str):
        token = self.inner.cache_token(drawing_id)
        return ("relabel", token) if drawing_id == self.drawing_id else token


class BuildTests(unittest.TestCase):
    def test_two_builds_are_byte_identical_whatever_the_sheet_order(self) -> None:
        sheets = synthetic_sheets()
        first = build(sheets).to_json()
        self.assertEqual(first, build(list(reversed(sheets))).to_json())
        self.assertEqual(first, build(sheets).to_json())
        data = json.loads(first)
        self.assertTrue(data["fingerprint"].startswith("sha256:"))
        self.assertEqual((data["skeleton_version"], data["reader_version"]), (skeleton_module.SKELETON_VERSION, skeleton_module.READER_VERSION))
        self.assertEqual(sorted(data), [
            "datum", "fingerprint", "flags", "frames", "levels", "missing_sheets", "reader_version", "registrations", "schedules", "skeleton_version",
            "zones",
        ])

    def test_hash_seed_does_not_change_the_result(self) -> None:
        code = f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parent)!r}); import test_skeleton; print(test_skeleton.synthetic_digest())"
        digests = {synthetic_digest()}
        for seed in ("0", "4242"):
            env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONDONTWRITEBYTECODE": "1"}
            done = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            digests.add(done.stdout.strip())
        self.assertEqual(len(digests), 1, digests)

    def test_fingerprint_follows_sheet_content_and_statements(self) -> None:
        sheets = full_sheets()
        base = build(sheets)
        d = Draw("F0000", "01/40")
        plan(d, FULL_TITLES[0], ox=FULL_ORIGINS[0][0], oy=FULL_ORIGINS[0][1])
        revised = build([d.sheet(revision="fixture-F0000-r2")] + sheets[1:])
        self.assertNotEqual(base.fingerprint, revised.fingerprint)
        self.assertEqual(base.to_dict()["frames"], revised.to_dict()["frames"])
        self.assertEqual(build(sheets).fingerprint, base.fingerprint)
        injected = build(sheets, level_statements=[statement("F0000", "01/40", value_m=4.15, written="4.150")])
        self.assertNotEqual(base.fingerprint, injected.fingerprint)
        d = Draw("F0002", "03/40")
        plan(d, FULL_TITLES[2], ox=FULL_ORIGINS[2][0], oy=FULL_ORIGINS[2][1])
        self.assertNotEqual(build(sheets[:2] + [d.sheet(revision="fixture-F0002-r2")]).fingerprint, base.fingerprint)
        other = UnitFactor(STATUS_PROVEN, MM, ("other",), (), None, None, None)
        self.assertNotEqual(build(sheets, {"F0001": other}).fingerprint, base.fingerprint)

        def unrevised(points: list[tuple[float, float]], roles: dict[str, str] | None = None):
            d = Draw("U0001", "10/40")
            plan(d, "楼梯间现浇板配筋图", xs=[("1", 0.0), ("2", 60.0)])
            d.polyline(points, "BEAM")
            if roles is None:
                return d.unrevised_sheet()
            return build_sheet(d.drawing_id, d.rows, index={"frame_bbox": [0.0, 0.0, 1189.0, 841.0]}, formal_number=d.formal_number, title=d.sheet_title,
                               layer_roles=roles)

        zigzag = [(160.0, 340.0), (200.0, 340.0), (160.0, 380.0), (200.0, 380.0)]
        u_shape = [(160.0, 340.0), (160.0, 380.0), (200.0, 380.0), (200.0, 340.0)]
        first = build(sheets + [unrevised(zigzag)])
        self.assertEqual(build(sheets + [unrevised(zigzag)]).fingerprint, first.fingerprint)
        self.assertNotEqual(build(sheets + [unrevised(u_shape)]).fingerprint, first.fingerprint)
        roles = {**layer_role_table(), "UNUSED-LAYER": "note"}
        self.assertNotEqual(build(sheets + [unrevised(zigzag, roles)]).fingerprint, first.fingerprint)

    def test_records_are_frozen(self) -> None:
        skeleton = build(full_sheets())
        with self.assertRaises(FrozenInstanceError):
            skeleton.frames[0].frame_id = "other"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            skeleton.levels[0].value_m = 1.0  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            skeleton.fingerprint = "sha256:x"  # type: ignore[misc]
        self.assertEqual(skeleton, replace(skeleton))
        with self.assertRaises(TypeError):
            skeleton._index["frames"]["other"] = None  # type: ignore[index]
        with self.assertRaises(TypeError):
            skeleton._index["other"] = {}  # type: ignore[index]
        copy = pickle.loads(pickle.dumps(skeleton))
        self.assertEqual((copy, copy.to_json()), (skeleton, skeleton.to_json()))
        self.assertEqual(copy.level("lv:main:4.150"), skeleton.level("lv:main:4.150"))

    def test_sheets_once_each_and_numbers_resolved_only_when_unique(self) -> None:
        sheets = full_sheets()
        self.assertEqual(build(sheets + [sheets[0]]).to_json(), build(sheets).to_json())
        d = Draw("F0000", "01/40")
        plan(d, FULL_TITLES[0], ox=FULL_ORIGINS[0][0], oy=FULL_ORIGINS[0][1])
        d.text("另一版本", 600, 700, 5)
        with self.assertRaises(ValueError):
            build(sheets + [d.sheet(revision="fixture-F0000-b")])
        twin, _ = one_plan("T0001", "01/40", "楼梯间现浇板配筋图", xs=[("1", 0.0), ("2", 60.0)])
        skeleton = build(sheets + [twin])
        self.assertIn("duplicate_formal_number:01/40", skeleton.flags)
        with self.assertRaises(KeyError):
            skeleton.registration("01/40", "primary")
        self.assertEqual(skeleton.registration("T0001", "primary").formal_number, "01/40")
        self.assertEqual(skeleton.registration("02/40", "primary").drawing_id, "F0001")

    def test_build_through_a_port_lists_missing_sheets(self) -> None:
        drawings = {}
        for position, ((ox, oy), title) in enumerate(zip(FULL_ORIGINS, FULL_TITLES)):
            d = Draw(f"F{position:04d}", f"{position + 1:02d}/40")
            plan(d, title, ox=ox, oy=oy)
            drawings[d.drawing_id] = (d.formal_number, d.rows)
        drawings["GONE1"] = ("09/40", None)
        port = MemoryPort(drawings)
        skeleton = build_skeleton(port)
        self.assertEqual(skeleton.missing_sheets, (("GONE1", "SheetNotFound"),))
        self.assertEqual(sorted({item.drawing_id for item in skeleton.registrations}), ["F0000", "F0001", "F0002"])
        key = (
            skeleton_module.READER_VERSION, skeleton_module.SKELETON_VERSION, skeleton_module._roles_digest(layer_role_table()),
            ("F0000", ("memory", id(port), "F0000")), ("F0001", ("memory", id(port), "F0001")), ("F0002", ("memory", id(port), "F0002")),
            ("GONE1", None),
        )
        self.assertEqual(skeleton_cache_key(port), key)
        statements = [statement("F0000", "01/40", value_m=4.15, written="4.150")]
        self.assertEqual(skeleton_cache_key(port, level_statements=statements), key + (("level_statements", skeleton_module._statements_digest(statements)),))
        self.assertNotEqual(skeleton_cache_key(port, level_statements=[]), key)
        self.assertEqual(build_skeleton(port).to_json(), skeleton.to_json())


@unittest.skipUnless((REAL_OUTPUTS / "presenter-view").is_dir(), "outputs/official-structure is not present")
class RealProjectTests(unittest.TestCase):
    """The 33-sheet set: design 11.2 and GK-1 … GK-10."""

    @classmethod
    def setUpClass(cls) -> None:
        from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort

        cls.port = CompilerSheetEntityPort(REAL_OUTPUTS)
        clear_sheet_cache()
        started = time.perf_counter()
        cpu_started = time.process_time()
        cls.skeleton = build_skeleton(cls.port)
        cls.cold_cpu_seconds = time.process_time() - cpu_started
        cls.cold_seconds = time.perf_counter() - started
        cls.views = [view for drawing_id in cls.port.drawing_ids() for view in split_sheet(load_sheet(cls.port, drawing_id)).views]

    def numbered(self, formal_number: str, *, plans_only: bool = True) -> list:
        return [item for item in self.skeleton.registrations if item.formal_number == formal_number and (item.is_plan or not plans_only)]

    def test_counts_of_design_11_2(self) -> None:
        registrations = self.skeleton.registrations
        self.assertEqual(len(self.port.drawing_ids()), 33)
        self.assertEqual(len(registrations), len(self.views))
        self.assertEqual(sum(1 for view in self.views if view.axes), 50)
        plans = [item for item in registrations if item.is_plan]
        self.assertEqual(len(plans), 37)
        self.assertEqual(sum(1 for item in plans if item.unit is not None and item.unit.proven and item.unit.mm_per_unit == 100.0), 35)
        self.assertEqual(self.skeleton.missing_sheets, ())
        main = [patch for item in registrations if item.frame_id == MAIN_FRAME for patch in item.patches]
        self.assertTrue(all(-4.83e6 <= patch.tx_mm <= -3.79e6 and -14.94e6 <= patch.ty_mm <= -14.38e6 for patch in main))
        titled = [item for item in registrations if item.level.kind != "none"]
        self.assertEqual(len(titled), 33)
        kinds = {}
        for item in titled:
            kinds[(item.view_type, item.level.kind)] = kinds.get((item.view_type, item.level.kind), 0) + 1
        self.assertEqual(kinds, {("beam_plan", "single"): 13, ("slab_plan", "single"): 11, ("column_plan", "range"): 9})
        statuses = {}
        for item in titled:
            statuses[item.level.status] = statuses.get(item.level.status, 0) + 1
        self.assertEqual(statuses, {LEVEL_STATED: 23, LEVEL_BORROWED: 2, LEVEL_UNRESOLVED: 8})

    def test_gk1_main_frame(self) -> None:
        frame = self.skeleton.frame(MAIN_FRAME)
        expected_x = [0, 8320, 18420, 28520, 38620, 48720, 58820, 68920, 79020, 87340]
        expected_y = [0, 8000, 15000, 28000, 41000, 48000, 56000]
        self.assertEqual([axis.label for axis in frame.axes_x], [str(number) for number in range(1, 11)])
        self.assertEqual([axis.label for axis in frame.axes_y], list("ABCDEFG"))
        for axis, value in zip(frame.axes_x + frame.axes_y, expected_x + expected_y):
            self.assertAlmostEqual(axis.coord_mm, value, delta=0.01)
        self.assertEqual((frame.origin, frame.flags, frame.located_in), (("1", "A"), (), None))

    def test_gk2_every_labelled_plan_is_registered_within_tolerance(self) -> None:
        labelled = [item for item in self.skeleton.registrations if item.frame_id == MAIN_FRAME]
        self.assertEqual(len(labelled), 27)
        counts = {}
        for item in labelled:
            counts[item.status] = counts.get(item.status, 0) + 1
        self.assertEqual(counts, {STATUS_REGISTERED: 20, STATUS_PATCHED: 5, STATUS_LABEL_CONFLICT: 2})
        residuals = [patch.residual_mm for item in labelled for patch in item.patches]
        self.assertLessEqual(max(residuals), 0.002)

    def test_gk3_break_lines(self) -> None:
        patched = [item for item in self.skeleton.registrations if item.status == STATUS_PATCHED]
        self.assertEqual(sorted(item.formal_number for item in patched), ["11/33", "29/33", "29/33", "30/33", "30/33"])
        self.assertEqual(self.numbered("11/33")[0].status, STATUS_PATCHED)
        for item in patched:
            self.assertEqual((len(item.patches), len(item.breaks)), (2, 1), item.view_key)
            (line,) = item.breaks
            expected = ("y", ("B", "F")) if item.formal_number == "30/33" else ("x", ("2", "9"))
            self.assertEqual((line.orientation, line.between, line.basis), expected + ("break_symbol",))
            self.assertEqual(len(line.handles), 6)
            region = item.patches[0].region
            middle = (line.band[0] + line.band[1]) / 2
            point = (middle, (region[1] + region[3]) / 2) if line.orientation == "x" else ((region[0] + region[2]) / 2, middle)
            self.assertIsNone(self.skeleton.to_frame(item.drawing_id, item.view_key, *point))
        omitted = sorted(round(item.breaks[0].omitted_mm) for item in patched)
        self.assertEqual(omitted, [19789, 20838, 52519, 54635, 55400])

    def test_gk4_axis_label_conflicts(self) -> None:
        for number, drawing_id, first in (("18/33", "548DB", ("543AE", "54448")), ("22/33", "378D2", ("31EE0", "31F79"))):
            (item,) = self.numbered(number)
            self.assertEqual((item.drawing_id, item.status), (drawing_id, STATUS_LABEL_CONFLICT))
            self.assertIn(FLAG_LABEL_CONFLICT, item.flags)
            self.assertEqual(
                [(conflict.drawn_label, conflict.frame_label) for conflict in item.label_conflicts],
                [("6", "5"), ("7", "6"), ("8", "7"), ("9", "8"), ("10", "9")],
            )
            self.assertTrue(set(first) <= set(item.label_conflicts[0].handles))
            self.assertEqual(item.extent.x_range, ("1", "10"))
        (correct,) = self.numbered("21/33")
        self.assertEqual(correct.status, STATUS_REGISTERED)

    def test_gk5_annex_has_its_own_frame(self) -> None:
        annex = self.numbered("33/33")
        self.assertEqual(len(annex), 8)
        self.assertEqual({(item.status, item.frame_id) for item in annex}, {(STATUS_OWN_FRAME, "annex:6D11D")})
        frame = self.skeleton.frame("annex:6D11D")
        self.assertIsNone(frame.located_in)
        self.assertEqual([round(axis.coord_mm, 3) for axis in frame.axes_x], [0.0, 3600.0, 7200.0])
        self.assertEqual([round(axis.coord_mm, 3) for axis in frame.axes_y], [0.0, 2820.0, 5640.0, 8460.0, 11280.0])
        self.assertNotIn("6D11D", {drawing_id for drawing_id, _ in self.skeleton.frame(MAIN_FRAME).views})

    def test_gk6_stair_layouts_are_unregistered(self) -> None:
        stairs = self.numbered("32/33")
        self.assertEqual(len(stairs), 2)
        for item in stairs:
            self.assertEqual(item.status, STATUS_UNREGISTERED)
            self.assertTrue(item.reason.startswith("unit_unresolved"), item.reason)

    def test_gk7_level_table(self) -> None:
        main = {
            level.value_m: level
            for level in self.skeleton.levels
            if level.frame_id == MAIN_FRAME and level.nature == "structural" and level.value_m is not None
        }
        design = {-0.05, 4.15, 7.75, 11.5, 12.0, 15.25, 18.85, 22.5, 26.2, 28.25, 31.6}
        self.assertTrue(design <= set(main))
        self.assertEqual(set(main) - design, {7.7, 15.2, 22.45, 30.4, 33.7})

        def cited(value: float, number: str, handle: str) -> bool:
            return any(source.formal_number == number and handle in source.handles and source.status == LEVEL_STATED for source in main[value].sources)

        self.assertTrue(cited(22.5, "10/33", "58AB2"))
        self.assertTrue(cited(22.5, "27/33", "24862"))
        self.assertEqual(main[22.5].value_range_m, (22.5, 23.0))
        self.assertTrue(cited(28.25, "29/33", "3BD3C"))
        self.assertTrue(cited(26.2, "11/33", "58AB5"))
        self.assertTrue(cited(31.6, "11/33", "58AD4"))
        self.assertEqual(main[12.0].role, ROLE_MEMBER)
        self.assertEqual({main[value].role for value in (-0.05, 4.15, 7.75, 11.5, 15.25, 18.85)}, {ROLE_FLOOR})
        self.assertEqual({main[value].role for value in (22.5, 26.2, 31.6)}, {ROLE_ROOF})
        annex = sorted(level.value_m for level in self.skeleton.levels if level.frame_id == "annex:6D11D" and level.value_m is not None)
        self.assertEqual(annex, [-0.05, 7.65, 15.15])
        bottoms = {level.value_m: level for level in self.skeleton.levels if level.nature == "bottom"}
        self.assertEqual(sorted(bottoms), [-3.1, -3.0, -2.0])
        self.assertTrue(any("80B53" in source.handles for source in bottoms[-2.0].sources))
        self.assertTrue(any("80B5F" in source.handles for source in bottoms[-3.1].sources))

    def test_gk8_datum(self) -> None:
        datum = self.skeleton.datum
        self.assertEqual((datum.absolute_m, datum.system, datum.status), (4.7, "85国家高程", "stated"))
        self.assertEqual([(source[1], source[2]) for source in datum.sources], [("01/33", ("94094",))])
        checks = {check.relative_m: check for check in datum.checks}
        self.assertTrue(checks[-3.1].agrees and checks[-2.0].agrees)
        self.assertEqual((checks[-3.1].stated_absolute_m, checks[-2.0].stated_absolute_m), (1.6, 2.7))
        self.assertEqual(
            [(item.handles, item.subject, item.absolute_m, item.relative_m) for item in datum.absolute_statements],
            [(("94093",), "室外地坪", 4.5, -0.2)],
        )

    def test_gk9_columns_land_on_one_frame_position(self) -> None:
        from cdm_ir.disciplines.structure.extractors.readers.column_bind import group_column_runs
        from cdm_ir.disciplines.structure.extractors.readers.column_plan import read_column_plan

        instances = []
        for view in self.views:
            if view.view_type == "column_plan":
                registration = self.skeleton.registration(view.drawing_id, view.key)
                instances.extend(read_column_plan(view, unit=registration.unit, port=self.port).instances)
        self.assertEqual(len(instances), 262)
        placed = {}
        for instance in instances:
            box = instance.outline.bbox
            placed[id(instance)] = self.skeleton.to_frame(instance.drawing_id, instance.view_key, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        main = [instance for instance in instances if placed[id(instance)] is not None and placed[id(instance)].frame_id == MAIN_FRAME]
        self.assertEqual(len(main), 244)
        self.assertEqual(sum(1 for point in placed.values() if point is not None and point.frame_id == "annex:6D11D"), 18)
        runs, ungrouped = group_column_runs(main, building=MAIN_FRAME)
        self.assertEqual((len(runs), len(ungrouped)), (74, 0))
        spreads = []
        for run in runs:
            if len({(member.drawing_id, member.view_key) for member in run.members}) < 2:
                continue
            points = [placed[id(member)] for member in run.members]
            mx, my = statistics.median(point.x_mm for point in points), statistics.median(point.y_mm for point in points)
            spreads.append(max(max(abs(point.x_mm - mx), abs(point.y_mm - my)) for point in points))
        self.assertEqual(len(spreads), 68)
        self.assertAlmostEqual(statistics.median(spreads), 0.0, delta=1e-6)
        self.assertEqual(sum(1 for value in spreads if value <= 1.0), 42)
        self.assertEqual(sum(1 for value in spreads if value <= 50.0 + 1e-6), 62)
        self.assertEqual(sum(1 for value in spreads if 75.0 - 1e-6 <= value <= 100.0 + 1e-6), 6)

    def test_gk10_nothing_is_guessed(self) -> None:
        for level in self.skeleton.levels:
            if "基础顶面" in level.names:
                self.assertEqual((level.value_m, level.status), (None, LEVEL_UNRESOLVED))
            if level.status == LEVEL_UNRESOLVED:
                self.assertIsNone(level.value_m)
            if level.value_m is not None:
                self.assertTrue(any(source.status == LEVEL_STATED for source in level.sources), level.level_id)
        named = [item for number in ("28/33", "29/33", "30/33") for item in self.numbered(number)]
        self.assertEqual(len(named), 5)
        self.assertEqual({item.level.status for item in named}, {LEVEL_UNRESOLVED})
        for number in ("07/33", "08/33", "33/33"):
            lower = [end for item in self.numbered(number) for end in item.level.ends if end.name == "基础顶面"]
            self.assertTrue(lower)
            self.assertEqual({(end.status, end.value_m) for end in lower}, {(LEVEL_UNRESOLVED, None)})
        borrowed = [item.formal_number for item in self.skeleton.registrations if item.level.status == LEVEL_BORROWED]
        self.assertEqual(sorted(borrowed), ["11/33", "27/33"])

    def test_a_default_beam_note_contradicting_its_title(self) -> None:
        level = self.skeleton.level("lv:main:4.150")
        (wrong,) = [source for source in level.sources if source.formal_number == "22/33"]
        self.assertEqual((wrong.handles, wrong.status, wrong.flags), (("3C139",), LEVEL_CONTRADICTS_TITLE, ("view_title_states:11.500",)))
        self.assertEqual((level.status, level.support, level.role), (LEVEL_STATED, 5, ROLE_FLOOR))
        self.assertEqual(plan_view(self.skeleton, "22/33").level.level_ids, ("lv:main:11.500",))

    def test_room_levels_name_no_zone_and_no_role(self) -> None:
        for value in ("7.700", "15.200", "22.450"):
            level = self.skeleton.level(f"lv:main:{value}")
            self.assertEqual((level.zone_status, level.zone_id, level.zone_ids, level.role, level.status), ("room_only", None, ("zone:main",), None, LEVEL_STATED), value)
        self.assertEqual(self.skeleton.level("lv:main:7.750").zone_status, "one")

    def test_axis_scoped_notes_on_29_33_and_30_33(self) -> None:
        stair = self.skeleton.level("lv:main:28.250")
        self.assertEqual((stair.zone_id, stair.zone_status, stair.role), ("zone:main:9-10/A-G", "one", ROLE_FLOOR))
        self.assertIn("axis_scoped_note", {item[0] for item in self.skeleton.zone("zone:main:9-10/A-G").derived_from})
        top = self.skeleton.level("lv:main:31.600:architectural")
        self.assertEqual((top.zone_id, top.zone_ids, top.zone_status), (None, ("zone:main:9-10/A-B", "zone:main:9-10/F-G"), "several"))
        finish = self.skeleton.level("lv:main:26.200:architectural")
        self.assertEqual(([source.handles for source in finish.sources], finish.zone_id), ([("3B62C",)], "zone:main:1-2/A-G"))
        self.assertEqual({source.nature for source in self.skeleton.level("lv:main:26.200").sources}, {"structural"})

    def test_a_relabelled_20_33_reads_as_a_label_conflict_not_a_break(self) -> None:
        sheet = load_sheet(self.port, "20/33")
        view = next(view for view in split_sheet(sheet).views if view.kind == "plan")
        shift = {"5": "6", "6": "7", "7": "8", "8": "9"}
        edits: dict[str, str | None] = {}
        for axis in view.axes:
            if axis.orientation == "vertical" and axis.label in (*shift, "9", "10"):
                for handle in axis.label_handles:
                    edits[handle] = shift.get(axis.label)
        self.assertGreaterEqual(len(edits), 6)
        skeleton = build_skeleton(RelabelPort(self.port, sheet.drawing_id, edits))
        relabelled = skeleton.registration(sheet.drawing_id, view.key)
        true = self.skeleton.registration(sheet.drawing_id, view.key)
        self.assertEqual((true.status, relabelled.status, relabelled.breaks), (STATUS_REGISTERED, STATUS_LABEL_CONFLICT, ()))
        self.assertEqual([(item.drawn_label, item.frame_label) for item in relabelled.label_conflicts], [("6", "5"), ("7", "6"), ("8", "7"), ("9", "8")])
        x0, y0, x1, y1 = true.patches[0].region
        for share in (0.05, 0.3, 0.55, 0.8, 0.95):
            x, y = x0 + share * (x1 - x0), y0 + share * (y1 - y0)
            moved, right = skeleton.to_frame(sheet.drawing_id, view.key, x, y), self.skeleton.to_frame(sheet.drawing_id, view.key, x, y)
            self.assertEqual(moved.frame_id, right.frame_id)
            self.assertAlmostEqual(moved.x_mm, right.x_mm, delta=1e-6)
            self.assertAlmostEqual(moved.y_mm, right.y_mm, delta=1e-6)
        self.assertEqual(
            [(item.drawing_id, item.view_key, item.status, item.reason, item.flags) for item in skeleton.registrations if item.drawing_id != sheet.drawing_id],
            [(item.drawing_id, item.view_key, item.status, item.reason, item.flags) for item in self.skeleton.registrations if item.drawing_id != sheet.drawing_id],
        )
        moved_frame, frame = skeleton.frame(MAIN_FRAME), self.skeleton.frame(MAIN_FRAME)
        self.assertEqual([axis.label for axis in moved_frame.axes_x + moved_frame.axes_y], [axis.label for axis in frame.axes_x + frame.axes_y])
        for moved_axis, axis in zip(moved_frame.axes_x + moved_frame.axes_y, frame.axes_x + frame.axes_y):
            self.assertAlmostEqual(moved_axis.coord_mm, axis.coord_mm, delta=1e-6)

    def test_break_symbols_are_found_exactly_where_drawn(self) -> None:
        breaks = {(item.drawing_id, item.view_key, line.orientation, line.between) for item in self.skeleton.registrations for line in item.breaks}
        found, bays = set(), 0
        for view in self.views:
            if view.kind != "plan":
                continue
            for orientation in ("x", "y"):
                labelled = sorted((axis for axis in skeleton_module._lines(view, orientation, include_stubs=True) if axis.label), key=lambda axis: axis.coord)
                for left, right in zip(labelled, labelled[1:]):
                    if right.coord - left.coord <= 0:
                        continue
                    bays += 1
                    if skeleton_module._break_symbol(view, orientation, left.coord, right.coord) is not None:
                        found.add((view.drawing_id, view.key, orientation, (left.label, right.label)))
        self.assertEqual((bays, len(breaks)), (329, 5))
        self.assertEqual(found, breaks)

    def test_members_lie_in_their_grid_and_a_zone_titles_and_notes_outside_the_grid(self) -> None:
        members = 0
        for view in self.views:
            registration = self.skeleton.registration(view.drawing_id, view.key)
            if not registration.registered:
                continue
            self.assertTrue(all(patch.grid_box is not None for patch in registration.patches), registration.formal_number)
            for box in [view.title.bbox] * (view.title is not None) + [note.bbox for note in view.notes]:
                point = self.skeleton.to_frame(view.drawing_id, view.key, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
                self.assertFalse(point is not None and point.inside_grid, (registration.formal_number, box))
            for entity in view.entities:
                if entity.role not in skeleton_module.MEMBER_ROLES or entity.text:
                    continue
                point = self.skeleton.to_frame(view.drawing_id, view.key, (entity.bbox[0] + entity.bbox[2]) / 2, (entity.bbox[1] + entity.bbox[3]) / 2)
                if point is None:
                    continue
                members += 1
                self.assertTrue(point.inside_grid, (registration.formal_number, entity.handle))
                self.assertTrue(self.skeleton.zones_at(point.frame_id, point.x_mm, point.y_mm), (registration.formal_number, entity.handle))
        self.assertGreater(members, 15000)
        zone = self.skeleton.zone("zone:main")
        self.assertEqual([round(value) for value in zone.bbox_mm], [-1300, -1300, 88640, 57300])

    def test_patch_corners_map_both_ways(self) -> None:
        corners = 0
        for registration in self.skeleton.registrations:
            for patch in registration.patches:
                x0, y0, x1, y1 = patch.region
                for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                    point = self.skeleton.to_frame(registration.drawing_id, registration.view_key, x, y)
                    back = self.skeleton.from_frame(point.frame_id, point.x_mm, point.y_mm, registration.drawing_id, registration.view_key)
                    self.assertIsNotNone(back, (registration.formal_number, registration.view_key, x, y))
                    self.assertAlmostEqual(back[0], x, delta=1e-6)
                    self.assertAlmostEqual(back[1], y, delta=1e-6)
                    corners += 1
        self.assertEqual(corners, 160)

    def test_rebuilds_are_byte_identical_and_independent_of_hash_seed(self) -> None:
        first = self.skeleton.to_json()
        self.assertEqual(build_skeleton(self.port).to_json(), first)
        clear_sheet_cache()
        self.assertEqual(build_skeleton(self.port).to_json(), first)
        digest = hashlib.sha256(first.encode("utf-8")).hexdigest()
        code = (
            "import hashlib; from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort; "
            "from cdm_ir.disciplines.structure.extractors.readers.skeleton import build_skeleton; "
            f"print(hashlib.sha256(build_skeleton(CompilerSheetEntityPort({str(REAL_OUTPUTS)!r})).to_json().encode('utf-8')).hexdigest())"
        )
        runs = [
            subprocess.Popen([sys.executable, "-c", code], cwd=REPO_ROOT, env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONDONTWRITEBYTECODE": "1"},
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for seed in ("0", "31337")
        ]
        for run in runs:
            out, err = run.communicate(timeout=600)
            self.assertEqual(run.returncode, 0, err[-2000:])
            self.assertEqual(out.strip(), digest)

    def test_cold_build_within_budget(self) -> None:
        self.assertLessEqual(self.cold_cpu_seconds, 12.0)
        load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
        cpus = os.cpu_count() or 1
        if self.cold_seconds > 4.0 and load > cpus / 2:
            self.skipTest(f"cold build {self.cold_seconds:.2f} s with load average {load:.1f} on {cpus} CPUs")
        self.assertLessEqual(self.cold_seconds, 4.0)
