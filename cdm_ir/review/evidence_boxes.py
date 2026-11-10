"""Resolve review evidence to sheet boxes: CAD handles via presenter-view, fact refs via Ground.

Boxes are raw DWG world coordinates (y up), the frame of presenter-view entity
bboxes and of the desktop hit index. Coordinates never come from the model:
callers pass a drawing id plus handles or Ground fact refs and get boxes back.
"""

from __future__ import annotations

import json
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from cdm_ir.evidence.linetype_resolve import raw_handle_key


Box = tuple[float, float, float, float]

BOX_DECIMALS = 4
FOCUS_PADDING_RATIO = 0.25
FOCUS_MIN_SIDE_RATIO = 0.04
SHEET_CACHE_LIMIT = 40
_FORMAL_NUMBER = re.compile(r"^\s*0*(\d+)\s*/\s*0*(\d+)\s*$")
_DRAWING_REF_PREFIX = "drawing:"

_SHEET_CACHE: OrderedDict[tuple[str, str], tuple[tuple[int, int], "SheetBoxes"]] = OrderedDict()
_CATALOG_CACHE: dict[str, tuple[tuple[int, ...], dict[str, "DrawingInfo"]]] = {}
_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class SheetBoxes:
    drawing_id: str
    frame_bbox: Box | None
    handle_boxes: Mapping[str, Box]


@dataclass(frozen=True, slots=True)
class HandleResolution:
    drawing_id: str
    frame_bbox: Box | None
    sheet_found: bool
    boxes: Mapping[str, Box]
    unresolved: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FactBox:
    fact_ref: str
    drawing_id: str
    drawing_title: str
    handle: str
    box: Box | None


@dataclass(frozen=True, slots=True)
class DrawingInfo:
    drawing_id: str
    title: str = ""
    number: str = ""
    aliases: tuple[str, ...] = field(default=())


def normalize_handle(raw: Any) -> str:
    """Canonical CAD handle (upper hex, no leading zeros); ``cad-entity:<d>:<h>`` accepted."""

    if isinstance(raw, str):
        text = raw.strip()
        if text.casefold().startswith("cad-entity:"):
            text = text.rsplit(":", 1)[-1]
        return raw_handle_key(text)
    return raw_handle_key(raw)


def coerce_box(raw: Any) -> Box | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    if any(isinstance(item, bool) for item in raw):
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in raw)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x0, y0, x1, y1)):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def union_boxes(boxes: Iterable[Any]) -> Box | None:
    found: Box | None = None
    for raw in boxes:
        box = coerce_box(raw)
        if box is None:
            continue
        if found is None:
            found = box
        else:
            found = (
                min(found[0], box[0]), min(found[1], box[1]),
                max(found[2], box[2]), max(found[3], box[3]),
            )
    return found


def clamp_box(box: Box, frame: Box | None) -> Box | None:
    """Intersect with the sheet frame; None when the box lies outside it."""

    if frame is None:
        return box
    x0, y0 = max(box[0], frame[0]), max(box[1], frame[1])
    x1, y1 = min(box[2], frame[2]), min(box[3], frame[3])
    if x0 > x1 or y0 > y1:
        return None
    return (x0, y0, x1, y1)


def box_list(box: Box) -> list[float]:
    return [round(float(value), BOX_DECIMALS) for value in box]


def focus_bbox(
    boxes: Iterable[Any],
    frame: Box | None,
    *,
    padding: float = FOCUS_PADDING_RATIO,
    min_side_ratio: float = FOCUS_MIN_SIDE_RATIO,
) -> list[float] | None:
    """Union of ``boxes`` padded on every side, at least a minimum size, kept inside the frame."""

    union = union_boxes(boxes)
    if union is None:
        return None
    x0, y0, x1, y1 = union
    width = (x1 - x0) * (1.0 + 2.0 * padding)
    height = (y1 - y0) * (1.0 + 2.0 * padding)
    if frame is not None:
        min_side = min(frame[2] - frame[0], frame[3] - frame[1]) * min_side_ratio
    else:
        min_side = max(x1 - x0, y1 - y0, 1.0) * min_side_ratio
    width = max(width, min_side)
    height = max(height, min_side)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    left, right = cx - width / 2.0, cx + width / 2.0
    bottom, top = cy - height / 2.0, cy + height / 2.0
    if frame is not None:
        left, right = _fit_span(left, right, frame[0], frame[2])
        bottom, top = _fit_span(bottom, top, frame[1], frame[3])
    return box_list((left, bottom, right, top))


def _fit_span(low: float, high: float, lower: float, upper: float) -> tuple[float, float]:
    """Shift [low, high] inside [lower, upper]; cap it to the frame when it is wider."""

    if high - low >= upper - lower:
        return lower, upper
    if low < lower:
        return lower, lower + (high - low)
    if high > upper:
        return upper - (high - low), upper
    return low, high


