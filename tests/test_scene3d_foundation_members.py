"""Work package F1 on synthetic data: the foundation and detail members of work package C in the
assembly (raft references mapped to the raft cards, stair flights and landings through the
converter, flights drawn as steps) and their junction rules (column bottoms on the highest
foundation member, sumps and foundation beams in the raft, footings as roots of the support chain,
stair flight ends on landings or floors, post-pour strips part of their slabs)."""

from __future__ import annotations

import unittest
from typing import Any

from cdm_ir.scene3d import junctions, registry
from cdm_ir.scene3d.assemble import assemble
from cdm_ir.scene3d.cards import card_from_dict, component_id, symbol_ref
from cdm_ir.scene3d.scene import geometry
from cdm_ir.scene3d.sources import raft as raft_source
from cdm_ir.scene3d.sources._convert import convert
from cdm_ir.scene3d.sources.foundations import FoundationTop, _Support, raft_component_id
from tests.test_scene3d_assembly import make_ctx, raft_fact
from tests.test_scene3d_junctions import VERTICAL, box, by_rule, codes, column, make, raft, slab

ROOF = "ground.slab-instance:raft"


def chain(records: list[dict[str, Any]]) -> dict[str, str]:
    return {record["component_id"]: record["status"] for record in by_rule(records, "support_chain")}


def footing(key: str, x: float, y: float, size: float, bottom: float, top: float) -> Any:
    h = size / 2
    return make("footing", key, {"kind": "polygon", "points_mm": box(x - h, y - h, x + h, y + h)}, bottom, top,
                params={"reader_id": f"footing:reader:{key}"})


def sump(key: str, x: float, y: float, rim: float = -2.5, floor: float = -3.3, relations: dict[str, list[str]] | None = None) -> Any:
    card = make("sump", key, {"kind": "polygon", "points_mm": box(x - 400, y - 400, x + 400, y + 400)}, floor, rim)
    for name, ids in (relations or {}).items():
        for cid in ids:
            card.relate(name, cid)
    return card


def foundation_beam(key: str, start: tuple[float, float], end: tuple[float, float], bottom: float = -3.1, top: float = -2.0) -> Any:
    plan = {"kind": "axis", "start_mm": list(start), "end_mm": list(end), "width_mm": 400.0}
    return make("foundation_beam", key, plan, bottom, top, mark="JL2", params={"reader_id": f"jl:reader:{key}"})


def flight(key: str, start: tuple[float, float], end: tuple[float, float], low: float, high: float, width: float = 1200.0,
           treads: int = 12) -> Any:
    plan = {"kind": "axis", "start_mm": list(start), "end_mm": list(end), "width_mm": width}
    return make("stair", key, plan, low, high, mark="TB1",
                params={"part": "flight", "section_mm": {"treads": treads, "risers": treads + 1, "tread": 270.0}})


def landing(key: str, ring: list[list[float]], top: float, thickness: float = 100.0) -> Any:
    return make("stair", key, {"kind": "polygon", "points_mm": ring}, round(top - thickness / 1000.0, 4), top, params={"part": "landing"})


def strip(key: str, ring: list[list[float]], top: float, thickness: float = 120.0) -> Any:
    return make("post_pour_strip", key, {"kind": "polygon", "points_mm": ring}, round(top - thickness / 1000.0, 4), top)


