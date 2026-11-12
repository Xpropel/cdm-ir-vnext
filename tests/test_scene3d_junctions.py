"""Work package E on synthetic data: junction rules v2, the reader-style card converter shared by
the beam and foundation sources, verified level aliases in the vertical system, and detached
sub-models (a frame no drawing places in the main one) drawn beside the building."""

from __future__ import annotations

import json
import math
import sys
import types
import unittest
from typing import Any
from unittest import mock

from cdm_ir.disciplines.structure.extractors.readers import skeleton as sk
from cdm_ir.scene3d import junctions
from cdm_ir.scene3d.assemble import FOUNDATION_TOP_SOURCE, assemble, foundation_top_hook
from cdm_ir.scene3d.cards import card_from_dict, component_id, symbol_ref
from cdm_ir.scene3d.context import (
    ALIAS_BASIS,
    DETACHED_GAP_MM,
    DETACHED_NOTE,
    LEVEL_ALIAS_TASK,
    AliasBinding,
    AssemblyContext,
    VerticalSystem,
    alias_bindings,
    detached_frames,
)
from cdm_ir.scene3d.sources import slabs as slabs_source
from cdm_ir.scene3d.sources._convert import convert, reader_ids
from tests.test_scene3d_assembly import TASK, _axis, _level, _patch, _view, make_ctx, synthetic_skeleton, wall_rows

VERTICAL = VerticalSystem(synthetic_skeleton(), "main")


def rect(x: float, y: float, b: float, h: float) -> list[list[float]]:
    return [[x - b / 2, y - h / 2], [x + b / 2, y - h / 2], [x + b / 2, y + h / 2], [x - b / 2, y + h / 2]]


