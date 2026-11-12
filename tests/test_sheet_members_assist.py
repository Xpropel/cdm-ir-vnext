"""``structure.sheet_members`` pilot: the sheet data pack and the code check of the model's answer.

Self-built geometry only (an A0 sheet at 1 drawing unit = 1 paper mm, plans at 1:100 or 1:50).
"""

from __future__ import annotations

import hashlib
import json
import unittest
from types import SimpleNamespace

from cdm_ir.disciplines.structure.extractors.readers import clear_sheet_cache
from cdm_ir.disciplines.structure.extractors.readers.sheet_members import (
    ONLY_THIS_SHEET,
    SheetMembersTask,
    sheet_members_candidates,
    verify_sheet_members,
)
from cdm_ir.disciplines.structure.extractors.readers.sheet_pack import build_sheet_pack, grade_letters, merge_collinear
from cdm_ir.llm.assist import (
    AssistAnswerRejected,
    AssistBudget,
    AssistConfig,
    AssistRegistry,
    ItemState,
    ProjectAssistSettings,
)
from cdm_ir.llm.assist.runner import AssistRunner, LLMProviderAdapter, build_assist_prompt
from cdm_ir.llm.assist.verify import find_forbidden_content, find_prompt_leak


class Rows:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self._next = 0x100

    def _add(self, dxf, kind, layer, bbox, **extra) -> str:
        handle = f"{self._next:X}"
        self._next += 1
        row = {"handle": handle, "occurrence_id": f"occurrence:1F/{handle}", "dxf": dxf, "graphic_kind": kind,
               "layer_name": layer, "bbox": [float(v) for v in bbox], "nested": False}
        row.update(extra)
        self.rows.append(row)
        return handle

    def line(self, x0, y0, x1, y1, layer="0") -> str:
        return self._add("LINE", "segment", layer, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
                         geometry={"start": [x0, y0], "end": [x1, y1]})

    def polyline(self, points, layer="0", *, closed=False) -> str:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        geometry = {"points": [list(p) for p in points], "closed": closed, "bulges": [0.0] * len(points)}
        return self._add("LWPOLYLINE", "polyline", layer, (min(xs), min(ys), max(xs), max(ys)), geometry=geometry)

    def rect(self, x0, y0, x1, y1, layer="0") -> str:
        return self.polyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer, closed=True)

    def hatch(self, points, layer) -> str:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return self._add("HATCH", "hatch", layer, (min(xs), min(ys), max(xs), max(ys)),
                         draw_ops=[{"op": "fill", "points": [list(p) for p in points]}])

    def circle(self, cx, cy, r, layer="AXIS-DIM") -> str:
        return self._add("CIRCLE", "circle", layer, (cx - r, cy - r, cx + r, cy + r), geometry={"center": [cx, cy], "radius": r})

    def tick(self, x, y, layer="AXIS-DIM") -> str:
        return self._add("INSERT", "insert", layer, (x - 0.5, y - 0.5, x + 0.5, y + 0.5), block_name="_ArchTick")

    def text(self, value, x, y, height, layer="0", *, horiz=0, vert=0, rotation=0.0, bbox=None, content=None) -> str:
        label = {"text": value, "origin": [x, y], "horiz": horiz, "vert": vert, "rotation": rotation, "height": height}
        box = bbox or (x, y, x + height * len(value) * 0.8, y + height)
        return self._add("TEXT", "text", layer, box, text={"content": content or value, "height": height},
                         draw_ops=[{"op": "label", "label": label}])

    def frame(self) -> None:
        self.rect(0, 0, 1189, 841, "PUB_TITLE")
        self.rect(25, 10, 1179, 831, "PUB_TITLE")
        for y0, y1 in ((10, 226), (231, 731), (731, 831)):
            self.rect(1101, y0, 1179, y1, "图框")
        self.text("测试结构平面图", 1110, 100, 5, "图框")
        self.text("审定张三", 1110, 150, 5, "图框")

    def table(self, x0, y_top, widths, height, cells, layer="TAB", text_layer="TAB-TEXT") -> None:
        xs = [x0]
        for w in widths:
            xs.append(xs[-1] + w)
        ys = [y_top - height * i for i in range(len(cells) + 1)]
        for y in ys:
            self.line(xs[0], y, xs[-1], y, layer)
        for x in xs:
            self.line(x, ys[0], x, ys[-1], layer)
        for r, row in enumerate(cells):
            for c, value in enumerate(row):
                cx, cy = (xs[c] + xs[c + 1]) / 2, (ys[r] + ys[r + 1]) / 2
                w = 2.5 * 0.8 * len(value)
                self.text(value, cx - w / 2, cy - 1.25, 2.5, text_layer, bbox=(cx - w / 2, cy - 1.25, cx + w / 2, cy + 1.25))