class RaftReferenceTest(unittest.TestCase):
    def test_reference_of_the_raft_drawing_maps_to_the_raft_card(self) -> None:
        ids = raft_source.reference_ids(make_ctx())
        self.assertEqual(ids, {raft_component_id("D4", "BPB01"): component_id("raft", ROOF)})

    def test_a_reference_two_rafts_share_is_left_out(self) -> None:
        twin = raft_fact()
        twin.key = "ground.slab-instance:raft-2"
        ctx = make_ctx()
        slabs = ctx.slabs()
        doubled = type(slabs)(**{**vars(slabs), "instances": [*slabs.instances, twin]})
        self.assertEqual(raft_source.reference_ids(make_ctx(slabs_entry=lambda: doubled)), {})

    def test_converted_sump_is_part_of_the_raft_card(self) -> None:
        ctx = make_ctx()
        reference = raft_component_id("D4", "BPB01")
        raw = {
            "card": "instance", "component_id": "sump:reader:1", "family": "sump", "mark": None, "type_id": None,
            "plan": {"status": "located", "kind": "polygon", "frame_id": "main", "outline_mm": box(1000, 1000, 1800, 1800)},
            "vertical": {"bottom": {"symbolic": "elevation:-3.300", "status": "resolved", "value_m": -3.3},
                         "top": {"symbolic": "elevation:-2.500", "status": "resolved", "value_m": -2.5}},
            "relations": {"part_of": [reference]}, "source": {"drawing_ids": ["D4"], "tool": "t", "verification": "rule"}, "issues": [],
        }
        card = convert([raw], [], ctx, external=raft_source.reference_ids(ctx))[0]
        self.assertEqual(card["relations"]["part_of"], [component_id("raft", ROOF)])
        self.assertEqual(card["params"]["reader_id"], "sump:reader:1")


class ConvertStairTest(unittest.TestCase):
    def test_flight_becomes_an_axis_and_landing_a_polygon(self) -> None:
        ctx = make_ctx()
        source = {"drawing_ids": ["D9"], "tool": "t", "verification": "rule"}
        flight_raw = {
            "card": "instance", "component_id": "stair:1:f1", "family": "stair", "mark": "TB1", "type_id": None, "part": "flight",
            "plan": {"status": "located", "kind": "flight", "frame_id": "main", "along": "x", "ascending": True,
                     "start_mm": [1000.0, 600.0], "end_mm": [4240.0, 600.0], "across_range_mm": [0.0, 1200.0]},
            "vertical": {"bottom": {"symbolic": "elevation:-0.050", "status": "resolved", "value_m": -0.05},
                         "top": {"symbolic": "elevation:+2.050", "status": "resolved", "value_m": 2.05}},
            "relations": {"part_of": ["stair:1"]}, "source": source, "issues": [],
            "section_mm": {"treads": 12, "risers": 13},
        }
        landing_raw = {
            "card": "instance", "component_id": "stair:1:l1", "family": "stair", "mark": None, "type_id": None, "part": "landing",
            "plan": {"status": "located", "kind": "landing", "frame_id": "main", "outline_mm": box(4240, 0, 5700, 1200)},
            "vertical": {"top": {"symbolic": "elevation:+2.050", "status": "resolved", "value_m": 2.05},
                         "bottom": {"symbolic": "top-t", "status": "unresolved", "value_m": None}},
            "relations": {}, "source": source, "issues": [],
        }
        converted = {card["params"]["reader_id"]: card for card in convert([flight_raw, landing_raw], [], ctx)}
        f, landing_card = card_from_dict(converted["stair:1:f1"]), card_from_dict(converted["stair:1:l1"])
        self.assertEqual((f.plan.kind, f.plan.start_mm, f.plan.end_mm, f.plan.width_mm), ("axis", (1000.0, 600.0), (4240.0, 600.0), 1200.0))
        self.assertEqual(f.z_range, (-0.05, 2.05))
        self.assertEqual(f.params["part"], "flight")
        self.assertEqual(f.params["reader_relations"], {"part_of": ["stair:1"]})
        self.assertEqual(landing_card.plan.kind, "polygon")
        self.assertIsNone(landing_card.z_range)  # no thickness drawn: not drawn, its top still known
        self.assertEqual(landing_card.top.value_m, 2.05)

    def test_flight_without_width_is_not_placed(self) -> None:
        raw = {"card": "instance", "component_id": "stair:1:f9", "family": "stair", "mark": None, "type_id": None,
               "plan": {"status": "located", "kind": "flight", "frame_id": "main", "start_mm": [0, 0], "end_mm": [3000, 0]},
               "vertical": {}, "relations": {}, "source": {"drawing_ids": ["D9"], "tool": "t", "verification": "rule"}, "issues": []}
        card = convert([raw], [], make_ctx())[0]
        self.assertIsNone(card["plan"])
        self.assertIn("plan_flight_incomplete", [issue["code"] for issue in card["issues"]])