def box(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def level_end(value: float | str) -> dict[str, Any]:
    """A number: a resolved elevation; ``"<name>@<bound>"``: an unresolved level drawn to its bound."""

    if isinstance(value, str):
        name, _, bound = value.partition("@")
        end: dict[str, Any] = {"symbol": f"level:{name}", "status": "unresolved", "value_m": None, "level_id": f"lv:main:name:{name}"}
        if bound:
            end["bound_m"] = float(bound)
        return end
    return {"symbol": f"elevation:{value:.3f}", "status": "resolved", "value_m": value}


def make(family: str, key: str, plan: dict[str, Any], bottom: float | str, top: float | str, *, mark: str | None = None,
         params: dict[str, Any] | None = None, frame: str = "main") -> Any:
    return card_from_dict({
        "card": "instance", "component_id": component_id(family, key), "family": family, "mark": mark, "type_id": None,
        "plan": {**plan, "frame_id": frame}, "vertical": {"bottom": level_end(bottom), "top": level_end(top)}, "relations": {},
        "source": {"drawing_ids": ["T1"], "tool": "test", "verification": "rule"}, "issues": [], "params": dict(params or {}),
    })


def column(key: str, x: float, y: float, bottom: float | str, top: float, b: float = 600.0, h: float = 600.0, **extra: Any) -> Any:
    return make("column", key, {"kind": "point", "point_mm": [x, y], "outline_mm": rect(x, y, b, h)}, bottom, top, **extra)


def beam(key: str, start: tuple[float, float], end: tuple[float, float], top: float, *, h: float = 600.0, width: float = 300.0,
         mark: str = "KL1", **extra: Any) -> Any:
    plan = {"kind": "axis", "start_mm": list(start), "end_mm": list(end), "width_mm": width}
    return make("beam", key, plan, round(top - h / 1000.0, 4), top, mark=mark, **extra)


def slab(key: str, ring: list[list[float]], top: float, thickness: float = 120.0, **extra: Any) -> Any:
    return make("slab", key, {"kind": "polygon", "points_mm": ring}, round(top - thickness / 1000.0, 4), top, **extra)


def wall(key: str, start: tuple[float, float], end: tuple[float, float], bottom: float | str, top: float, width: float = 300.0) -> Any:
    return make("wall", key, {"kind": "axis", "start_mm": list(start), "end_mm": list(end), "width_mm": width}, bottom, top)


def raft(key: str = "raft") -> Any:
    return make("raft", key, {"kind": "polygon", "points_mm": box(-1000, -1000, 7000, 7000)}, -3.1, -2.5)


def by_rule(records: list[dict[str, Any]], rule: str) -> list[dict[str, Any]]:
    return [record for record in records if record["rule"] == rule]


def codes(card: Any) -> set[str]:
    return {issue["code"] for issue in card.issues}


class BeamEndTest(unittest.TestCase):
    def test_ends_on_faces_gap_penetration_main_beam_and_cantilever(self) -> None:
        c1, c2 = column("c1", 0, 0, -0.05, 4.15), column("c2", 6000, 0, -0.05, 4.15)
        c3, c4 = column("c3", 0, 6000, -0.05, 4.15), column("c4", 6000, 6000, -0.05, 4.15)
        ok = beam("ok", (300, 0), (5700, 0), 4.15)
        gap = beam("gap", (400, 6000), (5700, 6000), 4.15)
        deep = beam("deep", (0, 300), (0, 5900), 4.15)
        cantilever = beam("xl", (6300, 0), (8000, 0), 4.15, mark="XL1")
        secondary = beam("sec", (3000, 150), (3000, 5850), 4.15, mark="L1")
        records = junctions.apply([c1, c2, c3, c4, ok, gap, deep, cantilever, secondary], VERTICAL)
        ends = {(record["component_id"], record["end"]): record for record in by_rule(records, "beam_end_on_support")}

        self.assertEqual(ok.relations["supported_by"], [c1.component_id, c2.component_id])
        self.assertTrue(all(ends[(ok.component_id, end)]["status"] == "ok" for end in ("start", "end")))
        self.assertEqual(ends[(gap.component_id, "start")]["status"], "issue")
        self.assertIn("缝隙 100 mm", ends[(gap.component_id, "start")]["detail"])
        self.assertEqual(ends[(gap.component_id, "start")]["target"], c3.component_id)
        self.assertIn("beam_end_unsupported", codes(gap))
        self.assertEqual(ends[(deep.component_id, "end")]["status"], "issue")
        self.assertIn("穿插 200 mm", ends[(deep.component_id, "end")]["detail"])
        self.assertIn("beam_end_penetrates", codes(deep))
        self.assertEqual(ends[(cantilever.component_id, "end")]["support"], "free")
        self.assertEqual(ends[(cantilever.component_id, "end")]["status"], "ok")
        self.assertEqual(set(secondary.relations["supported_by"]), {ok.component_id, gap.component_id})

    def test_reader_support_kind_is_preferred(self) -> None:
        post = column("post", 0, 0, -0.05, 4.15)
        main = beam("main", (-3000, 0), (-300, 0), 4.15, width=600)
        supports = [{"relation": "supported_by", "end": "start", "kind": "column", "handles": ["H1"], "reader_ids": [], "component_ids": []}]
        framing = beam("frame", (0, 300), (0, 3000), 4.15, params={"supports": supports})
        junctions.apply([post, main, framing], VERTICAL)
        self.assertEqual(framing.relations["supported_by"][0], post.component_id)


class BeamTopTest(unittest.TestCase):
    def test_top_equals_slab_top_or_is_reported(self) -> None:
        panel = slab("s", box(0, 0, 6000, 6000), 4.15)
        level = beam("on", (300, 0), (5700, 0), 4.15)
        low = beam("low", (300, 6000), (5700, 6000), 4.05)
        records = {record["component_id"]: record for record in by_rule(junctions.apply([panel, level, low], VERTICAL), "beam_top_vs_slab_top")}
        self.assertEqual(records[level.component_id]["status"], "ok")
        self.assertEqual(records[low.component_id]["status"], "issue")
        self.assertIn("beam_top_vs_slab_top", codes(low))


class SlabEdgeTest(unittest.TestCase):
    def test_each_edge_needs_a_beam_or_wall(self) -> None:
        panel = slab("s", box(0, 0, 6000, 6000), 4.15)
        south, north = beam("b1", (0, 0), (6000, 0), 4.15), beam("b2", (0, 6000), (6000, 6000), 4.15)
        west = wall("w", (0, 0), (0, 6000), -0.05, 4.15, width=200)
        record = by_rule(junctions.apply([panel, south, north, west], VERTICAL), "slab_edges_on_support")[0]
        self.assertEqual((record["status"], record["edges"], record["supported"]), ("issue", 4, 3))
        self.assertEqual(set(panel.relations["supported_by"]), {south.component_id, north.component_id, west.component_id})
        self.assertIn("slab_edge_unsupported", codes(panel))


class ColumnTest(unittest.TestCase):
    def test_continuity_section_change_gap_and_free_top(self) -> None:
        lower, upper = column("lo", 0, 0, -0.05, 4.15), column("up", 0, 0, 4.15, 7.75, b=500, h=500)
        gap_lower, gap_upper = column("gl", 6000, 0, -0.05, 4.15), column("gu", 6000, 0, 4.25, 7.75)
        floor = slab("floor", box(0, -3000, 6000, 3000), 4.15)
        records = junctions.apply([lower, upper, gap_lower, gap_upper, floor], VERTICAL)
        continuity = {record["component_id"]: record for record in by_rule(records, "column_continuity")}
        self.assertEqual(upper.relations["supported_by"], [lower.component_id])
        self.assertEqual(continuity[upper.component_id]["status"], "ok")
        self.assertIn("600×600 → 500×500", continuity[upper.component_id]["detail"])
        self.assertEqual(continuity[gap_upper.component_id]["status"], "issue")
        self.assertIn("缝隙 100 mm", continuity[gap_upper.component_id]["detail"])
        tops = {record["component_id"]: record["status"] for record in by_rule(records, "column_top_capped")}
        self.assertEqual(tops[lower.component_id], "ok")
        self.assertEqual(tops[gap_lower.component_id], "ok")
        self.assertEqual(tops[upper.component_id], "issue")
        self.assertIn("column_top_free", codes(upper))

    def test_bottoms_on_raft_pending_and_foundation_top_hook(self) -> None:
        base = raft()
        inside = column("in", 0, 0, "基础顶面@-0.05", 4.15)
        outside = column("out", 20000, 0, "基础顶面@-0.05", 4.15)
        footing = make("footing", "f", {"kind": "polygon", "points_mm": box(29000, -1000, 31000, 1000)}, -2.0, -1.5,
                       params={"reader_id": "footing:reader:1"})
        hooked = column("hk", 30000, 0, "基础顶面@-0.05", 4.15)
        asked: list[tuple[float, float]] = []

        def foundation_top(x: float, y: float) -> dict[str, Any] | None:
            asked.append((x, y))
            if x < 25000:
                return None
            return {"status": "resolved", "value_m": -1.5, "component_id": "footing:reader:1", "basis": "footing_top", "evidence": ["cad:F1:H1"]}

        records = junctions.apply([base, inside, outside, footing, hooked], VERTICAL, foundation_top=foundation_top)
        bottoms = {record["component_id"]: record for record in by_rule(records, "column_bottom_on_support")}
        self.assertEqual((inside.bottom.symbol, inside.bottom.value_m, inside.bottom.basis),
                         (symbol_ref(base.component_id, "top"), -2.5, "junction_on_raft_top"))
        self.assertEqual(inside.relations["supported_by"], [base.component_id])
        self.assertEqual(bottoms[outside.component_id]["support"], "foundation_pending")
        self.assertIn("foundation_top_pending", codes(outside))
        self.assertFalse(outside.bottom.resolved)
        self.assertEqual((hooked.bottom.symbol, hooked.bottom.value_m), (symbol_ref(footing.component_id, "top"), -1.5))
        self.assertTrue(hooked.bottom.basis.startswith("junction_on_foundation_top"))
        self.assertIn("cad:F1:H1", hooked.bottom.evidence)
        self.assertEqual(hooked.relations["supported_by"], [footing.component_id])
        self.assertEqual(sorted(asked), [(0.0, 0.0), (20000.0, 0.0), (30000.0, 0.0)])
        chain = {record["component_id"]: record["status"] for record in by_rule(records, "support_chain")}
        self.assertEqual((chain[inside.component_id], chain[hooked.component_id], chain[outside.component_id]), ("ok", "ok", "issue"))

    def test_hook_hands_the_foundation_source_the_assembly_context(self) -> None:
        port = object()
        seen: list[tuple[Any, ...]] = []

        def foundation_top(ctx: Any) -> junctions.FoundationTop:
            seen.append((ctx.sheet_port, ctx.frame_id, ctx.skeleton))
            return lambda x, y: None

        def broken(ctx: Any) -> junctions.FoundationTop:
            raise RuntimeError("no foundation plan")

        module = types.ModuleType(FOUNDATION_TOP_SOURCE)
        ctx = make_ctx(port=port)
        with mock.patch.dict(sys.modules, {FOUNDATION_TOP_SOURCE: module}):
            self.assertIsNone(foundation_top_hook(ctx))
            module.foundation_top = foundation_top
            self.assertIsNotNone(foundation_top_hook(ctx))
            module.foundation_top = broken
            self.assertIsNone(foundation_top_hook(ctx))
        self.assertEqual(seen, [(port, "main", ctx.skeleton)])
        self.assertIn("foundation_top_failed", [issue["code"] for issue in ctx.issues])

    def test_wall_column_is_part_of_its_wall(self) -> None:
        body = wall("w", (0, 0), (6000, 0), -2.5, -0.05)
        edge = make("wall_column", "ybz", {"kind": "point", "point_mm": [0, 0], "outline_mm": rect(0, 0, 400, 400)}, -2.5, -0.05)
        alone = make("wall_column", "lone", {"kind": "point", "point_mm": [0, 9000], "outline_mm": rect(0, 9000, 400, 400)}, -2.5, -0.05)
        records = by_rule(junctions.apply([body, edge, alone], VERTICAL), "wall_column_in_wall")
        self.assertEqual(edge.relations["part_of"], [body.component_id])
        self.assertEqual({record["component_id"]: record["status"] for record in records},
                         {edge.component_id: "ok", alone.component_id: "issue"})


class ChainTest(unittest.TestCase):
    def test_grounded_from_raft_floating_and_overlap(self) -> None:
        base = raft()
        posts = [column(f"c{i}", x, y, -2.5, 4.15) for i, (x, y) in enumerate(((0, 0), (6000, 0), (0, 6000), (6000, 6000)))]
        south, north = beam("b1", (300, 0), (5700, 0), 4.15), beam("b2", (300, 6000), (5700, 6000), 4.15)
        panel = slab("s", box(300, 0, 5700, 6000), 4.15)
        twin = slab("twin", box(300, 0, 5700, 6000), 4.15)
        loose = beam("loose", (20000, 0), (26000, 0), 4.15)
        records = junctions.apply([base, *posts, south, north, panel, twin, loose], VERTICAL)
        chain = {record["component_id"]: record["status"] for record in by_rule(records, "support_chain")}
        self.assertEqual(posts[0].relations["supported_by"], [base.component_id])
        self.assertEqual({chain[card.component_id] for card in (*posts, south, north, panel)}, {"ok"})
        self.assertEqual(chain[loose.component_id], "issue")
        self.assertIn("floating", codes(loose))
        overlap = by_rule(records, "overlap_same_family")
        self.assertEqual(len(overlap), 1)
        self.assertEqual({overlap[0]["component_id"], overlap[0]["target"]}, {panel.component_id, twin.component_id})

    def test_version_one_runs_the_first_rules_only(self) -> None:
        records = junctions.apply([column("c", 0, 0, -0.05, 4.15), beam("b", (300, 0), (5700, 0), 4.15)], VERTICAL, version=1)
        self.assertEqual({record["rule"] for record in records}, {"column_bottom_level", "column_top_level"})


class DetachedFrameTest(unittest.TestCase):
    def test_frames_never_join_and_the_foundation_hook_is_main_only(self) -> None:
        post = column("mc", 0, 0, "基础顶面@-0.05", 4.15)
        annex_beam = beam("ab", (300, 0), (5700, 0), 4.15, frame="annex:X")
        annex_post = column("ac", 9000, 0, "基础顶面@-0.05", 4.15, frame="annex:X")
        seen: list[str] = []

        def verticals(frame: str) -> VerticalSystem:
            seen.append(frame)
            return VERTICAL

        records = junctions.apply([post, annex_beam, annex_post], VERTICAL, verticals=verticals,
                                  foundation_top=lambda x, y: {"status": "resolved", "value_m": -1.0})
        self.assertEqual(sorted(seen), ["annex:X", "main"])
        self.assertNotIn("supported_by", annex_beam.relations)
        ends = [record for record in by_rule(records, "beam_end_on_support") if record["component_id"] == annex_beam.component_id]
        self.assertTrue(ends and all(record["status"] == "issue" for record in ends))
        self.assertEqual(post.bottom.value_m, -1.0)
        self.assertFalse(annex_post.bottom.resolved)
        self.assertIn("foundation_top_pending", codes(annex_post))

    def test_offset_beside_the_main_frame_and_scene_marking(self) -> None:
        skeleton = two_frame_skeleton()
        self.assertEqual(detached_frames(skeleton, "main"), {"annex:X": (12000.0 + DETACHED_GAP_MM, 0.0)})
        ctx = AssemblyContext(project_ref="project:p", port=None, skeleton=skeleton)
        annex_card = make("column", "annex-col", {"kind": "point", "point_mm": [0, 0], "outline_mm": rect(0, 0, 500, 500)},
                          -0.05, 4.15, frame="annex:X")
        main_card = column("main-col", 0, 0, -0.05, 4.15)
        cards = [_dict(main_card), _dict(annex_card)]
        built = assemble(ctx, project_ref="p", sources=("synthetic",), entries={"synthetic": lambda _ctx: cards})
        objects = {obj.scene_object_id: obj for obj in built["objects"]}
        shown = objects[annex_card.component_id]
        self.assertTrue(shown.display["label"].startswith("[未定位]"))
        self.assertEqual(shown.display["placement"]["note"], DETACHED_NOTE)
        self.assertEqual(shown.display["placement"]["offset_basis"], "display_only")
        self.assertIn("group:detached:annex:X", shown.candidate_group_ids)
        self.assertEqual(list(shown.geometry["origin"]), [22.0, 0.0])
        self.assertEqual(list(objects[main_card.component_id].geometry["origin"]), [0.0, 0.0])
        self.assertNotIn("placement", objects[main_card.component_id].display)
        detached = built["payload"]["detached_frames"]["annex:X"]
        self.assertEqual((detached["offset_basis"], detached["note"]), ("display_only", DETACHED_NOTE))


def _dict(card: Any) -> dict[str, Any]:
    return card.to_dict()


def two_frame_skeleton() -> sk.ProjectSkeleton:
    base = synthetic_skeleton()
    annex = sk.Frame("annex:X", ("1", "A"), (_axis("1", 0.0), _axis("2", 7200.0)), (_axis("A", 0.0), _axis("B", 11280.0)),
                     (), (), None, "labelled_axes", ())
    level = base.registrations[1].level
    patch = sk.Patch("annex:X", (0, 0, 200, 200), 0.0, 0.0, ("1", "A"), 0.0, "labels_and_spacing", 100.0, grid_box=(0, 0, 200, 200))
    view = _view("X1", "primary", "slab_plan", (patch,), level)
    view = sk.ViewRegistration(**{**{field: getattr(view, field) for field in view.__dataclass_fields__}, "frame_id": "annex:X"})
    return sk.ProjectSkeleton("fp2", (*base.frames, annex), (*base.registrations, view), base.levels, (), None, ())


def alias_row(value: float = 28.25, **extra: Any) -> dict[str, Any]:
    return {"unit": "title_block", "name": "机房屋面", "value_m": value, "level_id": f"lv:main:{value:.3f}", "frame_id": "main",
            "drawing_id": "D6", "view_key": "primary", "axis_from": "1", "axis_to": "2", "assist_ref": "assist:alias@1",
            "evidence_refs": ["cad:D6:T9"], "elevation_kind": "structural", **extra}


class AliasTest(unittest.TestCase):
    def test_binding_holds_in_its_axis_range_only(self) -> None:
        skeleton = synthetic_skeleton()
        vertical = VerticalSystem(skeleton, "main", alias_bindings([alias_row(), {"name": "机房屋面", "frame_id": "main"}], skeleton))
        self.assertEqual(len(vertical.aliases), 1)
        inside = vertical.view_end("D6", "primary", "at", (3000.0, 3000.0))
        self.assertEqual((inside.status, inside.value_m, inside.basis), ("resolved", 28.25, ALIAS_BASIS))
        self.assertEqual(inside.evidence[:2], ("level_alias:assist:alias@1", "cad:D6:T9"))
        self.assertFalse(vertical.view_end("D6", "primary", "at", (9000.0, 3000.0)).resolved)
        self.assertFalse(vertical.view_end("D6", "primary", "at").resolved)

    def test_axis_range_box_is_written_with_open_sides_as_null(self) -> None:
        binding = AliasBinding("schedule_row", "楼梯屋面", "楼梯屋面", 26.2, "lv:main:26.200", "main", (0.0, -math.inf, 8320.0, math.inf),
                               "1-2", "S1", "primary", "architectural", "assist:alias@3", ("cad:S1:R1",))
        self.assertTrue(binding.holds_at(4000.0, 90000.0))
        self.assertEqual(json.loads(json.dumps(binding.to_dict(), allow_nan=False))["box_mm"], [0.0, None, 8320.0, None])

    def test_conflicting_bindings_leave_the_end_open(self) -> None:
        skeleton = synthetic_skeleton()
        vertical = VerticalSystem(skeleton, "main", alias_bindings([alias_row(), alias_row(30.0, assist_ref="assist:alias@2")], skeleton))
        self.assertFalse(vertical.view_end("D6", "primary", "at", (3000.0, 3000.0)).resolved)

    def test_slab_source_takes_the_alias(self) -> None:
        rows = {LEVEL_ALIAS_TASK: [alias_row()], TASK: wall_rows()}
        ctx = make_ctx(rows_entry=lambda task: rows.get(task, []))
        roof = next(card for card in slabs_source.cards(ctx) if card.get("card") == "instance" and card["source"]["drawing_ids"] == ["D6"])
        self.assertEqual((roof["vertical"]["top"]["value_m"], roof["vertical"]["top"]["basis"]), (28.25, ALIAS_BASIS))


def reader_beam(key: str, plan: dict[str, Any], top: dict[str, Any], bottom: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"component_id": key, "family": "beam", "mark": "KL1", "type_id": "bt:1", "plan": plan,
            "vertical": {"top": top, "bottom": bottom}, "section_mm": [300, 600], "span": {"index": 0, "count": 1}, "status": "located",
            "source": {"drawing_ids": ["D6"], "view_key": "primary", "handles": {"label": ["L1"], "lines": ["E1", "E2"]},
                       "tool": "beam_plan_reader", "verification": "rule", "formal_number": "D6/9"}, "issues": [], **extra}


class ConverterTest(unittest.TestCase):
    def test_reader_cards_become_valid_type_and_instance_cards(self) -> None:
        ctx = make_ctx(rows_entry=lambda task: [alias_row()] if task == LEVEL_ALIAS_TASK else [])
        located = {"kind": "centerline", "status": "located", "frame_id": "main", "start_mm": [300, 3000], "end_mm": [5700, 3000],
                   "width_mm": 300}
        stated = reader_beam("beam:r1", located,
                             {"symbolic": "level:+4.150", "status": "resolved", "value_m": 4.1, "offset_mm": -50, "handles": ["T1"]},
                             {"symbolic": "top-h", "status": "resolved", "value_m": 3.5, "offset_mm": -600})
        roof = reader_beam("beam:r2", {**located, "start_mm": [300, 0], "end_mm": [5700, 0]},
                           {"symbolic": "level:机房屋面", "status": "unresolved", "level_id": "lv:main:name:机房屋面", "offset_mm": 0},
                           {"symbolic": "top-h", "status": "unresolved", "offset_mm": -600},
                           relations={"supported_by": [
                               {"end": "start", "kind": "column", "handles": ["C1"], "component_ids": []},
                               {"end": "end", "kind": "beam", "handles": ["B2"], "component_ids": ["beam:r1"]}]})
        lost = reader_beam("beam:r3", {"kind": "centerline", "status": "unresolved", "reason": "point outside patches"},
                           {"symbolic": "level:+4.150", "status": "resolved", "value_m": 4.15}, {"symbolic": "top-h", "status": "unresolved"})
        types = [{"type_id": "bt:1", "family": "beam", "mark": "KL1", "beam_family": "KL", "section": {"b_mm": 300, "h_mm": 600},
                  "source": {"drawing_ids": ["D6"], "tool": "beam_plan_reader"}}]
        out = convert([stated, roof, lost], types, ctx)
        for card in out:
            card_from_dict(card)
        self.assertEqual([card["card"] for card in out], ["type", "instance", "instance", "instance"])
        self.assertEqual(out[0]["section"], {"kind": "rect", "b_mm": 300, "h_mm": 600})
        ids = reader_ids(out)
        first, second, third = out[1:]
        self.assertEqual(first["plan"]["kind"], "axis")
        self.assertEqual(first["plan"]["width_mm"], 300.0)
        self.assertEqual(first["type_id"], out[0]["type_id"])
        self.assertEqual(first["vertical"]["top"]["symbol"], "elevation:4.150")
        self.assertEqual((first["vertical"]["top"]["offset_mm"], first["vertical"]["top"]["value_m"]), (-50.0, 4.1))
        self.assertEqual(first["vertical"]["bottom"]["symbol"], symbol_ref(ids["beam:r1"], "top"))
        self.assertEqual(first["params"]["beam_family"], "KL")
        self.assertEqual(second["vertical"]["top"]["value_m"], 28.25)
        self.assertEqual(second["vertical"]["top"]["basis"], ALIAS_BASIS)
        self.assertIn("level_alias:assist:alias@1", second["vertical"]["top"]["evidence"])
        self.assertEqual((second["vertical"]["bottom"]["status"], second["vertical"]["bottom"]["value_m"]), ("resolved", 27.65))
        self.assertEqual(second["relations"], {})
        self.assertEqual(second["params"]["supports"][1]["component_ids"], [ids["beam:r1"]])
        self.assertEqual(second["params"]["supports"][0]["kind"], "column")
        self.assertIsNone(third["plan"])
        self.assertIn("plan_outside_patches", {issue["code"] for issue in third["issues"]})
        self.assertEqual(first["source"]["handles"], ["L1", "E1", "E2"])
        self.assertEqual(first["params"]["formal_number"], "D6/9")

    def test_external_ids_and_unknown_families(self) -> None:
        ctx = make_ctx()
        located = {"kind": "centerline", "status": "located", "frame_id": "main", "start_mm": [300, 0], "end_mm": [5700, 0], "width_mm": 400}
        raw = reader_beam("fb:1", located, {"symbolic": "level:-1.500", "status": "resolved", "value_m": -1.5},
                          {"symbolic": "footing:9.top", "status": "unresolved"}, family="foundation_beam")
        other = {**raw, "component_id": "x:1", "family": "not_a_family"}
        out = convert([raw, other], [], ctx, external={"footing:9": component_id("footing", "footing:9")})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["vertical"]["bottom"]["symbol"], symbol_ref(component_id("footing", "footing:9"), "top"))


if __name__ == "__main__":
    unittest.main()
