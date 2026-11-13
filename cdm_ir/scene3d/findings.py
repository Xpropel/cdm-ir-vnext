"""Review findings on the scene (work package G1): the plan review's findings of the project
(``review/findings.jsonl`` and the archived ``review/archive/findings-*.jsonl``; the latest revision
of each finding) attached to the components they are about by a rule that does not guess.

A finding is attached to a component when one of its evidence items is on a drawing the component
is read from (``source.drawing_ids`` or a corroborating occurrence) and either

- the finding writes the component's mark as a whole token (title, reason, label, suggestion or that
  item's note; only marks with a letter and a digit, ``KL1`` does not match ``KL10``), or
- one of that item's boxes overlaps the box of one of the component's source entities on that
  drawing (drawing coordinates). When the box is drawn around components (their extent on that
  drawing and the box overlap by at least half of the two together), it attaches to those only.

A finding that writes the mark of a component it attaches to stays on the components it names: a box
drawn around a named member (a raft outline) also covers the walls, sumps and beams inside it, which
the finding is not about.

A finding attached to no component stays on the scene with its drawings only. ``scene_findings``
gives the scene-level list (``scene.review_findings``: ``finding_id``, ``title``, ``severity``,
``status``, ``drawing_id``, ``component_ids``, ``evidence`` [{``drawing_id``, ``handles``}], plus
``archived`` and ``matched_by``) and, per component, the entries ``display.review_findings`` carries.
Withdrawn findings are listed with their status; the viewer decides how to show them.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

CURRENT = Path("review") / "findings.jsonl"
ARCHIVE = Path("review") / "archive"
ARCHIVE_GLOB = "findings-*.jsonl"
_TEXT_KEYS = ("title", "reason", "label", "suggestion")
_MARK_RE = re.compile(r"(?=.*[A-Za-z])(?=.*\d)^[A-Za-z0-9\-]+$")
_FRAMED = 0.5

Box = tuple[float, float, float, float]
EntityBox = Callable[[str, str], "Box | None"]


def project_root(destination: Path) -> Path | None:
    """The project folder of a render destination (``<project>/artifacts/render3d/<stem>``): the
    parent of the nearest ``artifacts`` folder above it, when that holds a ``review`` folder."""

    for parent in Path(destination).parents:
        if parent.name == "artifacts":
            root = parent.parent
            return root if (root / "review").is_dir() else None
    return None


def finding_files(root: Path | None) -> list[Path]:
    if root is None:
        return []
    files = sorted((root / ARCHIVE).glob(ARCHIVE_GLOB)) if (root / ARCHIVE).is_dir() else []
    if (root / CURRENT).is_file():
        files.append(root / CURRENT)
    return files


def load_findings(root: Path | None) -> list[dict[str, Any]]:
    """The latest revision of every finding (archives first, the live file last; a later file or
    a higher revision wins), each with ``archived`` set from where it was read."""

    latest: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
    order = 0
    for path in finding_files(root):
        archived = path.parent.name == ARCHIVE.name
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            fid = str(record.get("finding_id") or "") if isinstance(record, Mapping) else ""
            if not fid:
                continue
            order += 1
            revision = record.get("revision") if isinstance(record.get("revision"), int) else 0
            key = (revision, order)
            if fid not in latest or key >= latest[fid][0]:
                latest[fid] = (key, {**record, "archived": archived})
    return [record for _, record in sorted(latest.values(), key=lambda item: str(item[1].get("finding_id")))]


def findings_digest(records: Sequence[Mapping[str, Any]]) -> str:
    text = json.dumps([[r.get("finding_id"), r.get("revision"), r.get("status"), r.get("recorded_at")] for r in records],
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def sheet_boxes(sheet_of: Callable[[str], Any]) -> EntityBox:
    """``(drawing_id, handle) -> box`` through ``sheet_of(drawing_id)`` (an entities ``Sheet``)."""

    cache: dict[str, Any] = {}

    def lookup(drawing: str, handle: str) -> Box | None:
        if drawing not in cache:
            try:
                cache[drawing] = sheet_of(drawing)
            except Exception:  # noqa: BLE001 - a sheet that cannot be read attaches nothing by box
                cache[drawing] = None
        sheet = cache[drawing]
        entity = sheet.entity(handle) if sheet is not None else None
        box = getattr(entity, "bbox", None)
        return tuple(float(v) for v in box) if box is not None and len(box) == 4 else None

    return lookup


def attach(records: Sequence[Mapping[str, Any]], cards: Iterable[Any], entity_box: EntityBox | None = None,
           ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """``(scene-level list, component id → display entries)`` for ``records`` (``load_findings``)
    over the instance ``cards`` (``cards.InstanceCard``)."""

    by_drawing: dict[str, list[Any]] = {}
    for card in cards:
        for drawing in _drawings(card):
            by_drawing.setdefault(drawing, []).append(card)
    boxes: dict[tuple[str, str], list[Box]] = {}

    def card_boxes(card: Any, drawing: str) -> list[Box]:
        key = (card.component_id, drawing)
        if key not in boxes:
            handles = _handles_on(card, drawing)
            found = [entity_box(drawing, handle) for handle in handles] if entity_box is not None else []
            boxes[key] = [box for box in found if box is not None]
        return boxes[key]

    scene: list[dict[str, Any]] = []
    per_card: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        text = " ".join(str(record.get(key) or "") for key in _TEXT_KEYS)
        evidence = [item for item in record.get("evidence") or () if isinstance(item, Mapping) and item.get("drawing_id")]
        matched: dict[str, set[str]] = {}
        for item in evidence:
            drawing = str(item["drawing_id"]).upper()
            item_text = f"{text} {item.get('note') or ''}"
            item_boxes = [_box(raw) for raw in item.get("boxes") or ()]
            item_boxes = [box for box in item_boxes if box is not None]
            for card in by_drawing.get(drawing, ()):
                if card.mark and _MARK_RE.match(card.mark) and _writes(item_text, card.mark):
                    matched.setdefault(card.component_id, set()).add("mark")
            for box in item_boxes:
                for card in _box_matches(box, [(card, card_boxes(card, drawing)) for card in by_drawing.get(drawing, ())]):
                    matched.setdefault(card.component_id, set()).add("box")
        if any("mark" in ways for ways in matched.values()):
            matched = {cid: ways for cid, ways in matched.items() if "mark" in ways}
        drawings = list(dict.fromkeys(str(item["drawing_id"]).upper() for item in evidence))
        entry = {
            "finding_id": record.get("finding_id"), "title": record.get("title"), "severity": record.get("severity"),
            "status": record.get("status"), "drawing_id": drawings[0] if drawings else None,
            "component_ids": sorted(matched),
            "evidence": [{"drawing_id": str(item["drawing_id"]).upper(), "handles": [str(h) for h in item.get("handles") or ()]} for item in evidence],
            "archived": bool(record.get("archived")),
            "matched_by": {cid: sorted(ways) for cid, ways in sorted(matched.items())},
        }
        scene.append(entry)
        for cid in matched:
            per_card.setdefault(cid, []).append({key: entry[key] for key in ("finding_id", "title", "severity", "status", "drawing_id", "archived")})
    return scene, per_card


def _drawings(card: Any) -> list[str]:
    out = [str(d).upper() for d in card.source.drawing_ids]
    out += [str(item.get("drawing_id")).upper() for item in card.source.corroborated_by if isinstance(item, Mapping) and item.get("drawing_id")]
    return list(dict.fromkeys(out))


def _handles_on(card: Any, drawing: str) -> list[str]:
    """The card's source handles on ``drawing``: its own when it is read from that drawing alone
    (handles do not say which drawing they are on), or a corroborating occurrence's."""

    handles: list[str] = []
    if len(card.source.drawing_ids) == 1 and str(card.source.drawing_ids[0]).upper() == drawing:
        handles += [str(h) for h in card.source.handles]
    for item in card.source.corroborated_by:
        if isinstance(item, Mapping) and str(item.get("drawing_id") or "").upper() == drawing:
            handles += [str(h) for h in item.get("handles") or ()]
    return list(dict.fromkeys(handles))


def _writes(text: str, mark: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(mark)}(?![A-Za-z0-9])", text) is not None


def _box(raw: Any) -> Box | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in raw)
    except (TypeError, ValueError):
        return None
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _overlap(a: Box, b: Box) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _box_matches(box: Box, cards: Sequence[tuple[Any, list[Box]]]) -> list[Any]:
    hits = [(card, _extent(own)) for card, own in cards if any(_overlap(box, b) for b in own)]
    framed = [card for card, extent in hits if _iou(box, extent) >= _FRAMED]
    return framed or [card for card, _ in hits]


def _extent(boxes: Sequence[Box]) -> Box:
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _iou(a: Box, b: Box) -> float:
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    common = max(width, 0.0) * max(height, 0.0)
    together = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - common
    return common / together if together > 0 else 0.0