class ColumnOnFoundationTest(unittest.TestCase):
    def test_highest_foundation_member_wins_over_the_raft(self) -> None:
        base = raft()
        jl = foundation_beam("jl", (3000, -1000), (3000, 7000))
        on_beam = column("on-beam", 3000, 3000, "基础顶面@-0.05", 4.15)
        on_raft = column("on-raft", 500, 500, "基础顶面@-0.05", 4.15)
        resolver = FoundationTop([
            _Support(jl.params["reader_id"], "foundation_beam", "JL2", -2.0, ((2800.0, -1000.0), (3200.0, -1000.0), (3200.0, 7000.0), (2800.0, 7000.0)),
                     ((2800.0, -1000.0), (3200.0, -1000.0), (3200.0, 7000.0), (2800.0, 7000.0)), "beam_top", ()),
            _Support("raft:D4:BPB01", "raft", "BPB01", -2.5, tuple(map(tuple, box(-1000, -1000, 7000, 7000))),
                     tuple(map(tuple, box(-1000, -1000, 7000, 7000))), "raft_top", ()),
        ], "main", external={"raft:D4:BPB01": base.component_id})
        records = junctions.apply([base, jl, on_beam, on_raft], VERTICAL, foundation_top=resolver)
        self.assertEqual((on_beam.bottom.symbol, on_beam.bottom.value_m), (symbol_ref(jl.component_id, "top"), -2.0))
        self.assertEqual(on_beam.relations["supported_by"], [jl.component_id])
        self.assertEqual((on_raft.bottom.symbol, on_raft.bottom.value_m), (symbol_ref(base.component_id, "top"), -2.5))
        self.assertEqual(on_raft.relations["supported_by"], [base.component_id])
        supports = {record["component_id"]: record["support"] for record in by_rule(records, "column_bottom_on_support")}
        self.assertEqual((supports[on_beam.component_id], supports[on_raft.component_id]), ("foundation_beam", "raft"))
        grounded = chain(records)
        self.assertEqual((grounded[on_beam.component_id], grounded[jl.component_id]), ("ok", "ok"))

    def test_column_on_a_footing_and_the_footing_is_a_root(self) -> None:
        base = footing("f1", 20000, 0, 3000, -2.0, -0.8)
        hooked = column("hk", 20000, 0, "基础顶面@-0.05", 4.15)
        stated = column("st", 20000, 0, -0.8, 4.15)
        lone = footing("f2", 40000, 0, 3000, -2.0, -0.8)

        def resolver(x: float, y: float) -> dict[str, Any]:
            return {"status": "resolved", "value_m": -0.8, "component_id": base.params["reader_id"], "family": "footing", "basis": "footing_top",
                    "issues": ["point_on_slope"]}

        records = junctions.apply([base, hooked, lone], VERTICAL, foundation_top=resolver)
        self.assertEqual((hooked.bottom.value_m, hooked.relations["supported_by"]), (-0.8, [base.component_id]))
        self.assertIn("foundation_top_position", codes(hooked))
        grounded = chain(records)
        self.assertEqual((grounded[base.component_id], grounded[lone.component_id], grounded[hooked.component_id]), ("ok", "ok", "ok"))
        junctions.apply([footing("f1", 20000, 0, 3000, -2.0, -0.8), stated], VERTICAL)
        self.assertEqual(stated.relations["supported_by"], [component_id("footing", "f1")])

    def test_column_with_nothing_read_under_it_is_pending(self) -> None:
        lone = column("lone", 90000, 0, "基础顶面@-0.05", 4.15)
        records = junctions.apply([lone], VERTICAL, foundation_top=lambda x, y: {"status": "unresolved", "reason": "no_foundation_under_point"})
        self.assertEqual(by_rule(records, "column_bottom_on_support")[0]["support"], "foundation_pending")
        self.assertIn("foundation_top_pending", codes(lone))