def axes(rows: Rows, xs, ys, labels, bay_text) -> None:
    bottom, top = ys[0], ys[-1]
    for x in xs:
        rows.line(x, bottom - 10, x, top + 10, "AXIS")
    for y in ys:
        rows.line(xs[0] - 10, y, xs[-1] + 10, y, "AXIS")
    for x, label in zip(xs, labels[0]):
        rows.circle(x, top + 44, 4)
        rows.text(label, x, top + 44, 4.4, "AXIS-DIM", horiz=1, vert=2, bbox=(x - 1.5, top + 41.8, x + 1.5, top + 46.2))
        rows.line(x, top + 40, x, top + 12, "AXIS-DIM")
    for y, label in zip(ys, labels[1]):
        rows.circle(xs[0] - 44, y, 4)
        rows.text(label, xs[0] - 44, y, 4.4, "AXIS-DIM", horiz=1, vert=2, bbox=(xs[0] - 45.5, y - 2.2, xs[0] - 42.5, y + 2.2))
        rows.line(xs[0] - 40, y, xs[0] - 12, y, "AXIS-DIM")
    for cy in (top + 32, bottom - 18):
        for x0, x1 in zip(xs, xs[1:]):
            rows.line(x0 - 1, cy, x1 + 1, cy, "AXIS-DIM")
            rows.text(bay_text, (x0 + x1) / 2, cy + 2.5, 3, "AXIS-DIM", horiz=1, vert=2,
                      bbox=((x0 + x1) / 2 - 6, cy + 1, (x0 + x1) / 2 + 6, cy + 4))
        for x in xs:
            rows.tick(x, cy)
    vx = xs[0] - 24
    rows.line(vx, bottom - 1, vx, top + 1, "AXIS-DIM")
    for y in ys:
        rows.tick(vx, y)
    for y0, y1 in zip(ys, ys[1:]):
        m = (y0 + y1) / 2
        rows.text(bay_text, vx - 2.5, m, 3, "AXIS-DIM", horiz=1, vert=2, rotation=90.0, bbox=(vx - 4, m - 6, vx - 1, m + 6))


def member_sheet(*, reverse: bool = False) -> tuple[list[dict], dict]:
    """1:100 plan, axes 1-3 / A-B 6000 apart, an unlabelled axis, columns, walls, a wall column, two tables."""

    rows = Rows()
    rows.frame()
    xs, ys = [200.0, 260.0, 320.0], [300.0, 360.0]
    axes(rows, xs, ys, ("123", "AB"), "6000")
    made: dict = {"aux": rows.line(230, 290, 230, 370, "AXIS")}
    for name, (x, y) in {"1A": (200, 300), "2A": (260, 300), "3A": (320, 300), "1B": (200, 360), "2B": (260, 360)}.items():
        made["col" + name] = rows.rect(x - 3, y - 3, x + 3, y + 3, "COLU")
    made["frame3B"] = [rows.line(317, 357, 323, 357, "COLU"), rows.line(323, 357, 323, 363, "COLU"),
                       rows.line(323, 363, 317, 363, "COLU"), rows.line(317, 363, 317, 357, "COLU")]
    for name, value, x, y in (("1A", "KZ-1", 204, 304), ("2A", "KZ-2", 264, 304), ("3A", "KZ-1", 324, 304),
                              ("1B", "KZ-3", 204, 364), ("2B", "KZ-2", 264, 364), ("3B", "KZ-4", 324, 364)):
        made["mark" + name] = rows.text(value, x, y, 3.5, "COLU-TEXT")
    made["wallA"] = [rows.line(203, 298.5, 257, 298.5, "WALL"), rows.line(203, 301.5, 230, 301.5, "WALL"),
                     rows.line(230, 301.5, 257, 301.5, "WALL")]
    made["wallB"] = [rows.line(203, 358.5, 257, 358.5, "WALL"), rows.line(203, 361.5, 257, 361.5, "WALL")]
    made["markQ1"] = rows.text("Q-1", 235, 293, 3.5, "WALL-TEXT")
    made["markQ2"] = rows.text("Q-2", 235, 353, 3.5, "WALL-TEXT")
    l_shape = [(288, 330), (294, 330), (294, 333), (291, 333), (291, 336), (288, 336)]
    made["ybz"] = rows.polyline(l_shape, "WCOL-DASH", closed=True)
    made["ybz_hatch"] = rows.hatch(l_shape, "WCOL-HATCH")
    made["leader"] = rows.polyline([(289.5, 334.5), (300, 340)], "WCOL-TEXT")
    made["markYBZ"] = rows.text("YBZ-1", 300, 340, 3.5, "WCOL-TEXT")
    made["note"] = rows.text("角筋4%%13220", 120, 250, 3.5, "SM", content="角筋4φ20")
    rows.table(500, 560, (40, 40, 40), 10, [("名称", "墙厚", "拉筋"), ("Q-1", "300", "\x846@600"), ("Q-2", "250", "%%1326@600")])
    rows.table(500, 470, (40, 40), 10, [("柱号", "截面"), ("KZ-1", "600×600"), ("KZ-2", "500×500")])
    title = rows.text("标高4.150m处柱平面布置图", 200, 240, 8)
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    rows.text("1:100", 318, 240, 8)
    made["title"] = title
    out = list(reversed(rows.rows)) if reverse else rows.rows
    return out, made


