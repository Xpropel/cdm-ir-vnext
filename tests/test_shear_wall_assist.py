"""The shear-wall recognition task (``structure.shear_wall_members``), its sheet selection, the wall
tool that shows it (``extract.structure_wall_band_extractor``), its background reading on demand and
the ``assist_basis`` stamp of ``review.findings.record``.

Self-built geometry only (an A0 sheet at 1 drawing unit = 1 paper mm, plans at 1:100); the model
is ``ScriptedProvider``; no test touches the network."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from cdm_ir.capabilities.assist_support import AssistServices
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.member_recognition import Recognition, recognised_handles
from cdm_ir.capabilities.review_findings_tools import _assist_basis
from cdm_ir.capabilities.wall_cross_check import cross_checks
from cdm_ir.capabilities.wall_tools import make_wall_extractor_executor, merge_walls, rule_bands, table_rows
from cdm_ir.disciplines.structure.extractors.readers import clear_sheet_cache
from cdm_ir.disciplines.structure.extractors.readers.sheet_members import (
    ACCOUNT_CATEGORY,
    ONLY_THIS_SHEET,
    SHEAR_WALL_TASK_ID,
    shear_wall_task,
    sheet_members_candidates,
)
from cdm_ir.disciplines.structure.extractors.readers.sheet_pack import build_sheet_pack
from cdm_ir.disciplines.structure.recognition import assist_tasks
from cdm_ir.llm.assist import AssistRegistry, ItemState, ScriptedProvider
from cdm_ir.llm.assist.runner import build_assist_prompt
from cdm_ir.review.findings_store import finding_http_row, normalize_finding_record
from tests.test_assist_capability import FakeIndex
from tests.test_sheet_members_assist import Port, Rows, alias_of, axes, cell_of

PROJECT = "project:shear-wall-test"
WALL_SHEET = "SW001"


def section_detail_table(rows: Rows, leg_mm: int) -> None:
    """A wall-column table drawn as a detail: 截面 over 编号 YBZ-1, the section an L of two
    ``leg_mm`` legs 300 thick at 1:40 with three exploded dimensions (two legs, one thickness)."""

    x0, top = 620.0, 760.0
    xs, ys = [x0, x0 + 20, x0 + 80], [top, top - 30, top - 40]
    for y in ys:
        rows.line(xs[0], y, xs[-1], y, "TAB")
    for x in xs:
        rows.line(x, ys[0], x, ys[-1], "TAB")
    for value, cx, cy in (("截面", x0 + 10, top - 15), ("编号", x0 + 10, top - 35), ("YBZ-1", x0 + 50, top - 35)):
        w = 2.5 * 0.8 * len(value)
        rows.text(value, cx - w / 2, cy - 1.25, 2.5, "TAB-TEXT", bbox=(cx - w / 2, cy - 1.25, cx + w / 2, cy + 1.25))
    leg, t, ox, oy = leg_mm / 40, 7.5, x0 + 38, top - 24
    corners = [(ox, oy), (ox + leg, oy), (ox + leg, oy + t), (ox + t, oy + t), (ox + t, oy + leg), (ox, oy + leg)]
    for (ax, ay), (bx, by) in zip(corners, corners[1:] + corners[:1]):
        rows.line(ax, ay, bx, by, "WCOL")
    for value, a, b, at in ((str(leg_mm), ox, ox + leg, oy - 3), ("300", ox, ox + t, oy + leg + 2)):
        rows.line(a, at, b, at, "DIM")
        rows.tick(a, at, "DIM")
        rows.tick(b, at, "DIM")
        w = 2.5 * 0.8 * len(value)
        rows.text(value, (a + b) / 2 - w / 2, at + 0.5, 2.5, "DIM", bbox=((a + b) / 2 - w / 2, at + 0.5, (a + b) / 2 + w / 2, at + 3))
    vx = ox - 3
    rows.line(vx, oy, vx, oy + leg, "DIM")
    rows.tick(vx, oy, "DIM")
    rows.tick(vx, oy + leg, "DIM")
    m = oy + leg / 2
    rows.text(str(leg_mm), vx - 0.5, m, 2.5, "DIM", rotation=90.0, bbox=(vx - 3, m - 3, vx - 0.5, m + 3))


def wall_sheet(title: str = "基础顶面~-0.050墙柱平面定位图", *, drawn_otherwise: bool = False,
               detail_leg_mm: int | None = None) -> tuple[list[dict], dict]:
    """1:100 plan on axes 1-3 / A-B: wall Q-1 and an unmarked wall, wall column YBZ-1 (L-shaped,
    leader), wall beams LL1 and LL2 (both drawn 300 wide), a wall table, a wall-beam table
    (LL2 written 250 wide) and a column table. ``drawn_otherwise`` adds two unmarked walls drawn
    the other ways: two two-point polylines on the wall layer, one thin closed rectangle;
    ``detail_leg_mm`` a wall-column table drawing YBZ-1's section as a detail
    (``section_detail_table``)."""

    rows = Rows()
    rows.frame()
    axes(rows, [200.0, 260.0, 320.0], [300.0, 360.0], ("123", "AB"), "6000")
    made: dict = {
        "wallA": [rows.line(203, 298.5, 257, 298.5, "WALL"), rows.line(203, 301.5, 257, 301.5, "WALL")],
        "markQ1": rows.text("Q-1", 235, 293, 3.5, "WALL-TEXT"),
        "wallB": [rows.line(203, 358.5, 257, 358.5, "WALL"), rows.line(203, 361.5, 257, 361.5, "WALL")],
    }
    l_shape = [(288, 330), (294, 330), (294, 333), (291, 333), (291, 336), (288, 336)]
    made["ybz"] = rows.polyline(l_shape, "WCOL-DASH", closed=True)
    made["ybz_hatch"] = rows.hatch(l_shape, "WCOL-HATCH")
    made["leader"] = rows.polyline([(289.5, 334.5), (300, 340)], "WCOL-TEXT")
    made["markYBZ"] = rows.text("YBZ-1", 300, 340, 3.5, "WCOL-TEXT")
    made["ll1"] = [rows.line(263, 318.5, 283, 318.5, "LL"), rows.line(263, 321.5, 283, 321.5, "LL")]
    made["markLL1"] = rows.text("LL1", 268, 323, 3.5, "LL-TEXT")
    made["ll2"] = [rows.line(263, 343.5, 283, 343.5, "LL"), rows.line(263, 346.5, 283, 346.5, "LL")]
    made["markLL2"] = rows.text("LL2", 268, 348, 3.5, "LL-TEXT")
    if drawn_otherwise:
        made["wallP"] = [rows.polyline([(238.5, 303), (238.5, 327)], "WALL"), rows.polyline([(241.5, 303), (241.5, 327)], "WALL")]
        made["wallR"] = rows.polyline([(203, 338.5), (230, 338.5), (230, 341.5), (203, 341.5)], "WALL", closed=True)
    rows.table(500, 560, (40, 40, 40), 10, [("名称", "墙厚", "拉筋"), ("Q-1", "300", "\x846@600")])
    rows.table(500, 470, (40, 40), 10, [("编号", "截面"), ("LL1", "300×600"), ("LL2", "250×600")])
    rows.table(500, 380, (40, 40), 10, [("柱号", "截面"), ("KZ-1", "600×600")])
    if detail_leg_mm is not None:
        section_detail_table(rows, detail_leg_mm)
    rows.text(title, 200, 240, 8)
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    rows.text("1:100", 318, 240, 8)
    return rows.rows, made


def unmarked_sheet(*, shift: tuple[float, float] = (40.0, 20.0), xs: tuple[float, ...] = (200.0, 260.0, 320.0)) -> tuple[list[dict], dict]:
    """Another 1:100 plan on axes 1-3 / A-B (axis 1-2-3 at ``xs``), drawn ``shift`` paper mm
    further on its sheet, with three unmarked 300 walls: ``onQ1`` along part of ``wall_sheet``'s
    Q-1, ``off`` 500 mm off that line, ``onB`` where ``wall_sheet``'s unmarked wall runs."""

    rows = Rows()
    rows.frame()
    dx, dy = shift
    axes(rows, [x + dx for x in xs], [300.0 + dy, 360.0 + dy], ("123", "AB"), "6000")

    def wall(x0: float, x1: float, y: float) -> list[str]:
        return [rows.line(x0 + dx, y - 1.5 + dy, x1 + dx, y - 1.5 + dy, "WALL"), rows.line(x0 + dx, y + 1.5 + dy, x1 + dx, y + 1.5 + dy, "WALL")]

    made = {"onQ1": wall(203, 230, 300), "off": wall(203, 257, 305), "onB": wall(203, 257, 360)}
    rows.text("基础平面图", 200 + dx, 240, 8)
    rows.polyline([(198 + dx, 236), (335 + dx, 236)], "图名底线")
    rows.text("1:100", 318 + dx, 240, 8)
    return rows.rows, made