class InRaftTest(unittest.TestCase):
    def test_sump_part_of_the_raft_and_grounded_through_it(self) -> None:
        base = raft()
        inside = sump("in", 3000, 3000)
        named = sump("named", 2000, 2000, relations={"part_of": [base.component_id]})
        deep_rim = sump("rim", 5000, 5000, rim=-2.3)
        outside = sump("out", 30000, 0)
        records = junctions.apply([base, inside, named, deep_rim, outside], VERTICAL)
        rule = {record["component_id"]: record for record in by_rule(records, "sump_in_raft")}
        self.assertEqual(inside.relations["part_of"], [base.component_id])
        self.assertEqual(named.relations["part_of"], [base.component_id])
        self.assertEqual((rule[inside.component_id]["status"], rule[named.component_id]["status"]), ("ok", "ok"))
        self.assertEqual(rule[deep_rim.component_id]["status"], "issue")
        self.assertIn("sump_vs_raft", codes(deep_rim))
        self.assertEqual(rule[outside.component_id]["status"], "issue")
        grounded = chain(records)
        self.assertEqual((grounded[inside.component_id], grounded[outside.component_id]), ("ok", "issue"))

    def test_foundation_beam_hosted_by_the_raft(self) -> None:
        base = raft()
        jl = foundation_beam("jl", (3000, 0), (3000, 6000))
        high = foundation_beam("high", (1000, 0), (1000, 6000), bottom=-2.0, top=-0.9)
        records = junctions.apply([base, jl, high], VERTICAL)
        rule = {record["component_id"]: record for record in by_rule(records, "foundation_beam_in_raft")}
        self.assertEqual(jl.relations["hosted_by"], [base.component_id])
        self.assertEqual(rule[jl.component_id]["status"], "ok")
        self.assertEqual(rule[high.component_id]["status"], "issue")
        self.assertEqual(chain(records)[jl.component_id], "ok")