def presenter_root(outputs_root: str | Path | None) -> Path | None:
    if outputs_root is None or not str(outputs_root).strip():
        return None
    base = Path(outputs_root).expanduser()
    for candidate in (base / "presenter-view", base):
        if (candidate / "manifest.json").is_file() and (candidate / "sheets").is_dir():
            return candidate
    return None


def sheet_boxes(outputs_root: str | Path | None, drawing_id: str) -> SheetBoxes | None:
    """Per-handle boxes of one presenter-view sheet (union over occurrences, clamped to the frame)."""

    root = presenter_root(outputs_root)
    token = str(drawing_id or "").strip().upper()
    if root is None or not _safe_segment(token):
        return None
    sheet_dir = root / "sheets" / token
    entities_path = sheet_dir / "entities.jsonl"
    index_path = sheet_dir / "index.json"
    if not entities_path.is_file():
        return None
    stamp = (_mtime_ns(entities_path), _mtime_ns(index_path))
    key = (str(root.resolve()), token)
    with _CACHE_LOCK:
        cached = _SHEET_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            _SHEET_CACHE.move_to_end(key)
            return cached[1]
    loaded = _load_sheet_boxes(token, entities_path, index_path)
    with _CACHE_LOCK:
        _SHEET_CACHE[key] = (stamp, loaded)
        _SHEET_CACHE.move_to_end(key)
        while len(_SHEET_CACHE) > SHEET_CACHE_LIMIT:
            _SHEET_CACHE.popitem(last=False)
    return loaded


def sheet_frame(outputs_root: str | Path | None, drawing_id: str) -> Box | None:
    sheet = sheet_boxes(outputs_root, drawing_id)
    return sheet.frame_bbox if sheet is not None else None


def resolve_handle_boxes(
    outputs_root: str | Path | None,
    drawing_id: str,
    handles: Iterable[Any],
) -> HandleResolution:
    sheet = sheet_boxes(outputs_root, drawing_id)
    boxes: dict[str, Box] = {}
    unresolved: list[str] = []
    for raw in handles:
        key = normalize_handle(raw)
        box = sheet.handle_boxes.get(key) if (sheet is not None and key) else None
        if box is not None:
            boxes.setdefault(key, box)
            continue
        token = key or str(raw or "").strip()
        if token and token not in unresolved:
            unresolved.append(token)
    return HandleResolution(
        drawing_id=str(drawing_id or "").strip(),
        frame_bbox=sheet.frame_bbox if sheet is not None else None,
        sheet_found=sheet is not None,
        boxes=boxes,
        unresolved=tuple(unresolved),
    )


def resolve_fact_boxes(index: Any, fact_refs: Iterable[Any]) -> dict[str, FactBox]:
    """Drawing, handle and source bbox of Ground drawing candidates, keyed by fact ref."""

    refs = list(dict.fromkeys(str(item).strip() for item in fact_refs if str(item or "").strip()))
    if index is None or not refs:
        return {}
    loader = getattr(index, "get_many", None)
    try:
        records = loader(refs) if callable(loader) else [index.get(ref) for ref in refs]
    except Exception:
        return {}
    found: dict[str, FactBox] = {}
    for ref, record in zip(refs, records):
        if not isinstance(record, Mapping):
            continue
        candidate = _candidate_payload(record)
        source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
        scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
        drawing = _strip_drawing_ref(scope.get("drawing_ref")) or str(
            source.get("drawing_number") or ""
        ).strip()
        if not drawing:
            continue
        found[ref] = FactBox(
            fact_ref=ref,
            drawing_id=drawing,
            drawing_title=str(source.get("drawing_title") or "").strip(),
            handle=normalize_handle(source.get("handle")),
            box=coerce_box(source.get("bbox")),
        )
    return found


def drawing_catalog(outputs_root: str | Path | None) -> dict[str, DrawingInfo]:
    """Known drawings of a compiler-outputs root: id → title and formal title-block number."""

    if outputs_root is None or not str(outputs_root).strip():
        return {}
    root = Path(outputs_root).expanduser()
    contexts = root / "documents" / "sheet_contexts.jsonl"
    view = presenter_root(root)
    manifest = view / "manifest.json" if view is not None else None
    packages = root / "sheet-packages"
    stamp = (
        _mtime_ns(contexts),
        _mtime_ns(manifest) if manifest is not None else 0,
        _mtime_ns(packages),
    )
    key = str(root.resolve()) if root.exists() else str(root)
    with _CACHE_LOCK:
        cached = _CATALOG_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            return dict(cached[1])
    catalog = _build_catalog(root, contexts, manifest, packages)
    with _CACHE_LOCK:
        _CATALOG_CACHE[key] = (stamp, catalog)
    return dict(catalog)


def resolve_drawing_id(catalog: Mapping[str, DrawingInfo], token: Any) -> str | None:
    """Accept a drawing id (any case) or a formal number such as ``06/33``."""

    text = str(token or "").strip()
    if not text:
        return None
    if text in catalog:
        return text
    upper = text.upper()
    if upper in catalog:
        return upper
    formal = formal_number_key(text)
    for info in catalog.values():
        if text in info.aliases or (formal and formal in info.aliases):
            return info.drawing_id
    return None