def unmarked_answer(pack, made) -> dict:
    return {"drawing_id": pack.drawing_id, "table_rows": [], "notes": [], "members": [
        member("墙身", None, None, faces=[alias_of(pack, handle) for handle in made[key]]) for key in ("onQ1", "off", "onB")
    ]}


def plain_sheet(title: str, labels: tuple[str, str]) -> list[dict]:
    rows = Rows()
    rows.frame()
    axes(rows, [200.0, 260.0, 320.0], [300.0, 360.0], labels, "6000")
    rows.text(title, 200, 240, 8)
    rows.polyline([(198, 236), (335, 236)], "图名底线")
    rows.text("1:100", 318, 240, 8)
    return rows.rows


def member(category, mark, text, *, faces=(), body=(), leader=None, shape=None):
    return {"category": category, "mark": mark, "mark_text": text, "leader": leader, "body": list(body),
            "faces": list(faces), "shape": shape, "uncertain": False, "note": ""}


def answer_for(pack, made) -> dict:
    a = {key: alias_of(pack, made[key]) for key in ("ybz", "ybz_hatch", "leader", "markYBZ", "markQ1", "markLL1", "markLL2")}
    face = {key: [alias_of(pack, handle) for handle in made[key]] for key in ("wallA", "wallB", "ll1", "ll2")}
    return {
        "drawing_id": pack.drawing_id,
        "members": [
            member("墙身", "Q-1", a["markQ1"], faces=face["wallA"]),
            member("墙身", None, None, faces=face["wallB"]),
            member("墙柱", "YBZ-1", a["markYBZ"], body=[a["ybz"], a["ybz_hatch"]], leader=a["leader"], shape="L形"),
            member("墙梁", "LL1", a["markLL1"], faces=face["ll1"]),
            member("墙梁", "LL2", a["markLL2"], faces=face["ll2"]),
        ],
        "table_rows": [
            {"mark": "Q-1", "mark_cell": cell_of(pack, "Q-1"), "uncertain": False, "note": "",
             "fields": [{"field": "墙厚", "cell": cell_of(pack, "300")}]},
            {"mark": "LL1", "mark_cell": cell_of(pack, "LL1"), "uncertain": False, "note": "",
             "fields": [{"field": "截面", "cell": cell_of(pack, "300x600")}]},
            {"mark": "KZ-1", "mark_cell": cell_of(pack, "KZ-1"), "uncertain": False, "note": "",
             "fields": [{"field": "截面", "cell": cell_of(pack, "600x600")}]},
        ],
        "notes": [],
    }


class ShearWallTaskTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_sheet_cache()
        rows, self.made = wall_sheet()
        self.port = Port({WALL_SHEET: rows})
        self.pack = build_sheet_pack(self.port, WALL_SHEET)
        self.task = shear_wall_task()
        self.candidates = sheet_members_candidates(self.pack, self.task.categories)

    def tearDown(self) -> None:
        clear_sheet_cache()

    def verify(self, answer=None):
        results = self.task.verify(answer or answer_for(self.pack, self.made), self.candidates)
        return {item.item_id: item for item in results}

    def test_prompt_sets_the_task_names_the_sheet_and_carries_its_pack(self) -> None:
        prompt = build_assist_prompt(self.task, self.task.render_candidates(self.candidates))
        first, second, third = prompt.index("一、任务设定"), prompt.index('"二、当前图纸信息":'), prompt.index('"三、本图数据":')
        self.assertLess(first, second)
        self.assertLess(second, third)
        self.assertIn("剪力墙工具", prompt)
        self.assertIn(ONLY_THIS_SHEET, prompt)
        self.assertIn(WALL_SHEET, prompt)
        self.assertIn("基础顶面~-0.050墙柱平面定位图", prompt)
        for line in self.pack.lines:
            self.assertIn(json.dumps(line, ensure_ascii=False)[1:-1], prompt)
        enum = self.task.answer_schema["properties"]["members"]["items"]["properties"]["category"]["enum"]
        self.assertEqual(enum, ["墙身", "墙柱", "墙梁"])
        self.assertEqual(self.task.thinking, "max")

    def test_code_checks_the_walls_wall_columns_wall_beams_and_rows(self) -> None:
        results = self.verify()
        wall, unmarked, ybz, ll1, ll2 = (results[f"member:{n}"] for n in range(1, 6))
        self.assertEqual(wall.state, ItemState.ACCEPTED)
        self.assertEqual((wall.payload["thickness_mm"], wall.payload["table_thickness_mm"]), (300, 300))
        self.assertIn("thickness_matches_table", wall.checks)
        self.assertEqual(wall.payload["checks"], list(wall.checks))
        self.assertEqual(wall.subject_ref, wall.evidence_refs[0])
        self.assertEqual((unmarked.state, unmarked.drop_reason), (ItemState.ABSTAINED, "unlabelled_member"))
        self.assertEqual(ybz.state, ItemState.ACCEPTED)
        self.assertIn("leader_connects", ybz.checks)
        self.assertEqual((ll1.state, ll1.payload["category"], ll1.payload["table_thickness_mm"]), (ItemState.ACCEPTED, "wall_beam", 300))
        self.assertIn("thickness_matches_table", ll1.checks)
        self.assertEqual((ll2.state, ll2.drop_reason), (ItemState.DROPPED, "thickness_conflicts_table"))
        self.assertEqual(results["row:1"].state, ItemState.ACCEPTED)
        self.assertEqual(results["row:2"].state, ItemState.ACCEPTED)
        self.assertEqual((results["row:3"].state, results["row:3"].drop_reason), (ItemState.ABSTAINED, "row_outside_wall_tables"))
        account = results["sheet:account"]
        self.assertEqual(account.state, ItemState.ACCEPTED)
        self.assertEqual(account.payload["category"], ACCOUNT_CATEGORY)
        self.assertEqual(account.payload["counts"], {"members": 3, "table_rows": 2, "hints": 2, "rejected": 1})
        self.assertEqual(account.payload["rejected"], {"thickness_conflicts_table": 1})
        self.assertEqual({hint["reason"] for hint in account.payload["hints"]}, {"unlabelled_member", "row_outside_wall_tables"})
        self.assertEqual(account.payload["pack_hash"], self.pack.pack_hash)
        unmarked_hint = next(hint for hint in account.payload["hints"] if hint["reason"] == "unlabelled_member")
        self.assertEqual(unmarked_hint["thickness_mm"], 300)
        self.assertTrue(all(ref.startswith(f"cad:{WALL_SHEET}:") for ref in unmarked_hint["evidence_refs"]))

    def test_walls_drawn_as_two_point_polylines_or_one_thin_rectangle(self) -> None:
        rows, made = wall_sheet(drawn_otherwise=True)
        pack = build_sheet_pack(Port({WALL_SHEET: rows}), WALL_SHEET)
        sides = [alias_of(pack, handle) for handle in made["wallP"]]
        rectangle = alias_of(pack, made["wallR"])
        self.assertEqual([pack.aliases[alias].kind for alias in sides], ["polyline", "polyline"])
        self.assertEqual(pack.aliases[rectangle].kind, "outline")
        answer = {"drawing_id": pack.drawing_id, "table_rows": [], "notes": [], "members": [
            member("墙身", None, None, faces=sides),
            member("墙身", None, None, body=[rectangle]),
            member("墙身", None, None, body=[alias_of(pack, made["ybz"])]),
        ]}
        results = {item.item_id: item for item in self.task.verify(answer, sheet_members_candidates(pack, self.task.categories))}
        lines, outline, l_shape = (results[f"member:{n}"] for n in range(1, 4))
        self.assertEqual((lines.state, lines.drop_reason), (ItemState.ABSTAINED, "unlabelled_member"))
        self.assertEqual((lines.payload["orientation"], lines.payload["thickness_mm"], lines.payload["run_mm"][1] - lines.payload["run_mm"][0]),
                         ("V", 300, 2400))
        self.assertEqual((outline.state, outline.drop_reason), (ItemState.ABSTAINED, "unlabelled_member"))
        self.assertEqual((outline.payload["orientation"], outline.payload["thickness_mm"]), ("H", 300))
        self.assertEqual(outline.payload["run_mm"][1] - outline.payload["run_mm"][0], 2700)
        self.assertEqual((l_shape.state, l_shape.drop_reason), (ItemState.DROPPED, "faces_invalid"))
        handles = [handle for band in rule_bands(pack) for handle in band["handles"]]
        self.assertTrue(set(made["wallP"]) <= set(handles))

    def test_a_section_drawn_as_a_detail_checks_the_outline_size(self) -> None:
        for leg, confirmed in ((600, True), (700, False)):
            rows, made = wall_sheet(detail_leg_mm=leg)
            pack = build_sheet_pack(Port({WALL_SHEET: rows}), WALL_SHEET)
            (dimensions,) = pack.detail_dimensions.values()
            self.assertEqual(sorted((d.value, d.axis, d.hi - d.lo) for d in dimensions), [(300.0, "x", 300), (leg, "x", leg), (leg, "y", leg)])
            self.assertNotIn("detail_dimensions", pack.text)
            results = self.task.verify(answer_for(pack, made), sheet_members_candidates(pack, self.task.categories))
            ybz = next(item for item in results if item.payload.get("mark") == "YBZ-1")
            self.assertEqual((ybz.state, "size_matches_detail" in ybz.checks), (ItemState.ACCEPTED, confirmed))

    def test_lines_without_points_still_pack(self) -> None:
        rows, _made = wall_sheet()
        for handle, layer, box in (("FFF0", "TAB", (505, 545, 515, 545)), ("FFF1", "AXIS-DIM", (205, 395, 215, 395))):
            rows.append({"handle": handle, "occurrence_id": f"occurrence:1F/{handle}", "dxf": "LINE", "graphic_kind": "segment",
                         "layer_name": layer, "bbox": [float(v) for v in box], "nested": False, "geometry": {}})
        pack = build_sheet_pack(Port({WALL_SHEET: rows}), WALL_SHEET)
        self.assertIn("[TAB] LINE 外框", pack.text)

    def test_the_task_reads_wall_sheets_only(self) -> None:
        sheets = {
            WALL_SHEET: wall_sheet()[0],
            "SW002": plain_sheet("标高-0.050m处楼面梁配筋图", ("123", "AB")),
            "SW003": plain_sheet("标高-0.050m处楼面梁配筋图", ("456", "CD")),
            "SW004": plain_sheet("标高4.150m处柱平面布置图", ("123", "AB")),
        }
        port = Port(sheets)
        chosen = [drawing for drawing in sheets if assist_tasks.shear_wall_sheet(port, drawing)]
        self.assertEqual(chosen, [WALL_SHEET, "SW002"])
        self.assertIsNone(assist_tasks.shear_wall_builder(SimpleNamespace(entities=port, drawing_id="SW004")))
        built = assist_tasks.shear_wall_builder(SimpleNamespace(entities=port, drawing_id=WALL_SHEET))
        self.assertIsNotNone(built)
        registry = AssistRegistry()
        assist_tasks.register(registry)
        entry = registry.find(SHEAR_WALL_TASK_ID)
        self.assertEqual((entry.scope, entry.enabled_by_default), ("drawing", True))