class StairTest(unittest.TestCase):
    def setUp(self) -> None:
        # a flight from x 0 to 3240 rising -2.5 → -0.4 off the raft top, a landing beyond its high end
        self.base = make("raft", "r", {"kind": "polygon", "points_mm": box(-3000, -600, 0, 600)}, -3.1, -2.5)
        self.first = flight("f1", (0, 0), (3240, 0), -2.5, -0.4)
        self.landing = landing("l1", box(3240, -600, 4700, 600), -0.4)
        self.second = flight("f2", (3240, 2000), (0, 2000), -0.4, 1.7)
        self.landing2 = landing("l2", box(3240, 1400, 4700, 2600), -0.4)

    def test_flight_ends_land_on_floor_and_landing(self) -> None:
        records = junctions.apply([self.base, self.first, self.landing], VERTICAL)
        ends = {record["end"]: record for record in by_rule(records, "stair_flight_end") if record["component_id"] == self.first.component_id}
        self.assertEqual((ends["low"]["status"], ends["low"]["target"]), ("ok", self.base.component_id))
        self.assertEqual((ends["high"]["status"], ends["high"]["target"]), ("ok", self.landing.component_id))
        self.assertEqual(sorted(self.first.relations["supported_by"]), sorted([self.base.component_id, self.landing.component_id]))
        grounded = chain(records)
        self.assertEqual((grounded[self.first.component_id], grounded[self.landing.component_id]), ("ok", "ok"))

    def test_level_and_plan_mismatches_are_reported(self) -> None:
        high_landing = landing("hi", box(3240, -600, 4700, 600), -0.3)
        far_landing = landing("far", box(3500, 1400, 4700, 2600), 1.7)
        records = junctions.apply([self.base, self.first, high_landing, self.second, far_landing], VERTICAL)
        ends = {(record["component_id"], record["end"]): record for record in by_rule(records, "stair_flight_end")}
        level = ends[(self.first.component_id, "high")]
        self.assertEqual((level["status"], level["target"]), ("issue", high_landing.component_id))
        self.assertIn("高差 100 mm", level["detail"])
        plan = ends[(self.second.component_id, "low")]
        self.assertEqual(plan["status"], "issue")
        self.assertIn("stair_flight_end_unsupported", codes(self.second))

    def test_a_same_level_landing_short_of_the_end_is_named_before_one_overhead(self) -> None:
        short = landing("short", box(3640, 1400, 4700, 2600), -0.4)
        overhead = landing("over", box(3240, 1400, 4700, 2600), 3.0)
        records = junctions.apply([self.base, self.first, self.landing, self.second, short, overhead], VERTICAL)
        low = next(record for record in by_rule(records, "stair_flight_end")
                   if record["component_id"] == self.second.component_id and record["end"] == "low")
        self.assertEqual((low["status"], low["target"]), ("issue", short.component_id))
        self.assertIn("同标高的平台或楼面没接上", low["detail"])
        self.assertIn("平面距 400 mm，高差 0 mm", low["detail"])

    def test_chain_climbs_through_landings(self) -> None:
        records = junctions.apply([self.base, self.first, self.landing, self.landing2, self.second], VERTICAL)
        self.assertIn(self.landing2.component_id, self.second.relations["supported_by"])
        grounded = chain(records)
        self.assertEqual(grounded[self.second.component_id], "issue")  # landing 2 touches neither flight 1 nor landing 1's flight
        joined = landing("l3", box(3240, -600, 4700, 2600), -0.4)
        records = junctions.apply([self.base, self.first, joined, flight("f2", (3240, 2000), (0, 2000), -0.4, 1.7)], VERTICAL)
        self.assertTrue(all(status == "ok" for status in chain(records).values()))

    def test_landing_beside_a_floor_slab_is_carried_by_it(self) -> None:
        beside = landing("side", box(-1500, 3000, 0, 4000), 4.15)
        floor = slab("floor", box(0, 3000, 6000, 6000), 4.15)
        junctions.apply([beside, floor], VERTICAL)
        self.assertEqual(beside.relations["supported_by"], [floor.component_id])


class StripTest(unittest.TestCase):
    def test_strip_part_of_its_slabs_and_not_an_overlap(self) -> None:
        left, right = slab("left", box(0, 0, 3000, 6000), 4.15), slab("right", box(3000, 0, 6000, 6000), 4.15)
        other_floor = slab("upper", box(0, 0, 6000, 6000), 7.75)
        band = strip("band", box(2600, 0, 3400, 6000), 4.15)
        off = strip("off", box(20000, 0, 20800, 6000), 4.15)
        records = junctions.apply([left, right, other_floor, band, off], VERTICAL)
        self.assertEqual(sorted(band.relations["part_of"]), sorted([left.component_id, right.component_id]))
        rule = {record["component_id"]: record["status"] for record in by_rule(records, "strip_in_slab")}
        self.assertEqual((rule[band.component_id], rule[off.component_id]), ("ok", "issue"))
        self.assertIn("strip_no_slab", codes(off))
        self.assertEqual([record for record in by_rule(records, "overlap_same_family") if band.component_id in (record["component_id"], record["target"])], [])