def formal_number_key(text: Any) -> str:
    match = _FORMAL_NUMBER.match(str(text or ""))
    if match is None:
        return ""
    return f"{int(match.group(1))}/{int(match.group(2))}"


def formal_number_label(text: Any) -> str:
    """``6/33`` → ``06/33`` (the way sheets are cited); other values unchanged."""

    key = formal_number_key(text)
    if not key:
        return str(text or "").strip()
    current, total = key.split("/", 1)
    width = max(2, len(total))
    return f"{int(current):0{width}d}/{int(total):0{width}d}"


def _build_catalog(
    root: Path,
    contexts: Path,
    manifest: Path | None,
    packages: Path,
) -> dict[str, DrawingInfo]:
    rows: dict[str, dict[str, str]] = {}

    def _add(drawing: Any, *, title: Any = "", number: Any = "") -> None:
        drawing_id = str(drawing or "").strip()
        if not drawing_id or not _safe_segment(drawing_id):
            return
        row = rows.setdefault(drawing_id, {"title": "", "number": ""})
        if not row["title"] and str(title or "").strip():
            row["title"] = str(title).strip()
        if not row["number"] and str(number or "").strip():
            row["number"] = str(number).strip()

    for item in _iter_jsonl(contexts):
        _add(
            item.get("drawing_number"),
            title=item.get("original_title") or item.get("normalized_title") or item.get("declared_title"),
            number=item.get("title_block_drawing_number"),
        )
    if manifest is not None:
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        sheets = payload.get("sheets") if isinstance(payload, Mapping) else None
        for item in sheets or ():
            if isinstance(item, Mapping):
                _add(item.get("drawing_number"))
    if not rows and packages.is_dir():
        from cdm_ir.vnext.desktop_bridge.catalog import (
            load_sheet_header,
            sheet_drawing_id,
            sheet_package_paths,
        )

        for path in sheet_package_paths(root):
            try:
                header = load_sheet_header(path)
            except (OSError, ValueError):
                continue
            _add(sheet_drawing_id(path, header), title=header.get("title"))
    catalog: dict[str, DrawingInfo] = {}
    for drawing_id, row in rows.items():
        aliases = [drawing_id.upper()]
        formal = formal_number_key(row["number"])
        if formal:
            aliases.append(formal)
        catalog[drawing_id] = DrawingInfo(
            drawing_id=drawing_id,
            title=row["title"],
            number=formal_number_label(row["number"]) if row["number"] else "",
            aliases=tuple(dict.fromkeys(aliases)),
        )
    return catalog


def _load_sheet_boxes(token: str, entities_path: Path, index_path: Path) -> SheetBoxes:
    frame: Box | None = None
    if index_path.is_file():
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            index = {}
        if isinstance(index, Mapping):
            frame = coerce_box(index.get("frame_bbox")) or coerce_box(index.get("view_bbox"))
    grouped: dict[str, Box] = {}
    for row in _iter_jsonl(entities_path):
        handle = raw_handle_key(row.get("handle"))
        box = coerce_box(row.get("bbox"))
        if not handle or box is None:
            continue
        current = grouped.get(handle)
        grouped[handle] = box if current is None else (
            min(current[0], box[0]), min(current[1], box[1]),
            max(current[2], box[2]), max(current[3], box[3]),
        )
    clamped: dict[str, Box] = {}
    for handle, box in grouped.items():
        inside = clamp_box(box, frame)
        if inside is not None:
            clamped[handle] = inside
    return SheetBoxes(
        drawing_id=token,
        frame_bbox=frame,
        handle_boxes=MappingProxyType(clamped),
    )


def _candidate_payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    value = record.get("value")
    if not isinstance(value, Mapping):
        return {}
    payload = value.get("payload")
    if isinstance(payload, Mapping):
        value = payload
    candidate = value.get("candidate")
    return candidate if isinstance(candidate, Mapping) else value


def _strip_drawing_ref(raw: Any) -> str:
    text = str(raw or "").strip()
    if text.startswith(_DRAWING_REF_PREFIX):
        text = text[len(_DRAWING_REF_PREFIX):]
    return text


def _iter_jsonl(path: Path) -> Iterable[Mapping[str, Any]]:
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, Mapping):
                yield row


def _safe_segment(token: str) -> bool:
    return bool(token) and "/" not in token and "\\" not in token and ".." not in token


def _mtime_ns(path: Path | None) -> int:
    if path is None:
        return 0
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


__all__ = [
    "BOX_DECIMALS",
    "Box",
    "DrawingInfo",
    "FactBox",
    "HandleResolution",
    "SheetBoxes",
    "box_list",
    "clamp_box",
    "coerce_box",
    "drawing_catalog",
    "focus_bbox",
    "formal_number_key",
    "formal_number_label",
    "normalize_handle",
    "presenter_root",
    "resolve_drawing_id",
    "resolve_fact_boxes",
    "resolve_handle_boxes",
    "sheet_boxes",
    "sheet_frame",
    "union_boxes",
]
