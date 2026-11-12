"""extract.column_extractor / extract.slab_extractor executors (WP-D).

Synthetic sheets are drawn in paper units (A0 frame, plans at 1:100 with axis dimension
chains, so their unit factor is proven the way the readers prove it) and reach the
executors through a fake sheet entity port; every call writes into a temporary Ground.
The real-drawing checks read ``outputs/official-structure`` read-only, write into a
temporary Ground and skip when the outputs are absent.

Run::
    .venv/bin/python -m unittest tests.test_column_slab_tools -v
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shutil
import tempfile
import time
import unittest
import uuid
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from jsonschema import Draft202012Validator

from cdm_ir.capabilities import column_slab_tools as tools
from cdm_ir.capabilities.column_slab_tools import (
    ASSIST_TOOL,
    COLUMN_COVERAGE_KIND,
    COLUMN_EXTRACTOR_ID,
    COLUMN_EXTRACTOR_INPUT_SCHEMA,
    COLUMN_EXTRACTOR_PURPOSE,
    COLUMN_FACT_KINDS,
    COLUMN_INSTANCE_KIND,
    COLUMN_SLAB_OUTPUT_SCHEMA,
    FACT_REFS_MAX,
    LEVEL_ALIAS_TASK,
    PAGE_LIMIT_DEFAULT,
    PAGE_LIMIT_MAX,
    SCHEDULE_ROW_KIND,
    SLAB_COVERAGE_KIND,
    SLAB_EXTRACTOR_ID,
    SLAB_EXTRACTOR_INPUT_SCHEMA,
    SLAB_EXTRACTOR_PURPOSE,
    SLAB_FACT_KINDS,
    SLAB_FIELD_KIND,
    SLAB_INSTANCE_KIND,
    SLAB_NOTE_CLAUSE_TASK,
    SLAB_PANEL_KIND,
    _COLUMN_TOOL,
    _SLAB_TOOL,
    _built,
    _port_of,
    clear_column_slab_memo,
    column_extractor_spec,
    make_column_extractor_executor,
    make_slab_extractor_executor,
    slab_extractor_spec,
)
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.models import GroundedAction
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.runtime import FORBIDDEN_PARAMETER_KEYS, FORBIDDEN_TOOL_TOKENS, ToolRuntime
from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort, NullSheetEntityPort, SheetDataError
from cdm_ir.disciplines.structure.extractors.readers import clear_sheet_cache
from cdm_ir.ground.store import GroundStore
from cdm_ir.kernel.contracts import RecordScope, canonical_hash, stable_id
from cdm_ir.review.evidence_boxes import CROSS_SHEET_VALUE_KIND


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
REAL_PRESENT = (REAL_OUTPUTS / "presenter-view" / "sheets").is_dir()
PROJECT = "project:wpd-test"
REAL_PROJECT = "project:official-structure"
FRAME_INDEX = {"frame_bbox": [0.0, 0.0, 1189.0, 841.0]}


# --------------------------------------------------------------------------- synthetic sheets


class Rows:
    """Presenter-view rows of a synthetic A0 sheet (1 unit = 1 paper mm)."""

    def __init__(self, start: int) -> None:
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

    def circle(self, cx, cy, r, layer="AXIS-DIM") -> str:
        return self._add("CIRCLE", "circle", layer, (cx - r, cy - r, cx + r, cy + r), geometry={"center": [cx, cy], "radius": r})

    def tick(self, x, y, layer="AXIS-DIM") -> str:
        return self._add("INSERT", "insert", layer, (x - 0.5, y - 0.5, x + 0.5, y + 0.5), block_name="_ArchTick")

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

    def title(self, text, x, y, *, width, scale=None) -> str:
        handle = self.text(text, x, y, 8)
        self.polyline([(x - 2, y - 4), (x + width, y - 4)], "图名底线")
        if scale:
            self.text(scale, x + width - 17, y, 8)
        return handle

    def without(self, *handles: str) -> list[dict]:
        drop = set(handles)
        return [row for row in self.rows if row["handle"] not in drop]


def add_axes(rows: Rows, xs, ys, x_labels: str, y_labels: str, *, dimensions: bool = True) -> None:
    """Axes with bubbles; ``dimensions`` adds exploded dimension chains (top, bottom, left)."""

    bottom, top = ys[0], ys[-1]
    for x in xs:
        rows.line(x, bottom - 10, x, top + 10, "AXIS")
    for y in ys:
        rows.line(xs[0] - 10, y, xs[-1] + 10, y, "AXIS")
    for x, label in zip(xs, x_labels):
        rows.circle(x, top + 44, 4)
        rows.text(label, x, top + 44, 4.4, "AXIS-DIM", centred=True)
        rows.line(x, top + 40, x, top + 12, "AXIS-DIM")
    for y, label in zip(ys, y_labels):
        rows.circle(xs[0] - 44, y, 4)
        rows.text(label, xs[0] - 44, y, 4.4, "AXIS-DIM", centred=True)
        rows.line(xs[0] - 40, y, xs[0] - 12, y, "AXIS-DIM")
    if not dimensions:
        return
    for cy in (top + 32, bottom - 18):
        for x0, x1 in zip(xs, xs[1:]):
            rows.line(x0 - 1, cy, x1 + 1, cy, "AXIS-DIM")
            rows.text(f"{(x1 - x0) * 100:.0f}", (x0 + x1) / 2, cy + 2.5, 3, "AXIS-DIM", centred=True)
        for x in xs:
            rows.tick(x, cy)
    vx = xs[0] - 24
    rows.line(vx, bottom - 1, vx, top + 1, "AXIS-DIM")
    for y in ys:
        rows.tick(vx, y)
    for y0, y1 in zip(ys, ys[1:]):
        rows.text(f"{(y1 - y0) * 100:.0f}", vx - 2.5, (y0 + y1) / 2, 3, "AXIS-DIM", centred=True, rotation=90.0)


PLAN_TITLE = "基础顶面至标高7.750m柱平面定位图"
BARE_TITLE = "标高7.750m至标高11.500m柱平面定位图"


def column_plan(title: str = PLAN_TITLE, *, scale: str | None = "1:100", axes: bool = True) -> tuple[Rows, dict]:
    """Axes 1–3 / A–B at 1:100 (100 units = 10 m) and five 700 mm columns, marks beside them:
    KZ-1 at 1/A and 1/B, KZ-10 at 2/A, KZ-2 at 3/A, LZ-9 at 2/B (the schedule calls it KZ-9)."""

    rows = Rows(0x100)
    rows.frame()
    if axes:
        add_axes(rows, (200, 300, 400), (300, 400), "123", "AB")
    made = {"title": rows.title(title, 200, 240, width=200, scale=scale)}
    for key, mark_key, mark, x, y in (
        ("c1", "kz1", "KZ-1", 200, 300), ("c2", "kz10", "KZ-10", 300, 300), ("c3", "kz2", "KZ-2", 400, 300),
        ("c4", "kz1b", "KZ-1", 200, 400), ("c5", "lz9", "LZ-9", 300, 400),
    ):
        made[key] = rows.rect(x - 3.5, y - 3.5, x + 3.5, y + 3.5, "COLU")
        made[mark_key] = rows.text(mark, x + 5.0, y, 3, "COLU-TEXT")
    return rows, made


def column_schedule() -> tuple[Rows, dict]:
    """A 截面大样 schedule: KZ-1 in two segments, KZ-10, KZ-2 and KZ-9 under an LZ-9 header."""

    rows = Rows(0x2000)
    rows.frame()
    xs, ys = (80, 100, 160, 220, 280, 340), (300, 310, 320, 390, 400, 470)
    for y in ys:
        for x0, x1 in zip(xs, xs[1:]):
            rows.line(x0, y, x1, y, "TAB")
    for x in xs:
        for y0, y1 in zip(ys, ys[1:]):
            rows.line(x, y0, x, y1, "TAB")
    rows.text("截面大样", 82, 350, 4, "TAB-TEXT")
    rows.text("标高", 85, 312, 4, "TAB-TEXT")
    rows.text("柱名", 85, 302, 4, "TAB-TEXT")
    made: dict = {}

    def cell(key, detail, x, top, lines, range_text, range_at):
        made[f"{key}_detail"] = rows.rect(*detail, "COLU-DE")
        made[f"{key}_texts"] = [rows.text(value, x, top - 3.8 * offset, 3, "COLU-TEXT") for offset, value in enumerate(lines)]
        made[f"{key}_range"] = rows.text(range_text, *range_at, 4.5, "SM")

    cell("a1", (110, 330, 138, 358), 139, 378, ("KZ-1", "700x700", "16%%13925", "φ10@100"), "基础顶面 - (-0.050)", (102, 312))
    cell("a2", (110, 410, 138, 438), 139, 458, ("KZ-1", "700x700", "16%%13922", "φ10@100/200"), "(-0.050)-7.750", (102, 392))
    cell("b1", (170, 330, 198, 358), 199, 378, ("KZ-10", "700x700", "12%%13922", "φ8@100"), "基础顶面-7.750", (162, 312))
    cell("c1", (230, 330, 258, 358), 259, 378, ("KZ-2", "700x700", "12%%13922", "φ8@100"), "(-0.050)-7.750", (222, 312))
    cell("d1", (290, 330, 318, 358), 319, 378, ("KZ-9", "700x700", "12%%13922", "φ8@100"), "(-0.050)-7.750", (282, 312))
    for key, mark, x in (("a", "KZ-1", 120), ("b", "KZ-10", 180), ("c", "KZ-2", 240), ("d", "LZ-9", 300)):
        made[f"{key}_header"] = rows.text(mark, x, 302, 3, "TAB-TEXT")
    made["title"] = rows.title("框架柱配筋表1", 150, 270, width=80)
    return rows, made


SLAB_TITLE = "标高7.750m处现浇板配筋图"
SLAB_NOTES = (
    "1.结构标高:7.750;平面图中未特殊注明的现浇板厚均为140",
    "2.3-4轴楼面结构标高7.700",
    "3.卫生间降板标高比楼面低0.050",
)


def slab_plan(notes=SLAB_NOTES, *, scale: str | None = "1:100", dimensions: bool = True) -> tuple[Rows, dict]:
    """Axes 1–4 / A–B (6 m bays), beams as double lines; bay 2–3 is a drawn opening, bay 3–4 has h=150."""

    rows = Rows(0x4000)
    rows.frame()
    xs, ys = (200.0, 260.0, 320.0, 380.0), (300.0, 360.0)
    add_axes(rows, xs, ys, "1234", "AB", dimensions=dimensions)
    made: dict = {}
    for x in xs:
        for y in ys:
            rows.rect(x - 2.5, y - 2.5, x + 2.5, y + 2.5, "COLU")
    for x in xs:
        for dx in (-1.5, 1.5):
            rows.line(x + dx, ys[0] - 1.5, x + dx, ys[-1] + 1.5, "BEAM")
    for y in ys:
        for dy in (-1.5, 1.5):
            rows.line(xs[0] - 1.5, y + dy, xs[-1] + 1.5, y + dy, "BEAM")
    made["hole"] = rows.rect(262.0, 302.0, 318.0, 358.0, "HOLE")
    made["folds"] = (rows.line(262.0, 302.0, 318.0, 358.0, "HOLE"), rows.line(262.0, 358.0, 318.0, 302.0, "HOLE"))
    made["h150"] = rows.text("h=150", 350.0, 315.0, 3.0, centred=True)
    made["bar"] = rows.polyline([(205.0, 330.0), (255.0, 330.0)], "楼板正筋钢筋")
    made["bar_text"] = rows.text("φ8@150", 230.0, 332.3, 2.5, "楼板正筋文字", centred=True)
    made["title"] = rows.title(SLAB_TITLE, 200, 240, width=135, scale=scale)
    made["notes"] = [rows.text("说明:", 200, 222, 4.5, "SM")] + [
        rows.text(line, 200, 222 - 8 * position, 4.5, "SM") for position, line in enumerate(notes, start=1)
    ]
    return rows, made


RAFT_NOTES = ("1.筏板混凝土等级C35,厚度为600mm", "2.基础,外墙(外围柱)等与土壤接触处混凝土抗渗等级P6")


def raft(title: str, *, dx: float = 0.0, mark: bool = True, notes=()) -> tuple[Rows, dict]:
    """Axes 1–3 / A–B and a raft outline of four LINEs; ``mark`` adds BPB01 with its leader."""

    rows = Rows(0x6000 if mark else 0x7000)
    rows.frame()
    xs, ys = tuple(x + dx for x in (200.0, 260.0, 320.0)), (300.0, 360.0)
    add_axes(rows, xs, ys, "123", "AB")
    x0, x1, y0, y1 = xs[0] - 9.5, xs[-1] + 9.5, ys[0] - 10.0, ys[-1] + 9.0
    made: dict = {"outline": (
        rows.line(x0, y0, x1, y0, "BASE-FB"),
        rows.line(x0, y1, x1, y1, "BASE-FB"),
        rows.line(x1, y0, x1, y1, "BASE-FB"),
        rows.line(x0, y1, x0, y0, "BASE-FB"),
    ), "box": (x0, y0, x1, y1)}
    if mark:
        made["mark"] = rows.text("BPB01 h=600", xs[0] + 40, 340.0, 3.5, "BASE-FB-JZ", centred=True)
        made["leader"] = rows.polyline([(xs[0] + 40, 337.8), (xs[0] + 50, 322.0)], "BASE-FB-JZ")
        made["bottom"] = rows.text("筏板板底标高-3.100", xs[0] + 40, 334.0, 3.5, "BASE-FB-JZ", centred=True)
    else:
        made["rebar"] = rows.text("φ18@100", xs[1] + 10, 340.0, 3.0, "BASE-FB-JZ", centred=True)
    made["title"] = rows.title(title, 200 + dx, 240, width=90, scale="1:100")
    made["notes"] = [rows.text("说明:", 200 + dx, 222, 4.5, "SM")] + [
        rows.text(line, 200 + dx, 222 - 8 * position, 4.5, "SM") for position, line in enumerate(notes, start=1)
    ]
    return rows, made


def notes_sheet(lines: tuple[str, ...] = ()) -> tuple[Rows, dict]:
    rows = Rows(0x9000)
    rows.frame()
    rows.text("设计说明", 200, 600, 8)
    rows.text("本工程结构安全等级为二级", 200, 580, 4.5, "SM")
    return rows, {"lines": [rows.text(line, 200, 580 - 8 * position, 4.5, "SM") for position, line in enumerate(lines, start=1)]}


class FakeSheetPort:
    """Sheets behind one port: ``{drawing_id: (rows, formal_number, title)}``.

    Cache tokens carry a per-port id and a per-sheet generation, so a changed sheet is
    re-read and two ports never share cached sheets.
    """

    available = True

    def __init__(self, sheets: dict) -> None:
        self.sheets = dict(sheets)
        self.generations = {drawing_id: 1 for drawing_id in sheets}
        self.uid = uuid.uuid4().hex
        self.corrupt: set[str] = set()
        self.missing: set[str] = set()

    def replace(self, drawing_id: str, rows: list[dict]) -> None:
        number, title = self.sheets[drawing_id][1:]
        self.sheets[drawing_id] = (rows, number, title)
        self.generations[drawing_id] += 1

    def corrupt_sheet(self, drawing_id: str) -> None:
        """Rows that stop part-way with a data error, as a truncated entities file reads."""
        self.corrupt.add(drawing_id)
        self.generations[drawing_id] += 1

    def lose_entities(self, drawing_id: str) -> None:
        """The entities file is gone; the catalogue and the sheet index still know the drawing."""
        self.missing.add(drawing_id)
        self.generations[drawing_id] += 1

    def forget(self, drawing_id: str) -> None:
        """The drawing is deleted from the project."""
        del self.sheets[drawing_id]

    def drawing_ids(self):
        return tuple(key for key in self.sheets if key not in self.missing)

    def resolve_drawing_id(self, token):
        text = str(token or "").strip()
        return next((key for key, value in self.sheets.items() if key not in self.missing and text in (key, value[1])), None)

    def drawing_info(self, drawing_id):
        _, number, title = self.sheets[drawing_id]
        return {"drawing_id": drawing_id, "number": number, "title": title, "aliases": []}

    def sheet_index(self, drawing_id):
        if drawing_id not in self.sheets:
            return None
        return {**FRAME_INDEX, "artifact_fingerprint": f"fixture-{drawing_id}-{self.generations[drawing_id]}"}

    def iter_entity_rows(self, drawing_id):
        rows = self.sheets[drawing_id][0]
        if drawing_id in self.corrupt:
            yield from rows[: len(rows) // 2]
            raise SheetDataError(f"{drawing_id}: entity rows cut short")
        yield from rows

    def sheet_context(self, drawing_id):
        return {}

    def source_revision(self, drawing_id):
        return f"fixture-{self.uid}-{drawing_id}-{self.generations[drawing_id]}"

    def cache_token(self, drawing_id):
        if drawing_id not in self.sheets or drawing_id in self.missing:
            return None
        return ("fixture", self.uid, drawing_id, self.generations[drawing_id])


def synthetic_project() -> tuple[FakeSheetPort, dict]:
    """01/07 column plan, 02/07 column plan without axes or scale, 03/07 column schedule,
    04/07 slab plan, 05/07 raft plan with BPB01, 06/07 raft rebar plan, 07/07 general notes."""

    plan, plan_made = column_plan()
    bare, bare_made = column_plan(BARE_TITLE, scale=None, axes=False)
    schedule, schedule_made = column_schedule()
    slab, slab_made = slab_plan()
    raft_one, raft_one_made = raft("基础平面布置图", notes=RAFT_NOTES)
    raft_two, raft_two_made = raft("筏板配筋图", dx=100.0, mark=False, notes=("1.筏板抗渗等级P8",))
    notes, _ = notes_sheet()
    port = FakeSheetPort({
        "CP1": (plan.rows, "01/07", PLAN_TITLE),
        "CP2": (bare.rows, "02/07", BARE_TITLE),
        "CS1": (schedule.rows, "03/07", "框架柱配筋表1"),
        "SP1": (slab.rows, "04/07", SLAB_TITLE),
        "FD1": (raft_one.rows, "05/07", "基础平面布置图"),
        "FD2": (raft_two.rows, "06/07", "筏板配筋图"),
        "NT1": (notes.rows, "07/07", "设计说明"),
    })
    made = {
        "plan": plan_made, "plan_rows": plan, "bare": bare_made, "schedule": schedule_made,
        "slab": slab_made, "slab_rows": slab, "raft_one": raft_one_made, "raft_one_rows": raft_one,
        "raft_two": raft_two_made,
    }
    return port, made


# --------------------------------------------------------------------------- harness


class StaticOverlay:
    """A read-only assist overlay returning stored items per task; records what it was asked.
    ``jobs`` maps a task to the ``job`` block of its running background job (or to
    ``{drawing_id: block}`` for a drawing task); ``off`` lists the tasks the project has
    switched off (an exception: ``task_enabled`` raises it)."""

    def __init__(
        self, items: dict | None = None, *, fail: bool = False, enabled: bool = True, jobs: dict | None = None,
        off: set[str] | tuple[str, ...] | Exception = (),
    ) -> None:
        self.items = items or {}
        self.fail = fail
        self.enabled = enabled
        self.jobs = jobs or {}
        self.off = off
        self.reads: list[tuple[str, dict]] = []

    def task_enabled(self, task_id):
        if isinstance(self.off, Exception):
            raise self.off
        return self.enabled and task_id not in self.off

    def read(self, task_id, scope):
        self.reads.append((task_id, dict(scope)))
        if self.fail:
            raise RuntimeError("overlay store unavailable")
        return [dict(item) for item in self.items.get(task_id, ()) if _in_scope(item, scope)]

    def job(self, task_id, scope):
        block = self.jobs.get(task_id)
        if isinstance(block, Exception):
            raise block
        if block and "drawing_id" in scope and "state" not in block:
            block = block.get(scope["drawing_id"])
        return dict(block) if block else None


def _in_scope(item: dict, scope: dict) -> bool:
    drawing = scope.get("drawing_id")
    return drawing is None or item.get("drawing_id") in (None, drawing)


def _scoped(arguments: dict, sheets) -> dict:
    """``drawing_id=X`` as the one drawing ``drawing_ids`` names; with neither, ``sheets()``."""

    if "drawing_ids" in arguments:
        return arguments
    if "drawing_id" not in arguments:
        return {**arguments, "drawing_ids": sheets()}
    rest = {key: value for key, value in arguments.items() if key != "drawing_id"}
    return {**rest, "drawing_ids": [arguments["drawing_id"]]}


class Harness:
    """Both executors over one port, writing into one temporary Ground."""

    def __init__(self, port, *, overlay=None, project_ref: str = PROJECT) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wpd-ground-")
        self.path = Path(self._tmp.name) / "ground" / "facts.jsonl"
        self.store = GroundStore(self.path)
        self.port = port
        self.project_ref = project_ref
        self.column = make_column_extractor_executor(port, assist_overlay=overlay)
        self.slab = make_slab_extractor_executor(port, assist_overlay=overlay)
        self.specs = {COLUMN_EXTRACTOR_ID: column_extractor_spec(), SLAB_EXTRACTOR_ID: slab_extractor_spec()}

    def close(self) -> None:
        self._tmp.cleanup()

    def context(self, capability_id: str):
        writer = CapabilityGroundWriter(self.store, self.specs[capability_id])
        return SimpleNamespace(
            scope=RecordScope(project_ref=self.project_ref), writer=writer,
            action=SimpleNamespace(action_id="action:wpd-test"), session_ref="session:wpd-test",
        )

    def sheets(self, tool) -> list[str]:
        """The drawings ``tool`` reads members on (all drawings when it reads none): what a call
        naming no drawing read before ``drawing_ids`` was required."""

        port = _port_of(self.port)
        if port is None or not port.drawing_ids():
            return ["01/01"]
        try:
            found = list(tool.sheets(_built(tool.memo, tool.build, port, self.project_ref)))
        except Exception:
            found = []
        return found or list(port.drawing_ids())

    def columns(self, **arguments) -> dict:
        return self.column(_scoped(arguments, lambda: self.sheets(_COLUMN_TOOL)), self.context(COLUMN_EXTRACTOR_ID))

    def slabs(self, **arguments) -> dict:
        return self.slab(_scoped(arguments, lambda: self.sheets(_SLAB_TOOL)), self.context(SLAB_EXTRACTOR_ID))

    def lines(self) -> list[str]:
        if not self.path.is_file():
            return []
        return self.path.read_text(encoding="utf-8").splitlines()

    def records(self) -> list[dict]:
        return [json.loads(line) for line in self.lines()]

    def latest(self) -> dict[str, dict]:
        found: dict[str, dict] = {}
        for record in self.records():
            found[record["stable_key"]] = record
        return found

    def fact(self, ref: str) -> dict:
        return next(record for record in self.records() if record["record_id"] == ref)

    def of_kind(self, kind: str) -> list[dict]:
        return [record for record in self.latest().values() if record["fact_kind"] == kind]


def items(envelope: dict) -> list[dict]:
    return envelope["data"]["items"]


def hint_args(envelope: dict, tool: str) -> list[dict]:
    return [hint.get("args") or {} for hint in envelope.get("next_hints") or () if hint.get("tool") == tool]


def occurrence(text: str) -> tuple[str, str, list[str]]:
    """``"05/07 mark_leader：h1、h2；轮廓 …"`` → drawing, how it was matched, outline handles."""

    head, rest = text.split("：", 1)
    drawing, matched_by = head.split(" ", 1)
    return drawing, matched_by, rest.split("；")[0].split("、")


def warned(envelope: dict, prefix: str) -> list[str]:
    return [text for text in envelope.get("warnings") or () if text.startswith(prefix)]


def cites(record: dict, drawing: str) -> bool:
    """Whether a column instance's value cites a schedule row of ``drawing`` (linked, excluded or in alias conflict)."""

    schedule = record["value"].get("schedule") or {}
    return any(item.get("drawing_id") == drawing for name in ("rows", "excluded_rows", "alias_conflicts") for item in schedule.get(name) or ())


class CutShortPort:
    """A port whose one sheet's entity rows stop part-way with a data error (a truncated entities file)."""

    def __init__(self, port, drawing_id: str, after: int = 500) -> None:
        self._port, self.broken, self.after = port, drawing_id, after

    def __getattr__(self, name):
        return getattr(self._port, name)

    def iter_entity_rows(self, drawing_id):
        for number, row in enumerate(self._port.iter_entity_rows(drawing_id)):
            if drawing_id == self.broken and number == self.after:
                raise SheetDataError(f"{drawing_id}: entity rows cut short")
            yield row

    def cache_token(self, drawing_id):
        token = self._port.cache_token(drawing_id)
        return ("cut-short", token) if drawing_id == self.broken and token is not None else token


class AddedRowsPort:
    """A port that appends rows to one sheet, as a revised drawing reads (the outputs stay untouched)."""

    def __init__(self, port, drawing_id: str, rows: list[dict]) -> None:
        self._port, self.changed, self.added = port, drawing_id, list(rows)

    def __getattr__(self, name):
        return getattr(self._port, name)

    def iter_entity_rows(self, drawing_id):
        yield from self._port.iter_entity_rows(drawing_id)
        if drawing_id == self.changed:
            yield from self.added

    def sheet_index(self, drawing_id):
        index = self._port.sheet_index(drawing_id)
        if drawing_id != self.changed or index is None:
            return index
        count = int(index.get("n_entities") or 0)
        return {
            **index,
            "n_entities": count + len(self.added),
            "by_handle": {**(index.get("by_handle") or {}), **{row["handle"]: [count + n] for n, row in enumerate(self.added)}},
            "artifact_fingerprint": f"{index.get('artifact_fingerprint')}+{len(self.added)}",
        }

    def cache_token(self, drawing_id):
        token = self._port.cache_token(drawing_id)
        return ("added", len(self.added), token) if drawing_id == self.changed and token is not None else token


def shifted(rows: list[dict], handles, dx: float, dy: float) -> list[dict]:
    """``rows`` with the polylines and texts of ``handles`` moved by (dx, dy), handles kept."""

    moved = set(handles)
    found = []
    for row in rows:
        if row["handle"] in moved:
            row = json.loads(json.dumps(row))
            x0, y0, x1, y1 = row["bbox"]
            row["bbox"] = [x0 + dx, y0 + dy, x1 + dx, y1 + dy]
            if "points" in (row.get("geometry") or {}):
                row["geometry"]["points"] = [[x + dx, y + dy] for x, y in row["geometry"]["points"]]
            for op in row.get("draw_ops") or ():
                if op.get("op") == "label":
                    op["label"]["origin"] = [op["label"]["origin"][0] + dx, op["label"]["origin"][1] + dy]
        found.append(row)
    return found


