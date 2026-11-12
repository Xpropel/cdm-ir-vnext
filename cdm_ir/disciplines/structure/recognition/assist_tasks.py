"""The shear-wall tool's recognition task (docs/llm-assisted-tools-architecture.md §2.6, §3.1):
``structure.shear_wall_members`` (``extract.structure_wall_band_extractor``). The model reads one
sheet's data pack (``sheet_pack``) and names the entities of every 墙身, 墙柱 and 墙梁 drawn on it
and the cells of every row of its wall, wall-column and wall-beam tables; code checks every
answer (``sheet_members``).

A drawing-scope task, on by default wherever the project has assist switched on: the prewarm
reads every sheet with shear-wall content once after the drawings are imported, and the tool
given such a sheet not yet read asks for it (``AssistOverlay.demand``). Which sheets have
shear-wall content is decided from the reader's views (kind, view type, title, labelled axes),
never from drawing numbers:

1. a wall sheet: one of its plans or tables is titled with 墙 (墙柱平面定位图, 墙身配筋表, 剪力墙平面图…);
2. a sheet that shows the same walls: one of its plans has every labelled axis of a wall sheet's
   plan and lies at a level those walls reach — the wall plan's title gives their level range
   (``基础顶面至标高-0.050m`` …), and a plan qualifies when it is a foundation plan and the range
   starts at the foundation, when its own range (``基础顶面至标高7.750m``) overlaps it, or when it
   is drawn at the range's top (``标高-0.050m处…``: the floor the walls carry).

Builders are pure: they read the compiler sheets and write nothing.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers.sheet_members import (
    SHEAR_WALL_CATEGORIES,
    shear_wall_task,
    sheet_members_candidates,
)
from cdm_ir.llm.assist import AssistCandidates

WALL_WORD = "墙"
FOUNDATION = float("-inf")
LEVEL_TOL_M = 0.001
_LEVEL = r"(基础顶面?|[-+±]?\d+(?:\.\d+)?)"
_RANGE_RE = re.compile(_LEVEL + r"\s*(?:m|米)?\s*(?:处)?\s*[至~～]\s*(?:标高\s*)?" + _LEVEL)
_AT_RE = re.compile(r"标高\s*" + _LEVEL + r"\s*(?:m|米)?\s*处")
_CACHE_SIZE = 64


@dataclass(frozen=True, slots=True)
class ViewInfo:
    kind: str
    view_type: str | None
    title: str
    x_labels: frozenset[str]
    y_labels: frozenset[str]


@dataclass(frozen=True, slots=True)
class WallBand:
    """The level range and the axes of a wall sheet's plan."""

    low: float
    high: float
    x_labels: frozenset[str]
    y_labels: frozenset[str]


_lock = threading.Lock()
_views_cache: OrderedDict[Any, tuple[ViewInfo, ...]] = OrderedDict()
_bands_cache: OrderedDict[Any, tuple[WallBand, ...]] = OrderedDict()


def _remember(cache: OrderedDict, key: Any, value: Any) -> Any:
    with _lock:
        cache[key] = value
        while len(cache) > _CACHE_SIZE:
            cache.popitem(last=False)
    return value


def _token(port: Any, drawing_id: str) -> Any:
    token_of = getattr(port, "cache_token", None)
    token = token_of(drawing_id) if callable(token_of) else None
    try:
        hash(token)
    except TypeError:
        return None
    return token


def sheet_views(port: Any, drawing_id: str) -> tuple[ViewInfo, ...]:
    """The reader's views of one sheet (kind, view type, title, labelled axes)."""

    token = _token(port, drawing_id)
    key = (id(port), drawing_id, token) if token is not None else None
    if key is not None:
        with _lock:
            if key in _views_cache:
                return _views_cache[key]
    from cdm_ir.disciplines.structure.extractors.readers.entities import load_sheet
    from cdm_ir.disciplines.structure.extractors.readers.subviews import split_sheet

    views = tuple(
        ViewInfo(
            str(view.kind), view.view_type, _title(view),
            frozenset(a.label for a in view.axes if a.label and a.orientation == "vertical"),
            frozenset(a.label for a in view.axes if a.label and a.orientation != "vertical"),
        )
        for view in split_sheet(load_sheet(port, drawing_id)).views
    )
    return _remember(_views_cache, key, views) if key is not None else views