class FlightSceneTest(unittest.TestCase):
    def test_flight_is_drawn_as_steps(self) -> None:
        card = flight("f", (0, 0), (3240, 0), -0.05, 2.05, treads=12)
        drawn = geometry(card)
        self.assertEqual(drawn["kind"], "opening_assembly")
        self.assertEqual((drawn["axis"], drawn["thickness_m"]), ({"start": [0.0, 0.0], "end": [3.24, 0.0]}, 1.2))
        steps = drawn["representations"]
        self.assertEqual(len(steps), 12)
        rise = 2.1 / 13
        self.assertEqual((steps[0]["z_bottom_m"], steps[0]["z_top_m"]), (-0.05, round(-0.05 + rise, 4)))
        self.assertEqual((steps[-1]["axis"]["end"], steps[-1]["z_top_m"]), ([3.24, 0.0], round(-0.05 + 12 * rise, 4)))
        self.assertEqual(steps[5]["z_bottom_m"], round(-0.05 + 4 * rise, 4))
        self.assertEqual(drawn["stair_flight"]["risers"], 13)
        plain = geometry(landing("l", box(0, 0, 1000, 1000), 2.05))
        self.assertEqual(plain["kind"], "polygon_extrusion")


class FootingSceneTest(unittest.TestCase):
    def sloped(self, top: float = -0.8, top_outline: Any = None) -> Any:
        card = footing("j", 0, 0, 6600, -2.0, top)
        card.params.update({"section_mm": {"a": 6600.0, "b": 6600.0, "form": "sloped", "h_mm": [350, 850]},
                            "top_outline_mm": top_outline or box(-500, -450, 500, 450)})
        return card

    def test_sloped_footing_is_plate_and_steps_up_to_the_top_outline(self) -> None:
        drawn = geometry(self.sloped())
        self.assertEqual(drawn["kind"], "opening_assembly")
        self.assertEqual((drawn["axis"], drawn["thickness_m"]), ({"start": [-3.3, 0.0], "end": [3.3, 0.0]}, 6.6))
        parts = drawn["representations"]
        self.assertEqual([part["role"] for part in parts], ["footing_plate"] + ["footing_slope_step"] * 4)
        self.assertEqual((parts[0]["z_bottom_m"], parts[0]["z_top_m"], parts[0]["depth_m"]), (-2.0, -1.65, 6.6))
        self.assertEqual((parts[1]["z_bottom_m"], parts[1]["axis"]["start"], parts[1]["depth_m"]), (-1.65, [-2.6, 0.0], 5.175))
        self.assertEqual((parts[-1]["axis"], parts[-1]["depth_m"], parts[-1]["z_top_m"]),
                         ({"start": [-0.5, 0.0], "end": [0.5, 0.0]}, 0.9, -0.8))
        self.assertEqual((drawn["footing_slope"]["steps"], drawn["footing_slope"]["slope_m"]), (4, 0.85))

    def test_footing_stays_a_prism_when_heights_or_outline_disagree(self) -> None:
        self.assertEqual(geometry(self.sloped(top=-1.0))["kind"], "polygon_extrusion")
        self.assertEqual(geometry(self.sloped(top_outline=box(3000, 0, 4000, 900)))["kind"], "polygon_extrusion")
        self.assertEqual(geometry(footing("p", 0, 0, 2000, -2.0, -1.2))["kind"], "polygon_extrusion")


class RegistryTest(unittest.TestCase):
    def test_new_sources_registered_and_quiet_without_drawings(self) -> None:
        for name in ("footings", "sumps", "foundation_beams", "stairs", "post_pour_strips"):
            self.assertIn(name, registry.SOURCES)
            self.assertIsNotNone(registry.load_source(name), name)
        built = assemble(make_ctx(), project_ref="p")
        self.assertEqual([issue for issue in built["assembly"].issues if issue["code"] == "source_failed"], [])
        runs = {run.name: run.status for run in built["assembly"].sources}
        self.assertEqual({name: runs[name] for name in ("footings", "stairs", "post_pour_strips")},
                         {"footings": "ok", "stairs": "ok", "post_pour_strips": "ok"})


if __name__ == "__main__":
    unittest.main()
