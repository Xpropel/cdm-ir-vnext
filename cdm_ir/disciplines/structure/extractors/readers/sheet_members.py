"""``structure.sheet_members``: the model reads one sheet's data pack and says which entities form which member (pilot).

The model gets three things (owner, 2026-11-12): what the tool is extracting (the requested categories
among 柱 / 墙柱 / 墙身, with fixed reading conventions), which sheet it is looking at (drawing id, title-block
number, title, view type, scale, and that only this sheet counts), and the sheet's parsed data
(``sheet_pack.build_sheet_pack``). It answers with pack aliases only — mark text, leader, outline / hatch /
frame, wall lines, table cells — plus category, shape, ``uncertain`` and a note. It writes no coordinates
or dimensions: code computes size, centre, the nearest intersection of two labelled axes and the offsets.

``verify`` sorts every member and table row into one of three classes:

* accepted (``ItemState.ACCEPTED``) — a drawing fact: every alias exists in this pack and has the right
  kind, the mark text says the mark, the leader runs from the mark text to the member (or the mark sits in
  or next to the outline), the size agrees with a ``b×h`` written for the same mark in this sheet's tables,
  a wall's thickness equals its wall-table row, and no entity is claimed by two members;
* kept as a hint (``ItemState.ABSTAINED`` with the computed payload and a reason) — nothing contradicts it
  but a link could not be checked, the model was unsure, or the member has no mark;
* rejected (``ItemState.DROPPED`` with a reason).

An answer naming another drawing id is void (``AssistAnswerRejected``, ``task_mismatch``).
``member_facts`` turns a run's items into the drawing-fact record (JSON-ready, provenance included).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cdm_ir.llm.assist import (
    AssistAnswerRejected,
    AssistCandidates,
    AssistItemResult,
    CheckName,
    ItemState,
    OutcomeReason,
    ReasonCode,
    SchemaTask,
)

from .marks import mark_key
from .sheet_pack import (
    PACK_VERSION,
    PackAlias,
    PackCell,
    PackDimension,
    PackView,
    SheetPack,
    point_segment_distance,
    polygon_distance,
)

TASK_ID = "structure.sheet_members"
PROMPT_VERSION = "sm-2"
RULES_VERSION = "sm-rules-3"
THINKING = "max"
FACTS_SCHEMA = "cdm.sheet_member_facts/1"
CONTEXT_KEY = "sheet_members"
ONLY_THIS_SHEET = "只处理这一张图：下面的数据全部来自这张图，不要引用其它图纸的内容，也不要假设其它图纸上有什么。"

CATEGORIES: Mapping[str, str] = {"column": "柱", "wall_column": "墙柱", "wall": "墙身", "wall_beam": "墙梁"}
PILOT_CATEGORIES = ("column", "wall_column", "wall")
LINEAR_CATEGORIES = frozenset({"wall", "wall_beam"})  # two parallel lines, not an outline
CATEGORY_TEXT: Mapping[str, str] = {
    "column": (
        "柱：独立的竖向构件（框架柱、框支柱、梁上柱、墙上柱、芯柱等），编号如 KZ、KZZ、LZ、QZ、XZ（只是举例，以本图实际编号为准）。"
        "平面上是一个闭合轮廓（矩形、圆形或异形），可能带填充，也可能由四条散线围成；编号文字写在柱旁或用引线指向柱。"
    ),
    "wall_column": (
        "墙柱：剪力墙的边缘构件和暗柱等，编号如 YBZ（约束边缘构件）、GBZ（构造边缘构件）、AZ、FBZ、DZ（只是举例，以本图实际编号为准）。"
        "平面上常是 L形、T形、十字形、一字形或矩形的闭合轮廓，常带填充，编号常用引线指向构件；墙柱表（配筋表）里同编号有标高、纵筋、箍筋。"
    ),
    "wall": (
        "墙身：剪力墙墙身，编号如 Q1、Q-1、Q1(2排)（只是举例，以本图实际编号为准）。平面上是两条平行墙线夹出的条带，墙厚 = 两条墙线的间距；"
        "墙身表里同编号有墙厚、水平分布筋、垂直分布筋、拉筋。"
    ),
    "wall_beam": (
        "墙梁：剪力墙里的连梁、暗梁、边框梁，编号如 LL、AL、BKL（只是举例，以本图实际编号为准）；图上没有就不要输出。"
        "平面上是墙洞口上方或墙身内两条平行线夹出的条带（常为虚线），梁宽 = 两条线的间距；墙梁表里同编号有截面 b×h、上下部纵筋、箍筋。"
    ),
}
SHAPES = ("矩形", "一字形", "L形", "T形", "十字形", "圆形", "其它")
TABLE_FIELDS = ("标高", "截面", "纵筋", "箍筋", "墙厚", "水平分布筋", "垂直分布筋", "拉筋", "其它")
FIELD_HEADERS: Mapping[str, tuple[str, ...]] = {
    "标高": ("标高",),
    "截面": ("截面", "b×h", "bxh", "尺寸"),
    "纵筋": ("纵筋", "全部纵筋", "角筋"),
    "箍筋": ("箍筋",),
    "墙厚": ("墙厚", "厚度"),
    "水平分布筋": ("水平",),
    "垂直分布筋": ("垂直", "竖向"),
    "拉筋": ("拉筋",),
    "其它": (),
}
BODY_KINDS = frozenset({"outline", "circle", "hatch", "frame", "segment"})
ADJACENT_PAPER_MM = 1.5
ADJACENT_TEXT_HEIGHTS = 1.0
WALL_LABEL_TEXT_HEIGHTS = 4.0
WALL_THICKNESS_RANGE_MM = (80, 1500)
SIZE_TOL_MM = 1
DETAIL_TOL_MM = 5  # detail spans are scaled from the drawing and rounded
RECT_ASPECT_LINEAR = 2.0

# reason codes (snake case, beyond ReasonCode)
ALIAS_WRONG_KIND = "alias_wrong_kind"
CATEGORY_NOT_REQUESTED = "category_not_requested"
MARK_TEXT_MISMATCH = "mark_text_mismatch"
LEADER_NOT_CONNECTED = "leader_not_connected"
SIZE_CONFLICTS_TABLE = "size_conflicts_table"
THICKNESS_CONFLICTS_TABLE = "thickness_conflicts_table"
ENTITY_SHARED = "entity_shared"
DUPLICATE_MEMBER = "duplicate_member"
NO_BODY = "no_body"
FACES_INVALID = "faces_invalid"
CELL_NOT_IN_ROW = "cell_not_in_row"
LINK_UNVERIFIED = "link_unverified"
MODEL_UNCERTAIN = "model_uncertain"
UNLABELLED_MEMBER = "unlabelled_member"
SHAPE_UNVERIFIED = "shape_unverified"
HEADER_UNVERIFIED = "header_unverified"
AMBIGUOUS_ADJACENCY = "ambiguous_adjacency"

_ALIAS = {"type": "string", "maxLength": 32}
SHEET_MEMBERS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["drawing_id", "members", "table_rows"],
    "properties": {
        "drawing_id": {"type": "string", "maxLength": 64},
        "members": {
            "type": "array",
            "maxItems": 400,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "mark", "mark_text", "body", "uncertain"],
                "properties": {
                    "category": {"type": "string", "enum": [CATEGORIES[c] for c in PILOT_CATEGORIES]},
                    "mark": {"type": ["string", "null"], "maxLength": 40},
                    "mark_text": {"type": ["string", "null"], "maxLength": 32},
                    "leader": {"type": ["string", "null"], "maxLength": 32},
                    "body": {"type": "array", "maxItems": 8, "items": _ALIAS},
                    "faces": {"type": "array", "maxItems": 4, "items": _ALIAS},
                    "shape": {"type": ["string", "null"], "enum": [*SHAPES, None]},
                    "uncertain": {"type": "boolean"},
                    "note": {"type": "string", "maxLength": 300},
                },
            },
        },
        "table_rows": {
            "type": "array",
            "maxItems": 200,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["mark", "mark_cell", "fields", "uncertain"],
                "properties": {
                    "mark": {"type": "string", "maxLength": 40},
                    "mark_cell": _ALIAS,
                    "fields": {
                        "type": "array",
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["field", "cell"],
                            "properties": {"field": {"type": "string", "enum": list(TABLE_FIELDS)}, "cell": _ALIAS},
                        },
                    },
                    "uncertain": {"type": "boolean"},
                    "note": {"type": "string", "maxLength": 300},
                },
            },
        },
        "notes": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 300}},
    },
}
SHEET_MEMBERS_EXAMPLE: Mapping[str, Any] = {
    "drawing_id": "<回显本图 drawing_id>",
    "members": [
        {"category": "墙柱", "mark": "<编号>", "mark_text": "<T别名>", "leader": "<L别名或null>", "body": ["<O或H别名>"],
         "faces": [], "shape": "L形", "uncertain": False, "note": ""},
        {"category": "墙身", "mark": "<编号>", "mark_text": "<T别名>", "leader": None, "body": [],
         "faces": ["<W别名>", "<W别名>"], "shape": None, "uncertain": False, "note": ""},
    ],
    "table_rows": [
        {"mark": "<编号>", "mark_cell": "<G别名>", "fields": [{"field": "纵筋", "cell": "<G别名>"}], "uncertain": False, "note": ""},
    ],
    "notes": [],
}

CONVENTIONS = (
    "定位基准只用两条都有轴号的轴线的交点；无轴号的辅助轴线不作基准。",
    "截面 b 沿 x 方向（左右），h 沿 y 方向（上下）。",
    "墙段在轴线交点处的墙柱或框架柱处截断；夹在墙段中间的一字形墙柱不截断墙段。",
    "同一编号出现在多处的，逐处分别输出，每处一个构件。",
    "不要按对称、行列规律或常识补齐图上没有画出或没有标注的构件。",
    "看不清、对不上或靠推测的，uncertain 写 true，并在 note 里写原因。",
)
RULES = (
    "回答只能引用数据里出现的别名（含义见数据开头“别名”一行：T 文字、O 轮廓或圆、H 填充、K 散线矩形、S 线段、L 引线、W 墙线、G 表格单元格等），不要编造别名。",
    "不要写任何坐标、尺寸、距离或面积数字（note 也不要写）；尺寸、中心、所在轴线交点和偏移由程序根据你给的别名计算。",
    "mark 写编号原文；mark_text 写内容就是这个编号的那条文字的别名；编号用引线指向构件的，leader 写那条引线的别名，否则写 null。",
    "柱和墙柱：body 写组成构件的闭合轮廓、填充或散线矩形的别名（同一个构件的轮廓和填充可以都写）；faces 写空数组。",
    "墙身：faces 写夹出这段墙的两条平行墙线的别名（每侧一条）；body 写空数组；shape 写 null。",
    "shape 只能取：矩形、一字形、L形、T形、十字形、圆形、其它。",
    "table_rows：本图表格里请求类别的每个编号一行；mark_cell 写编号所在单元格，fields 写该编号各项内容所在的单元格（标高、截面、纵筋、箍筋、墙厚、水平分布筋、垂直分布筋、拉筋）。没有表格就给空数组。",
    "drawing_id 必须原样回显本图的 drawing_id。",
)


def _instructions(categories: Sequence[str]) -> str:
    names = "、".join(CATEGORIES[c] for c in categories)
    lines = [
        "一、任务设定",
        "本工具把施工方案和结构施工图对照审查，需要从结构施工图上读出构件。现在请你读下面“三、本图数据”里这一张图的解析数据，"
        f"找出本图上画出并标注的【{names}】构件，指出每个构件由哪些图元组成（编号文字、引线、轮廓/填充或墙线），并把本图表格里这些编号的行对应到单元格。",
        "要找的构件：",
        *(f"- {CATEGORY_TEXT[c]}" for c in categories),
        "固定约定：",
        *(f"- {rule}" for rule in CONVENTIONS),
        "“二、当前图纸信息”说明你正在处理哪一张图；只处理这一张图。",
    ]
    return "\n".join(lines)


def normalize_categories(categories: Iterable[str]) -> tuple[str, ...]:
    by_name = {**{k: k for k in CATEGORIES}, **{v: k for k, v in CATEGORIES.items()}}
    out = []
    for item in categories:
        key = by_name.get(str(item).strip())
        if key is None:
            raise ValueError(f"unknown category {item!r}; use {sorted(by_name)}")
        if key not in out:
            out.append(key)
    if not out:
        raise ValueError("at least one category is needed")
    return tuple(c for c in CATEGORIES if c in out)


class SheetMembersTask(SchemaTask):
    """Which entities of one sheet form which requested members (pilot)."""

    task_id = TASK_ID
    prompt_version = PROMPT_VERSION
    rules_version = RULES_VERSION
    answer_schema = SHEET_MEMBERS_SCHEMA
    answer_example = SHEET_MEMBERS_EXAMPLE
    rules = RULES
    thinking = THINKING

    def __init__(self, categories: Iterable[str] = ("column", "wall_column", "wall"), *, thinking: str = THINKING) -> None:
        self.categories = normalize_categories(categories)
        self.instructions = _instructions(self.categories)
        self.thinking = thinking

    def allowed_refs(self, candidates: Any) -> frozenset[str]:
        """Every handle behind a pack alias (a merged wall line or a table cell has several)."""

        context = getattr(candidates, "context", None) or {}
        value = context.get(CONTEXT_KEY)
        if not isinstance(value, SheetMembersContext):
            return super().allowed_refs(candidates)
        pack = value.pack
        return frozenset(f"cad:{pack.drawing_id}:{h}" for item in pack.aliases.values() for h in item.handles)

    def verify(self, answer: Mapping[str, Any], candidates: Any) -> Sequence[AssistItemResult]:
        return verify_sheet_members(answer, candidates)


def register(registry: Any) -> None:
    """Add the task to an ``AssistRegistry`` (pilot: not part of the tool's default registry)."""

    registry.register(SheetMembersTask())


# --------------------------------------------------------------------------- candidates


@dataclass(frozen=True)
class SheetMembersContext:
    pack: SheetPack
    categories: tuple[str, ...]


def sheet_members_candidates(pack: SheetPack, categories: Iterable[str]) -> AssistCandidates:
    """Section two (this sheet) and three (its data) of the prompt, plus the closed alias table."""

    cats = normalize_categories(categories)
    scale = pack.scale_text or "未写"
    if pack.mm_per_unit is not None:
        scale += f"（已由图面证实：{'、'.join(pack.scale_basis)}）"
    else:
        scale += "（未能由图面证实）"
    info = {
        "drawing_id": pack.drawing_id,
        "标题栏图号": pack.sheet_number,
        "图名": pack.title,
        "视图类型": pack.view_type or "未定",
        "比例": scale,
        "本图视图": [f"{v.title or '未命名'}（{v.kind}）" for v in pack.views],
        "本次要找的构件类别": [CATEGORIES[c] for c in cats],
        "说明": ONLY_THIS_SHEET,
        "回显要求": f"回答的 drawing_id 必须写 {pack.drawing_id}",
    }
    refs = {}
    for alias, item in pack.aliases.items():
        if item.handles:
            refs[alias] = f"cad:{pack.drawing_id}:{item.handles[0]}"
    return AssistCandidates(
        view={"二、当前图纸信息": info, "三、本图数据": list(pack.lines)},
        refs=refs,
        context={CONTEXT_KEY: SheetMembersContext(pack, cats)},
    )


# --------------------------------------------------------------------------- verify


def norm_mark(text: str | None) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    key = mark_key(value)
    if key:
        return key
    value = re.sub(r"[(（][^)）]*[)）]\s*$", "", value)
    key = mark_key(value)
    if key:
        return key
    return re.sub(r"[\s\-_—–~]", "", value).upper()


def _refs(pack: SheetPack, aliases: Iterable[str]) -> list[str]:
    out: list[str] = []
    for alias in aliases:
        item = pack.aliases.get(alias)
        if item is None:
            continue
        out.extend(f"cad:{pack.drawing_id}:{h}" for h in item.handles)
    return list(dict.fromkeys(out))


def _geometry_key(item: PackAlias) -> tuple:
    if item.kind == "hatch" and item.meta.get("same_as"):
        return ("poly", frozenset(item.points))
    if item.kind in ("outline", "hatch", "frame"):
        return ("poly", frozenset(item.points))
    if item.kind == "circle":
        return ("circle", item.points, item.meta.get("diameter"))
    return (item.kind, item.alias)


def _box_union(boxes: Iterable[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    boxes = list(boxes)
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _gap(a: Sequence[float], b: Sequence[float]) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return math.hypot(dx, dy)


def _text_box_distance(point: tuple[float, float], box: Sequence[float]) -> float:
    return _gap(box, (point[0], point[1], point[0], point[1]))


def _body_distance(point: tuple[float, float], body: Sequence[PackAlias]) -> float:
    best = math.inf
    for item in body:
        if item.kind == "circle":
            c = item.points[0]
            best = min(best, max(0.0, math.dist(point, c) - item.meta.get("diameter", 0) / 2))
        elif item.kind == "segment":
            best = min(best, point_segment_distance(point, item.points[0], item.points[1]))
        else:
            best = min(best, polygon_distance(point, item.points))
    return best


def locate(pack: SheetPack, point: tuple[float, float]) -> dict[str, Any] | None:
    """Nearest intersection of two labelled axes of the point's view, and the offsets."""

    view = pack.view_of(point)
    xs = pack.labelled_axes(view, "x") or pack.labelled_axes(None, "x")
    ys = pack.labelled_axes(view, "y") or pack.labelled_axes(None, "y")
    if not xs or not ys:
        return None
    ax = min(xs, key=lambda a: abs(point[0] - a.coord))
    ay = min(ys, key=lambda a: abs(point[1] - a.coord))
    return {"grid": f"{ax.label}/{ay.label}", "offset_x_mm": int(round(point[0] - ax.coord)), "offset_y_mm": int(round(point[1] - ay.coord))}


def geometric_shape(body: Sequence[PackAlias]) -> str | None:
    """Shapes the outline allows: None when it cannot tell (several pieces, many vertices)."""

    polys = {_geometry_key(b) for b in body}
    if len(polys) != 1:
        return None
    item = body[0]
    if item.kind == "circle":
        return "圆形"
    n = len(item.points)
    if n == 4:
        x0, y0, x1, y1 = item.box
        w, h = x1 - x0, y1 - y0
        return "一字形" if max(w, h) >= RECT_ASPECT_LINEAR * max(1, min(w, h)) else "矩形"
    return None


@dataclass
class _Judged:
    item_id: str
    kind: str  # member | row
    verdict: str  # accepted | hint | rejected
    reason: str | None
    payload: dict[str, Any]
    evidence: list[str]
    checks: list[str]
    claims: set[tuple] = field(default_factory=set)
    labelled: bool = False
    signature: tuple = ()


def _context(candidates: Any) -> SheetMembersContext:
    context = getattr(candidates, "context", None) or {}
    value = context.get(CONTEXT_KEY)
    if not isinstance(value, SheetMembersContext):
        raise AssistAnswerRejected(OutcomeReason.TASK_MISMATCH, "candidates carry no sheet pack")
    return value


def verify_sheet_members(answer: Mapping[str, Any], candidates: Any) -> list[AssistItemResult]:
    ctx = _context(candidates)
    pack = ctx.pack
    echo = str(answer.get("drawing_id") or "").strip()
    if echo.upper() != pack.drawing_id.upper():
        raise AssistAnswerRejected(OutcomeReason.TASK_MISMATCH, f"answer is for drawing {echo!r}, not {pack.drawing_id!r}")
    tables = _TableIndex(pack)
    judged: list[_Judged] = []
    for index, entry in enumerate(answer.get("members") or (), start=1):
        judged.append(_judge_member(ctx, tables, f"member:{index}", entry))
    rows = [_judge_row(ctx, tables, f"row:{index}", entry) for index, entry in enumerate(answer.get("table_rows") or (), start=1)]
    _resolve_conflicts(judged)
    _resolve_conflicts(rows)
    return [_result(item) for item in [*judged, *rows]]


def _result(item: _Judged) -> AssistItemResult:
    if item.verdict == "accepted":
        return AssistItemResult.accepted(item.item_id, item.payload, item.evidence, checks=item.checks)
    if item.verdict == "hint":
        return AssistItemResult(item.item_id, ItemState.ABSTAINED, {**item.payload, "hint_reason": item.reason},
                                tuple(item.evidence), tuple(item.checks), item.reason)
    return AssistItemResult.dropped(item.item_id, item.reason or ReasonCode.MALFORMED_ITEM, checks=item.checks)


def _reject(item_id: str, kind: str, reason: str, payload: Mapping[str, Any] | None = None, checks: Sequence[str] = ()) -> _Judged:
    return _Judged(item_id, kind, "rejected", reason, dict(payload or {}), [], list(checks))


def _resolve_conflicts(items: list[_Judged]) -> None:
    """Identical claims: later copies rejected as duplicates. Different claims on one entity: a labelled
    member keeps it over unlabelled ones; among equals every claimant is rejected."""

    seen: dict[tuple, int] = {}
    for i, item in enumerate(items):
        if item.verdict == "rejected" or not item.signature:
            continue
        if item.signature in seen:
            item.verdict, item.reason = "rejected", DUPLICATE_MEMBER if item.kind == "member" else ReasonCode.DUPLICATE_ID
        else:
            seen[item.signature] = i
    owners: dict[tuple, list[int]] = defaultdict(list)
    for i, item in enumerate(items):
        if item.verdict != "rejected":
            for claim in item.claims:
                owners[claim].append(i)
    losers: set[int] = set()
    for claim, idx in owners.items():
        if len(idx) < 2:
            continue
        labelled = [i for i in idx if items[i].labelled]
        if len(labelled) == 1:
            losers.update(i for i in idx if i != labelled[0])
        else:
            losers.update(idx)
    for i in losers:
        items[i].verdict, items[i].reason = "rejected", ENTITY_SHARED if items[i].kind == "member" else ReasonCode.CONFLICT
    # walls: two walls on one stretch of the same centre line
    walls = [i for i, item in enumerate(items) if item.verdict != "rejected" and item.payload.get("category") == "wall"]
    clash: set[int] = set()
    for a_pos, i in enumerate(walls):
        for j in walls[a_pos + 1:]:
            pi, pj = items[i].payload, items[j].payload
            if pi.get("orientation") != pj.get("orientation") or abs(pi["centre_line_mm"] - pj["centre_line_mm"]) > 1:
                continue
            lo, hi = max(pi["run_mm"][0], pj["run_mm"][0]), min(pi["run_mm"][1], pj["run_mm"][1])
            shorter = min(pi["run_mm"][1] - pi["run_mm"][0], pj["run_mm"][1] - pj["run_mm"][0])
            if hi - lo > 0.5 * shorter and not _different_pieces(pi, pj):
                clash.update((i, j))
    for i in clash:
        items[i].verdict, items[i].reason = "rejected", ENTITY_SHARED


def _different_pieces(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    pa, pb = a.get("label_piece_mm"), b.get("label_piece_mm")
    if not pa or not pb:
        return False
    return pa[1] <= pb[0] + 1 or pb[1] <= pa[0] + 1


def _aliases_of(entry: Mapping[str, Any]) -> list[str]:
    out = [entry.get("mark_text"), entry.get("leader")]
    out.extend(entry.get("body") or ())
    out.extend(entry.get("faces") or ())
    return [str(a).strip() for a in out if a not in (None, "")]


def _judge_member(ctx: SheetMembersContext, tables: "_TableIndex", item_id: str, entry: Mapping[str, Any]) -> _Judged:
    pack = ctx.pack
    by_name = {v: k for k, v in CATEGORIES.items()}
    category = by_name.get(str(entry.get("category") or ""))
    base = {"category": category, "mark": entry.get("mark"), "model_shape": entry.get("shape"), "note": entry.get("note") or ""}
    if category is None or category not in ctx.categories:
        return _reject(item_id, "member", CATEGORY_NOT_REQUESTED, base)
    cited = _aliases_of(entry)
    missing = [a for a in cited if a not in pack.aliases]
    if missing:
        return _reject(item_id, "member", ReasonCode.UNKNOWN_ID, {**base, "unknown_aliases": missing})
    checks = [CheckName.CLOSED_IDS]
    mark = str(entry.get("mark") or "").strip() or None
    text_alias = str(entry.get("mark_text") or "").strip() or None
    leader_alias = str(entry.get("leader") or "").strip() or None
    text = pack.aliases.get(text_alias) if text_alias else None
    leader = pack.aliases.get(leader_alias) if leader_alias else None
    if text is not None and text.kind != "text" or leader is not None and leader.kind != "leader":
        return _reject(item_id, "member", ALIAS_WRONG_KIND, base, checks)
    if mark and text is None:
        return _reject(item_id, "member", ReasonCode.LABEL_NOT_IN_EVIDENCE, base, checks)
    if text is not None:
        if not mark or norm_mark(text.text) != norm_mark(mark):
            return _reject(item_id, "member", MARK_TEXT_MISMATCH, {**base, "mark_text_says": text.text}, checks)
        checks.append(CheckName.LABEL_IN_EVIDENCE)
    claims: set[tuple] = set()
    if text is not None:
        claims.add(("text", text.alias))
    if leader is not None:
        claims.add(("leader", leader.alias))
    if category in LINEAR_CATEGORIES:
        judged = _judge_wall(ctx, tables, item_id, entry, base, checks, text, leader)
    else:
        judged = _judge_body(ctx, tables, item_id, entry, base, checks, text, leader)
    judged.claims |= claims
    judged.labelled = text is not None
    judged.evidence = _refs(pack, cited)
    if judged.verdict == "accepted" and entry.get("uncertain") is True:
        judged.verdict, judged.reason = "hint", MODEL_UNCERTAIN
    if judged.verdict == "accepted" and text is None:
        judged.verdict, judged.reason = "hint", UNLABELLED_MEMBER
    return judged


def _judge_body(ctx, tables, item_id, entry, base, checks, text, leader) -> _Judged:
    pack = ctx.pack
    aliases = [str(a).strip() for a in entry.get("body") or ()]
    if not aliases or entry.get("faces"):
        return _reject(item_id, "member", NO_BODY, base, checks)
    body = [pack.aliases[a] for a in aliases]
    if any(b.kind not in BODY_KINDS for b in body):
        return _reject(item_id, "member", ALIAS_WRONG_KIND, base, checks)
    box = _box_union(b.box for b in body)
    w, h = box[2] - box[0], box[3] - box[1]
    centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    where = locate(pack, centre)
    shape_geo = geometric_shape(body)
    payload = {
        **base,
        "shape": entry.get("shape") or shape_geo,
        "size_x_mm": w,
        "size_y_mm": h,
        "centre_mm": [int(round(centre[0])), int(round(centre[1]))],
        "view": pack.view_of(centre),
        **(where or {"grid": None}),
        "body_vertices": sum(len(b.points) for b in body if b.kind != "circle"),
    }
    th = pack.text_height
    verdict, reason = "accepted", None
    if text is not None:
        if leader is not None:
            a, b = leader.points[0], leader.points[-1]
            reach = 1.0 * th
            tip = 0.5 * th
            ok = (_text_box_distance(a, text.box) <= reach and _body_distance(b, body) <= tip) or (
                _text_box_distance(b, text.box) <= reach and _body_distance(a, body) <= tip)
            if not ok:
                return _reject(item_id, "member", LEADER_NOT_CONNECTED, payload, checks)
            checks.append("leader_connects")
        else:
            reach = max(ADJACENT_TEXT_HEIGHTS * th, ADJACENT_PAPER_MM * _mm_per_paper_mm(pack))
            gap = _gap(text.box, box)
            if gap > reach:
                verdict, reason = "hint", LINK_UNVERIFIED
            else:
                rivals = [o for o in pack.aliases.values() if o.kind in ("outline", "circle", "frame") and _geometry_key(o) not in {_geometry_key(b) for b in body}
                          and o.box is not None and _gap(text.box, o.box) < 0.5 * gap]
                if rivals:
                    verdict, reason = "hint", AMBIGUOUS_ADJACENCY
                else:
                    checks.append("mark_adjacent")
    model_shape = entry.get("shape")
    if model_shape and shape_geo and model_shape != shape_geo and not {model_shape, shape_geo} <= {"矩形", "一字形"}:
        if verdict == "accepted":
            verdict, reason = "hint", SHAPE_UNVERIFIED
    if text is not None:
        written = tables.size_of(text.text)
        if written is not None:
            b, hh = written
            if abs(b - w) <= SIZE_TOL_MM and abs(hh - h) <= SIZE_TOL_MM:
                checks.append("size_matches_table")
                payload["table_size"] = f"{b}×{hh}"
            elif abs(b - h) <= SIZE_TOL_MM and abs(hh - w) <= SIZE_TOL_MM:
                payload["table_size"] = f"{b}×{hh}"
                if verdict == "accepted":
                    verdict, reason = "hint", "size_orientation_differs"
            else:
                payload["table_size"] = f"{b}×{hh}"
                return _reject(item_id, "member", SIZE_CONFLICTS_TABLE, payload, checks)
        else:
            detail = tables.detail_of(text.text)
            if detail is not None and _detail_shows(w, h, detail[1]):
                checks.append("size_matches_detail")
    judged = _Judged(item_id, "member", verdict, reason, payload, [], checks)
    judged.claims = {("body", _geometry_key(b)) for b in body}
    judged.signature = (payload["category"], norm_mark(base["mark"]), text.alias if text else None,
                        frozenset(_geometry_key(b) for b in body))
    return judged


def _detail_shows(w: float, h: float, dimensions: Sequence[PackDimension]) -> bool:
    """The outline's width and depth each match a dimension of the section detail, or the distance
    between two dimension ends, along one axis each; either way round (one detail serves turned copies)."""

    def along(size: float, axis: str) -> bool:
        mine = [d for d in dimensions if d.axis == axis]
        ends = sorted({d.lo for d in mine} | {d.hi for d in mine})
        return any(abs(d.value - size) <= DETAIL_TOL_MM for d in mine) or any(
            abs(far - near - size) <= DETAIL_TOL_MM for i, near in enumerate(ends) for far in ends[i + 1:]
        )

    return (along(w, "x") and along(h, "y")) or (along(w, "y") and along(h, "x"))


def _mm_per_paper_mm(pack: SheetPack) -> float:
    return (pack.mm_per_unit or 1.0) / pack.paper_mm_per_unit if pack.paper_mm_per_unit else (pack.mm_per_unit or 1.0)


def _judge_wall(ctx, tables, item_id, entry, base, checks, text, leader) -> _Judged:
    pack = ctx.pack
    faces_alias = [str(a).strip() for a in entry.get("faces") or ()]
    body_alias = [str(a).strip() for a in entry.get("body") or ()]
    if not faces_alias and len(body_alias) == 1:
        sides = _rectangle_sides(pack.aliases[body_alias[0]])
        if sides is None:
            return _reject(item_id, "member", FACES_INVALID, {**base, "why": "body_not_a_thin_rectangle"}, checks)
        g1, g2 = sides
    elif len(faces_alias) != 2 or body_alias:
        return _reject(item_id, "member", FACES_INVALID if faces_alias else NO_BODY, base, checks)
    else:
        faces = [pack.aliases[a] for a in faces_alias]
        if any(f.kind not in FACE_KINDS for f in faces):
            return _reject(item_id, "member", ALIAS_WRONG_KIND, base, checks)
        g1, g2 = (line_geom(f) for f in faces)
    if g1 is None or g2 is None or g1[0] != g2[0]:
        return _reject(item_id, "member", FACES_INVALID, {**base, "why": "not_parallel"}, checks)
    c1, c2 = sorted((g1[1], g2[1]))
    thickness = c2 - c1
    lo = max(g1[2], g2[2])
    hi = min(g1[3], g2[3])
    if not (WALL_THICKNESS_RANGE_MM[0] <= thickness <= WALL_THICKNESS_RANGE_MM[1]) or hi - lo <= 0:
        return _reject(item_id, "member", FACES_INVALID, {**base, "why": "no_overlap_or_thickness"}, checks)
    centre = (c1 + c2) / 2
    orient = g1[0]

    def at(along: float) -> tuple[float, float]:
        return (along, centre) if orient == "H" else (centre, along)

    piece = None
    th = pack.text_height
    if text is not None:
        tc = text.points[0]
        along = tc[0] if orient == "H" else tc[1]
        piece = _label_piece(pack, orient, centre, along, lo, hi)
    payload = {
        **base,
        "shape": None,
        "orientation": orient,
        "thickness_mm": int(thickness),
        "centre_line_mm": int(round(centre)),
        "run_mm": [int(lo), int(hi)],
        "run_start": locate(pack, at(lo)),
        "run_end": locate(pack, at(hi)),
        "label_piece_mm": list(piece) if piece else None,
        "label_piece_start": locate(pack, at(piece[0])) if piece else None,
        "label_piece_end": locate(pack, at(piece[1])) if piece else None,
    }
    verdict, reason = "accepted", None
    if text is not None:
        tc = text.points[0]
        along = tc[0] if orient == "H" else tc[1]
        across = abs((tc[1] if orient == "H" else tc[0]) - centre)
        if leader is not None:
            a, b = leader.points[0], leader.points[-1]

            def on_wall(p: tuple[float, float]) -> bool:
                pa, pc = (p[0], p[1]) if orient == "H" else (p[1], p[0])
                return abs(pc - centre) <= thickness / 2 + 0.5 * th and lo - 0.5 * th <= pa <= hi + 0.5 * th

            ok = (_text_box_distance(a, text.box) <= th and on_wall(b)) or (_text_box_distance(b, text.box) <= th and on_wall(a))
            if not ok:
                return _reject(item_id, "member", LEADER_NOT_CONNECTED, payload, checks)
            checks.append("leader_connects")
        elif lo - th <= along <= hi + th and across <= thickness / 2 + WALL_LABEL_TEXT_HEIGHTS * th:
            checks.append("mark_beside_wall")
        else:
            verdict, reason = "hint", LINK_UNVERIFIED
        if base["category"] == "wall_beam":
            size = tables.size_of(text.text)
            written = size[0] if size is not None else None
        else:
            written = tables.thickness_of(text.text)
        if written is not None:
            payload["table_thickness_mm"] = written
            if abs(written - thickness) > SIZE_TOL_MM:
                return _reject(item_id, "member", THICKNESS_CONFLICTS_TABLE, payload, checks)
            checks.append("thickness_matches_table")
    judged = _Judged(item_id, "member", verdict, reason, payload, [], checks)
    judged.signature = (base["category"], norm_mark(base["mark"]), text.alias if text else None, frozenset(faces_alias or body_alias))
    return judged


FACE_KINDS = frozenset({"wall_line", "segment", "polyline"})
RECTANGLE_KINDS = frozenset({"outline", "frame"})


def line_geom(item: PackAlias) -> tuple[str, float, float, float] | None:
    """``(orientation, coord, from, to)`` of a straight horizontal or vertical line; None otherwise."""

    meta = item.meta or {}
    if item.kind == "wall_line" and meta.get("orientation") in ("H", "V"):
        return meta["orientation"], float(meta["coord"]), float(meta["from"]), float(meta["to"])
    if len(item.points) != 2 or meta.get("arcs"):
        return None
    (x0, y0), (x1, y1) = item.points
    if abs(y0 - y1) <= SIZE_TOL_MM:
        return "H", (y0 + y1) / 2, min(x0, x1), max(x0, x1)
    if abs(x0 - x1) <= SIZE_TOL_MM:
        return "V", (x0 + x1) / 2, min(y0, y1), max(y0, y1)
    return None


def _rectangle_sides(item: PackAlias) -> tuple[tuple[str, float, float, float], ...] | None:
    """The two long sides of a closed axis-aligned rectangle at least twice as long as it is wide
    (a wall segment drawn as one outline), as ``line_geom`` tuples; None for anything else."""

    if item.kind not in RECTANGLE_KINDS or item.box is None or (item.meta or {}).get("arcs"):
        return None
    x0, y0, x1, y1 = item.box
    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    if not 4 <= len(item.points) <= 5 or any(
        min(abs(x - cx) + abs(y - cy) for cx, cy in corners) > SIZE_TOL_MM for x, y in item.points
    ):
        return None
    width, height = x1 - x0, y1 - y0
    if min(width, height) <= 0 or max(width, height) < 2 * min(width, height):
        return None
    if width >= height:
        return ("H", float(y0), float(x0), float(x1)), ("H", float(y1), float(x0), float(x1))
    return ("V", float(x0), float(y0), float(y1)), ("V", float(x1), float(y0), float(y1))


def _label_piece(pack: SheetPack, orient: str, centre: float, along: float, lo: float, hi: float) -> tuple[int, int] | None:
    """Stretch of the wall between the members on either side of its label (second convention)."""

    spans = []
    for item in pack.aliases.values():
        if item.kind not in ("outline", "circle", "frame", "hatch") or item.box is None:
            continue
        x0, y0, x1, y1 = item.box
        if orient == "H" and y0 - 1 <= centre <= y1 + 1:
            spans.append((x0, x1))
        elif orient == "V" and x0 - 1 <= centre <= x1 + 1:
            spans.append((y0, y1))
    before = max([b for a, b in spans if b <= along + 1], default=None)
    after = min([a for a, b in spans if a >= along - 1], default=None)
    if before is None or after is None or after <= before:
        return None
    return int(before), int(after)


# --------------------------------------------------------------------------- tables


_SIZE_RE = re.compile(r"(?<!\d)(\d{3,4})\s*[x×X*]\s*(\d{3,4})(?!\d)")
_INT_RE = re.compile(r"^\s*(\d{2,4})\s*$")


class _TableIndex:
    """Cells of the sheet's tables by mark, with the header relation of a value cell to a mark cell."""

    def __init__(self, pack: SheetPack) -> None:
        self.pack = pack
        self.cells = {c.alias: c for c in pack.cells}
        self.by_table: dict[int, list[PackCell]] = defaultdict(list)
        for cell in pack.cells:
            self.by_table[cell.table].append(cell)

    def mark_cells(self, mark: str) -> list[PackCell]:
        key = norm_mark(mark)
        return [c for c in self.pack.cells if c.text and norm_mark(c.text) == key]

    def related(self, mark_cell: PackCell, cell: PackCell) -> str | None:
        """``row`` (same row band: one mark per row) or ``column`` (overlapping columns: one mark per column)."""

        if cell.table != mark_cell.table:
            return None
        if cell.row <= mark_cell.row + mark_cell.row_span - 1 and mark_cell.row <= cell.row + cell.row_span - 1:
            return "row"
        if cell.col <= mark_cell.col + mark_cell.col_span - 1 and mark_cell.col <= cell.col + cell.col_span - 1:
            return "column"
        return None

    def header_says(self, mark_cell: PackCell, cell: PackCell, field_name: str) -> bool:
        words = FIELD_HEADERS.get(field_name) or ()
        if not words:
            return True
        relation = self.related(mark_cell, cell)
        for other in self.by_table[cell.table]:
            if other is cell or not other.text:
                continue
            if relation == "row":
                header = other.row < mark_cell.row and other.col <= cell.col + cell.col_span - 1 and cell.col <= other.col + other.col_span - 1
            else:
                header = other.col < mark_cell.col and other.row <= cell.row + cell.row_span - 1 and cell.row <= other.row + other.row_span - 1
            if header and any(w.lower() in other.text.lower() for w in words):
                return True
        return False

    def value(self, mark: str, field_name: str) -> str | None:
        found = []
        for mark_cell in self.mark_cells(mark):
            for cell in self.by_table[mark_cell.table]:
                if cell is mark_cell or not cell.text or self.related(mark_cell, cell) is None:
                    continue
                if self.header_says(mark_cell, cell, field_name):
                    found.append(cell.text)
        values = set(found)
        return found[0] if len(values) == 1 else None

    def size_of(self, mark: str) -> tuple[int, int] | None:
        text = self.value(mark, "截面")
        match = _SIZE_RE.search(text or "")
        if match is None or text is None or len(_SIZE_RE.findall(text)) != 1:
            return None
        return int(match.group(1)), int(match.group(2))

    def detail_of(self, mark: str) -> tuple[str, tuple[PackDimension, ...]] | None:
        """The detail sketch drawn as the mark's section (the nearest sketch cell under a section
        header, in the mark's row or column) with its dimensions; None unless exactly one."""

        found: set[str] = set()
        for mark_cell in self.mark_cells(mark):
            near: list[tuple[int, str]] = []
            for cell in self.by_table[mark_cell.table]:
                relation = None if cell is mark_cell else self.related(mark_cell, cell)
                if relation is None or cell.alias not in self.pack.detail_dimensions or not self.header_says(mark_cell, cell, "截面"):
                    continue
                near.append((abs(cell.row - mark_cell.row) if relation == "column" else abs(cell.col - mark_cell.col), cell.alias))
            found.update(alias for distance, alias in near if distance == min(near)[0])
        if len(found) != 1:
            return None
        alias = found.pop()
        return alias, self.pack.detail_dimensions[alias]

    def thickness_of(self, mark: str) -> int | None:
        match = _INT_RE.match(self.value(mark, "墙厚") or "")
        return int(match.group(1)) if match else None


def _judge_row(ctx: SheetMembersContext, tables: _TableIndex, item_id: str, entry: Mapping[str, Any]) -> _Judged:
    pack = ctx.pack
    mark = str(entry.get("mark") or "").strip()
    mark_alias = str(entry.get("mark_cell") or "").strip()
    fields = [f for f in entry.get("fields") or () if isinstance(f, Mapping)]
    cited = [mark_alias, *(str(f.get("cell") or "").strip() for f in fields)]
    base = {"category": "table_row", "mark": mark}
    missing = [a for a in cited if a not in pack.aliases]
    if missing:
        return _reject(item_id, "row", ReasonCode.UNKNOWN_ID, {**base, "unknown_aliases": missing})
    if any(pack.aliases[a].kind != "cell" for a in cited):
        return _reject(item_id, "row", ALIAS_WRONG_KIND, base)
    mark_cell = tables.cells[mark_alias]
    if not mark or norm_mark(mark_cell.text) != norm_mark(mark):
        return _reject(item_id, "row", MARK_TEXT_MISMATCH, {**base, "mark_cell_says": mark_cell.text})
    checks = [CheckName.CLOSED_IDS, CheckName.LABEL_IN_EVIDENCE]
    values: dict[str, str] = {}
    unverified: list[str] = []
    claims = {("cell", mark_alias)}
    for f in fields:
        name, alias = str(f.get("field")), str(f.get("cell")).strip()
        cell = tables.cells[alias]
        if tables.related(mark_cell, cell) is None:
            return _reject(item_id, "row", CELL_NOT_IN_ROW, {**base, "field": name, "cell": alias})
        if not tables.header_says(mark_cell, cell, name):
            unverified.append(name)
        values[name] = cell.text
        if cell.col_span == 1 and cell.row_span == 1 or tables.related(mark_cell, cell) == "row":
            claims.add(("cell", alias, name))
    payload = {**base, "table": mark_cell.table, "values": values, "mark_cell_text": mark_cell.text}
    verdict, reason = "accepted", None
    if unverified:
        verdict, reason = "hint", HEADER_UNVERIFIED
        payload["unverified_fields"] = unverified
    elif entry.get("uncertain") is True:
        verdict, reason = "hint", MODEL_UNCERTAIN
    judged = _Judged(item_id, "row", verdict, reason, payload, _refs(pack, cited), checks)
    judged.claims = {("cell", mark_alias)}
    judged.labelled = True
    judged.signature = ("row", mark_alias, tuple(sorted(values.items())))
    return judged


# --------------------------------------------------------------------------- facts


def member_facts(outcome: Any, pack: SheetPack, task: SheetMembersTask, *, model: str | None) -> dict[str, Any]:
    """The drawing-fact record of one run: verified members and rows, hints, rejections, provenance."""

    def item_dict(item: AssistItemResult) -> dict[str, Any]:
        return {"item_id": item.item_id, **dict(item.payload), "evidence": list(item.evidence_refs), "checks": list(item.checks),
                "call_ref": item.call_ref}

    accepted = [i for i in outcome.items if i.state == ItemState.ACCEPTED]
    hints = [i for i in outcome.items if i.state == ItemState.ABSTAINED and i.payload]
    dropped = [i for i in outcome.items if i.state == ItemState.DROPPED]
    meta = dict(getattr(outcome, "meta", {}) or {})
    return {
        "schema": FACTS_SCHEMA,
        "drawing_id": pack.drawing_id,
        "sheet_number": pack.sheet_number,
        "title": pack.title,
        "coordinates": "real mm, origin at the frame's lower-left corner, x right, y up",
        "provenance": {
            "task_id": task.task_id,
            "prompt_version": task.prompt_version,
            "rules_version": task.rules_version,
            "model": model,
            "pack_hash": pack.pack_hash,
            "pack_version": PACK_VERSION,
            "source_revision": pack.source_revision,
            "categories": [CATEGORIES[c] for c in task.categories],
            "status": str(getattr(outcome, "status", "")),
            "call_refs": sorted({i.call_ref for i in outcome.items if i.call_ref}),
            "prompt_hash": meta.get("prompt_hash"),
        },
        "members": [item_dict(i) for i in accepted if i.item_id.startswith("member:")],
        "table_rows": [item_dict(i) for i in accepted if i.item_id.startswith("row:")],
        "hints": [{**item_dict(i), "reason": i.drop_reason} for i in hints],
        "rejected": [{"item_id": i.item_id, "reason": i.drop_reason, "checks": list(i.checks)} for i in dropped],
    }


# --------------------------------------------------------------------------- the shear-wall tool's recognition task

SHEAR_WALL_TASK_ID = "structure.shear_wall_members"
SHEAR_WALL_PROMPT_VERSION = "sw-2"
SHEAR_WALL_RULES_VERSION = "sw-rules-3"
SHEAR_WALL_CATEGORIES = ("wall", "wall_column", "wall_beam")
ACCOUNT_ITEM = "sheet:account"
ACCOUNT_CATEGORY = "sheet_account"
NOT_IN_PLAN_VIEW = "not_in_plan_view"
ROW_OUTSIDE_WALL_TABLES = "row_outside_wall_tables"
HINTS_KEPT = 60
VERIFIED = "verified"
UNVERIFIED = "unverified"
# a table of the task: its title names a wall member (墙身表, 墙柱表, 墙梁表, 剪力墙…, 连梁表…)
WALL_TABLE_WORDS = ("墙", "连梁", "暗梁", "边框梁")

SHEAR_WALL_PURPOSE = (
    "本工具是剪力墙工具：从结构施工图上提取剪力墙——墙身（Q）每一段的编号、墙厚、走向和起止范围，"
    "墙柱（约束边缘构件、构造边缘构件、非边缘暗柱等）每一处的编号、截面形状和位置，墙梁（连梁、暗梁、边框梁）每一处的编号和位置，"
    "以及本图墙身表、墙柱表、墙梁表里每个编号的内容；审查时拿它和施工方案对照。"
    "现在请读下面“三、本图数据”里这一张图的解析数据，找出本图上画出的【{names}】，指出每个构件由哪些图元组成"
    "（编号文字、引线、墙柱的轮廓/填充、墙身和墙梁的两条边线），并把本图墙身表、墙柱表、墙梁表里每个编号的行对应到单元格"
    "（框架柱的柱表、框架梁的梁表不在本工具范围内）。"
)
SHEAR_WALL_CONVENTIONS = (
    *CONVENTIONS,
    "图上画出、但没有编号的剪力墙段（例如水池池壁），mark 和 mark_text 写 null 照样输出（程序把它列为待核对线索）；看不出是不是墙的不要输出。",
)
SHEAR_WALL_RULES = (
    *RULES[:3],
    "墙柱：body 写组成墙柱的闭合轮廓、填充或散线矩形的别名（同一个墙柱的轮廓和填充可以都写）；faces 写空数组。",
    "墙身、墙梁：faces 写夹出这一段的两条平行线的别名（每侧一条：W 墙线、S 线段或只有两个点的 P 直线），body 写空数组；"
    "这一段若整段画成一个闭合细长矩形，faces 写空数组、body 只写这个矩形的别名（O 或 K）；shape 写 null。",
    RULES[5],
    "table_rows：本图墙身表、墙柱表、墙梁表里的每个编号一行；mark_cell 写编号所在单元格，fields 写该编号各项内容所在的单元格"
    "（标高、截面、纵筋、箍筋、墙厚、水平分布筋、垂直分布筋、拉筋）。没有这些表就给空数组。",
    RULES[7],
)


def _purpose_instructions(purpose: str, categories: Sequence[str], conventions: Sequence[str]) -> str:
    names = "、".join(CATEGORIES[c] for c in categories)
    lines = [
        "一、任务设定",
        purpose.format(names=names),
        "要找的构件：",
        *(f"- {CATEGORY_TEXT[c]}" for c in categories),
        "固定约定：",
        *(f"- {rule}" for rule in conventions),
        "“二、当前图纸信息”说明你正在处理哪一张图；只处理这一张图。",
    ]
    return "\n".join(lines)


def _task_schema(categories: Sequence[str], fields: Sequence[str]) -> dict[str, Any]:
    import copy

    schema = copy.deepcopy(dict(SHEET_MEMBERS_SCHEMA))
    member = schema["properties"]["members"]["items"]["properties"]
    member["category"]["enum"] = [CATEGORIES[c] for c in categories]
    row = schema["properties"]["table_rows"]["items"]["properties"]["fields"]["items"]["properties"]
    row["field"]["enum"] = list(fields)
    return schema


def _task_example(categories: Sequence[str]) -> dict[str, Any]:
    members = []
    for category in categories:
        name = CATEGORIES[category]
        if category in LINEAR_CATEGORIES:
            members.append({"category": name, "mark": "<编号或null>", "mark_text": "<T别名或null>", "leader": None, "body": [],
                            "faces": ["<W或S别名>", "<W或S别名>"], "shape": None, "uncertain": False, "note": ""})
        else:
            members.append({"category": name, "mark": "<编号>", "mark_text": "<T别名>", "leader": "<L别名或null>",
                            "body": ["<O或H别名>"], "faces": [], "shape": "L形", "uncertain": False, "note": ""})
    return {
        "drawing_id": "<回显本图 drawing_id>",
        "members": members,
        "table_rows": [{"mark": "<编号>", "mark_cell": "<G别名>", "fields": [{"field": "墙厚", "cell": "<G别名>"}],
                        "uncertain": False, "note": ""}],
        "notes": [],
    }


class ShearWallTask(SheetMembersTask):
    """The shear-wall tool's recognition task (``extract.structure_wall_band_extractor``): 墙身,
    墙柱 and 墙梁 of one sheet with the rows of its wall, wall-column and wall-beam tables, on
    the shared pack and checks (``verify_sheet_members``: a wall's thickness against the wall
    table, a wall column's size against the wall-column table when that table writes one or
    against the dimensions of the section detail it draws, a wall beam's width against the
    wall-beam table).

    Beyond the shared checks: a table row is the task's when its table's title names a wall
    member or its mark is one of the answer's members, else it is a hint
    (``row_outside_wall_tables``); a member drawn inside a table or a detail and in no plan
    is a hint (``not_in_plan_view``). Accepted items get their first evidence ref as subject.
    Every usable run ends with one accepted ``sheet:account`` item: what was read (counts,
    pack hash, the plan views and labelled axes positions are measured on) and the hints and
    rejection reasons, so a stored run tells "read, nothing found" from "not read", and the
    hints stay listed as clues."""

    task_id = SHEAR_WALL_TASK_ID
    prompt_version = SHEAR_WALL_PROMPT_VERSION
    rules_version = SHEAR_WALL_RULES_VERSION
    task_label = "剪力墙识图"

    def __init__(self, *, thinking: str = THINKING) -> None:
        self.categories = SHEAR_WALL_CATEGORIES
        self.instructions = _purpose_instructions(SHEAR_WALL_PURPOSE, self.categories, SHEAR_WALL_CONVENTIONS)
        self.rules = SHEAR_WALL_RULES
        self.answer_schema = _task_schema(self.categories, TABLE_FIELDS)
        self.answer_example = _task_example(self.categories)
        self.thinking = thinking

    def verify(self, answer: Mapping[str, Any], candidates: Any) -> Sequence[AssistItemResult]:
        return finish_recognition(verify_sheet_members(answer, candidates), _context(candidates).pack)


def shear_wall_task() -> ShearWallTask:
    return ShearWallTask()


def member_point(payload: Mapping[str, Any]) -> tuple[float, float] | None:
    if payload.get("category") in LINEAR_CATEGORIES and payload.get("run_mm"):
        lo, hi = payload["run_mm"]
        along, across = (lo + hi) / 2, payload["centre_line_mm"]
        return (along, across) if payload.get("orientation") == "H" else (across, along)
    centre = payload.get("centre_mm")
    return (float(centre[0]), float(centre[1])) if centre else None


def _views_at(pack: SheetPack, point: tuple[float, float]) -> list[PackView]:
    return [view for view in pack.views if view.box[0] <= point[0] <= view.box[2] and view.box[1] <= point[1] <= view.box[3]]


def _in_plan_view(pack: SheetPack, payload: Mapping[str, Any]) -> bool:
    point = member_point(payload)
    if point is None:
        return True
    views = _views_at(pack, point)
    return not views or any(view.kind == "plan" for view in views)


def _wall_tables(pack: SheetPack) -> set[int]:
    """The tables whose title (their view's) names a wall member."""

    out: set[int] = set()
    for cell in pack.cells:
        x0, y0, x1, y1 = cell.box
        views = _views_at(pack, ((x0 + x1) / 2, (y0 + y1) / 2))
        if any(view.kind != "plan" and any(word in (view.title or "") for word in WALL_TABLE_WORDS) for view in views):
            out.add(cell.table)
    return out


def _hint_entry(item: AssistItemResult) -> dict[str, Any]:
    payload = dict(item.payload)
    reason = payload.pop("hint_reason", None) or item.drop_reason
    return {"item_id": item.item_id, **payload, "reason": reason, "checks": list(item.checks), "evidence_refs": list(item.evidence_refs)}


def _sheet_grid(pack: SheetPack) -> dict[str, Any]:
    """The sheet's plan views and labelled axes (real mm, pack origin) the run's positions are
    measured on, so readings of two sheets can be laid over each other by their shared axes."""

    return {
        "plan_views": [[view.key, *view.box] for view in pack.views if view.kind == "plan"],
        "axes": [[axis.label, axis.orientation, axis.coord, axis.view] for axis in pack.axes if axis.label],
    }


def _anchor_ref(pack: SheetPack) -> str:
    for alias in sorted(pack.aliases):
        item = pack.aliases[alias]
        if item.handles:
            return f"cad:{pack.drawing_id}:{item.handles[0]}"
    return f"cad:{pack.drawing_id}:0"


def _as_hint(item: AssistItemResult, reason: str) -> AssistItemResult:
    return AssistItemResult(item.item_id, ItemState.ABSTAINED, {**item.payload, "hint_reason": reason}, item.evidence_refs,
                            item.checks, reason)


def finish_recognition(results: Sequence[AssistItemResult], pack: SheetPack) -> list[AssistItemResult]:
    """The task-level checks and the run's ``sheet:account`` item (see ``ShearWallTask``)."""

    import dataclasses

    marks = {
        norm_mark(str(item.payload.get("mark") or "")) for item in results
        if item.item_id.startswith("member:") and item.state in (ItemState.ACCEPTED, ItemState.ABSTAINED) and item.payload
    } - {""}
    wall_tables = _wall_tables(pack)
    out: list[AssistItemResult] = []
    hints: list[dict[str, Any]] = []
    rejected: dict[str, int] = defaultdict(int)
    for item in results:
        if item.item_id.startswith("row:") and item.state == ItemState.ACCEPTED:
            if item.payload.get("table") not in wall_tables and norm_mark(str(item.payload.get("mark") or "")) not in marks:
                item = _as_hint(item, ROW_OUTSIDE_WALL_TABLES)
        if item.item_id.startswith("member:") and item.state == ItemState.ACCEPTED and not _in_plan_view(pack, item.payload):
            item = _as_hint(item, NOT_IN_PLAN_VIEW)
        if item.state == ItemState.ACCEPTED and item.evidence_refs:
            item = dataclasses.replace(item, subject_ref=item.evidence_refs[0], payload={**item.payload, "checks": list(item.checks)})
        elif item.state == ItemState.ABSTAINED and item.payload:
            hints.append(_hint_entry(item))
        elif item.state == ItemState.DROPPED:
            rejected[str(item.drop_reason)] += 1
        out.append(item)
    accepted = [item for item in out if item.state == ItemState.ACCEPTED]
    anchor = _anchor_ref(pack)
    account = {
        "category": ACCOUNT_CATEGORY,
        "drawing_id": pack.drawing_id,
        "sheet_number": pack.sheet_number,
        "title": pack.title,
        "pack_hash": pack.pack_hash,
        "pack_version": PACK_VERSION,
        "source_revision": pack.source_revision,
        "counts": {
            "members": sum(1 for item in accepted if item.item_id.startswith("member:")),
            "table_rows": sum(1 for item in accepted if item.item_id.startswith("row:")),
            "hints": len(hints),
            "rejected": sum(rejected.values()),
        },
        "rejected": dict(sorted(rejected.items())),
        "hints": hints[:HINTS_KEPT],
        "hints_more": max(0, len(hints) - HINTS_KEPT),
        "grid": _sheet_grid(pack),
    }
    out.append(AssistItemResult.accepted(ACCOUNT_ITEM, account, [anchor], checks=("drawing_echo",), subject_ref=anchor))
    return out


__all__ = [
    "ACCOUNT_CATEGORY",
    "ACCOUNT_ITEM",
    "CATEGORIES",
    "NOT_IN_PLAN_VIEW",
    "ONLY_THIS_SHEET",
    "PROMPT_VERSION",
    "ROW_OUTSIDE_WALL_TABLES",
    "SHEAR_WALL_CATEGORIES",
    "SHEAR_WALL_PROMPT_VERSION",
    "SHEAR_WALL_RULES_VERSION",
    "SHEAR_WALL_TASK_ID",
    "SHEET_MEMBERS_EXAMPLE",
    "SHEET_MEMBERS_SCHEMA",
    "ShearWallTask",
    "SheetMembersContext",
    "SheetMembersTask",
    "TASK_ID",
    "UNVERIFIED",
    "VERIFIED",
    "finish_recognition",
    "line_geom",
    "locate",
    "member_facts",
    "member_point",
    "norm_mark",
    "register",
    "shear_wall_task",
    "sheet_members_candidates",
    "verify_sheet_members",
]