def _title(view: Any) -> str:
    title = getattr(view, "title", None)
    return str(getattr(title, "text", title) or "")


def _level(text: str) -> float:
    if text.startswith("基础"):
        return FOUNDATION
    return float(text.replace("±", ""))


def level_range(title: str) -> tuple[float, float] | None:
    match = _RANGE_RE.search(title)
    if match is None:
        return None
    low, high = _level(match.group(1)), _level(match.group(2))
    return (low, high) if low <= high else (high, low)


def level_at(title: str) -> float | None:
    match = _AT_RE.search(title)
    return _level(match.group(1)) if match is not None and not _RANGE_RE.search(title) else None


def wall_sheet(views: Sequence[ViewInfo]) -> bool:
    """Rule 1: a plan or a table titled with 墙."""

    return any(view.kind in ("plan", "schedule") and WALL_WORD in view.title for view in views)


def wall_bands(port: Any) -> tuple[WallBand, ...]:
    """The level ranges and axes of every wall sheet's plans (rule 2's reference)."""

    drawings = tuple(port.drawing_ids())
    tokens = tuple(_token(port, drawing) for drawing in drawings)
    key = (id(port), drawings, tokens) if all(token is not None for token in tokens) else None
    if key is not None:
        with _lock:
            if key in _bands_cache:
                return _bands_cache[key]
    bands: list[WallBand] = []
    for drawing in drawings:
        views = sheet_views(port, drawing)
        if not wall_sheet(views):
            continue
        for view in views:
            span = level_range(view.title) if view.kind == "plan" else None
            if span is not None:
                bands.append(WallBand(span[0], span[1], view.x_labels, view.y_labels))
    found = tuple(dict.fromkeys(bands))
    return _remember(_bands_cache, key, found) if key is not None else found


def shows_band(view: ViewInfo, band: WallBand) -> bool:
    """Rule 2 for one plan: the band's axes and a level the band's walls reach."""

    if view.kind != "plan" or not (band.x_labels <= view.x_labels and band.y_labels <= view.y_labels):
        return False
    if view.view_type == "foundation_plan" and band.low == FOUNDATION:
        return True
    span = level_range(view.title)
    if span is not None:
        return span[0] < band.high - LEVEL_TOL_M and span[1] > band.low + LEVEL_TOL_M
    at = level_at(view.title)
    return at is not None and abs(at - band.high) <= LEVEL_TOL_M


def shear_wall_sheet(port: Any, drawing_id: str) -> bool:
    views = sheet_views(port, drawing_id)
    if wall_sheet(views):
        return True
    plans = [view for view in views if view.kind == "plan"]
    return bool(plans) and any(shows_band(view, band) for band in wall_bands(port) for view in plans)


def shear_wall_builder(request: Any) -> AssistCandidates | None:
    from cdm_ir.disciplines.structure.extractors.readers.sheet_pack import build_sheet_pack

    port = getattr(request, "entities", None)
    drawing_id = getattr(request, "drawing_id", None)
    if port is None or not drawing_id or not shear_wall_sheet(port, str(drawing_id)):
        return None
    return sheet_members_candidates(build_sheet_pack(port, str(drawing_id)), SHEAR_WALL_CATEGORIES)


def register(registry: Any, *, enabled_by_default: bool = True, replace: bool = False) -> Any:
    return registry.register(
        shear_wall_task(),
        enabled_by_default=enabled_by_default,
        scope="drawing",
        builder=shear_wall_builder,
        description="剪力墙工具的识图：一张图上的墙身、墙柱、墙梁由哪些图元组成，及本图墙身表/墙柱表/墙梁表的行（代码逐条核对）",
        replace=replace,
    )


__all__ = [
    "ViewInfo",
    "WallBand",
    "level_at",
    "level_range",
    "register",
    "shear_wall_builder",
    "shear_wall_sheet",
    "sheet_views",
    "shows_band",
    "wall_bands",
    "wall_sheet",
]