def write_outputs(root: Path, port: FakeSheetPort, *, titles: bool = True) -> None:
    """The port's sheets as a compiler outputs directory: presenter-view sheets and manifest, and the
    document catalogue (``documents/sheet_contexts.jsonl``)."""

    sheets = root / "presenter-view" / "sheets"
    contexts = []
    for drawing, (rows, number, title) in port.sheets.items():
        folder = sheets / drawing
        folder.mkdir(parents=True)
        (folder / "entities.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        index = {**FRAME_INDEX, "n_entities": len(rows), "artifact_fingerprint": f"fixture-{drawing}"}
        (folder / "index.json").write_text(json.dumps(index), encoding="utf-8")
        contexts.append({"drawing_number": drawing, "title_block_drawing_number": number, "original_title": title if titles else ""})
    write_catalogue(root, contexts)


def write_catalogue(root: Path, contexts: list[dict]) -> None:
    (root / "presenter-view").mkdir(parents=True, exist_ok=True)
    (root / "documents").mkdir(parents=True, exist_ok=True)
    manifest = {"sheets": [{"drawing_number": item["drawing_number"]} for item in contexts]}
    (root / "presenter-view" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "documents" / "sheet_contexts.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in contexts), encoding="utf-8",
    )


def ground_state(harness: "Harness") -> dict:
    """Every fact's latest revision, value hash and source revision."""

    return {key: (record["revision"], canonical_hash(record["value"]), record["source_revision_hash"]) for key, record in harness.latest().items()}


def ground_digest(records) -> str:
    """The reviewers' digest of tool facts: key, revision, value hash, source revision, content hash."""

    rows = sorted(
        (record["stable_key"], record["revision"], canonical_hash(record["value"]), record["source_revision_hash"], record.get("content_hash"))
        for record in records if record.get("producer") in (COLUMN_EXTRACTOR_ID, SLAB_EXTRACTOR_ID)
    )
    return hashlib.sha256("\n".join("|".join(map(str, row)) for row in rows).encode()).hexdigest()[:16]


class SyntheticCase(unittest.TestCase):
    """A fresh synthetic project and Ground per test."""

    overlay = None

    def setUp(self) -> None:
        clear_column_slab_memo()
        clear_sheet_cache()
        self.port, self.made = synthetic_project()
        self.h = Harness(self.port, overlay=self.overlay)
        self.addCleanup(self.h.close)

    def column_key(self, drawing_id: str, handle: str) -> str:
        return stable_id("ground.column-instance", PROJECT, drawing_id, handle)


# --------------------------------------------------------------------------- specs and schemas


class SpecTests(unittest.TestCase):
    SCHEMAS = {COLUMN_EXTRACTOR_ID: COLUMN_EXTRACTOR_INPUT_SCHEMA, SLAB_EXTRACTOR_ID: SLAB_EXTRACTOR_INPUT_SCHEMA}
    PURPOSES = {COLUMN_EXTRACTOR_ID: COLUMN_EXTRACTOR_PURPOSE, SLAB_EXTRACTOR_ID: SLAB_EXTRACTOR_PURPOSE}
    FORBIDDEN_NAMES = ("path", "file", "filename", "directory", "code", "command", "cmd", "shell", "python")

    def property_names(self, schema: dict) -> list[str]:
        names: list[str] = []
        stack = [schema]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                names.extend(node.get("properties", {}))
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
        return names

    def test_forbidden_input_names_are_absent(self) -> None:
        for capability_id, schema in self.SCHEMAS.items():
            with self.subTest(capability=capability_id):
                names = self.property_names(schema)
                self.assertTrue(names)
                for name in names:
                    lowered = name.lower()
                    self.assertNotIn(lowered, self.FORBIDDEN_NAMES)
                    self.assertNotIn(lowered, FORBIDDEN_PARAMETER_KEYS)
                    self.assertFalse(lowered.endswith("_path"), name)
                self.assertEqual(ToolRuntime._find_forbidden_keys({name: 1 for name in names}), set())
                self.assertNotIn("assist", names)
                self.assertFalse(schema.get("additionalProperties", True))

    def test_purpose_texts(self) -> None:
        for capability_id, purpose in self.PURPOSES.items():
            with self.subTest(capability=capability_id):
                self.assertNotIn("command", purpose.lower())
                identity = f"{capability_id} {purpose}".lower()
                self.assertFalse([token for token in FORBIDDEN_TOOL_TOKENS if token in identity])
                for cap in (str(PAGE_LIMIT_DEFAULT), str(PAGE_LIMIT_MAX), str(FACT_REFS_MAX)):
                    self.assertIn(cap, purpose)

    def test_caps_are_enforced_in_code_not_in_the_schema(self) -> None:
        for capability_id, schema in self.SCHEMAS.items():
            with self.subTest(capability=capability_id):
                text = json.dumps(schema)
                for keyword in ("maximum", "maxItems", "maxLength", "exclusiveMaximum"):
                    self.assertNotIn(f'"{keyword}"', text)
                validator = Draft202012Validator(schema)
                validator.validate({
                    "drawing_ids": [f"{n:02d}/07" for n in range(1, 8)],
                    "limit": 500, "fact_refs": [f"ground.x:{n}@1" for n in range(60)],
                })
                self.assertFalse(validator.is_valid({"limit": 5}))
                self.assertFalse(validator.is_valid({"drawing_ids": ["01/07"], "assist": True}))
                self.assertFalse(validator.is_valid({"drawing_ids": ["01/07"], "file_path": "x"}))

    def test_result_kinds_and_filters(self) -> None:
        column = COLUMN_EXTRACTOR_INPUT_SCHEMA["properties"]
        slab = SLAB_EXTRACTOR_INPUT_SCHEMA["properties"]
        self.assertEqual(column["result_kind"]["enum"], ["instances", "types", "schedule_rows"])
        self.assertEqual(slab["result_kind"]["enum"], ["fields", "panels", "instances"])
        self.assertEqual(slab["classification"]["enum"], ["slab", "void", "unresolved"])
        for name in ("drawing_ids", "mark", "elevation_m", "level", "include_geometry", "fact_refs", "page", "limit"):
            self.assertIn(name, column)
        for name in ("drawing_ids", "mark", "elevation_m", "classification", "include_geometry", "fact_refs", "page", "limit"):
            self.assertIn(name, slab)
        for schema in (COLUMN_EXTRACTOR_INPUT_SCHEMA, SLAB_EXTRACTOR_INPUT_SCHEMA):
            self.assertEqual(schema["required"], ["drawing_ids"])
            self.assertNotIn("drawing_id", schema["properties"])

    def test_specs(self) -> None:
        for spec, kinds in ((column_extractor_spec(), COLUMN_FACT_KINDS), (slab_extractor_spec(), SLAB_FACT_KINDS)):
            with self.subTest(capability=spec.capability_id):
                self.assertTrue(spec.capability_id.startswith("extract."))
                self.assertEqual(spec.emits, ("GroundFact",))
                self.assertFalse(spec.read_only)
                self.assertTrue(spec.deterministic and spec.idempotent)
                self.assertLessEqual(spec.timeout_seconds, 30)
                self.assertEqual(spec.output_schema, COLUMN_SLAB_OUTPUT_SCHEMA)
                self.assertEqual(spec.result_size_policy.max_items, PAGE_LIMIT_MAX)
                self.assertTrue(kinds)
        self.assertEqual(set(COLUMN_FACT_KINDS), {COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND, COLUMN_COVERAGE_KIND, CROSS_SHEET_VALUE_KIND})
        self.assertEqual(
            set(SLAB_FACT_KINDS), {SLAB_FIELD_KIND, SLAB_PANEL_KIND, SLAB_INSTANCE_KIND, SLAB_COVERAGE_KIND, CROSS_SHEET_VALUE_KIND},
        )

    def test_executor_attributes(self) -> None:
        for executor, capability_id in (
            (make_column_extractor_executor(None), COLUMN_EXTRACTOR_ID),
            (make_slab_extractor_executor(None), SLAB_EXTRACTOR_ID),
        ):
            self.assertEqual(executor.capability_id, capability_id)
            self.assertTrue(executor.enabled)
            self.assertFalse(executor.read_only)
            self.assertTrue(executor.deterministic)


# --------------------------------------------------------------------------- columns: Ground writes


class ColumnWriteTests(SyntheticCase):
    def test_first_call_writes_every_fact_under_a_stable_key(self) -> None:
        envelope = self.h.columns()
        self.assertEqual(envelope["status"], "ok", envelope)
        self.assertEqual(envelope["data"]["write"], {"written": 20, "reused": 0, "retracted": 0})
        kinds = Counter(record["fact_kind"] for record in self.h.records())
        self.assertEqual(kinds, Counter({COLUMN_INSTANCE_KIND: 10, SCHEDULE_ROW_KIND: 5, COLUMN_COVERAGE_KIND: 3, CROSS_SHEET_VALUE_KIND: 2}))
        latest = self.h.latest()
        plan = self.made["plan"]
        for handle in (plan["c1"], plan["c2"], plan["c3"], plan["c4"], plan["c5"]):
            self.assertEqual(latest[self.column_key("CP1", handle)]["fact_kind"], COLUMN_INSTANCE_KIND)
        row_key = stable_id("ground.schedule-row", PROJECT, "CS1", "KZ-1", "基础顶面 - (-0.050)")
        self.assertEqual(latest[row_key]["value"]["detail_handle"], self.made["schedule"]["a1_detail"])
        for drawing_id in ("CP1", "CP2", "CS1"):
            self.assertIn(stable_id("ground.column-extraction-coverage", PROJECT, drawing_id), latest)
        for record in latest.values():
            self.assertEqual((record["producer"], record["revision"], record["origin"]), (COLUMN_EXTRACTOR_ID, 1, "deterministic"))
            self.assertEqual(record["scope"]["project_ref"], PROJECT)
            self.assertTrue(record["scope"]["drawing_ref"].startswith("drawing:"))
            if record["fact_kind"] == COLUMN_COVERAGE_KIND:
                self.assertEqual(len(record["source_revision_hash"]), 64)
                revision = record["value"]["source_revision"]
                self.assertEqual(revision["reader_version"], tools.READER_VERSION)
                self.assertTrue(revision["sheet"].startswith("fixture-"))
            else:
                self.assertEqual(record["source_revision_hash"], tools.MEMBER_SOURCE_REVISION)
                self.assertNotIn("source_revision", record["value"])
                self.assertNotIn("column_run_key", record["value"])
            self.assertNotIn("llm_assisted", json.dumps(record["value"], ensure_ascii=False))

    def test_second_call_adds_no_revisions(self) -> None:
        self.h.columns()
        before = self.h.lines()
        again = self.h.columns()
        self.assertEqual(again["data"]["write"], {"written": 0, "reused": 20, "retracted": 0})
        self.assertEqual(self.h.lines(), before)
        clear_column_slab_memo()
        clear_sheet_cache()
        reread = self.h.columns(drawing_id="02/07")
        self.assertEqual(reread["data"]["write"]["written"], 0)
        self.assertEqual(self.h.lines(), before)

    def test_same_drawings_give_byte_identical_facts(self) -> None:
        self.h.columns()
        self.h.slabs()
        other = Harness(self.port)
        self.addCleanup(other.close)
        clear_column_slab_memo()
        clear_sheet_cache()
        other.slabs(result_kind="panels")
        other.columns(result_kind="types")
        self.assertEqual(sorted(other.lines()), sorted(self.h.lines()))

    def test_a_new_sheet_revision_rewrites_only_the_coverage_fact(self) -> None:
        self.h.columns()
        latest = self.h.latest()
        bare_key = self.column_key("CP2", self.made["bare"]["c1"])
        coverage = {drawing: stable_id("ground.column-extraction-coverage", PROJECT, drawing) for drawing in ("CP1", "CP2", "CS1")}
        before = latest[coverage["CP2"]]
        self.assertNotEqual(before["source_revision_hash"], latest[coverage["CP1"]]["source_revision_hash"])
        self.port.replace("CP2", list(self.port.sheets["CP2"][0]))
        second = self.h.columns()
        self.assertEqual(second["data"]["write"], {"written": 1, "reused": 19, "retracted": 0})
        latest = self.h.latest()
        self.assertEqual(latest[bare_key]["revision"], 1)
        moved = latest[coverage["CP2"]]
        self.assertEqual(moved["revision"], 2)
        self.assertNotEqual(moved["source_revision_hash"], before["source_revision_hash"])
        self.assertEqual(moved["value"]["source_revision"]["sheet"], "fixture-CP2-2")
        self.assertEqual(before["value"]["source_revision"]["sheet"], "fixture-CP2-1")
        self.assertEqual({latest[coverage[drawing]]["revision"] for drawing in ("CP1", "CS1")}, {1})

    def test_a_column_that_disappears_is_retracted(self) -> None:
        self.h.columns()
        plan = self.made["plan"]
        gone, kept = self.column_key("CP1", plan["c3"]), self.column_key("CP1", plan["c1"])
        elsewhere = self.column_key("CP2", self.made["bare"]["c1"])
        self.port.replace("CP1", self.made["plan_rows"].without(plan["c3"], plan["kz2"]))
        second = self.h.columns()
        self.assertEqual(second["data"]["write"]["retracted"], 1)
        self.assertEqual(warned(second, "retracted："), ["retracted：本次读取不再得到 1 条旧事实，已为它们写入撤回修订：01/07 1 条。"])
        latest = self.h.latest()
        self.assertEqual(latest[gone]["revision"], 2)
        self.assertEqual(latest[gone]["value"]["publication_status"], "withdrawn")
        self.assertTrue(latest[gone]["value"]["retired"])
        self.assertEqual(latest[gone]["fact_kind"], COLUMN_INSTANCE_KIND)
        self.assertEqual(latest[kept]["revision"], 1)
        self.assertEqual(latest[elsewhere]["revision"], 1)
        self.assertEqual(latest[stable_id("ground.column-extraction-coverage", PROJECT, "CP1")]["revision"], 2)
        listed = [card["outline_handle"] for card in items(self.h.columns(drawing_id="01/07"))]
        self.assertEqual(len(listed), 4)
        self.assertNotIn(plan["c3"], listed)
        before = self.h.lines()
        third = self.h.columns()
        self.assertEqual((third["data"]["write"]["written"], third["data"]["write"]["retracted"]), (0, 0))
        self.assertEqual(self.h.lines(), before)
        expanded = self.h.columns(fact_refs=[f"{gone}@1"])
        self.assertEqual(expanded["data"]["missing_refs"], [{"fact_ref": f"{gone}@1", "reason": "retired"}])
        self.port.replace("CP1", self.made["plan_rows"].rows)
        self.h.columns()
        back = self.h.latest()[gone]
        self.assertEqual(back["revision"], 3)
        self.assertEqual(back["value"]["mark"]["value"], "KZ-2")

    def test_an_unreadable_sheet_keeps_its_facts(self) -> None:
        self.h.columns()
        bare_key = self.column_key("CP2", self.made["bare"]["c1"])
        self.port.replace("CP2", [])
        envelope = self.h.columns(drawing_ids=["01/07", "02/07"])
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        self.assertTrue([text for text in warned(envelope, "sheet_unreadable") if "02/07" in text])
        self.assertEqual(self.h.latest()[bare_key]["revision"], 1)

    def test_a_corrupt_schedule_sheet_writes_nothing_that_depends_on_it(self) -> None:
        self.h.columns()
        before = self.h.lines()
        latest = self.h.latest()
        instances = {record["record_id"] for record in latest.values() if record["fact_kind"] == COLUMN_INSTANCE_KIND}
        bound = {record["record_id"] for record in latest.values() if record["fact_kind"] == COLUMN_INSTANCE_KIND and cites(record, "CS1")}
        rows = [record for record in latest.values() if record["fact_kind"] == SCHEDULE_ROW_KIND]
        self.assertTrue(bound and rows and instances - bound)
        self.port.corrupt_sheet("CS1")
        envelope = self.h.columns(drawing_ids=["01/07", "02/07", "03/07"])
        write = envelope["data"]["write"]
        self.assertEqual((write["written"], write["retracted"], write["not_written"]), (0, 0, 0))
        self.assertEqual(self.h.lines(), before)
        (warning,) = [text for text in warned(envelope, "sheet_unreadable：") if text.startswith("sheet_unreadable：03/07")]
        self.assertIn("编译产物损坏", warning)
        self.assertIn("上次成功读取时它上面有柱表，所有柱实例都可能引用它的柱表行", warning)
        self.assertIn(f"可能依赖它的 {len(instances)} 根柱实例、{len(rows)} 条柱表行、", warning)
        self.assertIn("本次未更新", warning)
        self.assertEqual(write["by_sheet"], {"03/07": {"not_refreshed": write["not_refreshed"]}})

        cards = items(self.h.columns(drawing_id="01/07"))
        self.assertTrue({card["fact_ref"] for card in cards} & bound)
        self.assertEqual({tuple(card.get("not_refreshed") or ()) for card in cards}, {("03/07",)})
        self.assertTrue([card for card in cards if card["fact_ref"] in bound and card.get("schedule_rows", "").startswith("03/07")])
        listed = self.h.columns(result_kind="schedule_rows", drawing_id="03/07")
        self.assertEqual(listed["status"], "ok")
        self.assertEqual({card["fact_ref"] for card in items(listed)}, {record["record_id"] for record in rows})
        self.assertEqual({tuple(card["not_refreshed"]) for card in items(listed)}, {("03/07",)})
        self.assertTrue(warned(listed, "not_refreshed："))
        unknown = self.h.columns(mark="KZ-99", drawing_id="01/07")
        self.assertEqual((unknown["status"], unknown["data"]["reason"]), ("empty", "sheet_unreadable"))
        self.assertIn("不能断定没有", unknown["summary"])
        self.assertIn("03/07", unknown["summary"])
        types = self.h.columns(result_kind="types", drawing_id="01/07")
        self.assertTrue(warned(types, "types_partial：柱类型由本次读到的柱表行汇总，03/07 读取失败"))

        self.port.corrupt.discard("CS1")
        self.port.generations["CS1"] += 1
        again = self.h.columns(drawing_ids=["01/07", "02/07", "03/07"])
        self.assertEqual((again["data"]["write"]["written"], again["data"]["write"]["retracted"]), (1, 0))
        self.assertNotIn("not_refreshed", again["data"]["write"])
        self.assertFalse(warned(self.h.columns(result_kind="types", drawing_id="01/07"), "types_partial："))

    def test_a_new_fact_that_depends_on_an_unreadable_sheet_is_neither_written_nor_shown(self) -> None:
        self.port.corrupt_sheet("CS1")
        envelope = self.h.columns(limit=40, drawing_id="01/07")
        write = envelope["data"]["write"]
        self.assertGreater(write["not_written"], 0)
        self.assertEqual((write["not_refreshed"], write["retracted"]), (0, 0))
        self.assertEqual(write["by_sheet"], {"03/07": {"not_written": write["not_written"]}})
        self.assertFalse([record for record in self.h.latest().values() if record["fact_kind"] == COLUMN_INSTANCE_KIND])
        self.assertEqual((envelope["status"], envelope["data"]["reason"]), ("empty", "sheet_unreadable"))
        self.assertIn("不能断定没有", envelope["summary"])
        self.assertIn("可能依赖读取失败的 03/07，Ground 里还没有，本次不写入、不列出", envelope["summary"])
        self.assertEqual((envelope["data"]["counts"]["outlines"], envelope["data"]["counts"]["not_written"]), (0, 5))
        self.assertEqual(envelope["data"]["coverage"], {})
        (warning,) = warned(envelope, "sheet_unreadable：03/07")
        self.assertIn("图名「框架柱配筋表1」是柱表图，所有柱实例都可能引用它的柱表行", warning)
        self.assertIn("可能依赖它的 5 根柱实例、1 条柱覆盖记录，Ground 里还没有，本次不写入、不列出（计入 write.not_written）", warning)
        both = self.h.columns(limit=40, drawing_ids=["01/07", "02/07"])
        self.assertEqual(both["data"]["write"]["not_written"], 10 + 2)
        self.assertEqual([group["reason"] for group in both["data"]["groups"]], ["sheet_unreadable"] * 2)
        self.assertNotIn("不依赖", warning)

    def test_a_sheet_whose_entities_file_is_missing_is_unreadable_not_deleted(self) -> None:
        self.h.columns()
        bare = {record["stable_key"] for record in self.h.latest().values() if record["scope"].get("drawing_ref") == "drawing:CP2"}
        self.assertTrue(bare)
        self.port.lose_entities("CP2")
        envelope = self.h.columns(drawing_ids=["01/07", "02/07"])
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        (warning,) = [text for text in warned(envelope, "sheet_unreadable：") if text.startswith("sheet_unreadable：02/07")]
        self.assertIn("实体文件或整个图目录不在磁盘上", warning)
        self.assertEqual({self.h.latest()[key]["revision"] for key in bare}, {1})
        listed = self.h.columns(drawing_id="02/07")
        self.assertEqual(listed["status"], "ok")
        self.assertTrue(items(listed))
        self.assertEqual({tuple(card["not_refreshed"]) for card in items(listed)}, {("02/07",)})

    def test_a_deleted_drawing_retracts_its_facts(self) -> None:
        self.h.columns()
        bare = {record["stable_key"] for record in self.h.latest().values() if record["scope"].get("drawing_ref") == "drawing:CP2"}
        self.port.forget("CP2")
        envelope = self.h.columns()
        self.assertEqual(envelope["data"]["drawing_ids"], ["CP1", "CS1"])
        self.assertFalse([text for text in warned(envelope, "sheet_unreadable：") if "02/07" in text])
        self.assertEqual({self.h.latest()[key]["value"].get("publication_status") for key in bare}, {"withdrawn"})
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        self.assertFalse(warned(envelope, "retracted："))
        gone = self.h.columns(drawing_id="02/07")
        self.assertEqual((gone["status"], gone["error"]["details"]["reason"]), ("error", "unknown_drawing"))

    def test_a_drawing_gone_while_the_catalogue_cannot_be_read_keeps_its_facts(self) -> None:
        self.h.columns()
        bare = {record["stable_key"] for record in self.h.latest().values() if record["scope"].get("drawing_ref") == "drawing:CP2"}
        before = self.h.lines()
        self.port.forget("CP2")
        listed = self.port.drawing_info

        def catalogue(drawing_id):
            if drawing_id == "CP2":
                raise OSError("documents/sheet_contexts.jsonl cannot be read")
            return listed(drawing_id)

        self.port.drawing_info = catalogue
        envelope = self.h.columns(drawing_ids=["01/07", "02/07"])
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        self.assertEqual(self.h.lines(), before)
        (warning,) = warned(envelope, "sheet_unreadable：02/07")
        self.assertIn("图目录清单读取出错，不能断定这张图已删除", warning)
        self.assertEqual({tuple(card["not_refreshed"]) for card in items(self.h.columns(drawing_id="02/07"))}, {("02/07",)})
        self.assertEqual({self.h.latest()[key]["revision"] for key in bare}, {1})

    def test_a_drawing_only_its_sheet_index_still_knows_keeps_its_facts(self) -> None:
        self.h.columns()
        before = self.h.lines()
        self.port.lose_entities("CP2")
        listed = self.port.drawing_info
        self.port.drawing_info = lambda drawing_id: None if drawing_id == "CP2" else listed(drawing_id)
        envelope = self.h.columns(drawing_ids=["01/07", "02/07"])
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        self.assertEqual(self.h.lines(), before)
        (warning,) = warned(envelope, "sheet_unreadable：02/07")
        self.assertIn("图目录清单里查不到这张图，但它的图索引还在", warning)

    def test_an_unreadable_sheet_without_title_or_reading_may_hold_schedule_rows_and_marked_slabs(self) -> None:
        notes, _ = notes_sheet()
        self.port.sheets["XX1"] = (notes.rows, "08/07", "")
        self.port.generations["XX1"] = 1
        self.port.corrupt_sheet("XX1")
        envelope = self.h.columns(drawing_ids=["01/07", "02/07", "03/07", "08/07"])
        write = envelope["data"]["write"]
        self.assertEqual(write["by_sheet"], {"08/07": {"not_written": write["not_written"]}})
        self.assertEqual(self.h.of_kind(COLUMN_INSTANCE_KIND), [])
        (warning,) = warned(envelope, "sheet_unreadable：08/07")
        self.assertIn("读不到它的图名，Ground 里也没有它上次的读取记录，只能按可能有柱表处理", warning)
        slabs = self.h.slabs(result_kind="instances", drawing_id="05/07")
        self.assertEqual(self.h.of_kind(SLAB_INSTANCE_KIND), [])
        self.assertEqual((slabs["status"], slabs["data"]["reason"]), ("empty", "sheet_unreadable"))
        self.assertIn("只能按可能有编号板处理", warned(slabs, "sheet_unreadable：08/07")[0])

    def test_an_unreadable_sheet_nothing_may_depend_on_holds_nothing_back(self) -> None:
        self.port.corrupt_sheet("NT1")
        for envelope in (
            self.h.columns(drawing_ids=["01/07", "02/07", "03/07", "07/07"]),
            self.h.slabs(drawing_ids=["04/07", "05/07", "06/07", "07/07"]),
        ):
            write = envelope["data"]["write"]
            self.assertEqual((write["not_written"], write["not_refreshed"]), (0, 0))
            self.assertNotIn("by_sheet", write)
            (warning,) = warned(envelope, "sheet_unreadable：07/07")
            self.assertIn("图上的内容本次读不到，不能断定没有", warning)
            self.assertIn("按 Ground 里上次的读取记录和图名推断它上面没有", warning)
            self.assertIn("本次读到的事实和 Ground 里本工具的事实都不依赖它", warning)
        self.assertEqual(len(self.h.of_kind(COLUMN_INSTANCE_KIND)), 10)
        self.assertEqual(len(self.h.of_kind(SLAB_INSTANCE_KIND)), 1)

    def test_another_producers_facts_are_left_alone(self) -> None:
        spec = dataclasses.replace(column_extractor_spec(), capability_id="extract.column_schedule_table")
        writer = CapabilityGroundWriter(self.h.store, spec)
        context = SimpleNamespace(action=SimpleNamespace(action_id="action:other"), session_ref="session:other")
        batch = writer.fact_batch(context=context)
        foreign = stable_id("ground.schedule-row", PROJECT, "CS1", "KZ-77", "1.000-2.000")
        batch.add(
            stable_key=foreign, scope=RecordScope(project_ref=PROJECT, drawing_ref="drawing:CS1", discipline="structure"),
            fact_kind=SCHEDULE_ROW_KIND, value={"mark": "KZ-77"}, source_revision_hash="0" * 64,
            input_refs=(), evidence_refs=(), coordinate_system_ref="wcs", unit=None,
        )
        batch.commit()
        envelope = self.h.columns()
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        self.assertEqual(self.h.latest()[foreign]["revision"], 1)


# --------------------------------------------------------------------------- columns: filters and pages


class ColumnQueryTests(SyntheticCase):
    def test_default_lists_every_instance_with_its_evidence(self) -> None:
        envelope = self.h.columns(drawing_ids=["01/07", "02/07"])
        cards = items(envelope)
        self.assertEqual(envelope["data"]["result_kind"], "instances")
        self.assertEqual(len(cards), 10)
        self.assertEqual(envelope["counts"]["total"], 10)
        first = next(card for card in cards if card["outline_handle"] == self.made["plan"]["c1"])
        self.assertEqual((first["drawing"], first["mark"], first["mark_handle"]), ("01/07", "KZ-1", self.made["plan"]["kz1"]))
        self.assertEqual((first["grid"], first["section_mm"], first["schedule"]), ("1/A", "700x700", "agree"))
        self.assertEqual(first["offset_mm"], [0.0, 0.0])
        self.assertIn("03/07:" + self.made["schedule"]["a1_detail"], first["schedule_rows"])
        self.assertEqual(envelope["refs"]["facts"][: len(cards)], [card["fact_ref"] for card in cards])
        self.assertEqual(envelope["emitted_fact_refs"][: len(cards)], [card["fact_ref"] for card in cards])
        self.assertNotIn("emitted_fact_refs", envelope["data"])
        self.assertEqual([group["drawing"] for group in envelope["data"]["groups"]], ["01/07", "02/07"])
        self.assertEqual([group["returned"] for group in envelope["data"]["groups"]], [5, 5])
        Draft202012Validator(COLUMN_SLAB_OUTPUT_SCHEMA).validate(envelope)

    def test_drawing_by_formal_number_internal_id_or_ref(self) -> None:
        by_number = self.h.columns(drawing_id="01/07")
        self.assertEqual(len(items(by_number)), 5)
        self.assertEqual({card["drawing"] for card in items(by_number)}, {"01/07"})
        self.assertEqual(items(self.h.columns(drawing_id="CP1")), items(by_number))
        self.assertEqual(items(self.h.columns(drawing_id="drawing:CP1")), items(by_number))
        self.assertEqual(by_number["data"]["drawings"], {"01/07": {"drawing_id": "CP1", "title": PLAN_TITLE}})

    def test_mark_matches_exactly_by_normalised_key(self) -> None:
        kz1 = items(self.h.columns(mark="KZ-1"))
        self.assertEqual(len(kz1), 4)
        self.assertEqual({card["mark"] for card in kz1}, {"KZ-1"})
        for spelling in ("kz-1", "KZ1", "KZ 1"):
            self.assertEqual(items(self.h.columns(mark=spelling)), kz1, spelling)
        kz10 = items(self.h.columns(mark="KZ-10"))
        self.assertEqual((len(kz10), {card["mark"] for card in kz10}), (2, {"KZ-10"}))
        missing = self.h.columns(mark="KZ-3", drawing_id="01/07")
        self.assertEqual((missing["status"], missing["data"]["reason"]), ("empty", "no_match"))
        self.assertEqual(self.h.columns(mark="KZ-3")["status"], "empty")

    def test_schedule_rows_and_header_alias(self) -> None:
        rows = self.h.columns(result_kind="schedule_rows")
        self.assertEqual(len(items(rows)), 5)
        self.assertEqual({card["drawing"] for card in items(rows)}, {"03/07"})
        kz1 = items(self.h.columns(result_kind="schedule_rows", mark="KZ-1"))
        self.assertEqual([card["detail_handle"] for card in kz1], [self.made["schedule"]["a1_detail"], self.made["schedule"]["a2_detail"]])
        self.assertEqual([card["elevation"] for card in kz1], ["基础顶面 - (-0.050)", "(-0.050)-7.750"])
        self.assertEqual(kz1[0]["unresolved_levels"], "基础顶面")
        by_header = self.h.columns(result_kind="schedule_rows", mark="LZ-9", drawing_id="03/07")
        (card,) = items(by_header)
        self.assertEqual((card["mark"], card["header_mark"], card["mark_match"]), ("KZ-9", "LZ-9", "header"))
        self.assertTrue(warned(by_header, "mark_header："))

    def test_types(self) -> None:
        types = items(self.h.columns(result_kind="types", mark="KZ-1", drawing_id="01/07"))
        table = [entry for entry in types if entry["source"] == "table"]
        self.assertEqual([entry["elevation"] for entry in table], ["基础顶面 - (-0.050)", "(-0.050)-7.750"])
        for entry in table:
            self.assertEqual(entry["section_mm"], "700x700")
            self.assertTrue(entry["schedule_rows"][0].startswith("ground.schedule-row:"))

    def test_elevation_m(self) -> None:
        upper = self.h.columns(elevation_m=9.0)
        self.assertEqual({card["drawing"] for card in items(upper)}, {"02/07"})
        self.assertTrue(all("elevation_match" not in card for card in items(upper)))
        self.assertEqual(self.h.columns(elevation_m=3.0)["status"], "empty")
        lower = self.h.columns(elevation_m=3.0, drawing_id="01/07")
        self.assertEqual((lower["status"], lower["data"]["reason"], items(lower)), ("empty", "elevation_undetermined", []))
        self.assertIn("不能断定没有", lower["summary"])
        block = lower["data"]["elevation_undetermined"]
        self.assertEqual((block["total"], lower["data"]["counts"]["elevation_undetermined"]), (5, 5))
        self.assertEqual({(entry["drawing"], entry["unresolved_levels"]) for entry in block["items"]}, {("01/07", "基础顶面")})
        self.assertTrue(all(entry["fact_ref"].startswith("ground.column-instance:") for entry in block["items"]))
        self.assertEqual(block["reason"], "标高端点只写了名称、规则未能确定它对应的标高，无法按标高判断是否为 3 m")
        (undetermined,) = warned(lower, "elevation_undetermined：")
        self.assertIn("（基础顶面），规则未能确定名称对应的标高，无法按标高判断是否包含 3 m；", undetermined)
        above = self.h.columns(elevation_m=30.0)
        self.assertEqual(above["status"], "empty")
        rows = self.h.columns(result_kind="schedule_rows", elevation_m=-0.5, drawing_id="03/07")
        a1 = stable_id("ground.schedule-row", PROJECT, "CS1", "KZ-1", "基础顶面 - (-0.050)")
        self.assertNotIn(a1, {card["fact_ref"].split("@")[0] for card in items(rows)})
        self.assertIn(a1, {entry["fact_ref"].split("@")[0] for entry in rows["data"]["elevation_undetermined"]["items"]})

    def test_level(self) -> None:
        named = self.h.columns(level="基础顶面")
        self.assertEqual({card["drawing"] for card in items(named)}, {"01/07"})
        self.assertEqual(len(items(named)), 5)
        self.assertEqual(items(self.h.columns(level=" 基础 顶面")), items(named))
        numeric = self.h.columns(level="标高11.500m")
        self.assertEqual(numeric["status"], "empty")
        self.assertTrue(warned(numeric, "level 只按标高名称端点过滤"))
        misspelt = self.h.columns(level="基础面", drawing_id="01/07")
        self.assertEqual(misspelt["status"], "empty")
        (warning,) = warned(misspelt, "level_unknown：")
        self.assertIn("「基础面」", warning)
        self.assertIn("基础顶面", warning)
        self.assertFalse(warned(self.h.columns(level="基础顶面", drawing_id="01/07"), "level_unknown："))

    def test_size_guard_cuts_pages_and_fact_ref_expansions(self) -> None:
        whole = self.h.columns(limit=5, drawing_id="01/07")
        total = whole["counts"]["total"]
        refs = [card["fact_ref"] for card in items(whole)]
        budget = host_rendered_bytes(self.h.columns(limit=2, drawing_id="01/07")) + 300
        self.assertGreater(host_rendered_bytes(whole), budget)
        with mock.patch.object(tools, "INLINE_BUDGET", budget):
            page = self.h.columns(limit=5, drawing_id="01/07")
        self.assertLessEqual(host_rendered_bytes(page), budget)
        self.assertLess(page["page"]["limit"], 5)
        self.assertEqual((page["status"], page["counts"]["total"]), ("truncated", total))
        self.assertEqual([card["fact_ref"] for card in items(page)], refs[: page["page"]["limit"]])
        self.assertTrue(warned(page, "result_size_fit：limit 5 的这一页"))

        fakes = [f"ground.column-instance:{number:032x}@1" for number in range(FACT_REFS_MAX + 1 - len(refs))]
        requested = refs + fakes
        plain = self.h.columns(fact_refs=requested)
        self.assertEqual((plain["status"], plain["counts"]["total"]), ("truncated", len(requested)))
        self.assertEqual(plain["data"]["unexpanded_refs"], requested[FACT_REFS_MAX:])
        self.assertTrue(warned(plain, f"fact_refs 共 {len(requested)} 个，超过单次上限"))
        budget = host_rendered_bytes(plain) - 1
        with mock.patch.object(tools, "INLINE_BUDGET", budget):
            cut = self.h.columns(fact_refs=requested)
        self.assertLessEqual(host_rendered_bytes(cut), budget)
        self.assertEqual((cut["status"], cut["counts"]["total"], cut["counts"]["truncated"]), ("truncated", len(requested), True))
        self.assertTrue(plain["counts"]["truncated"])
        shown = [card["requested_ref"] if "requested_ref" in card else card["fact_ref"] for card in items(cut)]
        missing = [entry["fact_ref"] for entry in cut["data"].get("missing_refs") or ()]
        unexpanded = cut["data"]["unexpanded_refs"]
        self.assertEqual(shown + missing + unexpanded, requested)
        self.assertGreater(len(unexpanded), 1)
        self.assertTrue(warned(cut, f"fact_refs 共 {len(requested)} 个，超过单次上限"))
        self.assertTrue(warned(cut, "result_size_fit：全部展开会超过"))

    def test_include_geometry(self) -> None:
        plain = items(self.h.columns(drawing_id="01/07"))
        shaped = items(self.h.columns(drawing_id="01/07", include_geometry=True))
        self.assertTrue(all("outline" not in card for card in plain))
        self.assertTrue(all(card["outline"] for card in shaped))
        self.assertEqual([card["fact_ref"] for card in plain], [card["fact_ref"] for card in shaped])

    def test_fact_refs(self) -> None:
        cards = items(self.h.columns())
        wanted = [cards[3]["fact_ref"], cards[0]["fact_ref"]]
        expanded = self.h.columns(fact_refs=wanted, mark="KZ-2", limit=1)
        self.assertEqual([card["fact_ref"] for card in items(expanded)], wanted)
        self.assertEqual({card["fact_kind"] for card in items(expanded)}, {COLUMN_INSTANCE_KIND})
        self.assertEqual(expanded["data"]["result_kind"], "fact_refs")
        self.assertTrue([text for text in expanded["warnings"] if "已忽略" in text])
        rows = items(self.h.columns(result_kind="schedule_rows"))
        mixed = self.h.columns(fact_refs=[rows[0]["fact_ref"], "ground.slab-panel:0000@1", "ground.column-instance:ffff@1"])
        self.assertEqual([card["fact_kind"] for card in items(mixed)], [SCHEDULE_ROW_KIND])
        self.assertEqual(
            [(item["fact_ref"], item["reason"]) for item in mixed["data"]["missing_refs"]],
            [("ground.slab-panel:0000@1", "not_this_tool"), ("ground.column-instance:ffff@1", "not_found")],
        )

    def test_fact_refs_cap(self) -> None:
        cards = items(self.h.columns())
        refs = [card["fact_ref"] for card in cards] + [f"ground.column-instance:{n:04d}@1" for n in range(FACT_REFS_MAX)]
        expanded = self.h.columns(fact_refs=refs)
        self.assertEqual(len(items(expanded)), len(cards))
        self.assertEqual(len(expanded["data"]["missing_refs"]), FACT_REFS_MAX - len(cards))
        cap = [text for text in expanded["warnings"] if f"超过单次上限 {FACT_REFS_MAX}" in text]
        self.assertEqual(len(cap), 1)
        self.assertIn(f"共 {len(refs)} 个", cap[0])

    def test_superseded_ref_expands_to_the_current_revision(self) -> None:
        self.h.columns()
        old = f"{stable_id('ground.column-extraction-coverage', PROJECT, 'CP2')}@1"
        self.port.replace("CP2", list(self.port.sheets["CP2"][0]))
        expanded = self.h.columns(fact_refs=[old])
        (card,) = items(expanded)
        self.assertEqual((card["requested_ref"], card["fact_ref"]), (old, old.replace("@1", "@2")))

    def test_an_older_revision_is_answered_only_where_the_column_still_is(self) -> None:
        self.h.columns()
        plan = self.made["plan"]
        moved, nudged = self.column_key("CP1", plan["c3"]), self.column_key("CP1", plan["c1"])
        partly = self.column_key("CP1", plan["c2"])
        rows = shifted(self.made["plan_rows"].rows, (plan["c3"], plan["kz2"]), 0.0, 50.0)
        rows = shifted(rows, (plan["c2"], plan["kz10"]), 4.0, 0.0)
        self.port.replace("CP1", shifted(rows, (plan["c1"],), 1.0, 0.0))
        self.h.columns()
        latest = self.h.latest()
        self.assertEqual((latest[moved]["revision"], latest[nudged]["revision"], latest[partly]["revision"]), (2, 2, 2))
        before = self.h.fact(f"{moved}@1")["value"]
        requested = [f"{moved}@1", f"{nudged}@1", f"{partly}@1", f"{moved}@2", f"{moved}@3", f"{moved}@0", f"{moved}@x"]
        expanded = self.h.columns(fact_refs=requested)
        self.assertEqual(
            [(card["fact_ref"], card.get("requested_ref")) for card in items(expanded)],
            [(f"{nudged}@2", f"{nudged}@1"), (f"{moved}@2", None)],
        )
        nudged_card, moved_card = items(expanded)
        was = [round(item, 1) for item in self.h.fact(f"{nudged}@1")["value"]["outline"]["bbox"]]
        self.assertEqual((nudged_card["shape_changed"], nudged_card["requested_bbox"]), (True, was))
        self.assertNotEqual(nudged_card["bbox"], was)
        self.assertNotIn("shape_changed", moved_card)
        missing = {entry["fact_ref"]: entry for entry in expanded["data"]["missing_refs"]}
        self.assertEqual(missing[f"{moved}@1"], {
            "fact_ref": f"{moved}@1", "reason": "superseded_moved", "drawing": "01/07", "mark": "KZ-2",
            "grid": before["grid"]["label"], "bbox": [round(item, 1) for item in before["outline"]["bbox"]],
        })
        self.assertEqual((missing[f"{partly}@1"]["reason"], missing[f"{partly}@1"]["overlapping_refs"]), ("superseded_moved", [f"{partly}@2"]))
        self.assertIn(f"{partly}@2", expanded["refs"]["facts"])
        self.assertEqual({missing[ref]["reason"] for ref in requested[4:]}, {"revision_not_found"})
        self.assertTrue(warned(expanded, "superseded_moved：2 个 fact_ref"))
        self.assertTrue([args for args in hint_args(expanded, COLUMN_EXTRACTOR_ID) if args == {"drawing_ids": ["01/07"], "mark": "KZ-2"}])
        bare_key = self.h.columns(fact_refs=[moved])
        (bare,) = items(bare_key)
        self.assertEqual((bare["fact_ref"], bare.get("requested_ref")), (f"{moved}@2", None))
        self.assertFalse([text for text in bare_key["warnings"] if "已有更新的修订" in text])
        with mock.patch.object(tools, "_revision_reader", lambda context, writer: lambda ref: None):
            unverified = self.h.columns(fact_refs=[f"{moved}@1", f"{nudged}@1"])
        self.assertEqual(items(unverified), [])
        self.assertEqual([entry["reason"] for entry in unverified["data"]["missing_refs"]], ["superseded_unverified"] * 2)

    def test_the_fact_refs_cap_warning_names_what_was_expanded(self) -> None:
        cards = items(self.h.columns(limit=5, drawing_id="01/07"))
        refs = [card["fact_ref"] for card in cards] + [f"ground.column-instance:{n:04d}@1" for n in range(FACT_REFS_MAX)]
        budget = host_rendered_bytes(self.h.columns(fact_refs=refs[:2])) + 300
        with mock.patch.object(tools, "INLINE_BUDGET", budget):
            cut = self.h.columns(fact_refs=refs)
        expanded = len(items(cut)) + len(cut["data"]["missing_refs"])
        self.assertLess(expanded, FACT_REFS_MAX)
        self.assertEqual(len(cut["data"]["unexpanded_refs"]), len(refs) - expanded)
        (cap,) = [text for text in cut["warnings"] if "超过单次上限" in text]
        self.assertIn(f"只展开了前 {expanded} 个", cap)
        self.assertIn(f"其余 {len(refs) - expanded} 个", cap)

    def test_paging(self) -> None:
        first = self.h.columns(limit=2, drawing_id="01/07")
        self.assertEqual((first["status"], first["counts"]["returned"], first["counts"]["total"]), ("truncated", 2, 5))
        self.assertEqual(first["page"], {"page": 1, "limit": 2, "next": 2})
        (nxt,) = hint_args(first, COLUMN_EXTRACTOR_ID)
        self.assertEqual((nxt["page"], nxt["limit"], nxt["drawing_ids"]), (2, 2, ["01/07"]))
        pages = [items(first)] + [items(self.h.columns(limit=2, page=page, drawing_id="01/07")) for page in (2, 3)]
        refs = [card["fact_ref"] for page in pages for card in page]
        self.assertEqual(len(refs), 5)
        self.assertEqual(len(set(refs)), 5)
        self.assertEqual(refs, [card["fact_ref"] for card in items(self.h.columns(drawing_id="01/07"))])
        last = self.h.columns(limit=2, page=3, drawing_id="01/07")
        self.assertEqual((last["status"], last["page"]["next"]), ("ok", None))
        beyond = self.h.columns(limit=2, page=9, drawing_id="01/07")
        self.assertEqual((beyond["status"], beyond["data"]["reason"]), ("empty", "page_out_of_range"))
        self.assertEqual(beyond["counts"]["total"], 5)
        grouped = self.h.columns(limit=3)
        self.assertEqual([group["page"] for group in grouped["data"]["groups"][:2]], [{"page": 1, "limit": 3, "next": 2}] * 2)
        self.assertEqual((grouped["status"], grouped["counts"]["returned"], grouped["counts"]["total"]), ("truncated", 6, 10))

    def test_default_limit_and_clamp_warning(self) -> None:
        self.assertEqual(self.h.columns(drawing_id="01/07")["page"]["limit"], PAGE_LIMIT_DEFAULT)
        clamped = self.h.columns(limit=500, drawing_id="01/07")
        self.assertEqual(clamped["page"]["limit"], PAGE_LIMIT_MAX)
        self.assertEqual(len(items(clamped)), 5)
        warning = [text for text in clamped["warnings"] if "500" in text and str(PAGE_LIMIT_MAX) in text]
        self.assertEqual(len(warning), 1, clamped["warnings"])

    def test_invalid_arguments(self) -> None:
        for arguments, field in (
            ({"result_kind": "beams"}, "result_kind"),
            ({"limit": 0}, "limit"),
            ({"page": -1}, "page"),
            ({"elevation_m": "high"}, "elevation_m"),
            ({"fact_refs": "ground.column-instance:x@1"}, "fact_refs"),
            ({"unknown": 1}, "unknown"),
        ):
            with self.subTest(arguments=arguments):
                envelope = self.h.columns(**arguments)
                self.assertEqual((envelope["status"], envelope["error"]["code"]), ("error", "invalid_args"))
                self.assertIn(field, json.dumps(envelope["error"], ensure_ascii=False))
        self.assertEqual(self.h.lines(), [])


# --------------------------------------------------------------------------- columns: failure and uncertain cases


class ColumnFailureTests(SyntheticCase):
    def test_precondition_missing(self) -> None:
        for port in (None, NullSheetEntityPort(), FakeSheetPort({})):
            with self.subTest(port=type(port).__name__):
                executor = make_column_extractor_executor(port)
                envelope = executor({}, self.h.context(COLUMN_EXTRACTOR_ID))
                self.assertEqual((envelope["status"], envelope["error"]["code"]), ("error", "precondition_missing"))
        no_writer = SimpleNamespace(scope=RecordScope(project_ref=PROJECT), writer=None)
        envelope = make_column_extractor_executor(self.port)({}, no_writer)
        self.assertEqual(envelope["error"]["code"], "precondition_missing")
        unnamed = make_column_extractor_executor(self.port)({}, self.h.context(COLUMN_EXTRACTOR_ID))
        self.assertEqual((unnamed["error"]["code"], unnamed["error"]["details"]["reason"]), ("invalid_args", "drawing_ids_missing"))
        self.assertEqual(self.h.lines(), [])
        envelope = make_column_extractor_executor(lambda: self.port)({"drawing_ids": ["01/07"]}, self.h.context(COLUMN_EXTRACTOR_ID))
        self.assertEqual(envelope["status"], "ok")

    def test_unknown_drawing_lists_the_drawing_numbers(self) -> None:
        envelope = self.h.columns(drawing_id="99/99")
        self.assertEqual((envelope["status"], envelope["error"]["code"]), ("error", "invalid_args"))
        details = envelope["error"]["details"]
        self.assertEqual((details["reason"], details["unknown"]), ("unknown_drawing", ["99/99"]))
        self.assertEqual(details["drawings_with_members"], ["01/07", "02/07", "03/07"])
        self.assertEqual(len(details["available_drawings"]), 7)
        self.assertIn("不认识图号「99/99」", envelope["error"]["message"])
        self.assertIn("01/07、02/07、03/07", envelope["error"]["message"])
        slab = self.h.slabs(drawing_id="99/99")
        self.assertEqual(slab["error"]["details"]["drawings_with_members"], ["04/07", "05/07", "06/07"])

    def test_sheet_without_column_marks(self) -> None:
        for number in ("07/07", "04/07"):
            with self.subTest(drawing=number):
                envelope = self.h.columns(drawing_id=number)
                self.assertEqual((envelope["status"], envelope["data"]["reason"]), ("empty", "no_column_marks_on_sheet"))
                self.assertTrue(envelope["summary"])

    def test_schedule_rows_on_a_plan_sheet(self) -> None:
        envelope = self.h.columns(drawing_id="01/07", result_kind="schedule_rows")
        self.assertEqual((envelope["status"], envelope["data"]["reason"]), ("empty", "no_schedule_rows_on_sheet"))

    def test_unit_unresolved_gives_no_millimetres(self) -> None:
        envelope = self.h.columns(drawing_id="02/07")
        cards = items(envelope)
        self.assertEqual(len(cards), 5)
        for card in cards:
            self.assertNotIn("section_mm", card)
            self.assertNotIn("offset_mm", card)
            self.assertEqual(card["section_status"], "unit_unresolved")
            self.assertEqual(card["schedule"], "no_schedule")
        self.assertTrue(warned(envelope, "unit_unresolved"))
        fact = self.h.latest()[self.column_key("CP2", self.made["bare"]["c1"])]["value"]
        self.assertIsNone(fact["section_mm"]["b"])
        self.assertIsNone(fact["section_mm"]["h"])
        self.assertEqual(fact["unit_factor"]["status"], "unit_unresolved")

    def test_a_located_column_without_a_unit_has_no_millimetre_offset(self) -> None:
        rows, made = column_plan(BARE_TITLE, scale=None, axes=True)
        harness = Harness(FakeSheetPort({"CPX": (rows.rows, "01/01", BARE_TITLE)}))
        self.addCleanup(harness.close)
        cards = items(harness.columns())
        self.assertEqual(len(cards), 5)
        self.assertEqual({card["section_status"] for card in cards}, {"unit_unresolved"})
        self.assertTrue(all(card.get("grid") for card in cards))
        self.assertEqual([card for card in cards if "offset_mm" in card], [])
        value = harness.latest()[self.column_key("CPX", made["c1"])]["value"]
        self.assertEqual(value["unit_factor"]["status"], "unit_unresolved")
        self.assertTrue(value["grid"]["label"])
        self.assertIsNone(value["grid"]["offset_mm"])

    def test_no_grid(self) -> None:
        envelope = self.h.columns(drawing_id="02/07")
        self.assertTrue(all("grid" not in card for card in items(envelope)))
        self.assertTrue(warned(envelope, "grid_unresolved"))
        fact = self.h.latest()[self.column_key("CP2", self.made["bare"]["c1"])]["value"]
        self.assertIsNone(fact["grid"])

    def test_alias_conflict_keeps_both_sides(self) -> None:
        envelope = self.h.columns(mark="LZ-9", drawing_id="01/07")
        (card,) = items(envelope)
        self.assertEqual((card["schedule"], card["alias_conflict"]), ("mark_alias_conflict", ["平面 LZ-9 / 柱表 KZ-9"]))
        (conflict,) = envelope["data"]["conflicts"]
        self.assertEqual(conflict["kind"], "mark_alias_conflict")
        self.assertEqual((conflict["plan"]["mark"], conflict["plan"]["drawings"]), ("LZ-9", ["01/07"]))
        self.assertEqual((conflict["schedule"]["mark"], conflict["schedule"]["header_mark"]), ("KZ-9", "LZ-9"))
        self.assertEqual(conflict["schedule"]["detail_handle"], self.made["schedule"]["d1_detail"])
        self.assertTrue(conflict["schedule"]["row_ref"].startswith("ground.schedule-row:"))
        self.assertTrue(warned(envelope, "mark_alias_conflict："))
        by_schedule_side = self.h.columns(mark="KZ-9", result_kind="schedule_rows", drawing_id="03/07")
        self.assertEqual(by_schedule_side["data"]["conflicts"], envelope["data"]["conflicts"])

    def test_named_levels_stay_unresolved_without_assist(self) -> None:
        envelope = self.h.columns(drawing_id="01/07")
        self.assertEqual({card["unresolved_levels"] for card in items(envelope)}, {"基础顶面"})
        self.assertTrue(warned(envelope, "named_level_unresolved"))
        self.assertEqual(envelope["data"]["assist"]["status"], "disabled")
        self.assertEqual(hint_args(envelope, ASSIST_TOOL), [])
        fact = self.h.latest()[self.column_key("CP1", self.made["plan"]["c1"])]["value"]
        self.assertEqual(fact["elevation_range"]["lower"], {"name": "基础顶面", "value_m": None, "raw": "基础顶面"})

    def test_coverage(self) -> None:
        envelope = self.h.columns(drawing_ids=["01/07", "02/07", "03/07"])
        coverage = [group["coverage"] for group in envelope["data"]["groups"]]
        self.assertEqual([set(block) for block in coverage], [{"01/07"}, {"02/07"}, {"03/07"}])
        self.assertEqual(coverage[0]["01/07"]["status"], "partial")
        latest = self.h.latest()
        record = latest[stable_id("ground.column-extraction-coverage", PROJECT, "CP2")]
        self.assertEqual(record["fact_kind"], COLUMN_COVERAGE_KIND)


# --------------------------------------------------------------------------- slabs


def box_of(records: list[dict], handles) -> list[float]:
    """Union bbox of the presenter-view rows with ``handles``."""

    boxes = [row["bbox"] for row in records if row["handle"] in set(handles)]
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


class SlabWriteTests(SyntheticCase):
    FIELD = staticmethod(lambda: stable_id("ground.slab-field", PROJECT, "SP1", "primary"))
    BPB01 = staticmethod(lambda: stable_id("ground.slab-instance", PROJECT, "BPB01"))

    def test_first_call_writes_every_fact_under_a_stable_key(self) -> None:
        envelope = self.h.slabs()
        self.assertEqual(envelope["status"], "ok", envelope)
        self.assertEqual(envelope["data"]["write"], {"written": 10, "reused": 0, "retracted": 0})
        kinds = Counter(record["fact_kind"] for record in self.h.records())
        self.assertEqual(kinds, Counter({
            SLAB_FIELD_KIND: 1, SLAB_PANEL_KIND: 3, SLAB_INSTANCE_KIND: 1, SLAB_COVERAGE_KIND: 3, CROSS_SHEET_VALUE_KIND: 2,
        }))
        latest = self.h.latest()
        self.assertIn(self.FIELD(), latest)
        self.assertIn(self.BPB01(), latest)
        for record in self.h.of_kind(SLAB_PANEL_KIND):
            value = record["value"]
            key = stable_id("ground.slab-panel", PROJECT, "SP1", "primary", value["panel_key"])
            self.assertEqual(record["stable_key"], key)
            self.assertEqual(record["input_refs"], [f"{self.FIELD()}@1"])
        for drawing_id in ("SP1", "FD1", "FD2"):
            self.assertIn(stable_id("ground.slab-extraction-coverage", PROJECT, drawing_id), latest)
        self.assertEqual({record["producer"] for record in latest.values()}, {SLAB_EXTRACTOR_ID})

    def test_second_call_adds_no_revisions(self) -> None:
        self.h.slabs()
        before = self.h.lines()
        again = self.h.slabs(result_kind="instances")
        self.assertEqual(again["data"]["write"], {"written": 0, "reused": 10, "retracted": 0})
        self.assertEqual(self.h.lines(), before)

    def test_a_marked_slab_that_disappears_is_retracted(self) -> None:
        self.h.slabs()
        raft_one = self.made["raft_one"]
        self.port.replace("FD1", self.made["raft_one_rows"].without(raft_one["mark"], raft_one["leader"], raft_one["bottom"]))
        envelope = self.h.slabs(result_kind="instances", drawing_id="05/07")
        self.assertEqual(envelope["data"]["write"]["retracted"], 3)
        self.assertEqual((envelope["status"], envelope["data"]["reason"]), ("empty", "no_slab_definition_on_sheet"))
        gone = self.h.latest()[self.BPB01()]
        self.assertEqual((gone["revision"], gone["value"]["publication_status"]), (2, "withdrawn"))
        values = self.h.of_kind(CROSS_SHEET_VALUE_KIND)
        self.assertEqual([(record["revision"], record["value"]["publication_status"]) for record in values], [(2, "withdrawn")] * 2)
        self.assertEqual(self.h.latest()[self.FIELD()]["revision"], 1)
        before = self.h.lines()
        self.assertEqual(self.h.slabs()["data"]["write"]["retracted"], 0)
        self.assertEqual(self.h.lines(), before)

    def test_changed_panel_values_get_a_new_revision(self) -> None:
        self.h.slabs()
        slab = self.made["slab"]
        self.port.replace("SP1", self.made["slab_rows"].without(slab["h150"]))
        envelope = self.h.slabs(result_kind="panels", drawing_id="04/07")
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        panels = {record["value"]["grid_bay"]["x"][0]: record for record in self.h.of_kind(SLAB_PANEL_KIND)}
        self.assertEqual(panels["3"]["revision"], 2)
        value = panels["3"]["value"]
        self.assertEqual((value["classification"]["value"], value["thickness_mm"]["value"]), ("unresolved", None))
        card = next(card for card in items(envelope) if card["bay"] == "3~4/A~B")
        self.assertEqual(card["classification"], "unresolved")
        self.assertTrue(card.get("reason"))
        self.assertTrue(warned(envelope, "unresolved_panel"))

    def test_a_corrupt_raft_sheet_keeps_its_marked_slab(self) -> None:
        self.h.slabs()
        before = self.h.lines()
        bpb01 = self.h.latest()[self.BPB01()]
        self.port.corrupt_sheet("FD1")
        envelope = self.h.slabs(result_kind="instances", mark="BPB01", drawing_id="05/07")
        write = envelope["data"]["write"]
        self.assertEqual((write["written"], write["retracted"]), (0, 0))
        self.assertEqual(self.h.lines(), before)
        (card,) = items(envelope)
        self.assertEqual((card["fact_ref"], card["mark"], card["not_refreshed"]), (bpb01["record_id"], "BPB01", ["05/07"]))
        (warning,) = [text for text in warned(envelope, "sheet_unreadable：") if text.startswith("sheet_unreadable：05/07")]
        self.assertIn("编译产物损坏", warning)
        self.assertIn("1 块标注板", warning)
        self.assertTrue(warned(envelope, "not_refreshed："))
        on_second = items(self.h.slabs(result_kind="instances", drawing_id="06/07"))
        self.assertEqual([(item["mark"], item["not_refreshed"]) for item in on_second], [("BPB01", ["05/07"])])
        unknown = self.h.slabs(result_kind="instances", mark="BPB02", drawing_id="05/07")
        self.assertEqual((unknown["status"], unknown["data"]["reason"]), ("empty", "sheet_unreadable"))
        self.assertIn("不能断定没有", unknown["summary"])
        self.assertEqual(items(self.h.slabs(drawing_id="04/07"))[0].get("not_refreshed"), None)

    def test_a_corrupt_raft_rebar_sheet_keeps_bpb01_at_its_revision(self) -> None:
        self.h.slabs()
        before = self.h.lines()
        bpb01 = self.h.latest()[self.BPB01()]
        self.port.corrupt_sheet("FD2")
        envelope = self.h.slabs(result_kind="instances", mark="BPB01")
        self.assertEqual(self.h.lines(), before)
        (card,) = items(envelope)
        self.assertEqual((card["fact_ref"], card["not_refreshed"]), (bpb01["record_id"], ["06/07"]))
        (warning,) = warned(envelope, "sheet_unreadable：06/07")
        self.assertIn("上次成功读取时它上面有编号板、编号板的出现位置或基础平面，所有编号板都可能出现在它上面", warning)

    def test_a_corrupt_raft_rebar_sheet_on_an_empty_ground_writes_no_marked_slab_until_it_reads(self) -> None:
        self.port.corrupt_sheet("FD2")
        envelope = self.h.slabs(result_kind="instances", drawing_id="05/07")
        self.assertEqual(self.h.of_kind(SLAB_INSTANCE_KIND), [])
        write = envelope["data"]["write"]
        self.assertEqual(write["by_sheet"], {"06/07": {"not_written": write["not_written"]}})
        self.assertEqual(envelope["status"], "empty")
        self.assertIn("05/07 上另有 1 块标注板可能依赖读取失败的 06/07，Ground 里还没有，本次不写入、不列出", envelope["summary"])
        (warning,) = warned(envelope, "sheet_unreadable：06/07")
        self.assertIn("图名「筏板配筋图」是基础或筏板类图，所有编号板都可能出现在它上面", warning)
        self.assertIn("可能依赖它的 1 块标注板", warning)
        self.port.corrupt.discard("FD2")
        self.port.generations["FD2"] += 1
        self.assertEqual(self.h.slabs(result_kind="instances", drawing_id="05/07")["counts"]["total"], 1)
        self.assertEqual(ground_state(self.h), self.never_broken("FD2"))

    def test_a_corrupt_raft_sheet_on_an_empty_ground_writes_no_coverage_of_the_other_raft_sheet(self) -> None:
        self.port.corrupt_sheet("FD1")
        envelope = self.h.slabs(result_kind="fields", drawing_id="06/07")
        self.assertNotIn(stable_id("ground.slab-extraction-coverage", PROJECT, "FD2"), self.h.latest())
        self.assertEqual(envelope["data"]["write"]["by_sheet"], {"05/07": {"not_written": 1}})
        (warning,) = warned(envelope, "sheet_unreadable：05/07")
        self.assertIn("图名「基础平面布置图」是基础或筏板类图，所有编号板都可能出现在它上面", warning)
        self.assertNotIn("不依赖它", warning)
        self.assertNotIn("没有板的说明，也没有板号", envelope["summary"])
        self.port.corrupt.discard("FD1")
        self.port.generations["FD1"] += 1
        self.h.slabs()
        self.assertEqual(ground_state(self.h), self.never_broken("FD1"))

    def test_a_sole_raft_sheet_that_cannot_be_read_is_named_though_nothing_read_depends_on_it(self) -> None:
        rows, _ = slab_plan()
        raft_rows, _ = raft("基础平面布置图", notes=RAFT_NOTES)
        port = FakeSheetPort({"SP2": (rows.rows, "01/02", SLAB_TITLE), "FD9": (raft_rows.rows, "02/02", "基础平面布置图")})
        port.corrupt_sheet("FD9")
        harness = Harness(port)
        self.addCleanup(harness.close)
        envelope = harness.slabs()
        self.assertEqual((envelope["data"]["write"]["not_written"], envelope["data"]["write"]["not_refreshed"]), (0, 0))
        (warning,) = warned(envelope, "sheet_unreadable：02/02")
        self.assertIn("图名「基础平面布置图」是基础或筏板类图，所有编号板都可能出现在它上面", warning)
        self.assertIn("本次读到的事实都不依赖它，但它上面可能有的编号板本次读不到，不能断定没有", warning)
        self.assertNotIn("推断", warning)

    def never_broken(self, drawing_id: str) -> dict:
        """Ground of the same project read once at ``drawing_id``'s current generation, never broken."""

        port, _ = synthetic_project()
        port.generations[drawing_id] = self.port.generations[drawing_id]
        clean = Harness(port)
        self.addCleanup(clean.close)
        clean.slabs()
        return ground_state(clean)

    def test_a_marked_slab_gone_from_its_sheets_stays_while_a_foundation_sheet_is_unreadable(self) -> None:
        self.h.slabs()
        bpb01 = self.h.latest()[self.BPB01()]
        raft_one = self.made["raft_one"]
        self.port.replace("FD1", self.made["raft_one_rows"].without(raft_one["mark"], raft_one["leader"], raft_one["bottom"]))
        notes, _ = notes_sheet()
        self.port.sheets["FD3"] = (notes.rows, "08/07", "承台平面布置图")
        self.port.generations["FD3"] = 1
        self.port.corrupt_sheet("FD3")
        envelope = self.h.slabs(result_kind="instances", drawing_id="05/07")
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        (card,) = items(envelope)
        self.assertEqual((card["fact_ref"], card["not_refreshed"]), (bpb01["record_id"], ["08/07"]))
        self.assertIn("图名「承台平面布置图」是基础或筏板类图，所有编号板都可能出现在它上面", warned(envelope, "sheet_unreadable：08/07")[0])

    def test_a_sheet_last_read_with_a_foundation_plan_may_hold_marked_slabs_whatever_its_catalogue_title(self) -> None:
        unmarked, _ = raft("基础平面布置图", mark=False, notes=RAFT_NOTES)
        self.port.sheets["FD1"] = (unmarked.rows, "05/07", "地下室结构平面图")
        self.port.generations["FD1"] += 1
        self.h.slabs()
        coverage = self.h.latest()[stable_id("ground.slab-extraction-coverage", PROJECT, "FD1")]["value"]
        self.assertEqual((coverage["marked_slabs"], coverage["occurrences_of"]), ([], []))
        self.assertEqual([view["view_type"] for view in coverage["other_views"]], ["foundation_plan"])
        self.port.corrupt_sheet("FD1")
        envelope = self.h.slabs(drawing_ids=["04/07", "05/07", "06/07"])
        (warning,) = warned(envelope, "sheet_unreadable：05/07")
        self.assertIn("上次成功读取时它上面有编号板、编号板的出现位置或基础平面，所有编号板都可能出现在它上面", warning)
        self.assertEqual(envelope["data"]["write"]["by_sheet"], {"05/07": {"not_refreshed": 2}})

    def test_a_marked_slab_ref_whose_key_moved_to_another_drawing_is_refused(self) -> None:
        self.h.slabs()
        raft_one, _ = raft("基础平面布置图", mark=False, notes=RAFT_NOTES)
        raft_two, _ = raft("筏板配筋图", notes=("1.筏板抗渗等级P8",))
        self.port.replace("FD1", raft_one.rows)
        self.port.replace("FD2", raft_two.rows)
        self.h.slabs()
        latest = self.h.latest()[self.BPB01()]
        self.assertEqual((latest["revision"], latest["value"]["drawing_id"]), (2, "FD2"))
        expanded = self.h.slabs(fact_refs=[f"{self.BPB01()}@1", f"{self.BPB01()}@2"])
        self.assertEqual([card["fact_ref"] for card in items(expanded)], [f"{self.BPB01()}@2"])
        self.assertEqual(expanded["data"]["missing_refs"], [{
            "fact_ref": f"{self.BPB01()}@1", "reason": "superseded_moved", "drawing": "05/07", "mark": "BPB01",
            "overlapping_refs": [f"{self.BPB01()}@2"],
        }])
        self.assertTrue([args for args in hint_args(expanded, SLAB_EXTRACTOR_ID) if args == {"drawing_ids": ["05/07"], "mark": "BPB01"}])

    def test_a_new_sheet_fingerprint_gives_members_no_revision(self) -> None:
        self.h.slabs()
        self.port.generations["SP1"] += 1
        envelope = self.h.slabs()
        self.assertEqual(envelope["data"]["write"], {"written": 1, "reused": 9, "retracted": 0})
        revised = [record["fact_kind"] for record in self.h.latest().values() if record["revision"] > 1]
        self.assertEqual(revised, [SLAB_COVERAGE_KIND])

    def test_panels_stay_when_the_unit_can_no_longer_be_proven(self) -> None:
        rows, _ = slab_plan()
        bare, _ = slab_plan(scale=None, dimensions=False)
        port = FakeSheetPort({"SP2": (rows.rows, "01/01", SLAB_TITLE)})
        harness = Harness(port)
        self.addCleanup(harness.close)
        harness.slabs()
        panels = {record["record_id"] for record in harness.of_kind(SLAB_PANEL_KIND)}
        self.assertEqual(len(panels), 3)
        port.replace("SP2", bare.rows)
        envelope = harness.slabs(result_kind="panels")
        write = envelope["data"]["write"]
        self.assertEqual((write["retracted"], write["not_refreshed"], write["unit_unresolved_kept"]), (0, 3, 3))
        self.assertEqual({record["record_id"] for record in harness.of_kind(SLAB_PANEL_KIND)}, panels)
        self.assertEqual({card["fact_ref"] for card in items(envelope)}, panels)
        self.assertEqual({(tuple(card["not_refreshed"]), card["not_refreshed_reason"]) for card in items(envelope)}, {(("01/01",), "unit_unresolved")})
        (kept,) = warned(envelope, "unit_unresolved_kept：")
        self.assertIn("01/01 的 3 个区格", kept)
        self.assertFalse(warned(envelope, "not_refreshed：本页"))
        port.replace("SP2", rows.rows)
        back = harness.slabs(result_kind="panels")
        self.assertEqual((back["data"]["write"]["retracted"], back["data"]["write"]["reused"]), (0, 3))
        self.assertEqual({record["record_id"] for record in harness.of_kind(SLAB_PANEL_KIND)}, panels)
        self.assertFalse(warned(back, "unit_unresolved_kept"))
        self.assertFalse([card for card in items(back) if card.get("not_refreshed")])


class SlabQueryTests(SyntheticCase):
    def test_fields(self) -> None:
        envelope = self.h.slabs(drawing_id="04/07")
        self.assertEqual(envelope["data"]["result_kind"], "fields")
        (card,) = items(envelope)
        self.assertEqual((card["drawing"], card["default_thickness_mm"], card["default_top_elevation_m"]), ("04/07", 140.0, 7.75))
        self.assertEqual(card["note_handle"], self.made["slab"]["notes"][1])
        self.assertEqual(card["panel_counts"], {"slab": 2, "void": 1, "unresolved": 0, "total": 3})
        (exception,) = card["exceptions"]
        self.assertEqual((exception["value"], exception["binding"]), (7.7, "axis_range_located"))
        self.assertEqual(card["unparsed_clauses"], ["卫生间降板标高比楼面低0.050"])
        self.assertTrue(warned(envelope, "unparsed_clause"))
        self.assertEqual(items(self.h.slabs(drawing_id="SP1")), items(self.h.slabs(drawing_id="04/07")))
        Draft202012Validator(COLUMN_SLAB_OUTPUT_SCHEMA).validate(envelope)

    def test_panels_and_classification(self) -> None:
        panels = items(self.h.slabs(result_kind="panels"))
        self.assertEqual([card["bay"] for card in panels], ["1~2/A~B", "2~3/A~B", "3~4/A~B"])
        self.assertEqual([card["classification"] for card in panels], ["slab", "void", "slab"])
        first, opening, local = panels
        self.assertEqual((first["thickness_mm"], first["top_elevation_m"]), (140.0, 7.75))
        self.assertNotIn("thickness_basis", first)
        self.assertEqual((local["thickness_mm"], local["thickness_basis"]), (150.0, "local_text"))
        self.assertEqual((local["top_elevation_m"], local["top_basis"]), (7.7, "sheet_note_exception"))
        self.assertNotIn("thickness_mm", opening)
        self.assertEqual(self.h.slabs(result_kind="panels", drawing_id="04/07")["data"]["card_defaults"], tools.PANEL_CARD_DEFAULTS)
        voids = items(self.h.slabs(result_kind="panels", classification="void"))
        self.assertEqual([card["bay"] for card in voids], ["2~3/A~B"])
        none = self.h.slabs(result_kind="panels", classification="unresolved", drawing_id="04/07")
        self.assertEqual((none["status"], none["data"]["reason"]), ("empty", "no_match"))
        ignored = self.h.slabs(classification="void")
        self.assertTrue([text for text in ignored["warnings"] if text.startswith("classification 只用于")])

    def test_elevation_m(self) -> None:
        lower = items(self.h.slabs(result_kind="panels", elevation_m=7.7))
        self.assertEqual(
            {card["bay"]: card.get("elevation_match") for card in lower},
            {"3~4/A~B": None, "1~2/A~B": "pending_exception"},
        )
        default = items(self.h.slabs(result_kind="panels", elevation_m=7.75))
        self.assertEqual({card["bay"]: card.get("elevation_match") for card in default}, {"1~2/A~B": None, "3~4/A~B": "pending_exception"})
        fields = items(self.h.slabs(elevation_m=7.7))
        self.assertEqual([card["drawing"] for card in fields], ["04/07"])
        self.assertEqual(self.h.slabs(elevation_m=12.0)["status"], "empty")
        rafts = items(self.h.slabs(result_kind="instances", elevation_m=-2.5, drawing_id="05/07"))
        self.assertEqual([card["mark"] for card in rafts], ["BPB01"])
        self.assertEqual(self.h.slabs(result_kind="instances", elevation_m=5.0)["status"], "empty")

    def test_instances_mark_and_occurrences(self) -> None:
        envelope = self.h.slabs(result_kind="instances", drawing_id="05/07")
        (card,) = items(envelope)
        self.assertEqual((card["mark"], card["drawing"]), ("BPB01", "05/07"))
        first, second = (occurrence(text) for text in card["occurrences"])
        self.assertEqual((first[:2], second[:2]), (("05/07", "mark_leader"), ("06/07", "same_axis_relative_outline")))
        self.assertEqual(set(first[2]), set(self.made["raft_one"]["outline"]))
        self.assertEqual(set(second[2]), set(self.made["raft_two"]["outline"]))
        self.assertEqual((card["thickness_mm"], card["bottom_elevation_m"], card["top_elevation_m"], card["concrete"]), (600.0, -3.1, -2.5, "C35"))
        self.assertNotIn("impermeability", card)
        evidence = card["evidence"]
        self.assertIn("板厚 600：BPB01 h=600（另 1 处一致：05/07）", evidence)
        self.assertIn("板面标高 -2.5：由板底标高和板厚推算", evidence)
        (conflict,) = [line for line in evidence if line.startswith("抗渗等级 冲突：")]
        own_side, other_side = conflict.split("：", 1)[1].split("／")
        self.assertTrue(own_side.startswith("P6（") and own_side.endswith("抗渗等级P6）") and "05/07" not in own_side, own_side)
        self.assertTrue(other_side.startswith("P8（06/07 ") and other_side.endswith("抗渗等级P8）"), other_side)
        for spelling in ("bpb-01", "BPB 01", "BPB01"):
            self.assertEqual(items(self.h.slabs(result_kind="instances", mark=spelling, drawing_id="05/07")), [card], spelling)
        for prefix_or_other in ("BPB1", "BPB0", "BPB011", "PB01"):
            self.assertEqual(self.h.slabs(result_kind="instances", mark=prefix_or_other)["status"], "empty", prefix_or_other)
        on_second = items(self.h.slabs(result_kind="instances", drawing_id="06/07"))
        self.assertEqual([item["mark"] for item in on_second], ["BPB01"])
        ignored = self.h.slabs(mark="BPB01")
        self.assertTrue([text for text in ignored["warnings"] if text.startswith("mark 只用于")])

    def test_value_conflict_keeps_both_sides(self) -> None:
        envelope = self.h.slabs(result_kind="instances", drawing_id="05/07")
        conflicts = [item for item in envelope["data"]["conflicts"] if item["quantity"] == "impermeability"]
        self.assertEqual(len(conflicts), 1)
        sides = {(side["drawing"], side["value"]) for side in conflicts[0]["values"]}
        self.assertEqual(sides, {("05/07", "P6"), ("06/07", "P8")})
        self.assertTrue([text for text in warned(envelope, "value_conflict：") if "BPB01" in text and "抗渗等级" in text])
        fact = self.h.latest()[stable_id("ground.slab-instance", PROJECT, "BPB01")]["value"]
        self.assertEqual(fact["impermeability"]["status"], "conflict")
        self.assertEqual({(item["drawing_id"], item["value"]) for item in fact["impermeability"]["conflicts"]}, {("FD1", "P6"), ("FD2", "P8")})

    def test_include_geometry(self) -> None:
        plain = items(self.h.slabs(result_kind="panels"))
        shaped = items(self.h.slabs(result_kind="panels", include_geometry=True))
        self.assertTrue(all("outline" not in card for card in plain))
        self.assertTrue(all(card["outline"] for card in shaped))
        raft_card = items(self.h.slabs(result_kind="instances", include_geometry=True))[0]
        self.assertTrue(all("；轮廓 " in text for text in raft_card["occurrences"]))
        plain_raft = items(self.h.slabs(result_kind="instances"))[0]
        self.assertFalse([text for text in plain_raft["occurrences"] if "轮廓" in text])

    def test_fact_refs(self) -> None:
        panels = items(self.h.slabs(result_kind="panels"))
        raft_card = items(self.h.slabs(result_kind="instances"))[0]
        expanded = self.h.slabs(fact_refs=[raft_card["fact_ref"], panels[2]["fact_ref"]])
        self.assertEqual([card["fact_kind"] for card in items(expanded)], [SLAB_INSTANCE_KIND, SLAB_PANEL_KIND])
        self.assertEqual(expanded["data"]["card_defaults"], tools.PANEL_CARD_DEFAULTS)
        column_ref = items(self.h.columns())[0]["fact_ref"]
        other = self.h.slabs(fact_refs=[column_ref])
        self.assertEqual(other["data"]["missing_refs"], [{"fact_ref": column_ref, "reason": "not_this_tool"}])

    def test_paging(self) -> None:
        first = self.h.slabs(result_kind="panels", limit=2, drawing_id="04/07")
        self.assertEqual((first["status"], first["counts"]["returned"], first["counts"]["total"]), ("truncated", 2, 3))
        (nxt,) = hint_args(first, SLAB_EXTRACTOR_ID)
        self.assertEqual((nxt["result_kind"], nxt["page"], nxt["limit"], nxt["drawing_ids"]), ("panels", 2, 2, ["04/07"]))
        second = self.h.slabs(**nxt)
        self.assertEqual([card["bay"] for card in items(second)], ["3~4/A~B"])
        clamped = self.h.slabs(result_kind="panels", limit=41, drawing_id="04/07")
        self.assertEqual(clamped["page"]["limit"], PAGE_LIMIT_MAX)
        self.assertEqual(len([text for text in clamped["warnings"] if "41" in text]), 1)
        shaped = self.h.slabs(result_kind="panels", include_geometry=True, limit=PAGE_LIMIT_MAX, drawing_id="04/07")
        self.assertEqual(shaped["page"]["limit"], tools.PANEL_GEOMETRY_LIMIT_MAX)
        self.assertTrue(warned(shaped, f"limit {PAGE_LIMIT_MAX} 超过每页上限 {tools.PANEL_GEOMETRY_LIMIT_MAX}"))
        self.assertTrue(warned(shaped, "带 include_geometry 的板区格每页最多"))
        self.assertEqual(self.h.slabs(result_kind="panels", include_geometry=True, limit=30)["warnings"],
                         self.h.slabs(result_kind="panels", include_geometry=True)["warnings"])
        self.assertEqual(
            self.h.slabs(result_kind="instances", include_geometry=True, limit=PAGE_LIMIT_MAX, drawing_id="05/07")["page"]["limit"],
            PAGE_LIMIT_MAX,
        )

    def test_pending_clause_elevations(self) -> None:
        def top(raw: str, reason: str = "scope_unlocated") -> dict:
            return {"pending_exceptions": [{"raw": raw, "reason": reason}]}

        self.assertEqual(tools._clause_elevation("卫生间:7.700"), 7.7)
        self.assertTrue(tools._pending_match(top("卫生间:7.700"), 7.7))
        self.assertFalse(tools._pending_match(top("卫生间:7.700"), 7.75))
        for raw in ("卫生间降板标高比楼面低0.050", "H-0.050", "7.700~7.750", "标高7.700、7.750", "建筑标高7.700", "卫生间：－0.050", "卫生间降板"):
            with self.subTest(clause=raw):
                self.assertIsNone(tools._clause_elevation(raw))
                self.assertTrue(tools._pending_match(top(raw), 7.75))
        for raw in ("屋面为建筑找坡标高26.200", "屋面找坡"):
            with self.subTest(clause=raw):
                self.assertFalse(tools._pending_match(top(raw, "not_structural_elevation"), 26.2))


class SlabKeyTests(SyntheticCase):
    def test_views_are_keyed_by_title_or_geometric_anchor_never_by_position(self) -> None:
        sheet = SimpleNamespace(frame_bbox=(1000.0, 2000.0, 85100.0, 61400.0), paper_scale=100.0)

        def view(key, title, bbox, *handles):
            return SimpleNamespace(key=key, title=title, bbox=bbox, entities=[SimpleNamespace(handle=handle) for handle in handles])

        views = [
            view("primary", "二层板配筋图", (1000.0, 2000.0, 41000.0, 30000.0), "A1"),
            view("untitled#2", None, (42000.0, 2000.0, 82000.0, 30000.0), "B1"),
            view("大样#3", "大样", (1000.0, 31000.0, 11000.0, 41000.0), "C1"),
            view("大样#4", "大样", (12000.0, 31000.0, 22000.0, 41000.0), "C9"),
            view("屋面层", "屋面层", (23000.0, 31000.0, 33000.0, 41000.0), "D1"),
        ]
        keys = tools._view_ids(sheet, views)
        self.assertEqual(keys, {
            "primary": "primary", "untitled#2": "untitled@610,140",
            "大样#3": "大样@50,340", "大样#4": "大样@160,340", "屋面层": "屋面层",
        })
        renumbered = [SimpleNamespace(**{**vars(item), "key": key})
                      for item, key in zip(reversed(views), ("屋面层", "大样#2", "大样#3", "untitled#4", "primary"))]
        self.assertEqual(set(tools._view_ids(sheet, renumbered).values()), set(keys.values()))
        twins = [view("untitled#1", None, (42000.0, 2000.0, 82000.0, 30000.0), "2B", "1F"),
                 view("untitled#2", None, (42001.0, 2001.0, 82001.0, 30001.0), "3C")]
        self.assertEqual(tools._view_ids(sheet, twins), {"untitled#1": "untitled@610,140:1F", "untitled#2": "untitled@610,140:3C"})
        self.assertFalse([key for key in keys.values() if "#" in key])

    def test_a_repeated_panel_key_is_told_apart_by_its_geometric_anchor(self) -> None:
        reader = tools.read_slab_sheet

        def repeated(sheet, **options):
            reading = reader(sheet, **options)
            views = []
            for item in reading.views:
                panels = item.faces.panels
                if len(panels) > 1:
                    panels = (panels[0], dataclasses.replace(panels[1], key=panels[0].key), *panels[2:])
                views.append(dataclasses.replace(item, faces=dataclasses.replace(item.faces, panels=panels)))
            return dataclasses.replace(reading, views=tuple(views))

        with mock.patch.object(tools, "read_slab_sheet", repeated):
            envelope = self.h.slabs(result_kind="panels", drawing_id="04/07")
        (warning,) = warned(envelope, "panel_key_repeated：")
        self.assertIn("04/07", warning)
        panels = self.h.of_kind(SLAB_PANEL_KIND)
        self.assertEqual(len({record["stable_key"] for record in panels}), 3)
        keys = Counter(record["value"]["panel_key"] for record in panels)
        self.assertEqual(sorted(keys.values()), [1, 2])
        for record in panels:
            self.assertNotIn("index", record["value"])
            self.assertNotIn("panel_index", record["value"])
        self.assertEqual(len({card["fact_ref"] for card in items(envelope)}), 3)


class SlabFailureTests(SyntheticCase):
    def test_sheets_without_slab_definitions(self) -> None:
        for number in ("07/07", "01/07", "03/07"):
            with self.subTest(drawing=number):
                envelope = self.h.slabs(drawing_id=number)
                self.assertEqual((envelope["status"], envelope["data"]["reason"]), ("empty", "no_slab_definition_on_sheet"))

    def test_foundation_sheet_has_no_slab_field(self) -> None:
        envelope = self.h.slabs(drawing_id="05/07")
        self.assertEqual((envelope["status"], envelope["data"]["reason"]), ("empty", "no_slab_field_on_sheet"))
        self.assertTrue([hint for hint in envelope["next_hints"] if (hint.get("args") or {}).get("result_kind") == "instances"])

    def test_slab_plan_without_marked_slabs(self) -> None:
        envelope = self.h.slabs(drawing_id="04/07", result_kind="instances")
        self.assertEqual((envelope["status"], envelope["data"]["reason"]), ("empty", "no_marked_slab_on_sheet"))

    def test_unproven_unit_leaves_the_field_only(self) -> None:
        rows, _ = slab_plan(scale=None, dimensions=False)
        port = FakeSheetPort({"SP2": (rows.rows, "01/01", SLAB_TITLE)})
        harness = Harness(port)
        self.addCleanup(harness.close)
        panels = harness.slabs(result_kind="panels")
        self.assertEqual((panels["status"], panels["data"]["reason"]), ("empty", "subview_grid_unresolved"))
        self.assertTrue(warned(panels, "subview_grid_unresolved"))
        (field,) = items(harness.slabs())
        self.assertEqual((field["default_thickness_mm"], field["default_top_elevation_m"]), (140.0, 7.75))
        self.assertNotIn("panel_counts", field)
        self.assertTrue(warned(harness.slabs(), "unit_unresolved"))
        self.assertEqual(harness.of_kind(SLAB_PANEL_KIND), [])

    def test_no_drawings_or_no_writer(self) -> None:
        envelope = make_slab_extractor_executor(NullSheetEntityPort())({}, self.h.context(SLAB_EXTRACTOR_ID))
        self.assertEqual(envelope["error"]["code"], "precondition_missing")
        envelope = make_slab_extractor_executor(self.port)({}, SimpleNamespace(scope=RecordScope(project_ref=PROJECT)))
        self.assertEqual(envelope["error"]["code"], "precondition_missing")
        envelope = make_slab_extractor_executor(self.port)({}, SimpleNamespace(writer=self.h.context(SLAB_EXTRACTOR_ID).writer))
        self.assertEqual(envelope["error"]["code"], "precondition_missing")


# --------------------------------------------------------------------------- dependencies on unreadable sheets


class DependencyTests(unittest.TestCase):
    def test_a_marked_slab_may_depend_on_every_sheet_it_was_read_from(self) -> None:
        value = {
            "occurrences": [{"drawing_id": "FD2"}],
            "handles_by_drawing": {"FD1": ["6001"], "FD3": ["6002"]},
            "thickness_mm": {"corroboration": [{"drawing_id": "FD4"}], "conflicts": [{"drawing_id": "FD5"}]},
            "concrete": {"conflicts": [{"drawing_id": "FD6"}]},
            "unit_factor": {"peer": {"drawing_id": "PL1"}},
        }
        self.assertEqual(tools._fact_drawings(SLAB_INSTANCE_KIND, value, "FD1"), {"FD1", "FD2", "FD3", "FD4", "FD5", "FD6", "PL1"})

    def test_a_column_instance_may_depend_on_every_schedule_row_it_cites(self) -> None:
        value = {
            "schedule": {"rows": [{"drawing_id": "CS1"}], "excluded_rows": [{"drawing_id": "CS2"}], "alias_conflicts": [{"drawing_id": "CS3"}]},
            "unit_factor": {"peer": {"drawing_id": "CP9"}},
        }
        self.assertEqual(tools._fact_drawings(COLUMN_INSTANCE_KIND, value, "CP1"), {"CP1", "CS1", "CS2", "CS3", "CP9"})
        self.assertEqual(tools._fact_drawings(COLUMN_COVERAGE_KIND, {"depends_on": ["CS1", "CP2"]}, "CP1"), {"CP1", "CS1", "CP2"})

    def test_scale_peer_notes_name_the_unreadable_sheets(self) -> None:
        units = (SimpleNamespace(notes=("peer_sheet_unreadable:B2", "unit_from_title")), None, SimpleNamespace(notes=("peer_sheet_unreadable:A1",)))
        self.assertEqual(tools._unreadable_peers(*units), ("A1", "B2"))
        self.assertEqual(tools._unreadable_peers(SimpleNamespace(notes=None)), ())

    def test_titles_that_may_hold_schedule_rows_or_marked_slabs(self) -> None:
        for title in ("框架柱配筋表1", "柱表", "KZ柱平法施工图及柱表"):
            self.assertTrue(tools._SCHEDULE_TITLE.search(title), title)
        for title in ("筏板配筋图", "基础平面布置图", "承台平面布置图", "地下室底板配筋图", "防水板配筋图"):
            self.assertTrue(tools._FOUNDATION_TITLE.search(title), title)
        for title in ("基础顶~4.150柱平法施工图", "设计说明", "标高7.750m处现浇板配筋图"):
            self.assertFalse(tools._SCHEDULE_TITLE.search(title) or tools._FOUNDATION_TITLE.search(title), title)


class CatalogueTests(unittest.TestCase):
    """A compiler outputs directory read through the real port: a sheet the drawing catalogue
    still lists but whose folder is gone is unreadable, not deleted."""

    def setUp(self) -> None:
        clear_column_slab_memo()
        clear_sheet_cache()
        self.addCleanup(clear_column_slab_memo)
        self.addCleanup(clear_sheet_cache)
        self.fake, _ = synthetic_project()
        self.root = Path(tempfile.mkdtemp(prefix="wpd-outputs-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        write_outputs(self.root, self.fake)
        self.h = Harness(CompilerSheetEntityPort(self.root))
        self.addCleanup(self.h.close)

    def folder(self, drawing_id: str) -> Path:
        return self.root / "presenter-view" / "sheets" / drawing_id

    def test_a_listed_sheet_whose_folder_is_gone_keeps_its_facts(self) -> None:
        slab_sheets = ["04/07", "05/07", "06/07"]
        self.h.slabs(drawing_ids=slab_sheets)
        on_sheet = {record["stable_key"]: record["record_id"] for record in self.h.latest().values() if record["scope"].get("drawing_ref") == "drawing:SP1"}
        self.assertEqual(len(on_sheet), 5)
        before = self.h.lines()
        shutil.rmtree(self.folder("SP1"))
        envelope = self.h.slabs(drawing_ids=slab_sheets)
        self.assertEqual(envelope["data"]["write"]["by_sheet"], {"04/07": {"not_refreshed": 5}})
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        self.assertEqual(self.h.lines(), before)
        (warning,) = warned(envelope, "sheet_unreadable：04/07")
        self.assertIn("实体文件或整个图目录不在磁盘上，图目录清单里仍有这张图", warning)
        panels = self.h.slabs(drawing_id="04/07", result_kind="panels")
        self.assertEqual({(card["fact_ref"], tuple(card["not_refreshed"])) for card in items(panels)},
                         {(ref, ("04/07",)) for key, ref in on_sheet.items() if key.startswith("ground.slab-panel:")})
        contexts = [json.loads(line) for line in (self.root / "documents" / "sheet_contexts.jsonl").read_text(encoding="utf-8").splitlines()]
        write_catalogue(self.root, [item for item in contexts if item["drawing_number"] != "SP1"])
        deleted = self.h.slabs(drawing_ids=["05/07", "06/07"])
        self.assertEqual(deleted["data"]["write"]["retracted"], 0)
        self.assertEqual({self.h.latest()[key]["value"].get("publication_status") for key in on_sheet}, {"withdrawn"})
        self.assertEqual(self.h.slabs(drawing_id="04/07")["error"]["details"]["reason"], "unknown_drawing")

    def test_a_schedule_folder_away_on_an_empty_ground_writes_nothing_until_it_is_back(self) -> None:
        shutil.move(str(self.folder("CS1")), str(self.root / "CS1.away"))
        envelope = self.h.columns(drawing_ids=["01/07", "02/07", "03/07"])
        write = envelope["data"]["write"]
        self.assertEqual((write["written"], write["by_sheet"]), (0, {"03/07": {"not_written": 12}}))
        self.assertEqual(self.h.records(), [])
        self.assertIn("可能依赖它的 10 根柱实例、2 条柱覆盖记录，Ground 里还没有", warned(envelope, "sheet_unreadable：03/07")[0])
        shutil.move(str(self.root / "CS1.away"), str(self.folder("CS1")))
        self.h.columns()
        clean = Harness(CompilerSheetEntityPort(self.root))
        self.addCleanup(clean.close)
        clean.columns()
        self.assertEqual(ground_digest(self.h.latest().values()), ground_digest(clean.latest().values()))
        self.assertEqual(len(self.h.records()), 20)

    def test_a_scale_peer_folder_away_on_an_empty_ground_holds_back_the_view_that_borrows_from_it(self) -> None:
        rows, _ = slab_plan()
        bare, _ = slab_plan(scale=None)
        root = Path(tempfile.mkdtemp(prefix="wpd-outputs-"))
        self.addCleanup(shutil.rmtree, root, True)
        write_outputs(root, FakeSheetPort({"SP1": (rows.rows, "01/02", SLAB_TITLE), "SP2": (bare.rows, "02/02", SLAB_TITLE)}))
        folder = root / "presenter-view" / "sheets" / "SP1"
        shutil.move(str(folder), str(root / "SP1.away"))
        harness = Harness(CompilerSheetEntityPort(root))
        self.addCleanup(harness.close)
        envelope = harness.slabs()
        self.assertEqual(harness.records(), [])
        self.assertEqual(envelope["data"]["write"]["by_sheet"], {"01/02": {"not_written": 2}})
        self.assertIn("借用绘图比例时可能的邻图（peer_sheet_unreadable）", warned(envelope, "sheet_unreadable：01/02")[0])
        shutil.move(str(root / "SP1.away"), str(folder))
        harness.slabs()
        field = harness.latest()[stable_id("ground.slab-field", PROJECT, "SP2", "primary")]
        self.assertEqual((field["revision"], field["value"]["unit_factor"]["peer"]["drawing_id"]), (1, "SP1"))
        clean = Harness(CompilerSheetEntityPort(root))
        self.addCleanup(clean.close)
        clean.slabs()
        self.assertEqual(ground_digest(harness.latest().values()), ground_digest(clean.latest().values()))


class PlacementTests(unittest.TestCase):
    def test_an_older_panel_is_the_same_only_in_the_same_view_and_grid_bay(self) -> None:
        """A panel key spelled in axis-line ordinals (``u:``) can stay the same while a labelled
        axis added between versions moves the panel into another grid bay."""

        old = {"drawing_id": "SP1", "view_key": "v", "grid_bay": {"x": ["1", "3"], "y": ["A", "B"]}, "grid_relative_mm": [0, 0, 6000, 4000]}
        new = {**old, "grid_relative_mm": [0, 0, 3100, 4000]}
        self.assertTrue(tools._same_place(SLAB_PANEL_KIND, old, new))
        self.assertFalse(tools._same_place(SLAB_PANEL_KIND, old, {**new, "grid_bay": {"x": ["1", "2"], "y": ["A", "B"]}}))
        self.assertFalse(tools._same_place(SLAB_PANEL_KIND, old, {**new, "view_key": "w"}))
        self.assertFalse(tools._same_place(SLAB_PANEL_KIND, old, {**new, "grid_relative_mm": [0, 0, 2900, 4000]}))
        self.assertIsNone(tools._same_place(SLAB_PANEL_KIND, old, {**new, "grid_relative_mm": None}))

    def test_a_card_answering_an_older_panel_revision_says_how_its_box_changed(self) -> None:
        old = {"geometry": {"bbox": [0, 0, 60, 40], "area_m2": 13.27}}
        cut = SimpleNamespace(kind=SLAB_PANEL_KIND, value={"geometry": {"bbox": [0, 0, 60, 22], "area_m2": 7.21}})
        self.assertEqual(tools._shape_change(cut, old), {"shape_changed": True, "requested_bbox": [0.0, 0.0, 60.0, 40.0], "requested_area_m2": 13.27})
        notched = SimpleNamespace(kind=SLAB_PANEL_KIND, value={"geometry": {"bbox": [0, 0, 60, 40], "area_m2": 12.5}})
        self.assertEqual(tools._shape_change(notched, old)["requested_area_m2"], 13.27)
        self.assertEqual(tools._shape_change(SimpleNamespace(kind=SLAB_PANEL_KIND, value=old), old), {})
        self.assertEqual(tools._shape_change(SimpleNamespace(kind=SLAB_INSTANCE_KIND, value={}), old), {})


# --------------------------------------------------------------------------- evidence-box fields


class EvidenceFieldTests(SyntheticCase):
    def test_column_instance_is_boxed_through_its_outline(self) -> None:
        self.h.columns()
        plan = self.made["plan"]
        value = self.h.latest()[self.column_key("CP1", plan["c2"])]["value"]
        self.assertEqual(value["source"]["handle"], plan["c2"])
        self.assertEqual(value["source"]["drawing_number"], "CP1")
        self.assertEqual(value["source"]["display_bbox"], box_of(self.made["plan_rows"].rows, [plan["c2"]]))
        self.assertEqual(self.h.latest()[self.column_key("CP1", plan["c2"])]["scope"]["drawing_ref"], "drawing:CP1")

    def test_slab_panel_carries_its_display_box(self) -> None:
        self.h.slabs()
        for record in self.h.of_kind(SLAB_PANEL_KIND):
            value = record["value"]
            self.assertEqual(value["source"]["display_bbox"], value["geometry"]["bbox"])
            self.assertEqual(value["source"]["drawing_number"], "SP1")
        opening = next(record for record in self.h.of_kind(SLAB_PANEL_KIND) if record["value"]["classification"]["value"] == "void")
        hole = box_of(self.made["slab_rows"].rows, [self.made["slab"]["hole"]])
        panel_box = opening["value"]["source"]["display_bbox"]
        self.assertTrue(panel_box[0] <= hole[0] and panel_box[1] <= hole[1] and panel_box[2] >= hole[2] and panel_box[3] >= hole[3])

    def test_slab_instance_carries_every_occurrence(self) -> None:
        self.h.slabs()
        value = self.h.latest()[stable_id("ground.slab-instance", PROJECT, "BPB01")]["value"]
        own_box = [round(item, 3) for item in self.made["raft_one"]["box"]]
        self.assertEqual(value["source"]["display_bbox"], own_box)
        self.assertEqual(value["source"]["drawing_number"], "FD1")
        first, second = value["occurrences"]
        self.assertEqual((first["drawing_id"], first["bbox"]), ("FD1", own_box))
        self.assertEqual(set(first["outline_handles"]), set(self.made["raft_one"]["outline"]))
        self.assertEqual(second["drawing_id"], "FD2")
        self.assertEqual(set(second["outline_handles"]), set(self.made["raft_two"]["outline"]))
        moved = self.made["raft_one"]["box"]
        self.assertEqual(second["bbox"], [round(moved[0] + 100, 3), moved[1], round(moved[2] + 100, 3), moved[3]])


# --------------------------------------------------------------------------- assist overlay


ROW_REF, TITLE_REF = "assist-proposal:level-row@1", "assist-proposal:level-title@1"
CLAUSE_PROPOSAL = {
    "assist_ref": "assist-proposal:clause-1@1", "drawing_id": "SP1", "quantity": "top_elevation_m", "value": 7.7,
    "scope_kind": "room", "scope_texts": ["卫生间"], "clause_text": "卫生间降板标高比楼面低0.050",
}
RUNNING_JOB = {"job_id": "assist-job:1", "state": "running", "done": 1, "total": 3, "eta_s": 95, "run_s": 20}


def row_level(made: dict, row: str = "a1", **changes) -> dict:
    """An A1 item as the overlay gives it: the lower end 基础顶面 of 03/07's row ``row``
    (subject: the row's elevation text)."""

    handle = made["schedule"][f"{row}_range"]
    return {
        "assist_ref": ROW_REF, "task_id": LEVEL_ALIAS_TASK, "subject_ref": f"cad:CS1:{handle}", "provenance": "llm_assisted",
        "unit": "schedule_row", "drawing_id": "CS1", "formal_number": "03/07", "view_key": "框架柱配筋表1",
        "handles": [handle], "name": "基础顶面", "name_key": "基础顶面", "end": "lower",
        "value_m": -1.5, "value_text": "-1.500", "elevation_kind": "structural", "kind_statements": [],
        "axis_from": None, "axis_to": None, **changes,
    }


def title_level(made: dict, **changes) -> dict:
    """An A1 item binding the 基础顶面 of 01/07's view title (subject: the title text)."""

    handle = made["plan"]["title"]
    return {
        "assist_ref": TITLE_REF, "task_id": LEVEL_ALIAS_TASK, "subject_ref": f"cad:CP1:{handle}", "provenance": "llm_assisted",
        "unit": "title_block", "drawing_id": "CP1", "formal_number": "01/07", "view_key": "primary",
        "handles": [handle], "name": "基础顶面", "name_key": "基础顶面", "end": "lower",
        "value_m": -1.5, "value_text": "-1.500", "elevation_kind": "structural", "kind_statements": [],
        "axis_from": None, "axis_to": None, **changes,
    }


def assisted(card: dict) -> list[tuple]:
    return [(item["name"], item["end"], item["value_m"], item.get("schedule_row")) for item in card.get("assisted_levels") or ()]


class AssistOverlayTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_column_slab_memo()
        clear_sheet_cache()
        self.port, self.made = synthetic_project()

    def run_with(self, overlay):
        harness = Harness(self.port, overlay=overlay)
        self.addCleanup(harness.close)
        column = harness.columns(drawing_id="01/07")
        slab = harness.slabs(drawing_id="04/07")
        return harness, column, slab

    def harness(self, *level_items, **options) -> Harness:
        harness = Harness(self.port, overlay=StaticOverlay({LEVEL_ALIAS_TASK: list(level_items)}, **options))
        self.addCleanup(harness.close)
        return harness

    def by_grid(self, envelope: dict) -> dict:
        return {f"{card['mark']}@{card['grid']}": card for card in items(envelope)}

    def test_facts_are_identical_with_and_without_assist(self) -> None:
        levels = [row_level(self.made), title_level(self.made)]
        runs = [self.run_with(overlay) for overlay in (
            None, StaticOverlay(), StaticOverlay({LEVEL_ALIAS_TASK: levels, SLAB_NOTE_CLAUSE_TASK: [CLAUSE_PROPOSAL]}),
            StaticOverlay(fail=True), StaticOverlay({LEVEL_ALIAS_TASK: levels}, jobs={LEVEL_ALIAS_TASK: RUNNING_JOB}),
        )]
        reference = runs[0][0].lines()
        self.assertTrue(reference)
        for harness, _, _ in runs[1:]:
            self.assertEqual(harness.lines(), reference)
        self.assertNotIn("llm_assisted", "\n".join(reference))
        self.assertNotIn("assist-proposal", "\n".join(reference))

    def test_no_reader(self) -> None:
        _, column, slab = self.run_with(None)
        for envelope in (column, slab):
            self.assertEqual(envelope["data"]["assist"]["status"], "disabled")
            self.assertEqual(hint_args(envelope, ASSIST_TOOL), [])
        self.assertEqual({card["unresolved_levels"] for card in items(column)}, {"基础顶面"})
        (unresolved,) = warned(column, "named_level_unresolved：")
        self.assertTrue(unresolved.endswith("（基础顶面），规则未能确定这些名称对应的标高，保持未解；不能据此说图纸没有给出数值。"))

    def test_empty_reader_points_to_assist_resolve(self) -> None:
        overlay = StaticOverlay()
        _, column, slab = self.run_with(overlay)
        self.assertEqual(column["data"]["assist"], {"status": "not_run", "used_for": [], "proposal_refs": []})
        self.assertEqual(hint_args(column, ASSIST_TOOL), [{"task": LEVEL_ALIAS_TASK}])
        (hint,) = [hint for hint in column["next_hints"] if hint["tool"] == ASSIST_TOOL]
        self.assertTrue(hint["why"].startswith("规则未能确定名称标高的数值；"))
        (unresolved,) = warned(column, "named_level_unresolved：")
        self.assertTrue(unresolved.endswith("不能据此说图纸没有给出数值，可由辅助判读补充（见 next_hints）。"))
        self.assertTrue(all("assisted_levels" not in card for card in items(column)))
        self.assertEqual({card["unresolved_levels"] for card in items(column)}, {"基础顶面"})
        self.assertEqual(slab["data"]["assist"]["status"], "not_run")
        self.assertEqual(hint_args(slab, ASSIST_TOOL), [{"task": SLAB_NOTE_CLAUSE_TASK, "drawing_ids": ["04/07"]}])
        self.assertIn((LEVEL_ALIAS_TASK, {"project_ref": PROJECT}), overlay.reads)
        self.assertIn(SLAB_NOTE_CLAUSE_TASK, [task for task, _ in overlay.reads])

    def test_a_task_the_project_switched_off_reads_disabled_and_points_nowhere(self) -> None:
        # the official project's switches: assist on, A1 on, A2 off (its default)
        a2_off = "本项目未开启板说明条款的模型辅助，这些条款保持未解析。"
        for level_items, column_status in (([], "not_run"), ([row_level(self.made)], "applied")):
            with self.subTest(column_status):
                clear_column_slab_memo()
                overlay = StaticOverlay(
                    {LEVEL_ALIAS_TASK: level_items, SLAB_NOTE_CLAUSE_TASK: [CLAUSE_PROPOSAL]}, off={SLAB_NOTE_CLAUSE_TASK},
                )
                harness, column, slab = self.run_with(overlay)
                self.assertEqual(slab["data"]["assist"], {"status": "disabled", "used_for": [], "proposal_refs": []})
                self.assertFalse(any(ASSIST_TOOL in str(hint) for hint in slab.get("next_hints") or ()))
                self.assertEqual(warned(slab, "本项目未开启"), [a2_off])
                (field,) = items(slab)
                self.assertEqual(field["unparsed_clauses"], ["卫生间降板标高比楼面低0.050"])
                self.assertNotIn("assisted_exceptions", field)
                self.assertNotIn(SLAB_NOTE_CLAUSE_TASK, [task for task, _ in overlay.reads])
                self.assertEqual(harness.slabs(result_kind="panels", drawing_id="04/07")["data"]["assist"]["status"], "disabled")
                self.assertEqual(column["data"]["assist"]["status"], column_status)
                self.assertEqual(hint_args(column, ASSIST_TOOL), [{"task": LEVEL_ALIAS_TASK}] if column_status == "not_run" else [])
                self.assertFalse(warned(column, "本项目未开启"))
        self.assertEqual(self.harness().slabs(result_kind="panels", drawing_id="04/07")["data"]["assist"]["status"], "not_run")

    def test_a_switched_off_level_task_leaves_the_names_unresolved_without_a_hint(self) -> None:
        overlay = StaticOverlay({LEVEL_ALIAS_TASK: [row_level(self.made)]}, off={LEVEL_ALIAS_TASK})
        _, column, slab = self.run_with(overlay)
        self.assertEqual(column["data"]["assist"], {"status": "disabled", "used_for": [], "proposal_refs": []})
        self.assertEqual(hint_args(column, ASSIST_TOOL), [])
        self.assertTrue(all("assisted_levels" not in card for card in items(column)))
        (unresolved,) = warned(column, "named_level_unresolved：")
        self.assertTrue(unresolved.endswith("不能据此说图纸没有给出数值。"))
        self.assertEqual(warned(column, "本项目未开启"), ["本项目未开启名称标高的模型辅助，这些名称保持未解。"])
        self.assertNotIn(LEVEL_ALIAS_TASK, [task for task, _ in overlay.reads])
        self.assertEqual(slab["data"]["assist"]["status"], "not_run")
        self.assertEqual(hint_args(slab, ASSIST_TOOL), [{"task": SLAB_NOTE_CLAUSE_TASK, "drawing_ids": ["04/07"]}])
        self.assertFalse(warned(slab, "本项目未开启"))

    def test_a_reader_that_cannot_tell_whether_a_task_is_off_reads_as_before(self) -> None:
        plain = SimpleNamespace(read=lambda task_id, scope: ())
        for case, overlay in (("raises", StaticOverlay(off=RuntimeError("settings unreadable"))), ("no switch", plain)):
            with self.subTest(case):
                clear_column_slab_memo()
                _, column, slab = self.run_with(overlay)
                self.assertEqual((column["data"]["assist"]["status"], slab["data"]["assist"]["status"]), ("not_run", "not_run"))
                self.assertEqual(hint_args(column, ASSIST_TOOL), [{"task": LEVEL_ALIAS_TASK}])
                self.assertEqual(hint_args(slab, ASSIST_TOOL), [{"task": SLAB_NOTE_CLAUSE_TASK, "drawing_ids": ["04/07"]}])
                self.assertFalse(warned(column, "本项目未开启") or warned(slab, "本项目未开启"))

    def test_a_schedule_row_proposal_reaches_its_row_its_type_and_the_columns_it_bounds(self) -> None:
        statement = {"formal_number": "07/07", "text": "1-2轴基础顶面为建筑完成面标高-1.500", "handles": ["9A"]}
        harness = self.harness(row_level(
            self.made, elevation_kind="architectural", kind_statements=[statement], axis_from="1", axis_to="2",
        ))
        expected = {
            "name": "基础顶面", "end": "lower", "value_m": -1.5, "elevation_kind": "architectural",
            "kind_statement": "07/07：1-2轴基础顶面为建筑完成面标高-1.500", "axes": "1-2",
            "provenance": "llm_assisted", "assist_ref": ROW_REF, "note": "模型辅助提案，不是图纸事实",
        }
        rows = harness.columns(result_kind="schedule_rows", drawing_id="03/07")
        by_handle = {card["detail_handle"]: card for card in items(rows)}
        self.assertEqual(by_handle[self.made["schedule"]["a1_detail"]]["assisted_levels"], [expected])
        self.assertEqual(by_handle[self.made["schedule"]["a1_detail"]]["unresolved_levels"], "基础顶面")
        # 03/07's KZ-10 row leaves 基础顶面 open too; the proposal is about another row's text
        self.assertEqual(by_handle[self.made["schedule"]["b1_detail"]]["unresolved_levels"], "基础顶面")
        self.assertNotIn("assisted_levels", by_handle[self.made["schedule"]["b1_detail"]])
        self.assertEqual(rows["data"]["assist"], {"status": "applied", "used_for": ["schedule_row_level"], "proposal_refs": [ROW_REF]})
        self.assertTrue(warned(rows, "contains_llm_assisted_items"))
        self.assertEqual(hint_args(rows, ASSIST_TOOL), [])

        types = {card["elevation"]: card for card in items(harness.columns(result_kind="types", mark="KZ-1", drawing_id="03/07"))}
        self.assertEqual(types["基础顶面 - (-0.050)"]["assisted_levels"], [expected])
        self.assertNotIn("assisted_levels", types["(-0.050)-7.750"])
        kz10 = harness.columns(result_kind="types", mark="KZ-10", drawing_id="03/07")
        self.assertNotIn("assisted_levels", items(kz10)[0])
        self.assertEqual(kz10["data"]["assist"], {"status": "not_applicable", "used_for": [], "proposal_refs": []})

        instances = harness.columns(drawing_id="01/07")
        cards = self.by_grid(instances)
        row = f"03/07:{self.made['schedule']['a1_detail']}"
        for key in ("KZ-1@1/A", "KZ-1@1/B"):
            # the row's end, said as the row's: the card's own 基础顶面 has no value to set beside it
            self.assertEqual(cards[key]["assisted_levels"], [{
                **expected, "via": "schedule_row", "schedule_row": row, "row_elevation": "基础顶面 - (-0.050)",
            }])
            self.assertEqual(cards[key]["unresolved_levels"], "基础顶面")
        for key in ("KZ-10@2/A", "KZ-2@3/A", "LZ-9@2/B"):
            self.assertNotIn("assisted_levels", cards[key])
        self.assertEqual(instances["data"]["assist"],
                         {"status": "applied", "used_for": ["schedule_row_level"], "proposal_refs": [ROW_REF]})
        (unresolved,) = warned(instances, "named_level_unresolved：")
        self.assertIn("其中 2 条有模型辅助提案给出数值（模型辅助提案，不是图纸事实，见相应卡片）；", unresolved)
        self.assertEqual(hint_args(instances, ASSIST_TOOL), [])

    def test_a_view_title_proposal_holds_on_its_view_within_its_zone(self) -> None:
        harness = self.harness(title_level(self.made, end="at", zone="1-2/A-A"))
        instances = harness.columns(drawing_id="01/07")
        cards = self.by_grid(instances)
        self.assertEqual(assisted(cards["KZ-1@1/A"]), [("基础顶面", "lower", -1.5, None)])
        self.assertEqual(cards["KZ-1@1/A"]["assisted_levels"][0]["zone"], "1-2/A-A")
        self.assertEqual(assisted(cards["KZ-10@2/A"]), [("基础顶面", "lower", -1.5, None)])
        for key in ("KZ-2@3/A", "KZ-1@1/B", "LZ-9@2/B"):
            self.assertNotIn("assisted_levels", cards[key], key)
        self.assertEqual(instances["data"]["assist"],
                         {"status": "applied", "used_for": ["column_instance_level"], "proposal_refs": [TITLE_REF]})
        rows = harness.columns(result_kind="schedule_rows", drawing_id="03/07")
        self.assertTrue(all("assisted_levels" not in card for card in items(rows)))
        self.assertEqual(rows["data"]["assist"]["status"], "not_applicable")
        everywhere = self.harness(title_level(self.made)).columns(drawing_id="01/07")
        self.assertTrue(all(assisted(card) == [("基础顶面", "lower", -1.5, None)] for card in items(everywhere)))

    def test_proposals_outside_their_scope_are_not_applied(self) -> None:
        bare_title = self.made["bare"]["title"]
        cases = {
            "other axes": [row_level(self.made, axis_from="3", axis_to="3")],
            "other drawing": [row_level(self.made, drawing_id="CP2")],
            "other mark": [row_level(self.made, mark_key="KZ10")],
            "other end": [row_level(self.made, end="upper")],
            "other title": [title_level(self.made, drawing_id="CP2", handles=[bare_title], subject_ref=f"cad:CP2:{bare_title}")],
            # the title's own handle or view, but named on another drawing
            "title text of another drawing": [title_level(self.made, drawing_id="CP2", subject_ref=f"cad:CP2:{self.made['plan']['title']}")],
            "view of another drawing": [title_level(self.made, drawing_id="CP2", handles=[], subject_ref="cad:CP2")],
            "zone elsewhere": [title_level(self.made, zone="5-6/A-B")],
            "name only": [{"assist_ref": ROW_REF, "name": "基础顶面", "value_m": -1.5, "elevation_kind": "structural"}],
            "no unit": [{**row_level(self.made), "unit": None}],
        }
        for case, level_items in cases.items():
            with self.subTest(case):
                clear_column_slab_memo()
                harness = self.harness(*level_items)
                instances = harness.columns(drawing_id="01/07")
                self.assertTrue(all("assisted_levels" not in card for card in items(instances)))
                self.assertEqual(instances["data"]["assist"], {"status": "not_applicable", "used_for": [], "proposal_refs": []})
                self.assertFalse(warned(instances, "contains_llm_assisted_items"))
                self.assertEqual(hint_args(instances, ASSIST_TOOL), [])
                self.assertNotIn("其中", warned(instances, "named_level_unresolved：")[0])
        # a row outside the axis range still shows its own proposal; only the columns do not take it
        rows = self.harness(*cases["other axes"]).columns(result_kind="schedule_rows", drawing_id="03/07")
        (shown,) = [card for card in items(rows) if card.get("assisted_levels")]
        self.assertEqual((shown["detail_handle"], shown["assisted_levels"][0]["axes"]), (self.made["schedule"]["a1_detail"], "3-3"))

    def test_proposals_that_disagree_in_value_or_kind_are_ambiguous_and_not_applied(self) -> None:
        second = "assist-proposal:level-row-2@1"
        for case, other in (
            ("kind", {"elevation_kind": "architectural"}),
            ("value", {"value_m": -1.45, "value_text": "-1.450"}),
        ):
            with self.subTest(case):
                clear_column_slab_memo()
                harness = self.harness(row_level(self.made), row_level(self.made, assist_ref=second, **other))
                proposals = sorted({"-1.500 结构标高", "-1.500 建筑标高"} if case == "kind" else {"-1.500 结构标高", "-1.450 结构标高"})
                rows = harness.columns(result_kind="schedule_rows", drawing_id="03/07")
                (card,) = [card for card in items(rows) if card.get("assist_ambiguous")]
                self.assertEqual(card["detail_handle"], self.made["schedule"]["a1_detail"])
                self.assertEqual(card["assist_ambiguous"], [{
                    "name": "基础顶面", "end": "lower", "proposals": proposals, "assist_refs": [ROW_REF, second],
                }])
                self.assertTrue(all("assisted_levels" not in card for card in items(rows)))
                self.assertEqual(rows["data"]["assist"], {"status": "not_applicable", "used_for": [], "proposal_refs": []})
                (ambiguous,) = warned(rows, "有名称标高的模型辅助提案在数值或性质")
                self.assertNotRegex(ambiguous, "[A-Za-z]")
                self.assertFalse(warned(rows, "contains_llm_assisted_items"))
                cards = self.by_grid(harness.columns(drawing_id="01/07"))
                for key in ("KZ-1@1/A", "KZ-1@1/B"):
                    self.assertNotIn("assisted_levels", cards[key])
                    self.assertEqual(cards[key]["assist_ambiguous"][0]["schedule_row"], f"03/07:{self.made['schedule']['a1_detail']}")
                types = items(harness.columns(result_kind="types", mark="KZ-1", drawing_id="03/07"))
                self.assertTrue(all("assisted_levels" not in card for card in types))
                self.assertEqual(sum(bool(card.get("assist_ambiguous")) for card in types), 1)

    def test_agreeing_proposals_are_applied_together(self) -> None:
        second = "assist-proposal:level-title-2@1"
        harness = self.harness(row_level(self.made), title_level(self.made, assist_ref=second))
        cards = self.by_grid(harness.columns(drawing_id="01/07"))
        self.assertEqual(assisted(cards["KZ-1@1/A"]), [
            ("基础顶面", "lower", -1.5, None), ("基础顶面", "lower", -1.5, f"03/07:{self.made['schedule']['a1_detail']}"),
        ])
        self.assertEqual(assisted(cards["KZ-10@2/A"]), [("基础顶面", "lower", -1.5, None)])

    def title_and_row(self, **title_changes) -> dict:
        """01/07's page with a title proposal (``title_changes``) and 03/07's row a1 proposal for
        基础顶面: KZ-1@1/A and KZ-1@1/B take both (the row binds them, the title holds everywhere)."""

        return self.harness(row_level(self.made), title_level(self.made, **title_changes)).columns(drawing_id="01/07")

    def assert_title_and_row_ambiguous(self, instances: dict, proposals: list[str], title_value: float) -> None:
        cards = self.by_grid(instances)
        for key in ("KZ-1@1/A", "KZ-1@1/B"):
            self.assertNotIn("assisted_levels", cards[key], key)
            self.assertEqual(cards[key]["assist_ambiguous"], [{
                "name": "基础顶面", "end": "lower", "schedule_row": f"03/07:{self.made['schedule']['a1_detail']}",
                "proposals": proposals, "assist_refs": [TITLE_REF, ROW_REF],
            }])
        for key in ("KZ-10@2/A", "KZ-2@3/A", "LZ-9@2/B"):
            self.assertEqual(assisted(cards[key]), [("基础顶面", "lower", title_value, None)], key)
            self.assertNotIn("assist_ambiguous", cards[key])
        self.assertEqual(instances["data"]["assist"],
                         {"status": "applied", "used_for": ["column_instance_level"], "proposal_refs": [TITLE_REF]})
        self.assertTrue(warned(instances, "有名称标高的模型辅助提案在数值或性质"))
        (unresolved,) = warned(instances, "named_level_unresolved：")
        self.assertIn("其中 3 条有模型辅助提案给出数值", unresolved)

    def test_a_title_and_a_row_that_disagree_in_value_on_one_column_are_ambiguous(self) -> None:
        self.assert_title_and_row_ambiguous(
            self.title_and_row(value_m=-1.45, value_text="-1.450"), ["03/07 柱表行 -1.500 结构标高", "本图图名 -1.450 结构标高"], -1.45,
        )

    def test_a_title_and_a_row_that_disagree_in_kind_on_one_column_are_ambiguous(self) -> None:
        self.assert_title_and_row_ambiguous(
            self.title_and_row(elevation_kind="architectural"), ["03/07 柱表行 -1.500 结构标高", "本图图名 -1.500 建筑标高"], -1.5,
        )

    def test_a_title_and_a_row_that_agree_on_one_column_are_each_shown_as_their_own(self) -> None:
        instances = self.title_and_row()
        cards = self.by_grid(instances)
        for key in ("KZ-1@1/A", "KZ-1@1/B"):
            title, row = cards[key]["assisted_levels"]
            self.assertEqual((title["assist_ref"], title.get("via"), title.get("schedule_row")), (TITLE_REF, None, None))
            self.assertEqual((row["assist_ref"], row["via"], row["schedule_row"]),
                             (ROW_REF, "schedule_row", f"03/07:{self.made['schedule']['a1_detail']}"))
            self.assertNotIn("assist_ambiguous", cards[key])
        self.assertEqual(instances["data"]["assist"], {
            "status": "applied", "used_for": ["column_instance_level", "schedule_row_level"], "proposal_refs": [TITLE_REF, ROW_REF],
        })
        self.assertFalse(warned(instances, "有名称标高的模型辅助提案在数值或性质"))
        (unresolved,) = warned(instances, "named_level_unresolved：")
        self.assertIn("其中 5 条有模型辅助提案给出数值", unresolved)

    def test_proposals_a_row_gives_by_axis_range_are_listed_by_range(self) -> None:
        second = "assist-proposal:level-row-2@1"

        def by_range(first: tuple, other: tuple) -> Harness:
            return self.harness(
                row_level(self.made, axis_from=first[0], axis_to=first[1]),
                row_level(self.made, assist_ref=second, value_m=-1.45, value_text="-1.450", axis_from=other[0], axis_to=other[1]),
            )

        harness = by_range(("1", "1"), ("2", "3"))
        rows = harness.columns(result_kind="schedule_rows", drawing_id="03/07")
        (card,) = [card for card in items(rows) if card.get("assisted_levels")]
        self.assertEqual(card["detail_handle"], self.made["schedule"]["a1_detail"])
        self.assertEqual([(level["axes"], level["value_m"], level["assist_ref"]) for level in card["assisted_levels"]],
                         [("1-1", -1.5, ROW_REF), ("2-3", -1.45, second)])
        self.assertNotIn("assist_ambiguous", card)
        self.assertEqual(rows["data"]["assist"],
                         {"status": "applied", "used_for": ["schedule_row_level"], "proposal_refs": [ROW_REF, second]})
        self.assertFalse(warned(rows, "有名称标高的模型辅助提案在数值或性质"))
        self.assertIn("其中 1 条有模型辅助提案给出数值", warned(rows, "named_level_unresolved：")[0])
        types = harness.columns(result_kind="types", mark="KZ-1", drawing_id="03/07")
        (typed,) = [card for card in items(types) if card.get("assisted_levels")]
        self.assertEqual([(level["axes"], level["value_m"]) for level in typed["assisted_levels"]], [("1-1", -1.5), ("2-3", -1.45)])
        self.assertEqual(types["data"]["assist"]["used_for"], ["column_type_level"])
        cards = self.by_grid(harness.columns(drawing_id="01/07"))
        for key in ("KZ-1@1/A", "KZ-1@1/B"):
            self.assertEqual(assisted(cards[key]), [("基础顶面", "lower", -1.5, f"03/07:{self.made['schedule']['a1_detail']}")])
        for case, first, other in (("ranges that meet", ("1", "2"), ("2", "3")), ("a range and none", ("1", "1"), (None, None))):
            with self.subTest(case):
                clear_column_slab_memo()
                rows = by_range(first, other).columns(result_kind="schedule_rows", drawing_id="03/07")
                (card,) = [card for card in items(rows) if card.get("assist_ambiguous")]
                self.assertEqual(card["assist_ambiguous"][0]["proposals"], ["-1.450 结构标高", "-1.500 结构标高"])
                self.assertTrue(all("assisted_levels" not in card for card in items(rows)))

    def test_a_columns_own_end_is_written_or_numbered_on_its_drawing(self) -> None:
        level = {"lower": {"name": "基础顶面"}, "upper": {"name": "屋面", "value_m": 22.45}}
        self.assertEqual(tools._end_value(level, "upper", {}), 22.45)
        self.assertIsNone(tools._end_value(level, "lower", {}))
        self.assertEqual(tools._end_value(level, "lower", {"基础顶面": {"value_m": -1.5}}), -1.5)
        self.assertIsNone(tools._end_value(None, "lower", {"基础顶面": {"value_m": -1.5}}))

    def test_a_type_takes_a_proposal_only_where_every_row_leaving_the_end_open_has_one(self) -> None:
        def row(key: str, handle: str):
            return tools._Fact(tools.SCHEDULE_ROW_KIND, key, "CS1", {
                "drawing_id": "CS1", "mark_key": "KZ1", "handles": [handle],
                "elevation": {"lower": {"name": "基础顶面"}, "upper": {"value_m": -0.05}, "handles": [handle]},
            })

        build = SimpleNamespace(by_key={fact.key: fact for fact in (row("r1", "h1"), row("r2", "h2"))},
                                scope=lambda drawing: {}, scope_of=lambda drawings: {})
        entry = {"elevation": {"lower": {"name": "基础顶面"}, "upper": {"value_m": -0.05}}, "drawings": ["CS1"], "row_keys": ["r1", "r2"]}
        second = "assist-proposal:level-row-2@1"
        one = tools._LevelAssist([row_level(self.made, handles=["h1"])], build)
        self.assertEqual([end for end, _, _ in one.row_ends("r1", build.by_key["r1"].value)], ["lower"])
        self.assertEqual(one.type_ends(entry), [])
        both = tools._LevelAssist([row_level(self.made, handles=["h1"]), row_level(self.made, handles=["h2"], assist_ref=second)], build)
        ((end, name, pick),) = both.type_ends(entry)
        self.assertEqual((end, name, pick.ambiguous, pick.refs), ("lower", "基础顶面", False, [ROW_REF, second]))

    def test_a_running_slab_page_points_no_other_drawing_at_assist_resolve(self) -> None:
        first, _ = slab_plan()
        other, _ = slab_plan()
        port = FakeSheetPort({"SP1": (first.rows, "01/02", SLAB_TITLE), "SP2": (other.rows, "02/02", SLAB_TITLE)})
        for jobs, hints in (
            ({}, [{"task": SLAB_NOTE_CLAUSE_TASK, "drawing_ids": ["01/02"]}, {"task": SLAB_NOTE_CLAUSE_TASK, "drawing_ids": ["02/02"]}]),
            ({SLAB_NOTE_CLAUSE_TASK: {"SP1": RUNNING_JOB}}, []),
        ):
            with self.subTest(jobs=jobs):
                clear_column_slab_memo()
                clear_sheet_cache()
                harness = Harness(port, overlay=StaticOverlay(jobs=jobs))
                self.addCleanup(harness.close)
                slab = harness.slabs(drawing_ids=["01/02", "02/02"])
                self.assertEqual({card["drawing"] for card in items(slab)}, {"01/02", "02/02"})
                self.assertEqual(hint_args(slab, ASSIST_TOOL), hints)
                self.assertEqual([group["assist"]["status"] for group in slab["data"]["groups"]], ["running" if jobs else "not_run", "not_run"])

    def test_level_bindings_hold_where_their_unit_says(self) -> None:
        made = self.made
        self.assertEqual(tools._level_bindings([{"assist_ref": "r", "name": "基础顶面", "value_m": -1.5}]), {})
        self.assertEqual(tools._level_bindings([{**row_level(made), "handles": []}]), {})
        self.assertEqual(tools._level_bindings([{**row_level(made), "drawing_id": None}]), {})
        (binding,) = tools._level_bindings([{**title_level(made), "handles": []}])["基础顶面"]
        self.assertEqual((binding.unit, binding.view_key, binding.handles), ("title_block", "primary", frozenset()))
        found = tools._level_bindings([{**row_level(made), "bindings": [{"value_m": 26.2}, {"value_m": "31.600", "axis_from": "9", "axis_to": "10"}]}])
        self.assertEqual([(b.value_m, b.axis_from, b.assist_ref) for b in found["基础顶面"]], [(26.2, None, ROW_REF), (31.6, "9", ROW_REF)])
        pick = tools._pick_binding(found["基础顶面"])
        self.assertTrue(pick.ambiguous)
        self.assertIsNone(tools._pick_binding([]))

    def test_a_running_job_reads_running_without_pointing_at_assist_resolve(self) -> None:
        elsewhere = {"state": "running", "reason": "running_elsewhere"}
        for case, job, progress in (
            ("here", RUNNING_JOB, "1 个任务，模型请求 1/3"), ("elsewhere", elsewhere, "1 个由本项目的另一进程在判读"),
        ):
            with self.subTest(case):
                clear_column_slab_memo()
                overlay = StaticOverlay(jobs={LEVEL_ALIAS_TASK: job, SLAB_NOTE_CLAUSE_TASK: {"SP1": job}})
                _, column, slab = self.run_with(overlay)
                for envelope in (column, slab):
                    self.assertEqual(envelope["data"]["assist"], {"status": "running", "used_for": [], "proposal_refs": [], "job": job})
                    self.assertEqual(hint_args(envelope, ASSIST_TOOL), [])
                    self.assertFalse(any(ASSIST_TOOL in str(hint) for hint in envelope.get("next_hints") or ()))
                    (running,) = warned(envelope, "模型判读正在后台进行")
                    self.assertEqual(running, tools._running_text(job))
                    self.assertTrue(running.startswith(f"模型判读正在后台进行（{progress}）；本页只叠加了已存的结果，不必等待，"))
                    self.assertNotRegex(running, "[A-Za-z]|秒")
                (unresolved,) = warned(column, "named_level_unresolved：")
                self.assertTrue(unresolved.endswith("不能据此说图纸没有给出数值。"))
                self.assertIn((LEVEL_ALIAS_TASK, {"project_ref": PROJECT}), overlay.reads)
        clear_column_slab_memo()
        harness = self.harness(row_level(self.made), jobs={LEVEL_ALIAS_TASK: RUNNING_JOB})
        instances = harness.columns(drawing_id="01/07")
        self.assertEqual(instances["data"]["assist"], {
            "status": "running", "used_for": ["schedule_row_level"], "proposal_refs": [ROW_REF], "job": RUNNING_JOB,
        })
        self.assertEqual(assisted(self.by_grid(instances)["KZ-1@1/A"]),
                         [("基础顶面", "lower", -1.5, f"03/07:{self.made['schedule']['a1_detail']}")])
        self.assertTrue(warned(instances, "contains_llm_assisted_items"))
        self.assertEqual(hint_args(instances, ASSIST_TOOL), [])

    def test_a_job_reader_that_fails_or_finds_nothing_reads_as_without_jobs(self) -> None:
        for jobs in ({LEVEL_ALIAS_TASK: RuntimeError("journal unreadable")}, {LEVEL_ALIAS_TASK: {}}):
            with self.subTest(jobs=jobs):
                clear_column_slab_memo()
                _, column, _ = self.run_with(StaticOverlay(jobs=jobs))
                self.assertEqual(column["data"]["assist"], {"status": "not_run", "used_for": [], "proposal_refs": []})
                self.assertEqual(hint_args(column, ASSIST_TOOL), [{"task": LEVEL_ALIAS_TASK}])
                self.assertFalse(warned(column, "模型判读"))

    def test_job_blocks_of_several_jobs(self) -> None:
        self.assertEqual(tools._job_block([RUNNING_JOB]), RUNNING_JOB)
        queued = {"job_id": "assist-job:2", "state": "queued", "done": 0, "total": 2, "eta_s": 210}
        self.assertEqual(tools._job_block([RUNNING_JOB, queued, {"state": "running", "reason": "running_elsewhere"}]), {
            "jobs": 3, "state": "running", "done": 1, "total": 5, "running_elsewhere": 1, "eta_s": 210,
        })
        self.assertEqual(tools._job_block([queued, queued])["state"], "queued")
        self.assertTrue(tools._running_text(tools._job_block([RUNNING_JOB, queued, {"state": "running", "reason": "running_elsewhere"}]))
                        .startswith("模型判读正在后台进行（2 个任务，模型请求 1/5；1 个由本项目的另一进程在判读）；"))
        self.assertTrue(tools._running_text({"job_id": "assist-job:3", "state": "queued", "done": 0, "total": 0})
                        .startswith("模型判读正在后台进行（1 个任务）；"))

    def test_stored_slab_clauses_are_shown_as_assisted(self) -> None:
        overlay = StaticOverlay({SLAB_NOTE_CLAUSE_TASK: [CLAUSE_PROPOSAL]})
        _, column, slab = self.run_with(overlay)
        self.assertEqual(column["data"]["assist"]["status"], "not_run")
        (field,) = items(slab)
        (exception,) = field["assisted_exceptions"]
        self.assertEqual((exception["provenance"], exception["assist_ref"], exception["scope"]), ("llm_assisted", CLAUSE_PROPOSAL["assist_ref"], "卫生间"))
        self.assertEqual(field["unparsed_clauses"], ["卫生间降板标高比楼面低0.050"])
        self.assertEqual(slab["data"]["assist"], {
            "status": "applied", "used_for": ["slab_note_exception"], "proposal_refs": [CLAUSE_PROPOSAL["assist_ref"]],
        })
        self.assertTrue(warned(slab, "contains_llm_assisted_items"))
        panels = Harness(self.port, overlay=overlay)
        self.addCleanup(panels.close)
        self.assertEqual(items(panels.slabs(result_kind="panels")), items(self.run_with(None)[0].slabs(result_kind="panels")))

    def test_assisted_values_do_not_change_filtering(self) -> None:
        harness = self.harness(row_level(self.made), title_level(self.made))
        envelope = harness.columns(elevation_m=3.0, drawing_id="01/07")
        self.assertEqual(items(envelope), [])
        block = envelope["data"]["elevation_undetermined"]
        self.assertEqual(block["total"], 5)
        self.assertEqual({entry["unresolved_levels"] for entry in block["items"]}, {"基础顶面"})

    def test_failing_or_switched_off_reader(self) -> None:
        _, column, slab = self.run_with(StaticOverlay(fail=True))
        for envelope in (column, slab):
            self.assertEqual(envelope["data"]["assist"]["status"], "not_run")
            self.assertTrue(warned(envelope, "assist_unavailable"))
            self.assertEqual(hint_args(envelope, ASSIST_TOOL), [])
        _, column, _ = self.run_with(StaticOverlay(
            {LEVEL_ALIAS_TASK: [title_level(self.made)]}, enabled=False, jobs={LEVEL_ALIAS_TASK: RUNNING_JOB},
        ))
        self.assertEqual(column["data"]["assist"], {"status": "disabled", "used_for": [], "proposal_refs": []})
        self.assertTrue(all("assisted_levels" not in card for card in items(column)))

    def test_overlay_reader_protocol(self) -> None:
        self.assertIsInstance(StaticOverlay(), tools.AssistOverlayReader)

    def test_assisted_level_values_must_be_metres(self) -> None:
        for given, metres in (("22.500", 22.5), ("-0.050m", -0.05), ("±0.000", 0.0), ("3米", 3.0), (" -1.5 ", -1.5), (-1.5, -1.5), (7, 7.0)):
            self.assertEqual(tools._number(given), metres, given)
        for given in ("50", "-7700", "-50mm", "50 mm", "±1.000", "1e3", "约3.0", "3.0m以上", "", None, True, float("nan"), float("inf")):
            self.assertIsNone(tools._number(given), given)
        _, column, _ = self.run_with(StaticOverlay({LEVEL_ALIAS_TASK: [title_level(self.made, value_m="-50mm", value_text="-50mm")]}))
        self.assertTrue(all("assisted_levels" not in card for card in items(column)))
        self.assertEqual(column["data"]["assist"], {"status": "not_applicable", "used_for": [], "proposal_refs": []})


# --------------------------------------------------------------------------- through ToolRuntime


class RuntimeTests(SyntheticCase):
    def run_tool(self, capability_id: str, parameters: dict) -> dict:
        registry = CapabilityRegistry()
        registry.register(column_extractor_spec(), self.h.column)
        registry.register(slab_extractor_spec(), self.h.slab)
        spec, _ = registry.resolve(capability_id, "1.0.0")
        digest = hashlib.sha256(capability_id.encode("utf-8")).hexdigest()
        action = GroundedAction(
            action_id=f"test:{capability_id}", goal="wpd runtime test", capability_id=capability_id,
            capability_version=spec.version, parameters=parameters, scope=RecordScope(project_ref=PROJECT),
            allowed_fact_refs=("desktop:empty-context",), allowed_object_types=(), allowed_properties=(),
            required_validators=spec.validators, skill_ref="constitution.grounded", skill_content_hash=digest,
            context_snapshot_hash=digest, schema_content_hashes=(digest,), model_version_hash=digest,
            session_ref="desktop:s1",
        )
        context = dataclasses.replace(
            ToolRuntime._context_from_action(spec, action), writer=CapabilityGroundWriter(self.h.store, spec),
        )
        runtime = ToolRuntime(registry, approved_ground_writers=frozenset({COLUMN_EXTRACTOR_ID, SLAB_EXTRACTOR_ID}))
        return runtime.execute(action, context).output

    def test_both_tools_run_through_the_runtime(self) -> None:
        columns, slabs = {"drawing_ids": ["01/07", "02/07", "03/07"]}, {"drawing_ids": ["04/07", "05/07", "06/07"]}
        for capability_id, parameters in (
            (COLUMN_EXTRACTOR_ID, columns), (COLUMN_EXTRACTOR_ID, {**columns, "limit": 500, "include_geometry": True}),
            (COLUMN_EXTRACTOR_ID, {"drawing_ids": ["03/07"], "result_kind": "schedule_rows", "mark": "KZ-1"}),
            (SLAB_EXTRACTOR_ID, slabs), (SLAB_EXTRACTOR_ID, {**slabs, "result_kind": "panels", "limit": 500}),
            (SLAB_EXTRACTOR_ID, {**slabs, "result_kind": "instances", "include_geometry": True}),
            (COLUMN_EXTRACTOR_ID, {"drawing_ids": ["99/99"]}),
        ):
            with self.subTest(capability=capability_id, parameters=parameters):
                output = self.run_tool(capability_id, parameters)
                self.assertIn(output["status"], ("ok", "error"))
                self.assertFalse([text for text in output["warnings"] if text.startswith("result_over_budget")])
        self.assertEqual(Counter(record["producer"] for record in self.h.records()),
                         Counter({COLUMN_EXTRACTOR_ID: 20, SLAB_EXTRACTOR_ID: 10}))

    def test_runtime_denies_forbidden_parameters(self) -> None:
        from cdm_ir.capabilities.runtime import ToolRuntimeDenied

        for parameters in ({"file_path": "/tmp/x"}, {"command": "ls"}, {"fact_refs": [{"path": "x"}]}):
            with self.subTest(parameters=parameters):
                with self.assertRaises(ToolRuntimeDenied):
                    self.run_tool(COLUMN_EXTRACTOR_ID, parameters)
        self.assertEqual(self.h.lines(), [])


def raft_grid(title: str, *, marks: bool = True, notes=(), count: int = 40) -> Rows:
    """``count`` rafts in the bays of an 8 x 5 grid; each marked one says ``BPB<n> h=5x0`` and
    disagrees with the 600 mm stated in the notes."""

    rows = Rows(0x6000 if marks else 0x7000)
    rows.frame()
    xs = tuple(60.0 + 60.0 * i for i in range(9))
    ys = tuple(250.0 + 60.0 * j for j in range(6))
    add_axes(rows, xs, ys, "123456789", "ABCDEF")
    for position in range(count):
        i, j = position % 8, position // 8
        x0, x1, y0, y1 = xs[i] + 6, xs[i + 1] - 6, ys[j] + 6, ys[j + 1] - 6
        rows.line(x0, y0, x1, y0, "BASE-FB")
        rows.line(x0, y1, x1, y1, "BASE-FB")
        rows.line(x1, y0, x1, y1, "BASE-FB")
        rows.line(x0, y1, x0, y0, "BASE-FB")
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if marks:
            rows.text(f"BPB{position + 1:02d} h={500 + 10 * (position % 5)}", cx, cy + 8, 3.5, "BASE-FB-JZ", centred=True)
            rows.polyline([(cx, cy + 5.8), (cx + 8, cy - 8)], "BASE-FB-JZ")
            rows.text("筏板板底标高-3.100", cx, cy + 2, 3.5, "BASE-FB-JZ", centred=True)
        else:
            rows.text("φ18@100", cx, cy, 3.0, "BASE-FB-JZ", centred=True)
    rows.title(title, 200, 200, width=90, scale="1:100")
    rows.text("说明:", 600, 222, 4.5, "SM")
    for position, line in enumerate(notes, start=1):
        rows.text(line, 600, 222 - 8 * position, 4.5, "SM")
    return rows


class DensePageTests(unittest.TestCase):
    """Forty marked slabs, each with a value conflict: a full page still fits the inline budget."""

    def setUp(self) -> None:
        clear_column_slab_memo()
        clear_sheet_cache()
        port = FakeSheetPort({
            "FD1": (raft_grid("基础平面布置图", notes=RAFT_NOTES).rows, "01/02", "基础平面布置图"),
            "FD2": (raft_grid("筏板配筋图", marks=False, notes=("1.筏板抗渗等级P8",)).rows, "02/02", "筏板配筋图"),
        })
        self.h = Harness(port)
        self.addCleanup(self.h.close)

    def test_a_full_page_of_marked_slabs_fits(self) -> None:
        paused = tools._CrossSheet(paused="failed:off")
        with mock.patch.object(tools, "_cross_sheet", lambda *args, **kwargs: paused):
            for geometry in (False, True):
                with self.subTest(include_geometry=geometry):
                    envelope = self.h.slabs(result_kind="instances", limit=40, include_geometry=geometry, drawing_id="01/02")
                    self.assertEqual((envelope["counts"]["total"], envelope["counts"]["returned"]), (40, 40))
                    self.assertLessEqual(host_rendered_bytes(envelope), INLINE_BUDGET)
                    self.assertFalse(warned(envelope, "result_size_fit"))
                    self.assertEqual(len(envelope["data"]["conflicts"]), tools.CONFLICTS_PER_PAGE)
                    (summary,) = warned(envelope, "value_conflict：")
                    self.assertIn("板号 BPB01 的板厚", summary)
                    self.assertRegex(summary, r"等 \d+ 处")
                    self.assertTrue(warned(envelope, "conflicts_more：本页条目共有"))
                    self.assertLessEqual(len(envelope["warnings"]), 6)
                    for card in items(envelope):
                        self.assertTrue([line for line in card["evidence"] if line.startswith("板厚 冲突：") and "600" in line])

    def test_with_their_cross_sheet_values_a_full_page_shrinks_once_and_keeps_every_statement(self) -> None:
        """The notes' concrete grade and the two drawings' impermeability grades of all forty are
        listed once each; a page that does not fit (with geometry) leaves out cards, not statements."""

        for geometry, returned in ((False, 40), (True, 30)):
            with self.subTest(include_geometry=geometry):
                envelope = self.h.slabs(result_kind="instances", limit=40, include_geometry=geometry, drawing_id="01/02")
                self.assertLessEqual(host_rendered_bytes(envelope), INLINE_BUDGET)
                self.assertEqual((envelope["counts"]["total"], envelope["counts"]["returned"]), (40, returned))
                self.assertEqual(bool(warned(envelope, "result_size_fit：limit 40 的这一页")), returned < 40)
                span = f"第 1–{returned} 条"
                conflict, value = envelope["data"]["cross_sheet_values"]
                self.assertEqual((conflict["status"], conflict["value"], conflict["applies_to"], conflict["fact_count"]),
                                 ("conflict", None, span, returned))
                self.assertEqual([(said["drawing"], said["value"]) for said in conflict["statements"]], [("01/02", "P6"), ("02/02", "P8")])
                self.assertEqual((value["value"], value["source_formal_number"], value["applies_to"]), ("C35", "01/02", span))
                gaps = envelope["data"]["gaps"]
                self.assertEqual({gap["applies_to"] for gap in gaps}, {span})
                self.assertEqual(sorted(gap["attribute"] for gap in gaps), ["垫层厚度", "垫层混凝土强度等级", "板面标高"])

    def test_conflicts_of_other_items_are_pointed_to(self) -> None:
        envelope = self.h.slabs(drawing_id="01/02")
        self.assertEqual(envelope["data"]["conflicts"], [])
        (text,) = warned(envelope, "conflicts_elsewhere：")
        self.assertRegex(text, r"另有 (\d+) 处")
        self.assertGreaterEqual(int(text.split("另有 ")[1].split(" 处")[0]), 40)
        self.assertIn("板号 BPB01 的板厚", text)


# --------------------------------------------------------------------------- cross-sheet values


COLUMN_GRADE_NOTE = "2.柱混凝土强度等级为C40"


class CrossSheetTests(SyntheticCase):
    """Cross-sheet completion on the synthetic project, 07/07's notes giving the columns' grade."""

    def setUp(self) -> None:
        super().setUp()
        self.note = self.notes(COLUMN_GRADE_NOTE)

    def notes(self, *lines: str) -> str | None:
        rows, made = notes_sheet(lines)
        self.port.replace("NT1", rows.rows)
        return (made["lines"] or [None])[0]

    def values(self, prop: str | None = None) -> list[dict]:
        return [record for record in self.h.of_kind(CROSS_SHEET_VALUE_KIND) if prop in (None, record["value"].get("property"))]

    def handle(self, drawing_id: str, fragment: str) -> str:
        return next(row["handle"] for row in self.port.sheets[drawing_id][0] if fragment in str(row.get("text") or ""))

    def test_a_value_from_the_notes_is_written_and_listed_once_with_its_source(self) -> None:
        envelope = self.h.columns(drawing_id="01/07")
        grades = self.values("material.concrete.grade")
        self.assertEqual(len(grades), 8)
        for record in grades:
            value = record["value"]
            self.assertEqual((value["status"], value["value"], value["rule"]), ("resolved", "C40", "R1.concrete_grade_by_level"))
            self.assertEqual(value["occurrences"], [{"drawing_id": "NT1", "formal_number": "07/07", "handles": [self.note]}])
        (entry,) = envelope["data"]["cross_sheet_values"]
        self.assertEqual(
            (entry["text"], entry["value"], entry["source_drawing_id"], entry["source_formal_number"], entry["handles"]),
            ("混凝土 C40（07/07）", "C40", "NT1", "07/07", [self.note]),
        )
        self.assertEqual((entry["provenance"], entry["basis"], entry["applies_to"], entry["fact_count"]),
                         ("cross_sheet", "R1.concrete_grade_by_level", "第 1–5 条", 2))
        self.assertEqual(self.h.fact(entry["value_ref"])["value"]["value"], "C40")
        self.assertIn(entry["value_ref"], envelope["refs"]["facts"])
        self.assertEqual(sum(ref.startswith("ground.cross-sheet-value:") for ref in envelope["refs"]["facts"]), 1)
        self.assertTrue(warned(envelope, "contains_cross_sheet_items：data.cross_sheet_values 的混凝土强度等级是按规则从其他图取的"))
        self.assertIn("跨图取值 1 条", envelope["summary"])
        self.assertFalse([card for card in items(envelope) if any(key.startswith("_") or "cross" in key for key in card)])
        rows = self.h.columns(result_kind="schedule_rows", drawing_id="03/07")
        (entry,) = rows["data"]["cross_sheet_values"]
        self.assertEqual((entry["value"], entry["applies_to"]), ("C40", "第 1–5 条"))
        both = self.h.columns(drawing_ids=["01/07", "02/07"])
        self.assertEqual([[(entry["value"], entry["applies_to"]) for entry in group["cross_sheet_values"]] for group in both["data"]["groups"]],
                         [[("C40", "第 1–5 条")], [("C40", "第 1–5 条")]])

    def test_the_members_facts_are_the_same_bytes_with_completion_or_without(self) -> None:
        self.h.columns()
        self.h.slabs()
        other = Harness(self.port)
        self.addCleanup(other.close)
        clear_column_slab_memo()
        paused = tools._CrossSheet(paused="failed:off")
        with mock.patch.object(tools, "_cross_sheet", lambda *args, **kwargs: paused):
            columns = other.columns(drawing_id="01/07")
            other.slabs()
        self.assertTrue(warned(columns, "cross_sheet_paused：跨图补全本次没有完成"))
        self.assertNotIn("cross_sheet_values", columns["data"])

        def members(harness: Harness) -> list[str]:
            return sorted(line for line in harness.lines() if json.loads(line)["fact_kind"] != CROSS_SHEET_VALUE_KIND)

        self.assertEqual(members(other), members(self.h))
        self.assertEqual((len(other.of_kind(CROSS_SHEET_VALUE_KIND)), len(self.values())), (0, 12))

    def test_a_second_call_writes_nothing_and_a_changed_note_revises_only_its_values(self) -> None:
        self.h.columns()
        before = self.h.lines()
        self.assertEqual(self.h.columns()["data"]["write"], {"written": 0, "reused": 28, "retracted": 0})
        self.assertEqual(self.h.lines(), before)
        self.notes("2.柱混凝土强度等级为C35")
        changed = self.h.columns()
        self.assertEqual(changed["data"]["write"], {"written": 8, "reused": 20, "retracted": 0})
        self.assertEqual({(record["revision"], record["value"]["value"]) for record in self.values("material.concrete.grade")}, {(2, "C35")})
        self.assertEqual({record["fact_kind"] for record in self.h.latest().values() if record["revision"] > 1}, {CROSS_SHEET_VALUE_KIND})
        self.assertEqual({group["cross_sheet_values"][0]["text"] for group in changed["data"]["groups"] if "cross_sheet_values" in group},
                         {"混凝土 C35（07/07）"})
        again = self.h.lines()
        self.assertEqual(self.h.columns()["data"]["write"]["written"], 0)
        self.assertEqual(self.h.lines(), again)

    def test_a_removed_note_withdraws_its_values(self) -> None:
        self.h.columns()
        self.notes()
        envelope = self.h.columns()
        self.assertEqual(envelope["data"]["write"], {"written": 0, "reused": 20, "retracted": 8})
        withdrawn = [record for record in self.values() if record["value"].get("publication_status") == "withdrawn"]
        self.assertEqual({record["revision"] for record in withdrawn}, {2})
        self.assertEqual(len(withdrawn), 8)
        groups = envelope["data"]["groups"]
        self.assertFalse([group for group in groups if "cross_sheet_values" in group])
        grade = [gap for group in groups for gap in group.get("gaps", ()) if gap["attribute"] == "混凝土强度等级"]
        self.assertTrue(grade)
        self.assertEqual({(gap["status"], gap["status_text"]) for gap in grade}, {("not_stated", "按已登记的规则查过本套图，没有写明")})
        self.assertEqual(self.h.columns()["data"]["write"], {"written": 0, "reused": 20, "retracted": 0})

    def test_a_conflict_lists_every_statement_and_gives_no_value(self) -> None:
        envelope = self.h.slabs(result_kind="instances", drawing_id="05/07")
        conflict, value = envelope["data"]["cross_sheet_values"]
        self.assertEqual((conflict["property"], conflict["status"], conflict["value"]), ("durability.impermeability_grade", "conflict", None))
        self.assertEqual(
            [(said["drawing"], said["value"], said["text"], said["handles"]) for said in conflict["statements"]],
            [("05/07", "P6", "基础,外墙(外围柱)等与土壤接触处混凝土抗渗等级P6", [self.handle("FD1", "抗渗等级P6")]),
             ("06/07", "P8", "筏板抗渗等级P8", [self.handle("FD2", "抗渗等级P8")])],
        )
        self.assertNotIn("source_formal_number", conflict)
        stored = self.h.fact(conflict["value_ref"])["value"]
        self.assertEqual((stored["status"], stored["value"], stored["segments"]), ("conflict", None, []))
        self.assertEqual({item["formal_number"] for item in stored["occurrences"]}, {"05/07", "06/07"})
        self.assertEqual((value["status"], value["value"], value["source_formal_number"]), ("resolved", "C35", "05/07"))
        (warning,) = warned(envelope, "contains_conflicts：")
        self.assertIn("（抗渗等级）", warning)
        self.assertIn("不要选边", warning)
        self.assertIn("多图说法冲突 1 处", envelope["summary"])

    def test_only_a_resolved_gap_gives_a_value(self) -> None:
        columns = self.h.columns()
        slabs = self.h.slabs()
        records = self.values()
        self.assertEqual(Counter(record["value"]["status"] for record in records), Counter({"resolved": 9, "conflict": 3}))
        for record in records:
            value = record["value"]
            with self.subTest(prop=value["property"], status=value["status"]):
                if value["status"] == "conflict":
                    self.assertEqual((value["value"], value["segments"]), (None, []))
                else:
                    self.assertTrue(value["value"] or value["segments"])
        gaps = [gap for envelope in (columns, slabs) for group in envelope["data"]["groups"] for gap in group.get("gaps", ())]
        self.assertTrue(gaps)
        for gap in gaps:
            with self.subTest(attribute=gap["attribute"]):
                self.assertNotIn("value", gap)
                self.assertNotIn(gap["status"], ("resolved_by_rule", "conflict"))

    def test_an_unreadable_sheet_pauses_completion(self) -> None:
        self.h.columns()
        before = {record["stable_key"]: record["revision"] for record in self.values()}
        self.notes()
        self.port.corrupt_sheet("NT1")
        envelope = self.h.columns(drawing_id="01/07")
        self.assertTrue(warned(envelope, "cross_sheet_paused：有图读取失败"))
        self.assertEqual(envelope["data"]["write"]["retracted"], 0)
        self.assertNotIn("cross_sheet_values", envelope["data"])
        self.assertEqual({record["stable_key"]: record["revision"] for record in self.values()}, before)

    def test_a_mark_conflict_the_readers_found_stays_in_the_page_conflicts(self) -> None:
        envelope = self.h.columns(drawing_id="01/07")
        marks = self.values("mark")
        self.assertEqual({(record["value"]["status"], record["value"]["rule"]) for record in marks}, {("conflict", "R2.local_conflict")})
        self.assertEqual([entry["property"] for entry in envelope["data"]["cross_sheet_values"]], ["material.concrete.grade"])
        self.assertTrue(warned(envelope, "mark_alias_conflict：平面柱号 LZ-9"))
        self.assertFalse(warned(envelope, "contains_conflicts"))

    def test_unresolved_gaps_are_listed_once_in_words(self) -> None:
        envelope = self.h.columns(drawing_ids=["01/07", "02/07"])
        groups = envelope["data"]["groups"]
        text = json.dumps([group["gaps"] for group in groups], ensure_ascii=False)
        for token in ("ground.", "gap:", "st:", "R1.", "R2.", "R3.", "R4.", "_id", "column_schedule"):
            self.assertNotIn(token, text)
        for gap in (gap for group in groups for gap in group["gaps"]):
            self.assertRegex(gap["applies_to"], r"^第 [\d–、]+ 条$")
            self.assertTrue(gap["status_text"])
            self.assertNotIn("subject", gap)
        self.assertEqual(
            [[(gap["attribute"], gap["need"], gap["status"], gap["applies_to"]) for gap in group["gaps"]] for group in groups],
            [[("标高段下端", "标高名称「基础顶面」", "not_stated", "第 1–5 条")],
             [("配筋", "柱表中对应的行", "unresolved", "第 1–5 条"), ("截面", "柱表中对应的行", "unresolved", "第 1–5 条")]],
        )
        for group in groups:
            self.assertIn("未解缺口", group["summary"])

    def test_a_value_ref_expands_to_its_member_and_statements(self) -> None:
        listed = self.h.slabs(result_kind="instances", drawing_id="05/07")["data"]["cross_sheet_values"]
        expanded = self.h.slabs(fact_refs=[entry["value_ref"] for entry in listed], drawing_id="04/07")
        cards = items(expanded)
        self.assertEqual([card["fact_ref"] for card in cards], [entry["value_ref"] for entry in listed])
        self.assertEqual([card["text"] for card in cards], [entry["text"] for entry in listed])
        self.assertEqual({card["subject"] for card in cards}, {"05/07 编号板 BPB01"})
        self.assertEqual(cards[0]["statements"], listed[0]["statements"])


# --------------------------------------------------------------------------- real drawings


def every_page(tool, build, written, port, arguments: dict) -> list[dict]:
    """Every page of one query, rendered as the executor renders it (the Ground write already done)."""

    envelopes = []
    page = 1
    while True:
        envelope = tools._render(tool, build, written, {**arguments, "page": page}, project_ref=REAL_PROJECT, port=port)
        envelopes.append(envelope)
        if not (envelope.get("page") or {}).get("next"):
            return envelopes
        page += 1


def close_box(test: unittest.TestCase, got, want, places: int = 1) -> None:
    test.assertEqual(len(got), 4)
    for left, right in zip(got, want):
        test.assertAlmostEqual(left, right, places=places)


REAL_COLUMN_BATCHES = (("08/33", "09/33", "10/33", "11/33", "33/33"), ("07/33", "12/33", "13/33"))
REAL_SLAB_BATCHES = (("05/33", "06/33", "14/33", "16/33", "19/33"), ("21/33", "23/33", "25/33", "27/33", "29/33"), ("30/33", "33/33"))


@unittest.skipUnless(REAL_PRESENT, "official structure outputs are not present")
class RealProjectTests(unittest.TestCase):
    """Both tools on the 33 official drawings, into an empty temporary Ground."""

    @classmethod
    def setUpClass(cls) -> None:
        clear_column_slab_memo()
        cls.port = CompilerSheetEntityPort(REAL_OUTPUTS)
        cls.h = Harness(cls.port, project_ref=REAL_PROJECT)
        start = time.perf_counter()
        cls.columns_first = cls.h.columns(drawing_ids=list(REAL_COLUMN_BATCHES[0]))
        cls.column_seconds = time.perf_counter() - start
        start = time.perf_counter()
        cls.slabs_first = cls.h.slabs(drawing_ids=list(REAL_SLAB_BATCHES[0]))
        cls.slab_seconds = time.perf_counter() - start
        cls.latest = cls.h.latest()
        cls.by_ref = {record["record_id"]: record for record in cls.latest.values()}

    @classmethod
    def tearDownClass(cls) -> None:
        cls.h.close()
        clear_column_slab_memo()

    def card(self, envelope: dict, **fields) -> dict:
        found = [card for card in items(envelope) if all(card.get(key) == value for key, value in fields.items())]
        self.assertEqual(len(found), 1, (fields, [card.get("fact_ref") for card in found]))
        return found[0]

    def value(self, ref: str) -> dict:
        return self.by_ref[ref]["value"]

    def groups(self, first: dict, executor, batches) -> list[dict]:
        """Every drawing's page: the first call's, then one call per further batch."""

        return [group for envelope in (first, *(executor(drawing_ids=list(batch)) for batch in batches[1:]))
                for group in envelope["data"]["groups"]]

    # ----------------------------------------------------------------- Ground

    def test_fact_counts(self) -> None:
        kinds = Counter(record["fact_kind"] for record in self.latest.values())
        panels = kinds.pop(SLAB_PANEL_KIND)
        self.assertEqual(kinds, Counter({
            COLUMN_INSTANCE_KIND: 262, SCHEDULE_ROW_KIND: 211, COLUMN_COVERAGE_KIND: 8,
            SLAB_FIELD_KIND: 11, SLAB_INSTANCE_KIND: 1, SLAB_COVERAGE_KIND: 12, CROSS_SHEET_VALUE_KIND: 80,
        }))
        cross = Counter(record["producer"] for record in self.latest.values() if record["fact_kind"] == CROSS_SHEET_VALUE_KIND)
        self.assertEqual(cross, Counter({COLUMN_EXTRACTOR_ID: 65, SLAB_EXTRACTOR_ID: 15}))
        fields = [record["value"] for record in self.latest.values() if record["fact_kind"] == SLAB_FIELD_KIND]
        self.assertEqual(panels, sum((value["panel_counts"] or {}).get("total", 0) for value in fields))
        self.assertGreaterEqual(panels, 1041)
        self.assertEqual(Counter(record["producer"] for record in self.latest.values()),
                         Counter({COLUMN_EXTRACTOR_ID: 481 + 65, SLAB_EXTRACTOR_ID: 24 + panels + 15}))
        # the whole set is written on the first call; its counts are those of the drawings named
        for envelope, whole in ((self.columns_first, 481 + 65), (self.slabs_first, 24 + panels + 15)):
            write = envelope["data"]["write"]
            self.assertEqual((write["reused"], write["retracted"]), (0, 0))
            self.assertTrue(0 < write["written"] < whole, write)

    def test_second_calls_add_nothing(self) -> None:
        before = len(self.h.lines())
        start = time.perf_counter()
        columns = self.h.columns(drawing_id="08/33")
        slabs = self.h.slabs(drawing_id="19/33", result_kind="panels")
        seconds = time.perf_counter() - start
        for envelope in (columns, slabs):
            write = envelope["data"]["write"]
            self.assertEqual((write["written"], write["retracted"]), (0, 0))
            self.assertGreater(write["reused"], 0)
        self.assertEqual(len(self.h.lines()), before)
        self.assertLess(self.column_seconds, 30.0)
        self.assertLess(self.slab_seconds, 30.0)
        self.assertLess(seconds, 10.0)

    def test_column_counts(self) -> None:
        groups = self.groups(self.columns_first, self.h.columns, REAL_COLUMN_BATCHES)
        self.assertEqual([group["drawing"] for group in groups], [number for batch in REAL_COLUMN_BATCHES for number in batch])
        totals, agreement = Counter(), Counter()
        for group in groups:
            totals.update({key: group["counts"][key] for key in ("outlines", "bound", "schedule_rows")})
            agreement.update(group["counts"]["agreement"])
        self.assertEqual((totals["outlines"], totals["bound"], totals["schedule_rows"]), (262, 262, 211))
        self.assertEqual(agreement, Counter({"agree": 243, "mark_alias_conflict": 10, "not_compared": 9}))
        per_sheet = Counter(record["value"]["formal_number"] for record in self.latest.values() if record["fact_kind"] == COLUMN_INSTANCE_KIND)
        self.assertEqual(per_sheet, Counter({"08/33": 66, "09/33": 66, "10/33": 66, "11/33": 46, "33/33": 18}))
        rows = Counter(record["value"]["formal_number"] for record in self.latest.values() if record["fact_kind"] == SCHEDULE_ROW_KIND)
        self.assertEqual(rows, Counter({"12/33": 98, "13/33": 95, "11/33": 18}))
        self.assertEqual(len({record["value"]["mark_key"] for record in self.latest.values() if record["fact_kind"] == SCHEDULE_ROW_KIND}), 36)
        coverage = {number: entry for group in groups for number, entry in group["coverage"].items()}
        self.assertEqual(coverage["07/33"]["status"], "no_column_marks")
        self.assertEqual((coverage["09/33"]["status"], coverage["10/33"]["status"]), ("complete", "complete"))
        empty = self.h.columns(drawing_id="07/33")
        self.assertEqual((empty["status"], empty["data"]["reason"]), ("empty", "no_column_marks_on_sheet"))

    def test_slab_counts(self) -> None:
        """Per main plan (slab, void) as in the reader baseline (design §2.4 plus its documented +1 voids);
        totals and unresolved cells are compared with a direct reader run, since the narrow-cell rule
        is still being revised by the reader authors."""

        from cdm_ir.disciplines.structure.extractors.readers import load_sheet, project_unit_factor, split_subviews
        from cdm_ir.disciplines.structure.extractors.readers.slab_rebar import read_slab_sheet

        baseline = {
            "14/33": (40, 40), "16/33": (15, 10), "19/33": (273, 10), "21/33": (15, 9),
            "23/33": (273, 10), "25/33": (17, 10), "27/33": (270, 8),
        }
        measured, direct = {}, {}
        for envelope in every_page(tools._SLAB_TOOL, *self.slab_state(), {"limit": 40}):
            for field in items(envelope):
                counts = field.get("panel_counts")
                if counts and field["drawing"] in baseline:
                    measured[field["drawing"]] = counts
        for number in baseline:
            sheet = load_sheet(self.port, number)
            units = {(view.sheet.drawing_id, view.key): project_unit_factor(self.port, view) for view in split_subviews(sheet) if view.kind == "plan"}
            (reading,) = read_slab_sheet(sheet, units=units).views
            direct[number] = {**dict(reading.faces.counts), "total": len(reading.faces.panels)}
        self.assertEqual(measured, direct)
        self.assertEqual({number: (counts["slab"], counts["void"]) for number, counts in measured.items()}, baseline)
        self.assertEqual({number for group in self.groups(self.slabs_first, self.h.slabs, REAL_SLAB_BATCHES) for number in group["coverage"]},
                         {"05/33", "06/33", "14/33", "16/33", "19/33", "21/33", "23/33", "25/33", "27/33", "29/33", "30/33", "33/33"})

    # ----------------------------------------------------------------- column goldens (design §9.1)

    def test_gc1(self) -> None:
        card = self.card(self.h.columns(drawing_id="08/33", mark="KZ-1", limit=40), outline_handle="4B496")
        self.assertEqual((card["mark"], card["mark_handle"], card["section_mm"]), ("KZ-1", "4B4F0", "700x700"))
        self.assertEqual((card["grid"], card["offset_mm"]), ("1/A", [110.0, 110.0]))
        self.assertEqual((card["elevation"], card["unresolved_levels"], card["schedule"]), ("基础顶面至标高7.750m", "基础顶面", "agree"))
        self.assertEqual(card["schedule_rows"], "12/33:4DDBC、12/33:4DE05")
        value = self.value(card["fact_ref"])
        self.assertEqual((value["elevation_range"]["lower"]["name"], value["elevation_range"]["upper"]["value_m"]), ("基础顶面", 7.75))

    def test_gc2(self) -> None:
        card = self.card(self.h.columns(drawing_id="08/33", mark="KZ-2", limit=40), outline_handle="4B497")
        close_box(self, card["bbox"], (38072.3, 148112.5, 38078.3, 148118.5))
        self.assertEqual((card["section_mm"], card["grid"], card["offset_mm"]), ("600x600", "1/A", [60.0, 3500.0]))

    def test_gc3(self) -> None:
        envelope = self.h.columns(drawing_id="10/33", mark="KZ-18", limit=40)
        card = self.card(envelope, mark_handle="4CD14")
        self.assertEqual((card["outline_handle"], card["section_mm"], card["schedule"]), ("4C9DB", "700x600", "agree"))
        self.assertIn("outline_from_line_loop", card["flags"])
        self.assertEqual(self.value(card["fact_ref"])["outline"]["handles"], ["4C9DB", "4C9DC", "4C9DD", "4C9DE"])
        neighbour = self.card(envelope, outline_handle="4C9E3")
        self.assertEqual(neighbour["mark_handle"], "4CD48")

    def test_gc4(self) -> None:
        envelope = self.h.columns(drawing_id="11/33", mark="LZ-36", limit=40)
        card = self.card(envelope, outline_handle="4D4FE")
        self.assertEqual((card["mark_handle"], card["section_mm"], card["grid"], card["offset_mm"]), ("4D7FB", "350x350", "1/F", [-65.0, -3300.0]))
        self.assertEqual((card["schedule"], card["alias_conflict"]), ("mark_alias_conflict", ["平面 LZ-36 / 柱表 KZ-36"]))
        (conflict,) = envelope["data"]["conflicts"]
        self.assertEqual((conflict["plan"]["mark"], conflict["plan"]["instances"]), ("LZ-36", 10))
        self.assertEqual((conflict["schedule"]["mark"], conflict["schedule"]["detail_handle"]), ("KZ-36", "5A9F0"))
        self.assertEqual(self.by_ref[conflict["schedule"]["row_ref"]]["value"]["detail_handle"], "5A9F0")

    def test_gc5(self) -> None:
        cards = items(self.h.columns(result_kind="schedule_rows", mark="KZ-1", drawing_id="12/33"))
        self.assertEqual([card["detail_handle"] for card in cards], ["4DDBC", "4DE05", "4DE46", "4DE87"])
        got = []
        for card in cards:
            value = self.value(card["fact_ref"])
            got.append((
                value["detail_handle"], value["mark_handle"], value["elevation"]["raw"], value["elevation"]["handles"][0],
                value["section"], value["longitudinal"]["raw"], value["stirrup"]["raw"],
            ))
        self.assertEqual(got, [
            ("4DDBC", "4DDBE", "基础顶面 - (-0.050)", "5AE17", "700x700", "16%%13925", "%%13210@100"),
            ("4DE05", "4DE07", "(-0.050) - 7.750", "58AEB", "700x700", "16%%13922", "%%13210@100/200"),
            ("4DE46", "4DE48", "7.750 - 22.450", "5AE19", "700x700", "16%%13920", "%%13210@100"),
            ("4DE87", "4DE89", "22.450-楼梯屋面", "58AED", "500x500", "12%%13918", "%%13210@100/200"),
        ])
        first = self.value(cards[0]["fact_ref"])
        self.assertEqual((first["stirrup"]["grade"], first["stirrup"]["grade_status"]), ("HRB400", "named"))
        self.assertEqual((first["longitudinal"]["grade"], first["longitudinal"]["grade_status"]), (None, "unknown"))
        self.assertEqual((first["longitudinal"]["handle"], first["stirrup"]["handle"]), ("4DDC6", "4DDCA"))
        self.assertIn("4DDC2", first["handles"])

    def test_gc6(self) -> None:
        cards = items(self.h.columns(result_kind="schedule_rows", mark="KZ-4", drawing_id="12/33"))
        self.assertEqual([card["detail_handle"] for card in cards], ["5B051", "5B013", "5AFD9", "4E265", "4E2A4", "4E2E2"])
        ends = [self.value(card["fact_ref"])["elevation"] for card in cards]
        for lower, upper in zip(ends, ends[1:]):
            self.assertEqual(lower["upper"]["value_m"], upper["lower"]["value_m"])

    def test_gc7(self) -> None:
        card = self.card(self.h.columns(result_kind="schedule_rows", mark="KZ-24", drawing_id="13/33"), detail_handle="505BB")
        self.assertEqual((card["section_mm"], card["elevation"]), ("500x500", "30.400~33.700"))
        self.assertEqual(self.value(card["fact_ref"])["elevation"]["handles"], ["505F2"])

    # ----------------------------------------------------------------- slab goldens (design §9.1)

    def slab_state(self):
        build = tools._built(tools._SLAB_MEMO, tools._build_slabs, self.port, REAL_PROJECT)
        context = self.h.context(SLAB_EXTRACTOR_ID)
        written = tools._write(context.writer, context, SLAB_EXTRACTOR_ID, build, SLAB_FACT_KINDS)
        return build, written, self.port

    def column_state(self):
        build = tools._built(tools._COLUMN_MEMO, tools._build_columns, self.port, REAL_PROJECT)
        context = self.h.context(COLUMN_EXTRACTOR_ID)
        written = tools._write(context.writer, context, COLUMN_EXTRACTOR_ID, build, COLUMN_FACT_KINDS)
        return build, written, self.port

    def panel_with_text(self, drawing: str, handle: str) -> dict:
        owners = []
        for envelope in every_page(tools._SLAB_TOOL, *self.slab_state(), {"drawing_ids": [drawing], "result_kind": "panels", "limit": 40}):
            for card in items(envelope):
                value = self.value(card["fact_ref"])
                if any(text["handle"] == handle for text in value["local_texts"]):
                    owners.append(value)
        self.assertEqual(len(owners), 1, handle)
        return owners[0]

    def test_gs1(self) -> None:
        (card,) = items(self.h.slabs(drawing_id="16/33"))
        self.assertEqual((card["note_handle"], card["default_top_elevation_m"], card["default_thickness_mm"]), ("236AE", 4.15, 120.0))
        counts = card["panel_counts"]
        self.assertEqual((counts["slab"], counts["void"]), (15, 10))
        self.assertEqual(counts["total"], counts["slab"] + counts["void"] + counts["unresolved"])

    def test_gs2(self) -> None:
        voids = self.h.slabs(drawing_id="16/33", result_kind="panels", classification="void")
        hall = self.card(voids, bbox=[39467.2, 144824.1, 40255.0, 145382.9])
        self.assertIn("h_zero", hall["cues"])
        self.assertIn("hole_symbol", hall["cues"])
        evidence = self.value(hall["fact_ref"])["classification"]["evidence"]
        self.assertEqual([item["handles"] for item in evidence if item["cue"] == "h_zero"], [["577"]])

    def test_gs3(self) -> None:
        from cdm_ir.disciplines.structure.extractors.readers import load_sheet

        sheet = load_sheet(self.port, "16/33")
        panels = [self.value(card["fact_ref"]) for card in items(self.h.slabs(drawing_id="16/33", result_kind="panels", limit=40))]
        for handle in ("26467", "2654F", "26550", "26551", "26469", "26468", "2646A", "2646B"):
            with self.subTest(handle=handle):
                x, y = sheet.entity(handle).center
                owners = [panel for panel in panels if panel["geometry"]["bbox"][0] <= x <= panel["geometry"]["bbox"][2]
                          and panel["geometry"]["bbox"][1] <= y <= panel["geometry"]["bbox"][3]]
                self.assertTrue(owners)
                self.assertEqual({panel["classification"]["value"] for panel in owners}, {"void"})

    def test_gs4(self) -> None:
        (card,) = items(self.h.slabs(drawing_id="19/33"))
        self.assertEqual((card["note_handle"], card["default_thickness_mm"], card["default_top_elevation_m"]), ("247C1", 140.0, 7.75))
        (exception,) = card["exceptions"]
        self.assertEqual((exception["scope"], exception["value"], exception["binding"]), ("卫生间", 7.7, "scope_unlocated"))

    def test_gs5(self) -> None:
        for handle in ("6B9D", "6BB1", "38E14", "38E0A", "6BCD", "6BD1", "38E0F"):
            with self.subTest(handle=handle):
                panel = self.panel_with_text("19/33", handle)
                self.assertEqual(panel["classification"]["value"], "slab")
                self.assertEqual((panel["thickness_mm"]["value"], panel["thickness_mm"]["basis"], panel["thickness_mm"]["handles"]),
                                 (120.0, "local_text", [handle]))

    def test_gs6(self) -> None:
        for handle in ("3B4D6", "3B4DB", "3B4E0", "3B4E5", "3B4EA", "3B4EF"):
            with self.subTest(handle=handle):
                panel = self.panel_with_text("27/33", handle)
                self.assertEqual((panel["thickness_mm"]["value"], panel["thickness_mm"]["basis"]), (140.0, "local_text"))
                top = panel["top_elevation_m"]
                self.assertEqual((top["value"], top["low"], top["high"], top["elevation_kind"]), (None, 22.5, 23.0, "structural_slope"))

    def test_gs7(self) -> None:
        (card,) = items(self.h.slabs(drawing_id="14/33"))
        self.assertEqual((card["default_thickness_mm"], card["default_top_elevation_m"], card["note_handle"]), (250.0, -0.05, "447CE"))
        self.assertEqual(card["panel_counts"], {"slab": 40, "void": 40, "unresolved": 0, "total": 80})

    def test_gs8(self) -> None:
        envelope = self.h.slabs(result_kind="instances", mark="BPB01", drawing_id="05/33")
        card = self.card(envelope, mark="BPB01")
        self.assertEqual((card["drawing"], card["thickness_mm"], card["grid"]), ("05/33", 600.0, "3~8/C~E"))
        self.assertEqual((card["bottom_elevation_m"], card["top_elevation_m"], card["concrete"]), (-3.1, -2.5, "C35"))
        self.assertEqual((card["impermeability"], card["confidence"]), ("P6", "high"))
        self.assertIn("抗渗等级 P6：06/33 外墙(外围柱)等与土壤接触处混凝土抗渗等级P6", card["evidence"])
        self.assertEqual([occurrence(text)[:2] for text in card["occurrences"]],
                         [("05/33", "mark_leader"), ("06/33", "same_axis_relative_outline")])
        value = self.value(card["fact_ref"])
        self.assertEqual((value["thickness_mm"]["value"], value["thickness_mm"]["handles"], value["thickness_mm"]["status"]), (600.0, ["6EE95"], "corroborated"))
        self.assertEqual([item["handles"] for item in value["thickness_mm"]["corroboration"]], [["6B8DC"]])
        self.assertEqual((value["bottom_elevation_m"]["value"], value["bottom_elevation_m"]["handles"]), (-3.1, ["80C08"]))
        self.assertLessEqual({"80B5F", "A8257"}, {handle for item in value["bottom_elevation_m"]["corroboration"] for handle in item["handles"]})
        self.assertEqual((value["concrete"]["value"], value["concrete"]["handles"]), ("C35", ["6B8DC"]))
        first, second = value["occurrences"]
        self.assertEqual((first["drawing_id"], set(first["outline_handles"])), ("6DC25", {"80B46", "80B47", "80B48", "80B49"}))
        self.assertEqual((second["drawing_id"], set(second["outline_handles"])), ("6D8D4", {"81432", "81433", "81434", "81435"}))
        # P8 (6C5AF) is the elevator-pit detail's on 06/33, not the raft's
        self.assertEqual((value["impermeability"]["value"], value["impermeability"]["handles"]), ("P6", ["6B8DE"]))
        self.assertEqual([item for item in envelope["data"]["conflicts"] if item["quantity"] == "impermeability"], [])

    # ----------------------------------------------------------------- evidence boxes

    def evidence_boxes(self):
        from cdm_ir.ground.index.sqlite_index import GroundIndex, update_ground_index
        from cdm_ir.review.evidence_boxes import resolve_evidence_boxes

        database = Path(self.h._tmp.name) / "ground-index.sqlite"
        update_ground_index(self.h.path, database)
        index = GroundIndex(database)
        return lambda drawing_id, ref: resolve_evidence_boxes(REAL_OUTPUTS, drawing_id, fact_refs=[ref], index=index)

    def evidence_refs(self) -> dict[str, str]:
        return {
            "hall": self.card(self.h.slabs(drawing_id="16/33", result_kind="panels", classification="void"),
                              bbox=[39467.2, 144824.1, 40255.0, 145382.9])["fact_ref"],
            "raft": self.card(self.h.slabs(result_kind="instances", drawing_id="05/33"), mark="BPB01")["fact_ref"],
            "column": self.card(self.h.columns(drawing_id="08/33", mark="KZ-2", limit=40), outline_handle="4B497")["fact_ref"],
        }

    def test_evidence_boxes_once_approved_resolve_on_the_right_drawings(self) -> None:
        from cdm_ir.capabilities import catalog
        from cdm_ir.disciplines.structure.extractors.readers import load_sheet

        def union(drawing_id: str, handles) -> tuple:
            sheet = load_sheet(self.port, drawing_id)
            found = [sheet.entity(handle).bbox for handle in handles]
            return (min(b[0] for b in found), min(b[1] for b in found), max(b[2] for b in found), max(b[3] for b in found))

        refs = self.evidence_refs()
        approved = frozenset(catalog.APPROVED_GROUND_WRITERS) | {COLUMN_EXTRACTOR_ID, SLAB_EXTRACTOR_ID}
        with mock.patch.object(catalog, "APPROVED_GROUND_WRITERS", approved):
            boxes = self.evidence_boxes()
            result = boxes("170A6", refs["hall"])
            self.assertEqual(result.unresolved, ())
            (box,) = result.boxes
            close_box(self, box, (39467.2, 144824.1, 40255.0, 145382.9))
            for drawing_id, handles in (("6DC25", ("80B46", "80B47", "80B48", "80B49")), ("6D8D4", ("81432", "81433", "81434", "81435"))):
                with self.subTest(drawing=drawing_id):
                    result = boxes(drawing_id, refs["raft"])
                    self.assertEqual(result.unresolved, ())
                    (box,) = result.boxes
                    close_box(self, box, union(drawing_id, handles), places=2)
            elsewhere = boxes("170A6", refs["raft"])
            self.assertEqual(elsewhere.boxes, ())
            self.assertTrue(elsewhere.unresolved)
            result = boxes("57C41", refs["column"])
            self.assertEqual(result.unresolved, ())
            (box,) = result.boxes
            close_box(self, box, union("57C41", ("4B497",)), places=2)
            self.assertEqual(boxes("6DC25", refs["column"]).boxes, ())

    def test_evidence_boxes_are_refused_while_the_tools_are_not_approved(self) -> None:
        from cdm_ir.capabilities import catalog
        from cdm_ir.review.evidence_boxes import FACT_NOT_DRAWING_EVIDENCE

        refs = self.evidence_refs()
        unapproved = frozenset(catalog.APPROVED_GROUND_WRITERS) - {COLUMN_EXTRACTOR_ID, SLAB_EXTRACTOR_ID}
        with mock.patch.object(catalog, "APPROVED_GROUND_WRITERS", unapproved):
            boxes = self.evidence_boxes()
            for drawing_id, name in (("170A6", "hall"), ("6DC25", "raft"), ("57C41", "column")):
                with self.subTest(fact=name):
                    result = boxes(drawing_id, refs[name])
                    self.assertEqual(result.boxes, ())
                    self.assertEqual([item.reason for item in result.unresolved], [FACT_NOT_DRAWING_EVIDENCE])

    # ----------------------------------------------------------------- levels and pending exceptions

    def test_levels_the_reader_numbers_on_the_same_drawing_are_marked_borrowed(self) -> None:
        from cdm_ir.disciplines.structure.extractors.readers import load_sheet

        inside = self.h.columns(drawing_id="11/33", elevation_m=24.0, limit=40)
        self.assertEqual((inside["status"], inside["counts"]["total"]), ("ok", 32))
        (warning,) = warned(inside, "elevation_borrowed：")
        self.assertIn("主屋面=22.5 m（11/33）", warning)
        sheet = load_sheet(self.port, "11/33")
        for card in items(inside):
            self.assertEqual(card["elevation_match"], "borrowed")
            found = re.fullmatch(r"主屋面=22\.5 m（11/33:([0-9A-F、]+)）", card["level_source"])
            self.assertIsNotNone(found, card["level_source"])
            for handle in found.group(1).split("、"):
                self.assertIn("主屋面", sheet.entity(handle).text.raw)
        decided, page = Counter(), 1
        while page:
            envelope = self.h.columns(drawing_id="11/33", limit=40, page=page)
            decided.update(card["binding_decided_by"] for card in items(envelope) if "binding_decided_by" in card)
            page = envelope["page"]["next"]
        self.assertIn("borrowed_level:主屋面", decided)
        below = self.h.columns(drawing_id="11/33", elevation_m=7.7)
        self.assertEqual((below["status"], items(below)), ("empty", []))
        self.assertTrue(warned(below, "elevation_borrowed_excluded：另有 32 根"))
        unknown = self.h.columns(drawing_id="08/33", elevation_m=7.7)
        self.assertEqual((unknown["status"], unknown["data"]["reason"]), ("empty", "elevation_undetermined"))
        self.assertIn("不能断定没有", unknown["summary"])
        block = unknown["data"]["elevation_undetermined"]
        self.assertEqual((block["total"], len(block["items"]) + block["not_listed"]), (66, 66))
        self.assertEqual({entry["unresolved_levels"] for entry in block["items"]}, {"基础顶面"})
        first = self.h.columns(result_kind="schedule_rows", elevation_m=24.0, limit=2, drawing_id="13/33")
        second = self.h.columns(result_kind="schedule_rows", elevation_m=24.0, limit=2, page=2, drawing_id="13/33")
        listed = first["data"]["elevation_undetermined"]
        self.assertTrue(listed["items"])
        self.assertEqual(second["data"]["elevation_undetermined"],
                         {"total": listed["total"], "reason": listed["reason"], "listed_on_page": 1})
        self.assertNotEqual(items(first), items(second))

    def test_undetermined_beyond_the_listed_twenty_say_how_to_narrow(self) -> None:
        on_sheet = self.h.columns(drawing_id="08/33", elevation_m=7.7)
        block = on_sheet["data"]["elevation_undetermined"]
        self.assertEqual((block["total"], len(block["items"]), block["not_listed"]), (66, 20, 46))
        self.assertTrue(warned(on_sheet, "elevation_undetermined：无法按标高判断的共 66 条"))
        top, count = next(iter(block["by_mark"].items()))
        self.assertEqual(count, max(block["by_mark"].values()))
        (hint,) = [args for args in hint_args(on_sheet, COLUMN_EXTRACTOR_ID) if "mark" in args]
        self.assertEqual((hint["drawing_ids"], hint["elevation_m"], hint["mark"]), (["08/33"], 7.7, top))
        self.assertEqual(self.h.columns(**hint)["data"]["elevation_undetermined"]["total"], count)
        marks = {record["value"]["mark"]["value"] for record in self.latest.values()
                 if record["fact_kind"] == COLUMN_INSTANCE_KIND and record["value"]["formal_number"] == "08/33" and record["value"]["mark"]["value"]}
        self.assertEqual(block["marks_not_listed"], len(marks) - 20)
        self.assertIn(f"另有 {len(marks) - 20} 个编号的条目请去掉 elevation_m 按页逐条核对", warned(on_sheet, "elevation_undetermined：无法")[0])
        (whole,) = [args for args in hint_args(on_sheet, COLUMN_EXTRACTOR_ID) if "elevation_m" not in args]
        self.assertEqual((whole["drawing_ids"], self.h.columns(**whole)["counts"]["total"]), (["08/33"], 66))
        everywhere = self.h.columns(elevation_m=7.7, drawing_ids=list(REAL_COLUMN_BATCHES[0]))
        by_drawing = {group["drawing"]: group["elevation_undetermined"]["total"]
                      for group in everywhere["data"]["groups"] if group.get("elevation_undetermined")}
        self.assertEqual(by_drawing["08/33"], 66)
        self.assertTrue([args for args in hint_args(everywhere, COLUMN_EXTRACTOR_ID) if set(args.get("drawing_ids") or ()) & set(by_drawing)])
        for envelope in (on_sheet, everywhere):
            self.assertLessEqual(host_rendered_bytes(envelope), INLINE_BUDGET)

    def test_level_names_are_compared_exactly_and_an_unknown_one_lists_the_known(self) -> None:
        rows = self.h.columns(result_kind="schedule_rows", level="楼梯屋面", limit=40, drawing_ids=["11/33", "12/33", "13/33"])
        self.assertEqual(rows["counts"]["total"], 21)
        self.assertEqual({card["drawing"] for card in items(rows)}, {"11/33", "12/33", "13/33"})
        unresolved = warned(rows, "named_level_unresolved：")
        self.assertEqual(len(unresolved), 3)
        for text in unresolved:
            self.assertIn("（楼梯屋面），规则未能确定这些名称对应的标高，保持未解；不能据此说图纸没有给出数值", text)
        instances = self.h.columns(level="楼梯屋面", drawing_ids=list(REAL_COLUMN_BATCHES[0]))
        self.assertEqual(instances["status"], "empty")
        known = {name for text in warned(instances, "level_unknown：") for name in text.split("已有的名称：")[1].rstrip("。").split("、")}
        self.assertEqual(known - {"（无）"}, {"主屋面", "基础顶面", "楼电梯屋面"})
        (elsewhere,) = warned(instances, "level_elsewhere：")
        self.assertIn("柱表行（result_kind=schedule_rows）", elsewhere)
        self.assertEqual(self.h.columns(level="楼电梯屋面", limit=40, drawing_ids=list(REAL_COLUMN_BATCHES[0]))["counts"]["total"], 46)

    def test_pending_exceptions_keep_their_panels_in_an_elevation_query(self) -> None:
        envelope = self.h.slabs(drawing_id="19/33", result_kind="panels", elevation_m=7.7, limit=40)
        on_sheet = [record["value"] for record in self.latest.values()
                    if record["fact_kind"] == SLAB_PANEL_KIND and record["value"]["formal_number"] == "19/33"]
        pending = [value for value in on_sheet
                   if value["top_elevation_m"]["basis"] != "not_applicable" and value["top_elevation_m"]["pending_exceptions"]]
        self.assertGreater(len(pending), 200)
        self.assertEqual(envelope["counts"]["total"], len(pending))
        for card in items(envelope):
            self.assertEqual((card["elevation_match"], card["top_elevation_m"]), ("pending_exception", 7.75))
            self.assertIn("卫生间:7.700（范围未在本图标出）", card["pending"])
        self.assertTrue(warned(envelope, "elevation_pending_exception："))
        self.assertTrue(warned(envelope, "pending_exception：本页"))
        default = self.h.slabs(drawing_id="19/33", result_kind="panels", elevation_m=7.75, limit=40)
        self.assertTrue(items(default))
        self.assertFalse([card for card in items(default) if card.get("elevation_match")])
        self.assertEqual(self.h.slabs(drawing_id="19/33", result_kind="panels", elevation_m=11.5)["status"], "empty")

    def test_panels_without_a_top_elevation_are_listed_apart_never_matched(self) -> None:
        by_ref = {record["record_id"]: record["value"] for record in self.latest.values()}
        listed_anywhere = matched_anywhere = 0
        for number in ("16/33", "19/33", "21/33", "25/33", "29/33", "30/33"):
            with self.subTest(drawing=number):
                first = self.h.slabs(drawing_id=number, result_kind="panels", elevation_m=7.7, limit=40)
                block = first["data"].get("elevation_undetermined") or {"items": [], "total": 0}
                listed = {entry["fact_ref"] for entry in block["items"]}
                self.assertEqual(len(listed) + block.get("not_listed", 0), block["total"])
                if listed:
                    self.assertTrue(warned(first, f"elevation_undetermined：{block['total']} "))
                for ref in listed:
                    top = by_ref[ref]["top_elevation_m"]
                    low = top["low"] if top["low"] is not None else top["value"]
                    high = top["high"] if top["high"] is not None else top["value"]
                    self.assertTrue(low is None or high is None, ref)
                matched, page = set(), 1
                while page:
                    envelope = self.h.slabs(drawing_id=number, result_kind="panels", elevation_m=7.7, limit=40, page=page)
                    matched |= {card["fact_ref"] for card in items(envelope)}
                    self.assertFalse([card for card in items(envelope) if card.get("elevation_match") == "undetermined"])
                    page = envelope["page"]["next"]
                self.assertEqual(len(matched), first["counts"]["total"])
                self.assertFalse(listed & matched)
                listed_anywhere += len(listed)
                matched_anywhere += len(matched)
        self.assertGreater(listed_anywhere, 0)
        self.assertGreater(matched_anywhere, 0)

    def test_schedule_row_boxes_cover_their_texts(self) -> None:
        from cdm_ir.disciplines.structure.extractors.readers import load_sheet

        sheet = load_sheet(self.port, "12/33")
        rows = [record["value"] for record in self.latest.values()
                if record["fact_kind"] == SCHEDULE_ROW_KIND and record["value"]["formal_number"] == "12/33"]
        self.assertGreater(len(rows), 50)
        checked = 0
        for value in rows:
            box = value["source"]["display_bbox"]
            for handle in (value["mark_handle"], value["longitudinal"].get("handle"), value["stirrup"].get("handle")):
                found = sheet.find(handle) if handle else ()
                if len(found) != 1:
                    continue
                for inner in (found[0].bbox, found[0].text.box):
                    checked += 1
                    self.assertTrue(box[0] <= inner[0] + 0.05 and box[1] <= inner[1] + 0.05
                                    and box[2] >= inner[2] - 0.05 and box[3] >= inner[3] - 0.05, (handle, box, inner))
        self.assertGreater(checked, 3 * len(rows))
        self.assertTrue([value for value in rows if value["source"]["display_bbox"] != value["source"]["bbox"]])

    # ----------------------------------------------------------------- unreadable sheets

    def ground_copy(self, port, source: Harness | None = None) -> Harness:
        harness = Harness(port, project_ref=REAL_PROJECT)
        self.addCleanup(harness.close)
        harness.path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile((source or self.h).path, harness.path)
        harness.store = GroundStore(harness.path)
        return harness

    def test_a_truncated_schedule_sheet_writes_no_new_revision_elsewhere(self) -> None:
        harness = self.ground_copy(CutShortPort(self.port, self.port.resolve_drawing_id("12/33")))
        before = harness.lines()
        envelope = harness.columns(drawing_ids=list(REAL_COLUMN_BATCHES[0]))
        write = envelope["data"]["write"]
        self.assertEqual((write["written"], write["retracted"], write["not_written"]), (0, 0, 0))
        self.assertEqual(harness.lines(), before)
        instances = {record["record_id"] for record in self.latest.values() if record["fact_kind"] == COLUMN_INSTANCE_KIND}
        schedule = self.port.resolve_drawing_id("12/33")
        dependent = {record["record_id"] for record in self.latest.values() if record["fact_kind"] == COLUMN_INSTANCE_KIND and cites(record, schedule)}
        self.assertGreaterEqual(len(dependent), 114)
        self.assertGreater(len(instances), len(dependent))
        (warning,) = warned(envelope, "sheet_unreadable：12/33")
        self.assertIn("编译产物损坏", warning)
        self.assertIn("上次成功读取时它上面有柱表", warning)
        self.assertIn(f"可能依赖它的 {len(instances)} 根柱实例、", warning)
        cards = items(harness.columns(drawing_id="08/33", mark="KZ-2", limit=40))
        self.assertTrue({card["fact_ref"] for card in cards} & dependent)
        self.assertEqual({tuple(card.get("not_refreshed") or ()) for card in cards}, {("12/33",)})
        listed = harness.columns(result_kind="schedule_rows", drawing_id="12/33", limit=40)
        self.assertEqual(listed["counts"]["total"], 98)
        self.assertEqual({tuple(card["not_refreshed"]) for card in items(listed)}, {("12/33",)})

    def test_a_truncated_raft_sheet_still_answers_bpb01(self) -> None:
        original = self.card(self.h.slabs(result_kind="instances", drawing_id="05/33"), mark="BPB01")
        harness = self.ground_copy(CutShortPort(self.port, self.port.resolve_drawing_id("05/33")))
        before = harness.lines()
        envelope = harness.slabs(result_kind="instances", mark="BPB01", drawing_id="05/33")
        write = envelope["data"]["write"]
        self.assertEqual((write["written"], write["retracted"]), (0, 0))
        self.assertEqual(harness.lines(), before)
        (card,) = items(envelope)
        self.assertEqual((card["fact_ref"], card["not_refreshed"]), (original["fact_ref"], ["05/33"]))
        self.assertEqual(card["occurrences"], original["occurrences"])
        self.assertTrue(warned(envelope, "sheet_unreadable：05/33"))

    def test_an_unreadable_sheet_on_an_empty_ground_writes_no_degraded_value(self) -> None:
        clean = {key: canonical_hash(record["value"]) for key, record in self.latest.items()}
        digest = ground_digest(self.latest.values())
        bpb01 = stable_id("ground.slab-instance", REAL_PROJECT, "BPB01")
        for number in ("12/33", "06/33", "08/33"):
            with self.subTest(sheet=number):
                damaged = Harness(CutShortPort(self.port, self.port.resolve_drawing_id(number)), project_ref=REAL_PROJECT)
                self.addCleanup(damaged.close)
                envelopes = (damaged.columns(drawing_ids=list(REAL_COLUMN_BATCHES[0])), damaged.slabs(drawing_ids=list(REAL_SLAB_BATCHES[0])))
                written = damaged.latest()
                self.assertEqual({key: canonical_hash(record["value"]) for key, record in written.items()}, {key: clean[key] for key in written})
                self.assertNotIn(bpb01, written)
                if number == "12/33":
                    self.assertFalse([record for record in written.values() if record["fact_kind"] == COLUMN_INSTANCE_KIND])
                for envelope in envelopes:
                    write = envelope["data"]["write"]
                    (warning,) = warned(envelope, f"sheet_unreadable：{number}")
                    if write.get("not_written"):
                        self.assertEqual(write["by_sheet"], {number: {"not_written": write["not_written"]}})
                        self.assertIn("Ground 里还没有，本次不写入、不列出（计入 write.not_written）", warning)
                        self.assertNotIn("不依赖它", warning)
                restored = self.ground_copy(self.port, damaged)
                columns, slabs = {"drawing_ids": list(REAL_COLUMN_BATCHES[0])}, {"drawing_ids": list(REAL_SLAB_BATCHES[0])}
                restored.columns(**columns)
                restored.slabs(**slabs)
                self.assertEqual(ground_digest(restored.latest().values()), digest)
                self.assertEqual([restored.columns(**columns)["data"]["write"]["written"], restored.slabs(**slabs)["data"]["write"]["written"]], [0, 0])

    def test_bpb01_stays_at_its_revision_while_a_sheet_it_may_depend_on_is_unreadable(self) -> None:
        original = self.latest[stable_id("ground.slab-instance", REAL_PROJECT, "BPB01")]
        basis = {
            "06/33": "上次成功读取时它上面有编号板、编号板的出现位置或基础平面",
            "08/33": "读图库把它列为借用绘图比例时可能的邻图（peer_sheet_unreadable）",
        }
        for number, why in basis.items():
            with self.subTest(sheet=number):
                harness = self.ground_copy(CutShortPort(self.port, self.port.resolve_drawing_id(number)))
                before = harness.lines()
                envelope = harness.slabs(result_kind="instances", mark="BPB01", drawing_id="05/33")
                write = envelope["data"]["write"]
                self.assertEqual((write["written"], write["retracted"]), (0, 0))
                self.assertEqual(harness.lines(), before)
                (card,) = items(envelope)
                self.assertEqual((card["fact_ref"], card["not_refreshed"]), (original["record_id"], [number]))
                self.assertIn(why, warned(envelope, f"sheet_unreadable：{number}")[0])

    def test_a_panel_ref_whose_key_another_panel_took_over_is_refused(self) -> None:
        drawing = self.port.resolve_drawing_id("19/33")
        template = next(row for row in self.port.iter_entity_rows(drawing) if row.get("handle") == "3FDB")
        x0, x1 = template["geometry"]["start"][0], template["geometry"]["end"][0]
        beam = []
        for handle, y in (("FFF01", 145185.0), ("FFF02", 145188.0)):
            row = json.loads(json.dumps(template))
            row.update(handle=handle, cad_object_ref=f"cad:{handle}", occurrence_id=f"occurrence:1F/{handle}",
                       source_record_id=f"source-record:libredwg:review:{handle}", bbox=[x0, y, x1, y])
            row["geometry"] = {"type": "Segment", "start": [x0, y], "end": [x1, y]}
            row["draw_ops"] = [{"op": "line", "ref": handle, "segment": [[x0, y], [x1, y]], "width": 0.35}, {"key": "line", "n": 1, "op": "count"}]
            beam.append(row)
        old = {record["value"]["panel_key"]: record for record in self.latest.values()
               if record["fact_kind"] == SLAB_PANEL_KIND and record["value"]["formal_number"] == "19/33"
               and record["value"]["panel_key"].startswith("g:2-3/D-E#")}
        harness = self.ground_copy(AddedRowsPort(self.port, drawing, beam))
        self.assertGreater(harness.slabs(drawing_id="19/33")["data"]["write"]["written"], 0)
        moved, kept, split = (old[f"g:2-3/D-E#{n}"]["record_id"] for n in (8, 2, 1))
        expanded = harness.slabs(fact_refs=[moved, kept, moved.replace("@1", "@99")], drawing_id="19/33")
        self.assertEqual([card["fact_ref"] for card in items(expanded)], [kept])
        missing = expanded["data"]["missing_refs"]
        self.assertEqual([(entry["fact_ref"], entry["reason"]) for entry in missing],
                         [(moved, "superseded_moved"), (moved.replace("@1", "@99"), "revision_not_found")])
        self.assertEqual((missing[0]["drawing"], missing[0]["bay"], len(missing[0]["bbox"])), ("19/33", "2~3/D~E", 4))
        self.assertTrue(warned(expanded, "superseded_moved："))
        self.assertTrue([args for args in hint_args(expanded, SLAB_EXTRACTOR_ID) if args == {"drawing_ids": ["19/33"], "result_kind": "panels"}])
        (card,) = items(harness.slabs(fact_refs=[split], drawing_id="19/33"))
        self.assertEqual((card["requested_ref"], card["fact_ref"]), (split, split.replace("@1", "@2")))

    def test_panels_stay_when_a_sheet_scale_can_no_longer_be_proven(self) -> None:
        real = tools.project_unit_factor

        def unproven(port, view):
            factor = real(port, view)
            if view.sheet.formal_number == "16/33":
                return dataclasses.replace(factor, status="unresolved", mm_per_unit=None, reasons=("scale_hidden",), basis=())
            return factor

        panels = {record["record_id"] for record in self.latest.values()
                  if record["fact_kind"] == SLAB_PANEL_KIND and record["value"]["formal_number"] == "16/33"}
        self.assertEqual(len(panels), 26)
        harness = self.ground_copy(self.port)
        clear_column_slab_memo()
        self.addCleanup(clear_column_slab_memo)
        try:
            with mock.patch.object(tools, "project_unit_factor", unproven):
                envelope = harness.slabs(result_kind="panels", drawing_id="16/33", limit=40)
        finally:
            clear_column_slab_memo()
        write = envelope["data"]["write"]
        self.assertEqual((write["retracted"], write["unit_unresolved_kept"]), (0, 26))
        self.assertEqual({card["fact_ref"] for card in items(envelope)}, panels)
        self.assertEqual({card["not_refreshed_reason"] for card in items(envelope)}, {"unit_unresolved"})
        self.assertTrue(warned(envelope, "unit_unresolved_kept：16/33 的 26 个区格"))
        self.assertEqual({record["record_id"] for record in harness.of_kind(SLAB_PANEL_KIND) if record["value"]["formal_number"] == "16/33"}, panels)

    # ----------------------------------------------------------------- page sizes

    def assert_pages_fit(self, tool, state, kinds, drawings, elevations=(None,)) -> int:
        pages = 0
        for kind in kinds:
            for drawing in drawings:
                for geometry in (False, True):
                    for elevation in elevations:
                        arguments = {"result_kind": kind, "limit": PAGE_LIMIT_MAX, "include_geometry": geometry}
                        if drawing:
                            arguments["drawing_ids"] = [drawing]
                        if elevation is not None:
                            arguments["elevation_m"] = elevation
                        full = tools.PANEL_GEOMETRY_LIMIT_MAX if kind == "panels" and geometry else PAGE_LIMIT_MAX
                        envelopes = every_page(tool, *state, arguments)
                        for number, envelope in enumerate(envelopes, start=1):
                            pages += 1
                            size = host_rendered_bytes(envelope)
                            with self.subTest(kind=kind, drawing=drawing, geometry=geometry, elevation=elevation, page=number):
                                self.assertLessEqual(size, INLINE_BUDGET)
                                self.assertFalse(warned(envelope, "result_size_fit"))
                                if number < len(envelopes):
                                    self.assertEqual(envelope["counts"]["returned"], full)
        return pages

    def test_every_column_page_fits(self) -> None:
        state = self.column_state()
        drawings = [None, *(state[0].drawings[d]["number"] for d in state[0].column_sheets)]
        self.assertGreater(self.assert_pages_fit(tools._COLUMN_TOOL, state, ("instances", "types", "schedule_rows"), drawings), 100)
        self.assertGreater(self.assert_pages_fit(tools._COLUMN_TOOL, state, ("instances", "schedule_rows"), [None], (-0.05, 7.7, 24.0, 26.2)), 10)

    def test_every_slab_page_fits(self) -> None:
        state = self.slab_state()
        drawings = [None, *(state[0].drawings[d]["number"] for d in state[0].slab_sheets)]
        self.assertGreater(self.assert_pages_fit(tools._SLAB_TOOL, state, ("fields", "panels", "instances"), drawings), 100)
        self.assertGreater(self.assert_pages_fit(tools._SLAB_TOOL, state, ("panels",), [None], (7.7, 7.75)), 20)

    def test_full_fact_ref_expansions_fit(self) -> None:
        panels = [card["fact_ref"] for card in items(self.h.slabs(drawing_id="19/33", result_kind="panels", limit=40))]
        columns = [card["fact_ref"] for card in items(self.h.columns(drawing_id="33/33", limit=40))]
        for executor, refs, drawing in ((self.h.slabs, panels, "19/33"), (self.h.columns, columns, "33/33")):
            envelope = executor(fact_refs=refs, include_geometry=True, drawing_id=drawing)
            self.assertEqual(len(items(envelope)), len(refs))
            self.assertLessEqual(host_rendered_bytes(envelope), INLINE_BUDGET)


if __name__ == "__main__":
    unittest.main()