def scale_sheet(scale: str, bay: float) -> list[dict]:
    rows = Rows()
    rows.frame()
    xs = [200.0 + bay * i for i in range(3)]
    ys = [300.0, 300.0 + bay]
    axes(rows, xs, ys, ("123", "AB"), "6000")
    rows.text("标高4.150m处柱平面布置图", 200, 240, 8)
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    rows.text(scale, 318, 240, 8)
    return rows.rows


class Port:
    def __init__(self, sheets: dict[str, list[dict]]) -> None:
        self.sheets = sheets

    def drawing_ids(self):
        return tuple(self.sheets)

    def resolve_drawing_id(self, token: str):
        return token if token in self.sheets else None

    def drawing_info(self, drawing_id: str) -> dict:
        return {"drawing_id": drawing_id, "number": "05/09", "title": "标高4.150m处柱平面布置图", "aliases": []}

    def sheet_index(self, drawing_id: str) -> dict:
        return {"frame_bbox": [0.0, 0.0, 1189.0, 841.0], "artifact_fingerprint": f"fixture-{drawing_id}"}

    def iter_entity_rows(self, drawing_id: str):
        yield from self.sheets[drawing_id]

    def sheet_context(self, drawing_id: str) -> dict:
        return {}

    def cache_token(self, drawing_id: str):
        if drawing_id not in self.sheets:
            return None
        rows = json.dumps(self.sheets[drawing_id], sort_keys=True, default=str, ensure_ascii=False)
        return ("sheet-members-test", drawing_id, hashlib.sha256(rows.encode("utf-8")).hexdigest())


def alias_of(pack, handle: str) -> str:
    return next(a for a, item in pack.aliases.items() if handle in item.handles and item.kind != "cell")


def cell_of(pack, text: str) -> str:
    return next(c.alias for c in pack.cells if c.text == text)


class SheetPackTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_sheet_cache()
        rows, self.made = member_sheet()
        self.port = Port({"SM001": rows})
        self.pack = build_sheet_pack(self.port, "SM001")

    def tearDown(self) -> None:
        clear_sheet_cache()

    def test_frame_lines_are_redundant_and_title_block_texts_are_listed(self) -> None:
        frame = "\n".join(dict(self.pack.sections)["_frame"])
        self.assertIn("审定张三", frame)
        self.assertIn("测试结构平面图", frame)
        self.assertGreater(self.pack.excluded.get("title_block", 0) + self.pack.excluded.get("frame", 0), 0)
        rules = next(e for e in self.pack.ledger if e.category == "图框线、标题栏格线")
        self.assertEqual(rules.treatment, "redundant")
        self.assertEqual(rules.count, 5)
        body = "\n".join(line for key, lines in self.pack.sections if key != "_ledger" for line in lines)
        self.assertNotIn("PUB_TITLE", body)

    def test_scale_and_origin_come_from_the_drawing(self) -> None:
        self.assertEqual(self.pack.mm_per_unit, 100.0)
        self.assertIn("title_scale_text", self.pack.scale_basis)
        self.assertIn("竖向轴线（x）：1=20000  2=26000  3=32000", self.pack.text)
        clear_sheet_cache()
        half = build_sheet_pack(Port({"SM050": scale_sheet("1:50", 120.0)}), "SM050")
        self.assertEqual(half.mm_per_unit, 50.0)
        self.assertIn("竖向轴线（x）：1=10000  2=16000  3=22000", half.text)
        clear_sheet_cache()
        unproven = build_sheet_pack(Port({"SMBAD": scale_sheet("1:50", 60.0)}), "SMBAD")
        self.assertIsNone(unproven.mm_per_unit)
        self.assertIn("scale_unresolved", unproven.flags)
        self.assertIn("比例未证实", unproven.text)

    def test_unlabelled_axes_are_listed_apart(self) -> None:
        line = next(text for text in self.pack.lines if text.startswith("无轴号辅助线（不作定位基准）"))
        self.assertIn("x=23000", line)
        labelled = next(text for text in self.pack.lines if text.startswith("竖向轴线"))
        self.assertNotIn("23000", labelled)
        self.assertTrue(all(a.label for a in self.pack.labelled_axes(None, "x")))

    def test_rebar_grades_are_written_as_letters(self) -> None:
        self.assertEqual(grade_letters("4%%13220 \x846@600 %%1308"), "4C20 C6@600 A8")
        self.assertIn("角筋4C20", self.pack.text)
        self.assertIn("C6@600", [c.text for c in self.pack.cells])
        self.assertNotIn("φ", self.pack.text)

    def test_entities_get_kind_prefixed_aliases(self) -> None:
        kinds = {item.kind for item in self.pack.aliases.values()}
        self.assertLessEqual({"text", "outline", "hatch", "frame", "leader", "wall_line", "cell"}, kinds)
        self.assertEqual(self.pack.aliases[alias_of(self.pack, self.made["col1A"])].box, (19700, 29700, 20300, 30300))
        frame = self.pack.aliases[alias_of(self.pack, self.made["frame3B"][0])]
        self.assertEqual((frame.kind, frame.alias[0]), ("frame", "K"))
        hatch = self.pack.aliases[alias_of(self.pack, self.made["ybz_hatch"])]
        self.assertEqual(hatch.meta["same_as"], alias_of(self.pack, self.made["ybz"]))
        wall = self.pack.aliases[alias_of(self.pack, self.made["wallA"][1])]
        self.assertEqual(set(wall.handles), set(self.made["wallA"][1:]))  # collinear pieces merged
        self.assertEqual((wall.meta["from"], wall.meta["to"]), (20300, 25700))
        for alias in self.pack.aliases:
            self.assertFalse(all(ch in "0123456789ABCDEF" for ch in alias), alias)

    def test_aliases_are_stable(self) -> None:
        clear_sheet_cache()
        again = build_sheet_pack(self.port, "SM001")
        self.assertEqual(again.lines, self.pack.lines)
        self.assertEqual(again.pack_hash, self.pack.pack_hash)
        clear_sheet_cache()
        rows, _ = member_sheet(reverse=True)
        shuffled = build_sheet_pack(Port({"SM001": rows}), "SM001")
        self.assertEqual({a: i.handles for a, i in shuffled.aliases.items()}, {a: i.handles for a, i in self.pack.aliases.items()})

    def test_merge_collinear_joins_touching_pieces_only(self) -> None:
        merged = merge_collinear([("H", 0, 0, 10, "W", "a"), ("H", 0, 11, 20, "W", "b"), ("H", 0, 30, 40, "W", "c")])
        self.assertEqual([(m[2], m[3], m[5]) for m in merged], [(0, 20, ("a", "b")), (30, 40, ("c",))])


