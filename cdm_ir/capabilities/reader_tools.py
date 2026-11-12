"""Shared plumbing of the read-only member tools that answer from the rule readers
(``extract.beam_extractor``, ``extract.foundation_extractor``).

The readers (``cdm_ir.scene3d.sources`` and the plan readers under ``readers/``) are used through
their public functions only. A read is cached per sheet set (``skeleton_cache_key``) so one drawing
read by several calls, or by several drawings of one call in parallel, is read once. Positions are
named by the axis grid (``2+400/C-90``: axis 2 plus 400 mm, axis C minus 90 mm); evidence is the
drawing id with the CAD handles ``review.findings.record`` boxes. Nothing is written to Ground.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from cdm_ir.capabilities.envelope import empty_counts, wrap_empty, wrap_ok, wrap_truncated
from cdm_ir.capabilities.paging import limit_warnings
from cdm_ir.disciplines.structure.extractors.readers import skeleton as sk
from cdm_ir.disciplines.structure.extractors.readers.entities import on_cache_clear
from cdm_ir.disciplines.structure.extractors.readers.marks import mark_key
from cdm_ir.kernel.contracts import stable_id
from cdm_ir.scene3d.cards import component_id

PAGE_LIMIT_DEFAULT = 20
PAGE_LIMIT_MAX = 40
HANDLES_MAX = 8
READS_KEPT = 16
MAIN_FRAME = "main"

_READS: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_BUILDING: dict[tuple[Any, ...], threading.Lock] = {}
_LOCK = threading.Lock()


def _clear() -> None:
    with _LOCK:
        _READS.clear()
        _BUILDING.clear()


on_cache_clear(_clear)


def cached(port: Any, name: str, build: Callable[[], Any]) -> Any:
    """``build()`` once per sheet set of ``port`` and ``name``; concurrent callers wait for one build."""

    key = (name, id(port)) + tuple(sk.skeleton_cache_key(port))
    with _LOCK:
        if key in _READS:
            _READS.move_to_end(key)
            return _READS[key]
        lock = _BUILDING.setdefault(key, threading.Lock())
    with lock:
        with _LOCK:
            if key in _READS:
                return _READS[key]
        value = build()
        with _LOCK:
            _READS[key] = value
            _BUILDING.pop(key, None)
            while len(_READS) > READS_KEPT:
                _READS.popitem(last=False)
        return value


def same_mark(wanted: str | None, mark: Any) -> bool:
    """``mark`` is ``wanted`` (normalised: KL-1 is KL1, KL1 is not KL10); no ``wanted`` keeps all."""

    if not wanted:
        return True
    text = str(mark or "").strip()
    if not text:
        return False
    left, right = mark_key(wanted), mark_key(text)
    if left and right:
        return left == right
    return _folded(wanted) == _folded(text)


def _folded(text: str) -> str:
    return "".join(ch for ch in str(text).upper() if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def mark_order(mark: Any) -> tuple[Any, ...]:
    """Natural order of marks: KL2 before KL10, letters first."""

    text = str(mark or "")
    parts: list[Any] = []
    number = ""
    for ch in text:
        if ch.isdigit():
            number += ch
            continue
        if number:
            parts.append((1, int(number), ""))
            number = ""
        parts.append((0, 0, ch))
    if number:
        parts.append((1, int(number), ""))
    return (text == "", tuple(parts))


def grid_text(skeleton: Any, frame_id: str | None, point: Sequence[float] | None) -> str | None:
    if skeleton is None or not frame_id or not point or len(point) < 2:
        return None
    try:
        return skeleton.grid_ref(frame_id, float(point[0]), float(point[1])).text or None
    except Exception:  # a frame without axes names no position; the item keeps its coordinates
        return None


def handles(*groups: Any, limit: int = HANDLES_MAX) -> list[str]:
    """The handles of ``groups`` (strings, lists, nested lists or dicts of them), in order, once each."""

    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            text = value.strip().upper()
            if text and text not in found:
                found.append(text)
        elif isinstance(value, Mapping):
            for item in value.values():
                walk(item)
        elif isinstance(value, Iterable):
            for item in value:
                walk(item)

    for group in groups:
        walk(group)
    return found[:limit]


def evidence(drawing_id: str | None, *groups: Any, limit: int = HANDLES_MAX) -> dict[str, Any] | None:
    cited = handles(*groups, limit=limit)
    if not drawing_id or not cited:
        return None
    return {"drawing_id": drawing_id, "handles": cited}


def scene_id(family: str, reader_id: Any) -> str | None:
    """The 3D component id of a reader card (``cdm_ir.scene3d`` derives it the same way)."""

    text = str(reader_id or "").strip()
    if not text:
        return None
    try:
        return component_id(family, text)
    except Exception:  # an unknown family has no 3D card
        return None


def raft_scene_id(project_ref: str | None, mark: Any) -> str | None:
    """The 3D id of a marked raft: the scene keys it by the slab extractor's ``slab_instance`` fact."""

    key = mark_key(str(mark or ""))
    if not project_ref or not key:
        return None
    return scene_id("raft", stable_id("ground.slab-instance", project_ref, key))


