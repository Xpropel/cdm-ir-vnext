"""Runtime 3D assembly (``cdm_ir.scene3d``) on a synthetic project: a 3×3 grid frame, a column
plan, a slab plan, a wall plan, an unregistered view and a patched view with two pieces, with
hand-made extractor builds and stored wall rows. Covers the card checks, the registry, the
context's placement and vertical system, the sources, the junction rules, the scene package and
the service's cache and background answers."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from cdm_ir.disciplines.structure.extractors.readers import skeleton as sk
from cdm_ir.scene3d import cards as cardmod
from cdm_ir.scene3d import junctions, registry
from cdm_ir.scene3d.assemble import assemble
from cdm_ir.scene3d.cards import CardError, card_from_dict, component_id
from cdm_ir.scene3d.context import AssemblyContext, Unplaced
from cdm_ir.scene3d.scene import scene_objects, write_package
from cdm_ir.scene3d.service import RuntimeSceneService
from cdm_ir.scene3d.sources import columns as columns_source

TASK = "structure.shear_wall_members"
K = 100.0  # mm per drawing unit in every synthetic view


def _axis(label: str, coord: float) -> sk.FrameAxis:
    return sk.FrameAxis(label, coord, 3, ())


def _patch(region: tuple[float, float, float, float], tx: float, ty: float) -> sk.Patch:
    return sk.Patch("main", region, tx, ty, ("1", "A"), 0.0, "labels_and_spacing", K, grid_box=region)


def _end(end: str, written: str, name: str | None, value: float | None, level_id: str | None, status: str) -> sk.LevelEndRef:
    return sk.LevelEndRef(end, written, name, value, level_id, status)


FOUNDATION_END = _end("lower", "基础顶面", "基础顶面", None, "lv:main:name:基础顶面", "unresolved")


def _view(drawing: str, key: str, view_type: str, patches: tuple[sk.Patch, ...], level: sk.ViewLevel, status: str = "registered") -> sk.ViewRegistration:
    return sk.ViewRegistration(
        drawing_id=drawing, formal_number=f"{drawing}/9", view_key=key, view_index=0, kind="plan", view_type=view_type,
        title=None, unit=None, frame_id="main" if status != "unregistered" else None, patches=patches if status != "unregistered" else (),
        status=status, flags=(), reason=None if status != "unregistered" else "no labelled axes", residual_mm=0.0, breaks=(),
        label_conflicts=(), extent=None, level=level, zone_ids=(),
    )


def _level(level_id: str, value: float | None, role: str, nature: str = "structural", names: tuple[str, ...] = ()) -> sk.Level:
    return sk.Level(level_id, "main", names, value, None, nature, role, None, (), (), "stated" if value is not None else "unresolved")


def synthetic_skeleton() -> sk.ProjectSkeleton:
    frame = sk.Frame("main", ("1", "A"), (_axis("1", 0.0), _axis("2", 6000.0), _axis("3", 12000.0)),
                     (_axis("A", 0.0), _axis("B", 6000.0), _axis("C", 12000.0)), (), (), None, "labelled_axes", ())
    # drawing (x, y) → (x * 100 + tx, y * 100 + ty); every view draws the grid at its own place
    column_range = sk.ViewLevel("range", "基础顶面至标高4.150m", (), (FOUNDATION_END, _end("upper", "标高4.150m", None, 4.15, "lv:main:4.150", "stated")), "unresolved")
    slab_level = sk.ViewLevel("single", "标高4.150m处", (), (_end("at", "标高4.150m处", None, 4.15, "lv:main:4.150", "stated"),), "stated")
    wall_range = sk.ViewLevel("range", "基础顶面至标高-0.050m", (), (FOUNDATION_END, _end("upper", "标高-0.050m", None, -0.05, "lv:main:-0.050", "stated")), "unresolved")
    roof_level = sk.ViewLevel("single", "机房屋面", (), (_end("at", "机房屋面", "机房屋面", None, "lv:main:name:机房屋面", "unresolved"),), "unresolved")
    views = (
        _view("D1", "primary", "column_plan", (_patch((1000, 1000, 1200, 1200), -100000.0, -100000.0),), column_range),
        _view("D2", "primary", "slab_plan", (_patch((2000, 1000, 2200, 1200), -200000.0, -100000.0),), slab_level),
        _view("D3", "primary", "column_plan", (), column_range, status="unregistered"),
        _view("D4", "pool", "wall_plan", (_patch((2900, 900, 3200, 1200), -300000.0, -100000.0),), wall_range),
        _view("D5", "primary", "slab_plan", (_patch((4000, 1000, 4060, 1200), -400000.0, -100000.0), _patch((4070, 1000, 4200, 1200), -400000.0 - 2000.0, -100000.0)), slab_level),
        _view("D6", "primary", "slab_plan", (_patch((5000, 1000, 5200, 1200), -500000.0, -100000.0),), roof_level),
    )
    levels = (
        _level("lv:main:-3.100:bottom", -3.1, "foundation", "bottom"),
        _level("lv:main:-0.050", -0.05, "floor"),
        _level("lv:main:4.150", 4.15, "floor"),
        _level("lv:main:name:基础顶面", None, "foundation", names=("基础顶面",)),
        _level("lv:main:name:机房屋面", None, "roof", names=("机房屋面",)),
    )
    return sk.ProjectSkeleton("fp", (frame,), views, levels, (), None, ())


def _fact(kind: str, key: str, drawing: str, value: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(kind=kind, key=key, drawing_id=drawing, value=value)


def column_fact(key: str, drawing: str, centre: tuple[float, float], mark: str = "KZ-1", b: float = 600.0, h: float = 400.0) -> SimpleNamespace:
    cx, cy = centre
    hx, hy = b / K / 2, h / K / 2
    return _fact("column_instance", key, drawing, {
        "drawing_id": drawing, "formal_number": f"{drawing}/9", "view_key": "primary", "view_title": "基础顶面至标高4.150m柱平面定位图",
        "mark": {"value": mark, "handles": ["M1"]}, "outline": {"kind": "rect", "handles": ["H1"], "bbox": [cx - hx, cy - hy, cx + hx, cy + hy]},
        "center": [cx, cy], "section_mm": {"status": "measured", "b": b, "h": h, "diameter": None},
        "grid": {"label": "2/B", "offset_mm": [0.0, 0.0]},
        "elevation_range": {"raw": "基础顶面至标高4.150m", "lower": {"name": "基础顶面", "value_m": None}, "upper": {"name": None, "value_m": 4.15}},
        "schedule": {"agreement": "agree", "rows": [{"section": f"{b:g}x{h:g}"}]},
    })


def slab_fact(key: str, drawing: str, box: tuple[float, float, float, float], *, classification: str = "slab", top: float | None = 4.15, thickness: float | None = 120.0) -> SimpleNamespace:
    x0, y0, x1, y1 = box
    return _fact("slab_panel", key, drawing, {
        "drawing_id": drawing, "formal_number": f"{drawing}/9", "view_key": "primary", "panel_key": key,
        "classification": {"value": classification},
        "geometry": {"outline": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], "holes": [], "boundary_handles": ["B1"], "area_m2": 1.0},
        "thickness_mm": {"value": thickness, "basis": "sheet_note_default", "handles": ["N1"]},
        "top_elevation_m": {"value": top, "basis": "sheet_note_default" if top is not None else "missing", "handles": ["N1"] if top is not None else []},
        "grid_bay": {"x": ["1", "2"], "y": ["A", "B"]},
    })


def raft_fact() -> SimpleNamespace:
    # frame box -1000..13000 × -1000..13000 drawn on D4 (pool view origin at (3000, 1000))
    outline = [[2990, 990], [3130, 990], [3130, 1130], [2990, 1130]]
    return _fact("slab_instance", "ground.slab-instance:raft", "D4", {
        "mark": "BPB01", "slab_kind": "raft", "drawing_id": "D4", "formal_number": "D4/9",
        "occurrences": [{"drawing_id": "D4", "formal_number": "D4/9", "view_key": "pool", "outline": outline, "outline_handles": ["R1"]}],
        "thickness_mm": {"value": 600.0}, "bottom_elevation_m": {"value": -3.1, "basis": "adjacent_text", "drawing_id": "D4", "handles": ["R2"]},
        "top_elevation_m": {"value": -2.5, "basis": "derived_bottom_plus_thickness"},
        "concrete": {"value": "C35"}, "impermeability": {"value": "P8", "status": "corroborated"},
        "handles_by_drawing": {"D4": ["R1", "R2"]}, "size_mm": [14000, 14000], "grid": {},
    })


def wall_rows() -> list[dict[str, Any]]:
    # pack mm on D4: drawing = pack / 100 + origin (2900, 900); the pool view's frame mm = drawing * 100 - (300000, 100000)
    account = {"category": "sheet_account", "drawing_id": "D4", "pack_hash": "sha256:pack", "hints": [
        {"category": "wall", "mark": None, "orientation": "V", "evidence_refs": ["cad:D4:C1", "cad:D4:C2"]},
    ], "grid": {"plan_views": [["pool", 0, 0, 40000, 40000]]}}
    wall = {"category": "wall", "drawing_id": "D4", "mark": "Q-1", "orientation": "H", "thickness_mm": 300, "table_thickness_mm": 300,
            "centre_line_mm": 10000 + 6000, "run_mm": [10000 + 450, 10000 + 5700],
            "run_start": {"grid": "1/B", "offset_x_mm": 450, "offset_y_mm": 0}, "run_end": {"grid": "2/B", "offset_x_mm": -300, "offset_y_mm": 0},
            "evidence_refs": ["cad:D4:W1", "cad:D4:W2", "cad:D4:W3"], "assist_ref": "assist:x@1", "checks": ["closed_ids"]}
    column = {"category": "wall_column", "drawing_id": "D4", "mark": "YBZ-1", "shape": "矩形", "size_x_mm": 600, "size_y_mm": 600,
              "centre_mm": [10000 + 6000, 10000 + 6000], "view": "pool", "grid": "2/B", "offset_x_mm": 0, "offset_y_mm": 0,
              "evidence_refs": ["cad:D4:P1", "cad:D4:P2"], "assist_ref": "assist:x@1", "checks": ["closed_ids"]}
    return [account, wall, column]


class _Sheet:
    def __init__(self) -> None:
        # the wall column's body: drawing units around (3060, 1060), 6 × 6 units
        ring = ((3057.0, 1057.0), (3063.0, 1057.0), (3063.0, 1063.0), (3057.0, 1063.0))
        self.entities = (SimpleNamespace(handle="P1", owner_handle="P1", closed=True, points=ring, bulges=()),)


def make_ctx(**overrides: Any) -> AssemblyContext:
    columns = SimpleNamespace(instances=[
        column_fact("ground.column-instance:c1", "D1", (1060.0, 1060.0)),
        column_fact("ground.column-instance:c2", "D3", (1060.0, 1060.0)),
    ])
    slabs = SimpleNamespace(panels=[
        slab_fact("ground.slab-panel:s1", "D2", (2000.0, 1000.0, 2060.0, 1060.0)),
        slab_fact("ground.slab-panel:void", "D2", (2060.0, 1000.0, 2120.0, 1060.0), classification="void"),
        slab_fact("ground.slab-panel:odd", "D2", (2060.0, 1060.0, 2120.0, 1120.0), classification="unresolved"),
        slab_fact("ground.slab-panel:split", "D5", (4050.0, 1000.0, 4080.0, 1060.0)),
        slab_fact("ground.slab-panel:roof", "D6", (5000.0, 1000.0, 5060.0, 1060.0), top=None),
    ], instances=[raft_fact()])
    rows = wall_rows()
    pack = SimpleNamespace(mm_per_unit=K, origin=(2900.0, 900.0), pack_hash="sha256:pack")
    options: dict[str, Any] = {
        "project_ref": "project:p", "port": None, "skeleton": synthetic_skeleton(),
        "columns_entry": lambda: columns, "slabs_entry": lambda: slabs,
        "rows_entry": lambda task: rows if task == TASK else [],
        "pack_entry": lambda drawing: pack, "sheet_entry": lambda drawing: _Sheet(),
    }
    options.update(overrides)
    return AssemblyContext(**options)


def _instance(**extra: Any) -> dict[str, Any]:
    card = {
        "card": "instance", "component_id": component_id("column", "fact:1"), "family": "column", "mark": "KZ-1", "type_id": None,
        "plan": {"kind": "point", "frame_id": "main", "point_mm": [0, 0], "outline_mm": [[-200, -200], [200, -200], [200, 200], [-200, 200]]},
        "vertical": {"bottom": {"symbol": "elevation:-0.050", "status": "resolved", "value_m": -0.05},
                     "top": {"symbol": "elevation:4.150", "status": "resolved", "value_m": 4.15}},
        "relations": {}, "source": {"drawing_ids": ["D1"], "tool": "t", "verification": "rule"}, "issues": [],
    }
    card.update(extra)
    return card


class CardTest(unittest.TestCase):
    def test_valid_instance_round_trips(self) -> None:
        card = card_from_dict(_instance())
        self.assertEqual(card.z_range, (-0.05, 4.15))
        self.assertEqual(card_from_dict(card.to_dict()).to_dict(), card.to_dict())

    def test_rejections(self) -> None:
        cases = {
            "family": _instance(family="tower"),
            "component_id": _instance(component_id="cmp:slab:abc"),
            "vertical.bottom.value_m": _instance(vertical={"bottom": {"symbol": "level:基础顶面", "status": "unresolved", "value_m": -2.0},
                                                          "top": {"symbol": "elevation:4.150", "status": "resolved", "value_m": 4.15}}),
            "vertical.top.value_m": _instance(vertical={"bottom": {"symbol": "elevation:-0.050", "status": "resolved", "value_m": -0.05},
                                                       "top": {"symbol": "elevation:4.150", "status": "resolved"}}),
            "source.verification": _instance(source={"drawing_ids": ["D1"], "tool": "t", "verification": "lead"}),
            "plan.outline_mm": _instance(plan={"kind": "point", "frame_id": "main", "point_mm": [0, 0], "outline_mm": [[0, 0], [1, 1]]}),
            "relations": _instance(relations={"near": []}),
        }
        for field_name, raw in cases.items():
            with self.subTest(field_name), self.assertRaises(CardError) as caught:
                card_from_dict(raw)
            self.assertEqual(caught.exception.field, field_name)

    def test_unresolved_end_draws_to_its_stated_bound_only(self) -> None:
        card = card_from_dict(_instance(vertical={
            "bottom": {"symbol": "level:基础顶面", "status": "unresolved", "value_m": None, "bound_m": -0.05},
            "top": {"symbol": "elevation:4.150", "status": "resolved", "value_m": 4.15}}))
        self.assertFalse(card.fully_resolved)
        self.assertEqual(card.z_range, (-0.05, 4.15))
        without = card_from_dict(_instance(vertical={
            "bottom": {"symbol": "level:基础顶面", "status": "unresolved", "value_m": None},
            "top": {"symbol": "elevation:4.150", "status": "resolved", "value_m": 4.15}}))
        self.assertIsNone(without.z_range)


class RegistryTest(unittest.TestCase):
    def test_duplicates_beams_hook_and_failing_source(self) -> None:
        same = _instance()
        other = _instance(mark="KZ-2")
        entries = {
            "columns": lambda ctx: [same, dict(same)],
            "slabs": lambda ctx: [other],
            "walls": lambda ctx: (_ for _ in ()).throw(RuntimeError("broken")),
        }
        with mock.patch.object(registry, "load_source", side_effect=lambda name: None), \
                self.assertLogs("cdm_ir.scene3d.registry", level="ERROR"):
            found = registry.collect(SimpleNamespace(issues=[]), sources=("columns", "slabs", "walls", "beams"), entries=entries)
        runs = {run.name: run for run in found.sources}
        self.assertEqual(runs["beams"].status, "missing")
        self.assertEqual(runs["walls"].status, "error")
        self.assertEqual(found.instances, {})  # one id, two different contents: both left out
        codes = sorted(issue["code"] for issue in found.issues)
        self.assertEqual(codes, ["duplicate_id_conflict", "source_failed"])

    def test_rejected_card_is_an_issue(self) -> None:
        found = registry.collect(SimpleNamespace(issues=[]), sources=("columns",), entries={"columns": lambda ctx: [_instance(family="tower"), _instance()]})
        self.assertEqual(len(found.instances), 1)
        self.assertEqual(found.issues[0]["code"], "card_rejected")

    def test_beams_module_absent_by_default(self) -> None:
        if registry.load_source("beams") is not None:
            self.skipTest("beams source delivered")
        self.assertEqual(registry.source_digest("beams"), "")


class ContextTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = make_ctx()

    def test_locate_through_the_views_patch(self) -> None:
        (x, y), located = self.ctx.locate("D1", "primary", 1060.0, 1060.0)
        self.assertEqual((x, y), (6000.0, 6000.0))
        self.assertEqual((located.frame_id, located.basis), ("main", "view_key"))
        (x, y), located = self.ctx.locate("D1", "missing-key", 1000.0, 1000.0)
        self.assertEqual(((x, y), located.basis), ((0.0, 0.0), "view_region"))
        self.assertEqual(self.ctx.anchor(6110.0, 5890.0)["grid"], "2/B")

    def test_unregistered_and_torn_points_are_not_placed(self) -> None:
        with self.assertRaises(Unplaced) as caught:
            self.ctx.locate("D3", "primary", 1060.0, 1060.0)
        self.assertEqual(caught.exception.code, "view_unregistered")
        with self.assertRaises(Unplaced) as caught:
            self.ctx.locate_ring("D5", "primary", [(4050.0, 1000.0), (4080.0, 1000.0)])
        self.assertEqual(caught.exception.code, "spans_patches")

    def test_vertical_system(self) -> None:
        vertical = self.ctx.vertical
        lower = vertical.view_end("D1", "primary", "lower")
        upper = vertical.view_end("D1", "primary", "upper")
        self.assertEqual((lower.status, lower.symbol, lower.value_m), ("unresolved", "level:基础顶面", None))
        self.assertTrue(vertical.is_foundation(lower))
        self.assertEqual((upper.symbol, upper.value_m), ("elevation:4.150", 4.15))
        self.assertEqual(vertical.by_name("基础顶面").status, "unresolved")
        self.assertEqual(vertical.lowest_floor_m(), -0.05)
        self.assertEqual([storey.storey_id for storey in vertical.storeys()], ["el-3.100", "el-0.050", "el4.150"])
        self.assertEqual(vertical.storeys_of(4.03, 4.15, thin=True), ("el4.150",))
        self.assertEqual(vertical.storeys_of(-0.05, 4.15), ("el-0.050",))
        # a beam under the 4.150 floor, flush or 50 mm down, is in that floor's storey with its slab
        self.assertEqual(vertical.storeys_of(3.35, 4.15, thin=True), ("el4.150",))
        self.assertEqual(vertical.storeys_of(3.30, 4.10, thin=True), ("el4.150",))
        self.assertEqual(vertical.storeys_of(3.35, 4.15), ("el-0.050",))


class SourcesAndJunctionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = make_ctx()
        self.built = assemble(self.ctx, project_ref="p")
        self.cards = self.built["assembly"].instances

    def card(self, family: str, **match: Any) -> Any:
        found = [card for card in self.cards.values() if card.family == family and all(getattr(card, k) == v for k, v in match.items())]
        self.assertEqual(len(found), 1, (family, match, [c.component_id for c in self.cards.values() if c.family == family]))
        return found[0]

    def test_columns(self) -> None:
        columns = [card for card in self.cards.values() if card.family == "column"]
        placed = [card for card in columns if card.plan is not None]
        self.assertEqual(len(columns), 2)
        self.assertEqual(len(placed), 1)
        column = placed[0]
        self.assertEqual(column.plan.point_mm, (6000.0, 6000.0))
        xs = sorted({p[0] for p in column.plan.outline_mm})
        self.assertEqual(xs, [5700.0, 6300.0])  # b = 600 along x as drawn
        self.assertEqual(column.component_id, component_id("column", "ground.column-instance:c1"))
        raw = next(card for card in columns_source.cards(make_ctx()) if card["card"] == "instance" and card["plan"] is not None)
        self.assertEqual((raw["vertical"]["bottom"]["status"], raw["vertical"]["bottom"]["bound_m"]), ("unresolved", -0.05))
        raft = self.card("raft")
        self.assertEqual((column.bottom.status, column.bottom.value_m, column.bottom.basis, column.top.value_m),
                         ("resolved", raft.top.value_m, "junction_on_raft_top", 4.15))
        self.assertEqual(column.relations["supported_by"], [raft.component_id])
        unplaced = next(card for card in columns if card.plan is None)
        self.assertIn("plan_view_unregistered", [issue["code"] for issue in unplaced.issues])

    def test_slabs(self) -> None:
        slabs = {card.component_id: card for card in self.cards.values() if card.family == "slab"}
        self.assertEqual(len(slabs), 3)  # the void is an opening, the unclassified panel an issue
        slab = slabs[component_id("slab", "ground.slab-panel:s1")]
        self.assertEqual((slab.top.value_m, slab.bottom.value_m, slab.bottom.offset_mm), (4.15, 4.03, -120.0))
        self.assertEqual(sorted({p[0] for p in slab.plan.points_mm}), [0.0, 6000.0])
        split = slabs[component_id("slab", "ground.slab-panel:split")]
        self.assertIsNone(split.plan)
        roof = slabs[component_id("slab", "ground.slab-panel:roof")]
        self.assertEqual((roof.top.status, roof.top.symbol), ("unresolved", "level:机房屋面"))
        self.assertIn("slab_panel_unclassified", [issue["code"] for issue in self.built["assembly"].issues])

    def test_raft_walls_and_wall_columns_join_by_rule(self) -> None:
        raft = self.card("raft")
        self.assertEqual((raft.bottom.value_m, raft.top.value_m), (-3.1, -2.5))
        wall = self.card("wall")
        self.assertEqual((wall.plan.start_mm, wall.plan.end_mm, wall.plan.width_mm), ((450.0, 6000.0), (5700.0, 6000.0), 300.0))
        self.assertEqual((wall.bottom.value_m, wall.bottom.symbol), (-2.5, f"ref:{raft.component_id}.top"))
        self.assertEqual(wall.relations["supported_by"], [raft.component_id])
        self.assertEqual(wall.top.value_m, -0.05)
        column = self.card("wall_column")
        self.assertEqual(column.params["outline_basis"], "drawn_body_outline")
        self.assertEqual(column.relations["part_of"], [wall.component_id])
        self.assertEqual(column.bottom.value_m, -2.5)
        leads = [issue for issue in self.built["assembly"].issues if issue["code"] == "wall_leads_not_entities"]
        self.assertEqual(leads[0]["count"], 1)

    def test_cross_checked_clue_corroborates_instead_of_adding(self) -> None:
        rows = wall_rows()
        rows.append({"category": "sheet_account", "drawing_id": "D7", "hints": [{"category": "wall", "evidence_refs": ["cad:D7:X1"]}]})
        source = {"drawing_id": "D4", "drawing": "D4/9", "mark": "Q-1", "evidence_refs": ["cad:D4:W1", "cad:D4:W2", "cad:D4:W3", "cad:D4:T1"]}
        with mock.patch("cdm_ir.capabilities.wall_cross_check.cross_checks", side_effect=lambda all_rows, drawing: {"k": source} if drawing == "D7" else {}), \
                mock.patch("cdm_ir.capabilities.wall_cross_check.clue_key", return_value="k"):
            built = assemble(make_ctx(rows_entry=lambda task: rows), project_ref="p")
        walls = [card for card in built["assembly"].instances.values() if card.family == "wall"]
        self.assertEqual(len(walls), 1)
        self.assertEqual([item["drawing_id"] for item in walls[0].source.corroborated_by], ["D7"])

    def test_wall_off_raft_and_bottom_gap_are_reported_not_filled(self) -> None:
        wall = card_from_dict({
            **_instance(), "component_id": component_id("wall", "w"), "family": "wall",
            "plan": {"kind": "axis", "frame_id": "main", "start_mm": [50000, 0], "end_mm": [56000, 0], "width_mm": 300},
            "vertical": {"bottom": {"symbol": "level:基础顶面", "status": "unresolved"}, "top": {"symbol": "elevation:-0.050", "status": "resolved", "value_m": -0.05}},
        })
        gapped = card_from_dict({
            **_instance(), "component_id": component_id("wall", "g"), "family": "wall",
            "plan": {"kind": "axis", "frame_id": "main", "start_mm": [0, 0], "end_mm": [6000, 0], "width_mm": 300},
            "vertical": {"bottom": {"symbol": "elevation:-2.000", "status": "resolved", "value_m": -2.0}, "top": {"symbol": "elevation:-0.050", "status": "resolved", "value_m": -0.05}},
        })
        raft = self.card("raft")
        records = junctions.apply([raft, wall, gapped], self.ctx.vertical)
        self.assertIsNone(wall.z_range)
        self.assertIn("bottom_no_support", [issue["code"] for issue in wall.issues])
        self.assertEqual(gapped.bottom.value_m, -2.0)
        self.assertIn("bottom_vs_raft_top", [issue["code"] for issue in gapped.issues])
        self.assertEqual(sorted(record["status"] for record in records if record["rule"] == "wall_on_raft"), ["issue", "issue"])


class SceneTest(unittest.TestCase):
    def test_objects_and_package(self) -> None:
        ctx = make_ctx()
        built = assemble(ctx, project_ref="p")
        objects = {item.scene_object_id: item for item in built["objects"]}
        families = sorted(item.display["family"] for item in objects.values())
        self.assertEqual(families, ["column", "raft", "slab", "wall", "wall_column"])
        column = next(item for item in objects.values() if item.display["family"] == "column")
        self.assertEqual(column.geometry["kind"], "point_profile_extrusion")
        self.assertEqual(list(column.geometry["origin"]), [6.0, 6.0])
        self.assertEqual((column.z_bottom_m, column.z_top_m, column.status), (-2.5, 4.15, "evidenced"))
        self.assertEqual(column.missing_fields, ())
        wall = next(item for item in objects.values() if item.display["family"] == "wall")
        self.assertEqual((wall.solid_type, wall.geometry["kind"], wall.geometry["thickness_m"]), ("wall_leaf", "wall_axis_extrusion", 0.3))
        self.assertEqual(wall.display["source"]["verification"], "model_verified")
        reasons = sorted(item["reason"] for item in built["left_out"])
        self.assertEqual(reasons, ["plan_unplaced", "plan_unplaced", "vertical_unresolved"])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "scene-project-html"
            result = write_package(built["objects"], built["vertical"], "p", "project", dest, stamp="s1", cards_payload=built["payload"])
            root = dest / "3D_Shower"
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            scopes = sorted(item["scope"] for item in manifest["scenes"])
            self.assertIn("storey:el4.150", scopes)
            self.assertIn("discipline:structure+storey:el-3.100", scopes)
            self.assertEqual(manifest["shard_index"]["first_paint"]["project"], ["project"])
            self.assertEqual(result["objects"], len(objects))
            shards = {item["scope"]: root / item["data_path"].replace("scene.data.js", "scene.json") for item in manifest["scenes"]}
            project_scene = json.loads(shards["project"].read_text(encoding="utf-8"))
            self.assertEqual(sorted(item["reason"] for item in project_scene["omissions"]),
                             ["column:plan_unplaced", "slab:plan_unplaced", "slab:vertical_unresolved"])
            details = {item["reason"]: item["detail"] for item in project_scene["omissions"]}
            self.assertIn("视图未配准", details["column:plan_unplaced"])
            self.assertIn("标高未定：机房屋面", details["slab:vertical_unresolved"])
            self.assertNotIn("level:", details["slab:vertical_unresolved"])
            self.assertFalse(project_scene["complete"])
            storey_scene = json.loads(shards["storey:el4.150"].read_text(encoding="utf-8"))
            self.assertFalse([item for item in storey_scene["omissions"] if ":" in item["reason"]])
            self.assertTrue((root / "scene3d_cards.json").is_file())
            self.assertEqual(json.loads((root / "input_stamp.json").read_text())["input_stamp"], "s1")
            other = write_package(built["objects"], built["vertical"], "p", "storey:roof", Path(tmp) / "scene-storey-roof-html",
                                  stamp="s1", cards_payload=built["payload"])
            self.assertEqual(other["objects"], 0)
            self.assertEqual(other["warnings"], ["scope_empty:storey:roof；可用楼层：storey:el-3.100, storey:el-0.050, storey:el4.150"])


class _Service(RuntimeSceneService):
    def __init__(self, gate: threading.Event | None = None, **kwargs: Any) -> None:
        super().__init__(project_ref="project:p", outputs_root="/nonexistent", port_factory=lambda: object(),
                         context_factory=self._ctx, **kwargs)
        self.gate = gate
        self.builds = 0

    def _ctx(self, port: Any, overlay: Any) -> AssemblyContext:
        self.builds += 1
        if self.gate is not None:
            self.gate.wait(5)
        return make_ctx()

    def input_stamp(self, port: Any, overlay: Any) -> str:
        return f"scene3d/1:test-{id(self)}"


class ServiceTest(unittest.TestCase):
    def test_completed_then_cache_reuse(self) -> None:
        service = _Service()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "render3d" / "scene-project-html"
            first = service.request("project", dest)
            self.assertEqual(first["status"], "completed", first)
            self.assertTrue(first["artifact_ref"].endswith(":scene-project-html"))
            second = service.request("project", dest)
            self.assertEqual(second["warnings"], ["cache_reuse"])
            self.assertEqual(service.builds, 1)

    def test_long_build_answers_queued(self) -> None:
        gate = threading.Event()
        service = _Service(gate=gate, wait_s=0.05)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "render3d" / "scene-project-html"
            answer = service.request("project", dest)
            self.assertEqual(answer["status"], "queued")
            gate.set()
            service.wait_s = 10.0
            self.assertEqual(service.request("project", dest)["status"], "completed")

    def test_switch_off_keeps_compile_time_path(self) -> None:
        with mock.patch.dict("os.environ", {"CDM_IR_SCENE3D": "0"}):
            self.assertIsNone(_Service().request("project", Path("/nonexistent/x")))


class RendererHookTest(unittest.TestCase):
    def test_runtime_answer_wins_and_none_falls_back(self) -> None:
        from cdm_ir.vnext.render3d import Shower3DRenderer

        with tempfile.TemporaryDirectory() as tmp:
            layout = SimpleNamespace(root=tmp)
            answer = {"artifact_ref": "artifact:render3d:shower-3d@1.0.0:scene-project-html", "status": "queued", "warnings": ["scene_building:x"]}
            stub = SimpleNamespace(request=mock.Mock(return_value=answer))
            self.assertEqual(Shower3DRenderer(layout, runtime_scene=stub).request_scene({"scene_scope": "project", "format": "html"}), answer)
            destination = stub.request.call_args.args[1]
            self.assertEqual(destination.name, "scene-project-html")
            stub.request.return_value = None
            fallback = Shower3DRenderer(layout, runtime_scene=stub).request_scene({"scene_scope": "project", "format": "html"})
            self.assertEqual(fallback["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