def feature_sheet() -> tuple[list[dict], dict]:
    """1:100 plan with a sub-axis, a dashed outline, a pile circle and arc, an insert with an attribute, an
    unplotted text, an overlapping duplicate, a bulged open polyline and a detail cell with dots, hoop and tie."""

    rows = Rows()
    rows.frame()
    axes(rows, [200.0, 260.0, 320.0], [300.0, 360.0, 420.0], (["1", "2", "3"], ["A", "1/A", "B"]), "6000")
    made: dict = {"col": rows.rect(197, 297, 203, 303, "COLU")}
    made["dashed"] = rows.polyline([(240, 340), (246, 340), (246, 346), (240, 346)], "WCOL-DASH", closed=True)
    rows.rows[-1]["linetype_resolved"] = {"name": "线型3", "dashes": [300.0, -200.0], "line_kind": "solid"}
    made["fill"] = rows.hatch([(240, 340), (246, 340), (246, 346), (240, 346)], "WCOL-HATCH")
    made["pile"] = rows.circle(280, 390, 4, layer="PILE")
    made["arc"] = rows._add("ARC", "arc", "PILE", (276, 390, 284, 394),
                            geometry={"center": [280.0, 390.0], "radius": 4.0, "start_angle_deg": 0.0, "end_angle_deg": 180.0})
    made["hidden"] = rows.text("不打印的字", 150, 200, 3, "DEFPOINTS")
    rows.rows[-1]["plot_visible"] = False
    made["dup"] = [rows.text("重复的字", 150, 210, 3, "SM"), rows.text("重复的字", 150.2, 210, 3, "SM")]
    made["bulged"] = rows.polyline([(150, 220), (160, 220), (160, 230)], "SM")
    rows.rows[-1]["geometry"]["bulges"] = [0.4, 0.0, 0.0]
    rows.rows[-1]["bulge_arcs"] = [{"index": 0, "bulge": 0.4}]
    made["insert"] = rows._add("INSERT", "insert", "0", (150.0, 240.0, 160.0, 250.0), block_name="NORTH", composition={"LINE": 2})
    made["attrib"] = rows._add("ATTRIB", "text", "0", (150.0, 240.0, 153.0, 243.0), text={"content": "N", "height": 3.0},
                               draw_ops=[{"op": "label", "label": {"text": "N", "origin": [150, 240], "height": 3.0, "rotation": 0.0}}],
                               attrib={"owner_handle": made["insert"]})
    rows.table(500, 300, (40, 60), 40, [("编号", "YBZ-9"), ("箍筋", "C10@100")])
    made["dots"] = [rows.circle(x, y, 0.5, layer="REIN-D") for x, y in ((555, 235), (585, 235), (555, 250), (585, 250))]
    made["hoop"] = rows.polyline([(553, 233), (587, 233), (587, 252), (553, 252)], "REIN-L", closed=True)
    made["tie"] = rows.line(555, 242, 585, 242, "REIN-L")
    rows.text("标高4.150m处柱平面布置图", 200, 240, 8)
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    rows.text("1:100", 318, 240, 8)
    return rows.rows, made