def project_ref(context: Any) -> str | None:
    scope = getattr(context, "scope", None) or getattr(getattr(context, "action", None), "scope", None)
    value = scope.get("project_ref") if isinstance(scope, Mapping) else getattr(scope, "project_ref", None)
    text = str(value or "").strip()
    return text or None


def metres(value: Any) -> str:
    try:
        return f"{float(value):+.3f}".replace("+", "")
    except (TypeError, ValueError):
        return "?"


def page_args(parameters: Mapping[str, Any]) -> tuple[int, int, int | None]:
    page = parameters.get("page")
    page = page if isinstance(page, int) and not isinstance(page, bool) and page > 0 else 1
    requested = parameters.get("limit")
    requested = requested if isinstance(requested, int) and not isinstance(requested, bool) and requested > 0 else None
    limit = min(requested or PAGE_LIMIT_DEFAULT, PAGE_LIMIT_MAX)
    return page, limit, requested


def paged(
    capability_id: str,
    summary: str,
    data: dict[str, Any],
    items: Sequence[Mapping[str, Any]],
    *,
    page: int,
    limit: int,
    requested: int | None,
    args: Mapping[str, Any],
    warnings: list[str] | None = None,
    hints: list[dict[str, Any]] | None = None,
    items_key: str = "items",
) -> dict[str, Any]:
    """One drawing's page of ``items``: the envelope with ``data[items_key]``, the cursor and the
    hint that turns the page."""

    warnings = list(warnings or ())
    hints = list(hints or ())
    total = len(items)
    shown = list(items[(page - 1) * limit: page * limit])
    more = page * limit < total
    if requested is not None:
        warnings[:0] = limit_warnings(requested, PAGE_LIMIT_MAX, more=f"继续翻页请用 page = {page + 1}。" if more else "")
    if more:
        hints.insert(0, {
            "tool": capability_id,
            "why": f"还有 {total - page * limit} 条未显示，翻到第 {page + 1} 页",
            "args": {**args, "page": page + 1},
        })
    cursor = {"page": page, "limit": limit, "next": page + 1 if more else None}
    data = {**data, items_key: [dict(item) for item in shown]}
    if not shown:
        if total:
            warnings.append(f"page {page} 超出范围：共 {total} 条、{-(-total // limit)} 页。")
        return wrap_empty(capability_id, summary, data, total=total, page=cursor, warnings=warnings, next_hints=hints[:3])
    counts = empty_counts(total=total, returned=len(shown), truncated=more)
    wrap = wrap_truncated if more else wrap_ok
    return wrap(capability_id, summary, data, counts=counts, page=cursor, warnings=warnings, next_hints=hints[:3])


def drop_empty(value: Mapping[str, Any]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if item not in (None, "", [], {})}


__all__ = [
    "MAIN_FRAME",
    "PAGE_LIMIT_DEFAULT",
    "PAGE_LIMIT_MAX",
    "cached",
    "drop_empty",
    "evidence",
    "grid_text",
    "handles",
    "mark_order",
    "metres",
    "page_args",
    "paged",
    "project_ref",
    "raft_scene_id",
    "same_mark",
    "scene_id",
]