def stored_run(pack, answer, assist_ref: str = "assist:test@1") -> list[dict]:
    """The overlay rows of a stored run of the task answering ``answer`` (what ``AssistOverlay.read`` gives)."""

    task = shear_wall_task()
    results = task.verify(answer, sheet_members_candidates(pack, task.categories))
    rows = []
    for item in results:
        if item.state == ItemState.ACCEPTED:
            rows.append({**item.payload, "assist_ref": assist_ref, "task_id": SHEAR_WALL_TASK_ID, "drawing_id": pack.drawing_id,
                         "provenance": "llm_assisted", "evidence_refs": list(item.evidence_refs)})
    return rows


def stored_rows(pack, made) -> list[dict]:
    """A stored run on ``wall_sheet``."""

    return stored_run(pack, answer_for(pack, made))


class FakeOverlay:
    def __init__(self, rows=(), job=None, demand=None) -> None:
        self.rows, self._job, self._demand = list(rows), job, demand
        self.enabled = True
        self.demanded: list[str] = []

    def task_enabled(self, task_id):
        return task_id == SHEAR_WALL_TASK_ID

    def read(self, task_id, scope):
        return tuple(self.rows)

    def job(self, task_id, scope):
        return self._job

    def demand(self, task_id, scope, *, wait_s=0.0):
        self.demanded.append(scope["drawing_id"])
        return self._demand


class WallToolTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_sheet_cache()
        rows, self.made = wall_sheet()
        self.port = Port({WALL_SHEET: rows})
        self.pack = build_sheet_pack(self.port, WALL_SHEET)
        self.context = SimpleNamespace(scope={"project_ref": PROJECT})

    def tearDown(self) -> None:
        clear_sheet_cache()

    def call(self, overlay, **arguments):
        execute = make_wall_extractor_executor(self.port, assist_overlay=overlay)
        return execute({"drawing_id": WALL_SHEET, **arguments}, self.context)

    def test_merge_marks_agreement_model_only_and_rule_only(self) -> None:
        recognition = Recognition(SHEAR_WALL_TASK_ID, WALL_SHEET, "ready", members=[
            {"category": "wall", "mark": "Q-1", "evidence_refs": [f"cad:{WALL_SHEET}:A1", f"cad:{WALL_SHEET}:A2"]},
            {"category": "wall", "mark": "Q-2", "evidence_refs": [f"cad:{WALL_SHEET}:C1"]},
            {"category": "wall_column", "mark": "YBZ-10", "evidence_refs": [f"cad:{WALL_SHEET}:D1"]},
            {"category": "wall_column", "mark": "YBZ-2", "evidence_refs": [f"cad:{WALL_SHEET}:D2"]},
        ], account={"category": ACCOUNT_CATEGORY, "counts": {"hints": 1}, "hints": [
            {"category": "wall", "mark": None, "reason": "unlabelled_member", "evidence_refs": [f"cad:{WALL_SHEET}:B1"]},
        ]})
        band = {"orientation": "H", "thickness_mm": 300, "centre_line_mm": 0, "run_mm": [0, 1], "run_start": None, "run_end": None}
        bands = [{**band, "handles": ["A2", "A3"]}, {**band, "handles": ["B1"]}, {**band, "handles": ["E1"]}]
        items, counts = merge_walls(bands, recognition, WALL_SHEET, "07/33")
        shown = [(item["category"], item.get("mark"), item.get("verification"), item["model_check"] if "model_check" in item else None)
                 for item in items]
        self.assertEqual(shown, [
            ("墙身", "Q-1", "verified", "一致"),
            ("墙身", "Q-2", "verified", "仅模型"),
            ("墙柱", "YBZ-2", "verified", None),
            ("墙柱", "YBZ-10", "verified", None),
            ("墙身", None, "unverified", "一致"),
            ("墙厚带", None, None, "仅规则"),
        ])
        self.assertEqual(items[0]["verification_label"], "模型识别·已核对")
        self.assertEqual(items[4]["verification_label"], "模型识别·待核对")
        self.assertEqual({item["drawing_id"] for item in items}, {WALL_SHEET})
        self.assertEqual((items[-1]["provenance"], items[-1]["evidence_refs"]), ("deterministic", [f"cad:{WALL_SHEET}:E1"]))
        self.assertEqual({key: counts[key] for key in ("verified_wall", "verified_wall_column", "unverified_wall", "agree", "model_only", "rule_only")},
                         {"verified_wall": 2, "verified_wall_column": 2, "unverified_wall": 1, "agree": 2, "model_only": 1, "rule_only": 1})

    def test_a_read_sheet_lists_verified_members_rows_and_clues(self) -> None:
        overlay = FakeOverlay(stored_rows(self.pack, self.made))
        envelope = self.call(overlay)
        self.assertEqual(envelope["status"], "ok")
        data = envelope["data"]
        self.assertEqual(data["model_reading"]["state"], "ready")
        marks = {(item["category"], item.get("mark"), item.get("verification")) for item in data["items"]}
        self.assertLessEqual({("墙身", "Q-1", "verified"), ("墙柱", "YBZ-1", "verified"), ("墙梁", "LL1", "verified"),
                              ("墙身", None, "unverified")}, marks)
        wall = next(item for item in data["items"] if item.get("mark") == "Q-1")
        self.assertEqual((wall["model_check"], wall["provenance"], wall["drawing"]), ("一致", "llm_assisted", "05/09"))
        self.assertIn("thickness_matches_table", wall["checks"])
        self.assertEqual([row["mark"] for row in data["table_rows"]], ["Q-1", "LL1"])
        self.assertEqual([row["mark"] for row in data["table_row_clues"]], ["KZ-1"])
        self.assertTrue(any(text.startswith("contains_unverified_model_items") for text in envelope["warnings"]))
        self.assertEqual(overlay.demanded, [])
        only = self.call(overlay, mark="YBZ-1")
        self.assertEqual([item["mark"] for item in only["data"]["items"]], ["YBZ-1"])
        self.assertEqual((only["data"]["counts"]["verified_table_row"], only["data"]["counts"]["matched"]), (2, 1))
        self.assertIn("表格行 2", only["summary"])

    def test_an_unread_sheet_is_asked_for_and_the_rules_answer_now(self) -> None:
        overlay = FakeOverlay(demand={"state": "submitted", "job": {"job_id": "assist-job:1", "state": "queued", "eta_s": 90}})
        envelope = self.call(overlay)
        self.assertEqual(overlay.demanded, [WALL_SHEET])
        reading = envelope["data"]["model_reading"]
        self.assertEqual((reading["state"], reading["poll_after_s"]), ("queued", 90))
        self.assertEqual({item["model_check"] for item in envelope["data"]["items"]}, {"仅规则"})
        self.assertEqual(envelope["next_hints"][0]["args"], {"drawing_ids": ["05/09"]})
        self.assertTrue(any(text.startswith("model_reading_pending") for text in envelope["warnings"]))
        undecided = self.call(FakeOverlay(demand=None))
        self.assertEqual((undecided["data"]["model_reading"]["state"], undecided["data"]["model_reading"]["poll_after_s"]), ("requested", 15))
        self.assertIn("已请求后台读", undecided["next_hints"][0]["why"])
        running = self.call(FakeOverlay(job={"job_id": "assist-job:1", "state": "running", "eta_s": 5}))
        self.assertEqual((running["data"]["model_reading"]["state"], running["data"]["model_reading"]["poll_after_s"]), ("running", 15))
        other = self.call(FakeOverlay(demand={"state": "not_applicable"}))
        self.assertTrue(any(text.startswith("not_a_wall_plan") for text in other["warnings"]))
        off = self.call(None)
        self.assertEqual(off["data"]["model_reading"]["state"], "disabled")

    def test_a_page_too_big_for_its_share_of_the_budget_is_cut_down(self) -> None:
        stored = stored_rows(self.pack, self.made)
        ybz = next(row for row in stored if row.get("mark") == "YBZ-1")
        many = [{**ybz, "mark": f"YBZ-{n}", "view": "基础顶面至标高-0.050m处地下水池墙柱平面定位图"} for n in range(2, 62)]
        overlay = FakeOverlay([*stored, *many])
        whole = self.call(overlay, limit=40)
        self.assertEqual(len(whole["data"]["items"]), 40)
        named_five = SimpleNamespace(scope={"project_ref": PROJECT}, request=SimpleNamespace(arguments={"drawing_ids": ["a", "b", "c", "d", "e"]}))
        execute = make_wall_extractor_executor(self.port, assist_overlay=overlay)
        page = execute({"drawing_id": WALL_SHEET}, named_five)
        self.assertLessEqual(host_rendered_bytes(page), (48_000 - 2_000) // 5)
        size = page["page"]["limit"]
        self.assertLess(size, 30)
        self.assertTrue(any(text.startswith("result_size_fit") for text in page["warnings"]))
        self.assertEqual(page["next_hints"][0]["args"], {"drawing_ids": ["05/09"], "page": 2, "limit": size})
        self.assertEqual([row["mark"] for row in page["data"]["table_rows"]], ["Q-1", "LL1"])
        second = execute({"drawing_id": WALL_SHEET, "page": 2, "limit": size}, named_five)
        self.assertNotIn("table_rows", second["data"])
        self.assertEqual(second["data"]["items"][0]["mark"], whole["data"]["items"][size]["mark"])

    def test_table_rows_sort_by_table_and_mark(self) -> None:
        recognition = Recognition(SHEAR_WALL_TASK_ID, WALL_SHEET, "ready", rows=[
            {"category": "table_row", "mark": "YBZ-10", "table": 2}, {"category": "table_row", "mark": "YBZ-2", "table": 2},
            {"category": "table_row", "mark": "Q-1", "table": 1},
        ])
        rows, clues = table_rows(recognition, "07/33")
        self.assertEqual([row["mark"] for row in rows], ["Q-1", "YBZ-2", "YBZ-10"])
        self.assertEqual(clues, [])


class CrossSheetTests(unittest.TestCase):
    """Unmarked walls of one sheet checked against the verified walls of another (``wall_cross_check``)."""

    def setUp(self) -> None:
        clear_sheet_cache()
        rows, made = wall_sheet()
        sheets = {WALL_SHEET: rows}
        self.made = {}
        for drawing, xs in (("SW002", (200.0, 260.0, 320.0)), ("SW003", (200.0, 270.0, 340.0))):
            sheets[drawing], self.made[drawing] = unmarked_sheet(xs=xs)
        self.port = Port(sheets)
        packs = {drawing: build_sheet_pack(self.port, drawing) for drawing in sheets}
        self.rows = stored_run(packs[WALL_SHEET], answer_for(packs[WALL_SHEET], made))
        for drawing in ("SW002", "SW003"):
            self.rows += stored_run(packs[drawing], unmarked_answer(packs[drawing], self.made[drawing]), f"assist:{drawing}@1")
        self.q1 = next(row for row in self.rows if row.get("mark") == "Q-1")

    def tearDown(self) -> None:
        clear_sheet_cache()

    def handles(self, drawing: str, key: str) -> list[str]:
        return [handle.upper() for handle in self.made[drawing][key]]

    def test_a_wall_on_the_line_of_a_verified_wall_is_checked_by_it(self) -> None:
        found = cross_checks(self.rows, "SW002")
        (match,) = found.values()
        self.assertEqual((match["drawing_id"], match["mark"], match["table_thickness_mm"]), (WALL_SHEET, "Q-1", 300))
        q1_row = next(row for row in self.rows if row.get("category") == "table_row" and row.get("mark") == "Q-1")
        self.assertEqual(match["evidence_refs"], [*self.q1["evidence_refs"], *q1_row["evidence_refs"]])
        self.assertEqual(cross_checks(self.rows, "SW003"), {})
        self.assertEqual(cross_checks(self.rows, WALL_SHEET), {})

    def test_the_wall_tool_shows_it_with_both_sheets_handles(self) -> None:
        execute = make_wall_extractor_executor(self.port, assist_overlay=FakeOverlay(self.rows))
        envelope = execute({"drawing_id": "SW002"}, SimpleNamespace(scope={"project_ref": PROJECT}))
        items = envelope["data"]["items"]
        crossed = [item for item in items if item.get("verification") == "cross_checked"]
        self.assertEqual(len(crossed), 1)
        wall = crossed[0]
        self.assertEqual((items[0], wall["mark"], wall["verification_label"]), (wall, "Q-1", "模型识别·跨图已核对"))
        self.assertEqual(wall["cross_check"], {"drawing": "05/09", "drawing_id": WALL_SHEET, "mark": "Q-1", "assist_ref": "assist:test@1"})
        self.assertEqual(wall["evidence_refs"][:2], [f"cad:SW002:{handle}" for handle in self.handles("SW002", "onQ1")])
        self.assertLessEqual(set(self.q1["evidence_refs"]), set(wall["evidence_refs"]))
        self.assertEqual({item.get("verification") for item in items if item is not wall and item.get("provenance") == "llm_assisted"}, {"unverified"})
        self.assertEqual((envelope["data"]["counts"]["cross_checked_wall"], envelope["data"]["counts"]["unverified_wall"]), (1, 2))
        self.assertIn("跨图已核对 墙身 1", envelope["summary"])
        self.assertTrue(any(text.startswith("cross_checked_walls：本页有 1 条") for text in envelope["warnings"]))
        only = execute({"drawing_id": "SW002", "mark": "Q-1"}, SimpleNamespace(scope={"project_ref": PROJECT}))
        self.assertEqual([item["verification"] for item in only["data"]["items"]], ["cross_checked"])

    def test_the_stamp_counts_it_as_verified(self) -> None:
        overlay = FakeOverlay(self.rows)
        found = recognised_handles(overlay, SHEAR_WALL_TASK_ID, PROJECT, "SW002")
        on_q1, off = self.handles("SW002", "onQ1")[0], self.handles("SW002", "off")[0]
        self.assertEqual([(entry["status"], entry["mark"], entry["cross_check"]["drawing_id"]) for entry in found[on_q1]],
                         [("verified", "Q-1", WALL_SHEET)])
        self.assertEqual([entry["status"] for entry in found[off]], ["unverified"])
        finding = {"title": "墙厚不一致", "category": "drawing_conflict", "reason": "墙厚与方案不一致",
                   "evidence": [{"drawing_id": "SW002", "handles": [on_q1]}]}
        basis, note = _assist_basis(finding, overlay, PROJECT, {})
        self.assertEqual([(entry["status"], entry["label"], entry["mark"]) for entry in basis], [("verified", "模型识别·已核对", "Q-1")])
        self.assertIsNone(note)


class BackgroundReadingTests(unittest.TestCase):
    """The wall tool asks the background for a sheet it has no reading of; the reading runs once."""

    def setUp(self) -> None:
        clear_sheet_cache()
        tmp = tempfile.TemporaryDirectory(prefix="shear-wall-assist-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        rows, made = wall_sheet()
        self.port = Port({WALL_SHEET: rows, "SW004": plain_sheet("标高4.150m处柱平面布置图", ("456", "CD"))})
        pack = build_sheet_pack(self.port, WALL_SHEET)
        self.answer = answer_for(pack, made)
        settings = self.root / "settings" / "project.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"assist": {"enabled": True}}), encoding="utf-8")
        self.calls: list[str] = []
        registry = AssistRegistry()
        assist_tasks.register(registry)
        self.services = AssistServices(
            project_ref=PROJECT, proposals_path=self.root / "workspace" / "assist.jsonl", audit_path=self.root / "assist" / "calls.jsonl",
            cache_dir=None, jobs_path=self.root / "assist" / "jobs.jsonl", project_settings_path=settings, entities=self.port,
            index=FakeIndex(), environ={"CDM_IR_ASSIST": "1"}, provider=ScriptedProvider(self.reply), registry=registry, background=True,
        )
        self.addCleanup(self.services.close)
        self.execute = make_wall_extractor_executor(self.port, assist_overlay=self.services.overlay())
        self.context = SimpleNamespace(scope={"project_ref": PROJECT})

    def tearDown(self) -> None:
        clear_sheet_cache()

    def reply(self, request):
        self.calls.append(request.task_id)
        return self.answer

    def call(self, drawing: str) -> dict:
        return self.execute({"drawing_id": drawing}, self.context)

    def test_demand_reads_in_the_background_once_and_the_tool_then_shows_it(self) -> None:
        first = self.call(WALL_SHEET)
        self.assertIn(first["data"]["model_reading"]["state"], ("requested", "queued", "running", "ready"))
        deadline = time.monotonic() + 20
        envelope = first
        while envelope["data"]["model_reading"]["state"] != "ready" and time.monotonic() < deadline:
            time.sleep(0.1)
            envelope = self.call(WALL_SHEET)
        self.assertEqual(envelope["data"]["model_reading"]["state"], "ready")
        verified = {(item["category"], item.get("mark")) for item in envelope["data"]["items"] if item.get("verification") == "verified"}
        self.assertEqual(verified, {("墙身", "Q-1"), ("墙柱", "YBZ-1"), ("墙梁", "LL1")})
        self.assertEqual(self.calls, [SHEAR_WALL_TASK_ID])
        again = self.call(WALL_SHEET)
        self.assertEqual(again["data"]["model_reading"]["state"], "ready")
        self.assertEqual(self.calls, [SHEAR_WALL_TASK_ID])
        other = self.call("SW004")
        self.assertEqual(other["data"]["model_reading"]["state"], "not_applicable")
        self.assertEqual(self.calls, [SHEAR_WALL_TASK_ID])

    def test_prewarm_reads_the_wall_sheet_and_skips_the_others(self) -> None:
        submitted = self.services.background.prewarm_now()
        self.assertEqual([(view.task_id, view.scope.get("drawing_id")) for view in submitted], [(SHEAR_WALL_TASK_ID, WALL_SHEET)])
        self.services.jobs.wait([view.job_id for view in submitted], 20.0)
        self.assertEqual(self.call(WALL_SHEET)["data"]["model_reading"]["state"], "ready")
        self.assertEqual(self.services.background.prewarm_now(), [])
        self.assertEqual(self.calls, [SHEAR_WALL_TASK_ID])


class AssistBasisTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_sheet_cache()
        rows, made = wall_sheet()
        pack = build_sheet_pack(Port({WALL_SHEET: rows}), WALL_SHEET)
        task = shear_wall_task()
        results = task.verify(answer_for(pack, made), sheet_members_candidates(pack, task.categories))
        self.rows = stored_rows(pack, made)
        account = next(item for item in results if item.item_id == "sheet:account")
        self.rows.append({**account.payload, "assist_ref": "assist:test@1", "drawing_id": WALL_SHEET})
        self.wall_handle = next(row for row in self.rows if row.get("mark") == "Q-1")["evidence_refs"][-1].rsplit(":", 1)[1]
        unmarked = next(hint for hint in account.payload["hints"] if hint["reason"] == "unlabelled_member")
        self.clue_handle = unmarked["evidence_refs"][-1].rsplit(":", 1)[1]

    def tearDown(self) -> None:
        clear_sheet_cache()

    def finding(self, handles, *, category="drawing_conflict", reason="墙厚与方案不一致"):
        return {"title": "墙厚不一致", "category": category, "reason": reason,
                "evidence": [{"drawing_id": WALL_SHEET, "handles": list(handles)}]}

    def test_handles_map_to_verified_items_and_clues(self) -> None:
        found = recognised_handles(FakeOverlay(self.rows), SHEAR_WALL_TASK_ID, PROJECT, WALL_SHEET)
        self.assertEqual({entry["status"] for entry in found[self.wall_handle.upper()]}, {"verified"})
        self.assertEqual({entry["status"] for entry in found[self.clue_handle.upper()]}, {"unverified"})
        self.assertEqual(recognised_handles(None, SHEAR_WALL_TASK_ID, PROJECT, WALL_SHEET), {})

    def test_verified_basis_is_stamped_without_asking_for_confirmation(self) -> None:
        basis, note = _assist_basis(self.finding([self.wall_handle]), FakeOverlay(self.rows), PROJECT, {})
        self.assertEqual([(entry["status"], entry["label"], entry["mark"]) for entry in basis], [("verified", "模型识别·已核对", "Q-1")])
        self.assertIsNone(note)

    def test_clue_basis_asks_for_needs_confirmation_or_the_scope_sentence(self) -> None:
        overlay = FakeOverlay(self.rows)
        basis, note = _assist_basis(self.finding([self.clue_handle]), overlay, PROJECT, {})
        self.assertEqual([(entry["status"], entry["label"]) for entry in basis], [("unverified", "模型识别·待核对")])
        self.assertTrue(note.startswith("assist_clue_basis"))
        for finding in (self.finding([self.clue_handle], category="needs_confirmation"),
                        self.finding([self.clue_handle], reason="范围为模型辅助判定，需复核")):
            self.assertIsNone(_assist_basis(finding, overlay, PROJECT, {})[1])
        self.assertEqual(_assist_basis(self.finding(["FFFF"]), overlay, PROJECT, {}), ([], None))
        self.assertEqual(_assist_basis(self.finding([self.clue_handle]), None, PROJECT, {}), ([], None))

    def test_the_store_keeps_the_stamp(self) -> None:
        stamp = [{"kind": "drawing_recognition", "status": "verified", "handles": ["A1"]}]
        record = {"finding_id": "rf-1", "severity": "high", "category": "drawing_conflict", "title": "t", "evidence": []}
        self.assertEqual(normalize_finding_record({**record, "assist_basis": stamp})["assist_basis"], stamp)
        self.assertNotIn("assist_basis", normalize_finding_record(record))

    def test_the_findings_route_carries_the_stamp_for_the_card(self) -> None:
        stamp = [
            {"kind": "drawing_recognition", "status": "verified", "label": "模型识别·已核对", "task_id": SHEAR_WALL_TASK_ID,
             "drawing_id": WALL_SHEET, "assist_ref": "assist:test@1", "category": "wall", "mark": "Q-1", "handles": ["A1"]},
            {"kind": "drawing_recognition", "status": "unverified", "label": "模型识别·待核对", "drawing_id": "SW002",
             "category": "wall", "mark": None, "handles": ["B1"]},
        ]
        record = {"finding_id": "rf-1", "severity": "high", "category": "drawing_conflict", "title": "t", "evidence": [],
                  "assist_basis": stamp}
        self.assertEqual(finding_http_row(record)["assist_basis"], [
            {"status": "verified", "label": "模型识别·已核对", "category": "wall", "mark": "Q-1", "drawing_id": WALL_SHEET},
            {"status": "unverified", "label": "模型识别·待核对", "category": "wall", "drawing_id": "SW002"},
        ])
        self.assertEqual([entry["drawing_id"] for entry in finding_http_row(record, drawing_id="SW002")["assist_basis"]], ["SW002"])
        self.assertNotIn("assist_basis", finding_http_row({**record, "assist_basis": []}))


if __name__ == "__main__":
    unittest.main()
