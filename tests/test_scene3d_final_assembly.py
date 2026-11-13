"""Work package G1 on synthetic data: indicative roof ends (the slab plan's own note states an
architectural elevation and a column plan title a structural level of the same number over the same
place), walls and wall columns standing on the foundation member under them, review findings
attached to components, layer groups, and the scene-level findings list of the package."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers import skeleton as sk
from cdm_ir.scene3d import junctions
from cdm_ir.scene3d.assemble import assemble
from cdm_ir.scene3d.cards import card_from_dict, symbol_ref
from cdm_ir.scene3d.context import INDICATIVE_BASIS, INDICATIVE_LABEL
from cdm_ir.scene3d.findings import attach, load_findings, project_root
from cdm_ir.scene3d.scene import display
from cdm_ir.scene3d.service import publish
from cdm_ir.scene3d.sources import slabs as slabs_source
from cdm_ir.scene3d.sources._convert import convert
from tests.test_scene3d_assembly import _patch, _view, make_ctx, synthetic_skeleton
from tests.test_scene3d_junctions import VERTICAL, box, by_rule, codes, column, make, raft, rect, reader_beam, wall


def _source(drawing: str, kind: str, handle: str, value: float, nature: str, zone: str, text: str = "") -> sk.LevelSource:
    return sk.LevelSource(drawing, f"{drawing}/9", "primary", kind, (handle,), text or f"{value:.3f}", f"{value:.3f}", None, value, None,
                          nature, None, None, None, (zone,), "stated")


def _zone(zone_id: str, bbox: tuple[float, float, float, float]) -> sk.Zone:
    return sk.Zone(zone_id, "main", "axis_rectangle", ("1", "2"), ("A", "B"), bbox, (), ())


def _number(value: float, nature: str, drawing: str, kind: str, handle: str, zone: str) -> sk.Level:
    level_id = f"lv:main:{value:.3f}" + (":arch" if nature == "architectural" else "")
    return sk.Level(level_id, "main", (), value, None, nature, "roof", zone, (zone,), (_source(drawing, kind, handle, value, nature, zone),), "stated")


def roof_skeleton(*, title_zone: str = "zone:roof", title_view: str = "column_plan", second: bool = False) -> sk.ProjectSkeleton:
    """The synthetic project plus a column plan D7 whose title states 26.200 over 1-2/A-B and the
    roof slab plan D6's note stating 建筑找坡标高 26.200 over the same zone (D6's title names
    ``机房屋面`` without a number). ``second``: both also state 31.600 there."""

    base = synthetic_skeleton()
    zones = (_zone("zone:roof", (0.0, 0.0, 6000.0, 6000.0)), _zone("zone:far", (6000.0, 6000.0, 12000.0, 12000.0)))
    view = _view("D7", "primary", title_view, (_patch((7000, 1000, 7200, 1200), -700000.0, -100000.0),), base.registrations[0].level)
    levels = [_number(26.2, "structural", "D7", "view_title", "T7", title_zone), _number(26.2, "architectural", "D6", "slab_note", "N6", "zone:roof")]
    if second:
        levels += [_number(31.6, "structural", "D7", "view_title", "T8", title_zone), _number(31.6, "architectural", "D6", "slab_note", "N7", "zone:roof")]
    return sk.ProjectSkeleton("fp-roof", base.frames, (*base.registrations, view), (*base.levels, *levels), zones, None, ())


def roof_slab(skeleton: sk.ProjectSkeleton) -> dict[str, Any]:
    ctx = make_ctx(skeleton=skeleton)
    return next(card for card in slabs_source.cards(ctx) if card.get("card") == "instance" and card["source"]["drawing_ids"] == ["D6"])


class IndicativeTest(unittest.TestCase):
    def test_slab_is_drawn_at_the_indicated_value_and_stays_unresolved(self) -> None:
        card = roof_slab(roof_skeleton())
        top, bottom = card["vertical"]["top"], card["vertical"]["bottom"]
        self.assertEqual((top["status"], top["value_m"], top["bound_m"], top["basis"]), ("unresolved", None, 26.2, INDICATIVE_BASIS))
        self.assertEqual(set(top["evidence"]), {"cad:D6:N6", "cad:D7:T7"})
        self.assertEqual((bottom["status"], bottom["bound_m"]), ("unresolved", 26.08))
        self.assertTrue(bottom["basis"].startswith(INDICATIVE_BASIS))
        note = card["params"]["indicative"]
        self.assertEqual((note["label"], note["value_m"]), (INDICATIVE_LABEL, 26.2))
        self.assertEqual({item["drawing_id"]: item["handles"] for item in note["evidence"]}, {"D6": ["N6"], "D7": ["T7"]})
        self.assertIn("level_indicative", [issue["code"] for issue in card["issues"]])
        built = card_from_dict(card)
        self.assertFalse(built.fully_resolved)
        self.assertEqual(built.z_range, (26.08, 26.2))

    def test_no_indication_without_one_matching_column_plan_title(self) -> None:
        for skeleton in (roof_skeleton(title_zone="zone:far"), roof_skeleton(title_view="slab_plan"), roof_skeleton(second=True)):
            top = roof_slab(skeleton)["vertical"]["top"]
            self.assertEqual(top["status"], "unresolved")
            self.assertNotIn("bound_m", top)
            self.assertNotEqual(top["basis"], INDICATIVE_BASIS)

    def test_reader_beam_end_and_the_end_defined_from_it(self) -> None:
        ctx = make_ctx(skeleton=roof_skeleton())
        plan = {"kind": "centerline", "status": "located", "frame_id": "main", "start_mm": [300, 3000], "end_mm": [5700, 3000], "width_mm": 300}
        roof = reader_beam("beam:roof", plan, {"symbolic": "level:机房屋面", "status": "unresolved", "level_id": "lv:main:name:机房屋面", "offset_mm": 0},
                           {"symbolic": "top-h", "status": "unresolved", "offset_mm": -600})
        types = [{"type_id": "bt:1", "family": "beam", "mark": "KL1", "section": {"b_mm": 300, "h_mm": 600},
                  "source": {"drawing_ids": ["D6"], "tool": "beam_plan_reader"}}]
        instance = convert([roof], types, ctx)[1]
        card_from_dict(instance)
        top, bottom = instance["vertical"]["top"], instance["vertical"]["bottom"]
        self.assertEqual((top["status"], top["bound_m"], top["basis"]), ("unresolved", 26.2, INDICATIVE_BASIS))
        self.assertEqual((bottom["status"], bottom["bound_m"]), ("unresolved", 25.6))
        self.assertTrue(bottom["basis"].startswith(INDICATIVE_BASIS))
        self.assertEqual(instance["params"]["indicative"]["label"], INDICATIVE_LABEL)

    def test_scene_marks_the_object_and_column_tops_on_it_are_listed_apart(self) -> None:
        built = assemble(make_ctx(skeleton=roof_skeleton()), project_ref="p")
        roof = next(item for item in built["objects"] if item.display.get("indicative"))
        self.assertEqual((roof.z_bottom_m, roof.z_top_m, roof.status), (26.08, 26.2, "degraded"))
        self.assertEqual(roof.display["indicative"]["label"], INDICATIVE_LABEL)
        self.assertEqual(roof.display["indicative"]["basis"], INDICATIVE_BASIS.split(":", 1)[1])
        end = roof.display["vertical"]["top"]
        self.assertEqual((end["drawn_to_m"], end["indicative"], end["status"]), (26.2, True, "unresolved"))
        self.assertIn("示意", end["note"])
        shown = {"label": INDICATIVE_LABEL, "basis": "t", "evidence": []}
        post = column("c", 0, 0, 22.5, 26.2)
        accurate = column("c2", 6000, 0, 22.5, 26.2)
        on_roof = make("beam", "b", {"kind": "axis", "start_mm": [300, 0], "end_mm": [5700, 0], "width_mm": 300}, "机房屋面@25.6", "机房屋面@26.2",
                       mark="WKL1", params={"indicative": shown})
        stated = make("beam", "b2", {"kind": "axis", "start_mm": [6000, 300], "end_mm": [6000, 5700], "width_mm": 300}, 25.6, 26.2, mark="WKL2")
        tops = {record["component_id"]: record for record in by_rule(junctions.apply([post, accurate, on_roof, stated], VERTICAL), "column_top_capped")}
        self.assertEqual((tops[post.component_id]["status"], tops[post.component_id].get("indicative")), ("ok", True))
        self.assertIn("示意", tops[post.component_id]["detail"])
        self.assertNotIn("indicative", tops[accurate.component_id])


def jl_hook(x: float, y: float) -> dict[str, Any] | None:
    """A foundation beam JL along x = 3000 (b = 500) inside a raft (top -2.5); the beam top -2.0."""

    if not (-1000 <= x <= 7000 and -1000 <= y <= 7000):
        return None
    if abs(x - 3000) <= 250:
        return {"status": "resolved", "value_m": -2.0, "component_id": "jl:reader:1", "basis": "foundation_beam_top", "evidence": ["cad:F9:J1"]}
    return {"status": "resolved", "value_m": -2.5, "component_id": "raft:reader:1", "basis": "raft_top"}


class WallsOnFoundationTest(unittest.TestCase):
    def cards(self) -> dict[str, Any]:
        base = make("raft", "raft", {"kind": "polygon", "points_mm": box(-1000, -1000, 7000, 7000)}, -3.1, -2.5, params={"reader_id": "raft:reader:1"})
        beam = make("foundation_beam", "jl", {"kind": "axis", "start_mm": [3000, 0], "end_mm": [3000, 6000], "width_mm": 500}, -3.1, -2.0,
                    mark="JL2", params={"reader_id": "jl:reader:1"})
        point = make("wall_column", "ybz", {"kind": "point", "point_mm": [3000, 3000], "outline_mm": rect(3000, 3000, 500, 500)}, "基础顶面@-0.05", -0.05)
        along = wall("along", (3000, 500), (3000, 5500), "基础顶面@-0.05", -0.05)
        across = wall("across", (500, 3000), (5500, 3000), "基础顶面@-0.05", -0.05)
        plain = wall("plain", (500, 500), (2500, 500), "基础顶面@-0.05", -0.05)
        return {"raft": base, "jl": beam, "point": point, "along": along, "across": across, "plain": plain}

    def test_wall_column_and_wall_stand_on_the_foundation_beam_not_in_it(self) -> None:
        cards = self.cards()
        records = junctions.apply(list(cards.values()), VERTICAL, foundation_top=jl_hook)
        jl, point, along = cards["jl"], cards["point"], cards["along"]
        for card in (point, along):
            self.assertEqual((card.bottom.symbol, card.bottom.value_m), (symbol_ref(jl.component_id, "top"), -2.0))
            self.assertTrue(card.bottom.basis.startswith("junction_on_foundation_top:foundation_beam_top"))
            self.assertIn("cad:F9:J1", card.bottom.evidence)
            self.assertEqual(card.relations["supported_by"], [jl.component_id])
        supported = {record["component_id"]: record for record in records if record["rule"].endswith("_bottom_on_support")}
        self.assertEqual((supported[point.component_id]["status"], supported[point.component_id]["support"]), ("ok", "foundation_beam"))
        self.assertEqual(supported[along.component_id]["rule"], "wall_bottom_on_support")

    def test_wall_over_different_tops_keeps_the_raft_rule_and_reports_it(self) -> None:
        cards = self.cards()
        junctions.apply(list(cards.values()), VERTICAL, foundation_top=jl_hook)
        across, plain, base = cards["across"], cards["plain"], cards["raft"]
        self.assertEqual((across.bottom.value_m, across.bottom.basis), (-2.5, "junction_on_raft_top"))
        self.assertIn("foundation_top_varies", codes(across))
        self.assertEqual((plain.bottom.value_m, plain.relations["supported_by"]), (-2.5, [base.component_id]))
        self.assertTrue(plain.bottom.basis.startswith("junction_on_foundation_top:raft_top"))

    def test_v1_rules_keep_walls_on_the_raft(self) -> None:
        cards = self.cards()
        asked: list[tuple[float, float]] = []
        junctions.apply(list(cards.values()), VERTICAL, foundation_top=lambda x, y: asked.append((x, y)) or jl_hook(x, y), version=1)
        self.assertEqual((cards["point"].bottom.value_m, cards["point"].bottom.basis), (-2.5, "junction_on_raft_top"))
        self.assertEqual(asked, [])


def finding(fid: str, title: str, evidence: list[dict[str, Any]], *, status: str = "open", revision: int = 1) -> dict[str, Any]:
    return {"finding_id": fid, "title": title, "severity": "high", "status": status, "revision": revision, "reason": "", "evidence": evidence}


class FindingsTest(unittest.TestCase):
    def cards(self) -> list[Any]:
        base = raft()
        base = card_from_dict({**base.to_dict(), "mark": "BPB01", "source": {"drawing_ids": ["D4"], "handles": ["R1"], "tool": "t", "verification": "rule"}})
        kl1 = card_from_dict({**make("beam", "kl1", {"kind": "axis", "start_mm": [0, 0], "end_mm": [6000, 0], "width_mm": 300}, 3.55, 4.15, mark="KL1").to_dict(),
                              "source": {"drawing_ids": ["D6"], "handles": ["E1"], "tool": "t", "verification": "rule"}})
        kl10 = card_from_dict({**make("beam", "kl10", {"kind": "axis", "start_mm": [0, 6000], "end_mm": [6000, 6000], "width_mm": 300}, 3.55, 4.15, mark="KL10").to_dict(),
                               "source": {"drawing_ids": ["D6"], "handles": ["E2"], "tool": "t", "verification": "rule"}})
        return [base, kl1, kl10]

    def test_same_drawing_and_mark_or_box_attach_nothing_else_does(self) -> None:
        boxes = {("D4", "R1"): (0.0, 0.0, 100.0, 100.0), ("D6", "E1"): (500.0, 500.0, 600.0, 600.0), ("D6", "E2"): (0.0, 900.0, 600.0, 1000.0)}
        records = [
            finding("f-mark", "方案未写明 BPB01 筏板厚度", [{"drawing_id": "D4", "handles": ["N1"], "boxes": [[900, 900, 950, 950]]}]),
            finding("f-box", "梁顶标高与方案不符", [{"drawing_id": "D6", "handles": ["X1"], "boxes": [[550, 550, 560, 560]]}]),
            finding("f-other-drawing", "KL1 截面", [{"drawing_id": "D9", "handles": ["Y1"], "boxes": [[550, 550, 560, 560]]}]),
            finding("f-token", "KL1 与方案不符", [{"drawing_id": "D6", "handles": ["Z1"], "note": "见 KL1 原位标注"}], status="withdrawn"),
            finding("f-note", "筏板混凝土等级", [{"drawing_id": "D4", "handles": ["N2"], "boxes": [[5000, 5000, 5100, 5100]]}]),
        ]
        cards = self.cards()
        scene, per_card = attach(records, cards, lambda drawing, handle: boxes.get((drawing, handle)))
        by_id = {entry["finding_id"]: entry for entry in scene}
        base, kl1, kl10 = cards
        self.assertEqual(by_id["f-mark"]["component_ids"], [base.component_id])
        self.assertEqual(by_id["f-mark"]["matched_by"], {base.component_id: ["mark"]})
        self.assertEqual(by_id["f-box"]["component_ids"], [kl1.component_id])
        self.assertEqual(by_id["f-box"]["matched_by"], {kl1.component_id: ["box"]})
        self.assertEqual(by_id["f-other-drawing"]["component_ids"], [])
        self.assertEqual(by_id["f-token"]["component_ids"], [kl1.component_id])
        self.assertEqual((by_id["f-note"]["component_ids"], by_id["f-note"]["drawing_id"]), ([], "D4"))
        self.assertEqual(by_id["f-note"]["evidence"], [{"drawing_id": "D4", "handles": ["N2"]}])
        self.assertNotIn(kl10.component_id, per_card)
        self.assertEqual([entry["finding_id"] for entry in per_card[kl1.component_id]], ["f-box", "f-token"])
        self.assertEqual(per_card[kl1.component_id][1]["status"], "withdrawn")
        self.assertEqual(set(scene[0]), {"finding_id", "title", "severity", "status", "drawing_id", "component_ids", "evidence", "archived", "matched_by"})

    def test_a_finding_stays_on_the_member_it_names_or_its_box_frames(self) -> None:
        base, kl1, kl10 = self.cards()
        wall = card_from_dict({**kl1.to_dict(), "source": {"drawing_ids": ["D4"], "handles": ["W1"], "tool": "t", "verification": "rule"}})
        sump = card_from_dict({**kl10.to_dict(), "source": {"drawing_ids": ["D4"], "handles": ["S1"], "tool": "t", "verification": "rule"}})
        boxes = {("D4", "R1"): (0.0, 0.0, 100.0, 100.0), ("D4", "W1"): (40.0, 40.0, 60.0, 42.0), ("D4", "S1"): (45.0, 50.0, 55.0, 60.0)}

        def at(box: list[float]) -> list[dict[str, Any]]:
            return [{"drawing_id": "D4", "handles": ["R1"], "boxes": [box]}]

        records = [
            finding("f-named", "方案未写明 BPB01 板底标高", at([30, 30, 70, 70])),
            finding("f-outline", "筏板抗渗等级方案未写", at([-2, -2, 101, 101])),
            finding("f-region", "水池区域做法未写", at([35, 35, 65, 65])),
        ]
        scene, per_card = attach(records, [base, wall, sump], lambda drawing, handle: boxes.get((drawing, handle)))
        by_id = {entry["finding_id"]: entry for entry in scene}
        self.assertEqual(by_id["f-named"]["matched_by"], {base.component_id: ["box", "mark"]})
        self.assertEqual(by_id["f-outline"]["matched_by"], {base.component_id: ["box"]})
        self.assertEqual(by_id["f-region"]["component_ids"], sorted([base.component_id, wall.component_id, sump.component_id]))
        self.assertEqual([entry["finding_id"] for entry in per_card[wall.component_id]], ["f-region"])

    def test_latest_revision_from_archive_and_live_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            (root / "review" / "archive").mkdir(parents=True)
            (root / "review" / "archive" / "findings-1.jsonl").write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in (
                finding("a", "first", []), finding("a", "second", [], status="withdrawn", revision=2), finding("b", "kept", []))) + "\n", encoding="utf-8")
            (root / "review" / "findings.jsonl").write_text(json.dumps(finding("c", "live", [])) + "\n", encoding="utf-8")
            loaded = {item["finding_id"]: item for item in load_findings(root)}
            self.assertEqual((loaded["a"]["title"], loaded["a"]["status"], loaded["a"]["archived"]), ("second", "withdrawn", True))
            self.assertEqual((loaded["c"]["archived"], sorted(loaded)), (False, ["a", "b", "c"]))
            self.assertEqual(project_root(root / "artifacts" / "render3d" / "scene-project-html"), root)
            self.assertIsNone(project_root(Path(tmp) / "elsewhere" / "scene-project-html"))
            self.assertEqual(load_findings(None), [])


class PackageTest(unittest.TestCase):
    def test_layer_groups_for_the_new_families_only(self) -> None:
        assembly = SimpleNamespace(types={})
        plan = {"kind": "polygon", "points_mm": box(0, 0, 1000, 1000)}
        groups = {family: display(make(family, family, plan, -2.0, -1.5), assembly, {}).get("layer_group")
                  for family in ("footing", "sump", "foundation_beam", "stair", "post_pour_strip", "column", "slab", "raft")}
        self.assertEqual(groups, {"footing": "基础", "sump": "基础", "foundation_beam": "基础", "stair": "楼梯", "post_pour_strip": "后浇带",
                                  "column": None, "slab": None, "raft": None})

    def test_scene_level_findings_and_card_findings_in_the_package(self) -> None:
        built = assemble(make_ctx(), project_ref="p")
        records = [finding("f-raft", "BPB01 厚度", [{"drawing_id": "D4", "handles": ["N1"]}]),
                   finding("f-loose", "总说明", [{"drawing_id": "D9", "handles": ["N9"]}])]
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "artifacts" / "render3d" / "scene-project-html"
            dest.parent.mkdir(parents=True)
            publish(built, "project", dest, "s1", "p", findings=records)
            root = dest / "3D_Shower"
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            for item in manifest["scenes"]:
                scene = json.loads((root / item["data_path"].replace("scene.data.js", "scene.json")).read_text(encoding="utf-8"))
                self.assertEqual([entry["finding_id"] for entry in scene["review_findings"]], ["f-raft", "f-loose"])
                data = (root / item["data_path"]).read_text(encoding="utf-8")
                self.assertIn('"review_findings":[', data)
            project = json.loads((root / next(item["data_path"] for item in manifest["scenes"] if item["scope"] == "project")
                                  .replace("scene.data.js", "scene.json")).read_text(encoding="utf-8"))
            raft_object = next(item for item in project["objects"] if item["display"]["family"] == "raft")
            self.assertEqual([entry["finding_id"] for entry in raft_object["display"]["review_findings"]], ["f-raft"])
            loose = next(entry for entry in project["review_findings"] if entry["finding_id"] == "f-loose")
            self.assertEqual((loose["component_ids"], loose["drawing_id"]), ([], "D9"))


if __name__ == "__main__":
    unittest.main()