class SheetPackV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        clear_sheet_cache()
        self.rows, self.made = feature_sheet()
        self.tmp = tempfile.TemporaryDirectory()
        source = Path(self.tmp.name) / "source"
        source.mkdir()
        records = [
            {"dxf_type": "HATCH", "handle": self.made["fill"], "payload": {"pattern_name": "SOLID", "solid_fill": True}},
            {"dxf_type": "INSERT", "handle": self.made["insert"],
             "payload": {"insertion_point": [155.0, 245.0, 0.0], "scale": [2.0, 2.0, 1.0], "rotation": 1.5707963267948966,
                         "referenced_block_ref": {"name": "NORTH"}, "attribute_count": 1}},
        ]
        (source / "source_records.jsonl").write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in records) + "\n", encoding="utf-8")
        port = Port({"SMV2": self.rows})
        port.root = self.tmp.name
        self.pack = build_sheet_pack(port, "SMV2")

    def tearDown(self) -> None:
        clear_sheet_cache()
        self.tmp.cleanup()

    def test_every_row_is_accounted_for_once(self) -> None:
        totals = self.pack.totals
        self.assertEqual(totals["total"], len(self.rows))
        self.assertEqual(totals["unclassified"], 0)
        self.assertEqual(sum(totals.get(k, 0) for k in ("listed", "summarised", "redundant", "not_plotted")), len(self.rows))
        self.assertEqual(sum(e.count for e in self.pack.ledger), len(self.rows))
        self.assertIn("未归类 0", self.pack.text)

    def test_sub_axis_labels_count_as_labelled(self) -> None:
        self.assertIn("横向轴线（y）：A=30000  1/A=36000  B=42000", self.pack.text)

    def test_linetype_fill_and_pattern_are_attributes(self) -> None:
        dashed = self.pack.aliases[alias_of(self.pack, self.made["dashed"])]
        self.assertEqual(dashed.meta["linetype"], "虚线(300,-200)")
        self.assertIn("[WCOL-DASH 虚线(300,-200)] 1 个", self.pack.text)
        self.assertEqual(dashed.meta["fill_pattern"], "SOLID")
        line = next(text for text in self.pack.lines if text.strip().startswith(dashed.alias + " "))
        self.assertIn("已填充(SOLID，", line)

    def test_dash_longer_than_the_outline_is_reported_as_plotting_continuous(self) -> None:
        from pathlib import Path

        note = next(text for text in self.pack.head if text.startswith("## 线型出图"))
        self.assertIn("LTSCALE 未给出，按 1", note)
        self.assertIn("虚线(300,-200) 的 1 个图元都不长于一段划线 300 图面单位", note)
        (Path(self.tmp.name) / "presenter-view").mkdir()
        (Path(self.tmp.name) / "presenter-view" / "tables.json").write_text(json.dumps({"drawing_ltscale": 0.01}), encoding="utf-8")
        clear_sheet_cache()
        port = Port({"SMV2": self.rows})
        port.root = self.tmp.name
        rebuilt = build_sheet_pack(port, "SMV2")
        self.assertFalse(any(text.startswith("## 线型出图") for text in rebuilt.head))

    def test_circles_arcs_and_bulges_are_kept(self) -> None:
        pile = self.pack.aliases[alias_of(self.pack, self.made["pile"])]
        self.assertEqual((pile.kind, pile.points, pile.meta["diameter"]), ("circle", ((28000, 39000),), 800))
        arc = self.pack.aliases[alias_of(self.pack, self.made["arc"])]
        self.assertEqual((arc.kind, arc.alias[0], arc.meta["radius"]), ("arc", "U", 400))
        self.assertIn("圆弧 圆心 28000,39000 半径 400 0°→180°", self.pack.text)
        bulged = self.pack.aliases[alias_of(self.pack, self.made["bulged"])]
        self.assertEqual((bulged.kind, bulged.meta["arcs"]), ("polyline", 1))
        self.assertIn("含弧段1段", self.pack.text)

    def test_inserts_carry_transform_and_attributes(self) -> None:
        item = self.pack.aliases[alias_of(self.pack, self.made["insert"])]
        self.assertEqual((item.kind, item.text, item.meta["attributes"]), ("insert", "NORTH", ["N"]))
        line = next(text for text in self.pack.lines if text.strip().startswith(item.alias + " "))
        self.assertIn("插入点 15500,24500 旋转90° 比例 2×2", line)
        self.assertIn("属性：N", line)
        self.assertIn("图块「NORTH」插入 1 次", self.pack.text)

    def test_unplotted_and_duplicates_are_counted_not_dropped(self) -> None:
        self.assertNotIn("不打印的字", self.pack.text)
        self.assertEqual(self.pack.totals["not_plotted"], 1)
        dup = self.pack.aliases[alias_of(self.pack, self.made["dup"][0])]
        self.assertEqual(set(dup.handles), set(self.made["dup"]))
        self.assertRegex(self.pack.text, r"T\d+「重复的字」@\d+,21150 ×2")

    def test_detail_rebar_is_summarised_with_positions(self) -> None:
        text = self.pack.text
        self.assertIn("钢筋点 4 个 [REIN-D 4]", text)
        self.assertIn("闭合箍 1 道", text)
        self.assertIn("拉筋/钢筋线 1 根", text)
        dots = next(e for e in self.pack.ledger if e.category == "大样钢筋点")
        self.assertEqual((dots.treatment, dots.count), ("summarised", 4))


class SheetMembersTaskTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_sheet_cache()
        rows, self.made = member_sheet()
        self.pack = build_sheet_pack(Port({"SM001": rows}), "SM001")
        self.task = SheetMembersTask(["柱", "墙柱", "墙身"])
        self.candidates = sheet_members_candidates(self.pack, self.task.categories)
        p, m = self.pack, self.made
        self.a = {key: alias_of(p, m[key]) for key in ("col1A", "col2A", "col1B", "ybz", "ybz_hatch", "leader", "mark1A",
                                                       "mark2A", "mark1B", "markYBZ", "markQ1", "markQ2")}
        self.a["frame3B"] = alias_of(p, m["frame3B"][0])
        self.a["mark3B"] = alias_of(p, m["mark3B"])
        self.a["wallA_low"] = alias_of(p, m["wallA"][0])
        self.a["wallA_high"] = alias_of(p, m["wallA"][1])
        self.a["wallB_low"] = alias_of(p, m["wallB"][0])
        self.a["wallB_high"] = alias_of(p, m["wallB"][1])

    def tearDown(self) -> None:
        clear_sheet_cache()

    def column(self, mark, text, body, leader=None, shape="矩形", category="柱", uncertain=False):
        return {"category": category, "mark": mark, "mark_text": text, "leader": leader, "body": body, "faces": [],
                "shape": shape, "uncertain": uncertain, "note": ""}

    def wall(self, mark, text, faces, leader=None):
        return {"category": "墙身", "mark": mark, "mark_text": text, "leader": leader, "body": [], "faces": faces,
                "shape": None, "uncertain": False, "note": ""}

    def judge(self, members, rows=(), drawing_id="SM001"):
        answer = {"drawing_id": drawing_id, "members": list(members), "table_rows": list(rows)}
        return {r.item_id: r for r in verify_sheet_members(answer, self.candidates)}

    def test_prompt_has_three_sections_and_names_only_this_sheet(self) -> None:
        prompt = build_assist_prompt(self.task, self.task.render_candidates(self.candidates))
        first, second, third = prompt.index("一、任务设定"), prompt.index('"二、当前图纸信息":'), prompt.index('"三、本图数据":')
        self.assertLess(first, second)
        self.assertLess(second, third)
        self.assertIn(ONLY_THIS_SHEET, prompt)
        self.assertIn("SM001", prompt)
        self.assertIn("1:100", prompt)
        self.assertIn("标高4.150m处柱平面布置图", prompt)
        self.assertIsNone(find_prompt_leak(self.candidates.view))
        self.assertIsNone(find_forbidden_content(self.task.answer_example))
        only_columns = SheetMembersTask(["柱"])
        self.assertIn("KZ", only_columns.instructions)
        self.assertNotIn("墙身：", only_columns.instructions)
        registry = AssistRegistry()
        registry.register(self.task)

    def test_verified_members_become_drawing_facts(self) -> None:
        a = self.a
        results = self.judge([
            self.column("KZ-1", a["mark1A"], [a["col1A"]]),
            self.column("YBZ-1", a["markYBZ"], [a["ybz"], a["ybz_hatch"]], leader=a["leader"], shape="L形", category="墙柱"),
            self.wall("Q-1", a["markQ1"], [a["wallA_low"], a["wallA_high"]]),
            self.column("KZ-4", a["mark3B"], [a["frame3B"]]),
        ], rows=[{"mark": "Q-1", "mark_cell": cell_of(self.pack, "Q-1"), "uncertain": False,
                  "fields": [{"field": "墙厚", "cell": cell_of(self.pack, "300")}, {"field": "拉筋", "cell": cell_of(self.pack, "C6@600")}]}])
        column = results["member:1"]
        self.assertEqual(column.state, ItemState.ACCEPTED)
        self.assertEqual((column.payload["grid"], column.payload["offset_x_mm"], column.payload["offset_y_mm"]), ("1/A", 0, 0))
        self.assertEqual((column.payload["size_x_mm"], column.payload["size_y_mm"]), (600, 600))
        self.assertIn("size_matches_table", column.checks)
        self.assertEqual(results["member:2"].state, ItemState.ACCEPTED)
        self.assertIn("leader_connects", results["member:2"].checks)
        wall = results["member:3"]
        self.assertEqual(wall.state, ItemState.ACCEPTED)
        self.assertEqual((wall.payload["thickness_mm"], wall.payload["run_mm"]), (300, [20300, 25700]))
        self.assertEqual(wall.payload["run_start"]["grid"], "1/A")
        self.assertIn("thickness_matches_table", wall.checks)
        self.assertEqual(results["member:4"].state, ItemState.ACCEPTED)
        self.assertEqual(results["row:1"].state, ItemState.ACCEPTED)
        self.assertEqual(results["row:1"].payload["values"], {"墙厚": "300", "拉筋": "C6@600"})
        self.assertTrue(all(ref.startswith("cad:SM001:") for ref in column.evidence_refs))

    def test_uncertain_or_unlabelled_members_stay_hints(self) -> None:
        a = self.a
        results = self.judge([self.column("KZ-3", a["mark1B"], [a["col1B"]], uncertain=True),
                              self.column(None, None, [a["col2A"]])])
        self.assertEqual((results["member:1"].state, results["member:1"].drop_reason), (ItemState.ABSTAINED, "model_uncertain"))
        self.assertEqual(results["member:1"].payload["grid"], "1/B")
        self.assertEqual((results["member:2"].state, results["member:2"].drop_reason), (ItemState.ABSTAINED, "unlabelled_member"))

    def test_rejections(self) -> None:
        a = self.a
        results = self.judge([
            self.column("KZ-1", a["mark1A"], ["O999"]),  # alias not in the pack
            self.column("KZ-9", a["mark1A"], [a["col1A"]]),  # mark text says KZ-1
            self.column("YBZ-1", a["markYBZ"], [a["col1A"]], leader=a["leader"], category="墙柱"),  # leader ends elsewhere
            self.column("KZ-2", a["mark2A"], [a["col2A"]]),  # drawn 600×600, table says 500×500
            self.wall("Q-2", a["markQ2"], [a["wallB_low"], a["wallB_high"]]),  # 300 apart, wall table says 250
            self.column("KZ-7", "T999", [a["col1B"]]),  # fabricated mark
        ])
        expected = {"member:1": "unknown_id", "member:2": "mark_text_mismatch", "member:3": "leader_not_connected",
                    "member:4": "size_conflicts_table", "member:5": "thickness_conflicts_table", "member:6": "unknown_id"}
        self.assertEqual({k: (r.state, r.drop_reason) for k, r in results.items()},
                         {k: (ItemState.DROPPED, v) for k, v in expected.items()})

    def test_one_entity_cannot_make_two_members(self) -> None:
        a = self.a
        results = self.judge([self.column("KZ-1", a["mark1A"], [a["col1A"]]), self.column("KZ-3", a["mark1B"], [a["col1A"]])])
        self.assertEqual({r.drop_reason for r in results.values()}, {"entity_shared"})
        hatch_and_outline = self.judge([
            self.column("YBZ-1", a["markYBZ"], [a["ybz"]], leader=a["leader"], shape="L形", category="墙柱"),
            self.column("KZ-1", a["mark1A"], [a["ybz_hatch"]]),
        ])
        self.assertEqual({r.drop_reason for r in hatch_and_outline.values()}, {"entity_shared"})
        twice = self.judge([self.column("KZ-1", a["mark1A"], [a["col1A"]]), self.column("KZ-1", a["mark1A"], [a["col1A"]])])
        self.assertEqual((twice["member:1"].state, twice["member:2"].drop_reason), (ItemState.ACCEPTED, "duplicate_member"))

    def test_answer_for_another_drawing_is_void(self) -> None:
        with self.assertRaises(AssistAnswerRejected):
            self.judge([self.column("KZ-1", self.a["mark1A"], [self.a["col1A"]])], drawing_id="OTHER")

    def test_category_not_requested_is_rejected(self) -> None:
        task = SheetMembersTask(["墙身"])
        candidates = sheet_members_candidates(self.pack, task.categories)
        answer = {"drawing_id": "SM001", "members": [self.column("KZ-1", self.a["mark1A"], [self.a["col1A"]])], "table_rows": []}
        (result,) = verify_sheet_members(answer, candidates)
        self.assertEqual(result.drop_reason, "category_not_requested")

    def test_runner_keeps_verified_members(self) -> None:
        a = self.a
        answer = {"drawing_id": "SM001", "table_rows": [], "members": [
            self.column("KZ-1", a["mark1A"], [a["col1A"]]),
            self.wall("Q-1", a["markQ1"], [a["wallA_low"], a["wallA_high"]]),
            self.column("KZ-9", a["mark1A"], [a["col1B"]]),
        ]}

        class Fake:
            model = "fake-model"

            def complete(self, prompt, **_):
                return SimpleNamespace(text=json.dumps(answer, ensure_ascii=False), model="fake-model", finish_reason="stop",
                                       usage={"prompt_tokens": 1, "completion_tokens": 1}, latency_ms=1, cache_hit=False)

        registry = AssistRegistry()
        registry.register(self.task)
        config = AssistConfig(assist_enabled=True, project=ProjectAssistSettings(enabled=True, tasks={self.task.task_id: True}))
        runner = AssistRunner(LLMProviderAdapter(Fake()), config=config, registry=registry)
        outcome = runner.run(self.task, self.candidates, AssistBudget.for_job("max", planned=1, max_calls=1, split_allowance=0))
        states = {item.item_id: item.state for item in outcome.items}
        self.assertEqual(states, {"member:1": ItemState.ACCEPTED, "member:2": ItemState.ACCEPTED, "member:3": ItemState.DROPPED})
        self.assertEqual(outcome.meta["errors"], [])


if __name__ == "__main__":
    unittest.main()
