"""索引圈 / 房间号圈（GB/T 50001 纸面直径，不是图层名）。

国标图面语法，住 common 层。建筑包 ``rules.index_bubble`` 再导出本模块。

一圈成立，当且仅当：圆的图纸直径约 6–12 mm，且对象端有唯一短号，
或圈内是拆开的图号+序号（上半图号、下半详图号，圈即对象）。
禁止就近文字。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.common.physical_evidence import (
    LeaderTextIndex,
    build_leader_text_index,
    leaders_for_text,
    physical_text_key,
)

RULE_ID = "index_bubble"

#: 房间号圈约 6 mm，索引圈约 8–12 mm。直径是证据，不是唯一门槛。
PAPER_DIAMETER_MM = (3.0, 20.0)
MAX_LABEL_LEN = 6
#: 短号须带数字。句号、指北不是号。
_SHORT_NO_RE = re.compile(r"^(?=.*\d)[A-Za-z0-9]{1,6}$")
#: 索引圈上半：图号。下半：详图序号。两字都在圈内才拼，不就近。
_DRAWING_NO_RE = re.compile(r"^[A-Za-z]{1,3}\d+[A-Za-z]?$")
_SEQ_NO_RE = re.compile(r"^\d{1,3}$")


@dataclass(frozen=True)
class IndexBubble:
    value: str
    circle: Mapping[str, Any]
    text: Mapping[str, Any]
    extras: tuple[Mapping[str, Any], ...] = ()
    basis: str = RULE_ID

    def as_record(self) -> dict[str, Any]:
        refs = _refs(self.circle, self.text, *self.extras)
        center = self.circle.get("center") or self.circle.get("center_local")
        return {
            "kind": "index_bubble",
            "mark": self.value,
            "basis": self.basis,
            "center": list(center) if isinstance(center, (list, tuple)) else None,
            "source_record_id": refs[0] if refs else None,
            "occurrence_id": self.circle.get("occurrence_id"),
            "evidence_refs": refs,
            "circle": {
                "radius": self.circle.get("radius"),
                "paper_diameter_mm": self.circle.get("paper_diameter_mm"),
            },
        }


def identify_index_bubbles(
    circles: Sequence[Mapping[str, Any]],
    texts: Sequence[Mapping[str, Any]],
    *,
    scale: float | None,
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[IndexBubble]:
    """对象端唯一短号，或圈内唯一短号。没有比例就不估纸面直径，不猜。"""

    normalized_circles = _deduplicate_circle_records(circles)
    publishable_circle_keys = {
        _circle_identity_key(circle) for circle in normalized_circles
    }
    normalized_texts = _deduplicate_text_records(texts)
    by_text = _leaders_by_text(leaders)
    proposals: list[
        tuple[
            tuple[Any, ...],
            str,
            Mapping[str, Any],
            Mapping[str, Any],
            tuple[Mapping[str, Any], ...],
            tuple[tuple[Any, ...], ...],
        ]
    ] = []
    association_owners: dict[tuple[Any, ...], set[tuple[Any, ...]]] = {}
    for circle in _circle_record_variants(circles):
        try:
            radius = float(circle.get("radius") or 0.0)
        except (TypeError, ValueError):
            continue
        if radius <= 0:
            continue
        try:
            local_scale = float(circle.get("paper_scale") or scale or 0.0)
        except (TypeError, ValueError):
            local_scale = 0.0
        if local_scale <= 0:
            continue
        paper_d = 2.0 * radius / local_scale
        if paper_d < PAPER_DIAMETER_MM[0] or paper_d > PAPER_DIAMETER_MM[1]:
            continue
        center = _xy(circle)
        if center is None or not circle.get("source_record_id"):
            continue
        circle_key = _circle_identity_key(circle)
        pointed = [
            text
            for text in normalized_texts
            if _is_short_number(text.get("value"))
            and _object_end_in_circle(text, by_text, center, radius)
        ]
        inside = [
            text
            for text in normalized_texts
            if _is_short_number(text.get("value"))
            and _text_in_circle(text, center, radius)
        ]
        inside_packed = _pack_index_hits(inside)
        pointed_packed = _pack_index_hits(pointed) if pointed else None
        if inside_packed is not None:
            value, text, extras = inside_packed
            mask_texts: tuple[Mapping[str, Any], ...] = tuple(inside)
        elif pointed_packed is not None:
            value, text, extras = pointed_packed
            mask_texts = (text, *extras)
        else:
            value, text, extras = None, {}, ()
            mask_texts = tuple(inside)
        # 圈内字始终遮罩，避免邻圈捡走。引出线只在无圈内身份时
        # 参与对象端消歧，不得把路过的 leader 登记成共有主。
        for text_key in {_text_identity_key(item) for item in mask_texts}:
            association_owners.setdefault(text_key, set()).add(circle_key)
        if circle_key not in publishable_circle_keys or value is None:
            continue
        consumed = tuple(
            sorted(
                {_text_identity_key(item) for item in (text, *extras)},
                key=str,
            )
        )
        proposals.append((circle_key, value, circle, text, extras, consumed))

    found = [
        IndexBubble(value=value, circle=circle, text=text, extras=extras)
        for circle_key, value, circle, text, extras, consumed in proposals
        if all(
            association_owners.get(text_key) == {circle_key}
            for text_key in consumed
        )
    ]
    found.sort(
        key=lambda item: (
            _circle_sort_key(item.circle),
            item.value,
            _text_identity_key(item.text),
        )
    )
    return found


def _is_short_number(value: Any) -> bool:
    text = str(value or "").strip()
    return (
        bool(text)
        and len(text) <= MAX_LABEL_LEN
        and _SHORT_NO_RE.match(text) is not None
    )


def _pack_index_hits(
    hits: Sequence[Mapping[str, Any]],
) -> tuple[str, Mapping[str, Any], tuple[Mapping[str, Any], ...]] | None:
    """一圈一字，或圈内图号+序号。两序号/两图号不拼。"""

    if len(hits) == 1:
        value = str(hits[0].get("value") or "").strip()
        return (value, hits[0], ()) if value else None
    if len(hits) != 2:
        return None
    left = str(hits[0].get("value") or "").strip()
    right = str(hits[1].get("value") or "").strip()
    if _DRAWING_NO_RE.match(left) and _SEQ_NO_RE.match(right):
        return f"{left}-{right}", hits[0], (hits[1],)
    if _DRAWING_NO_RE.match(right) and _SEQ_NO_RE.match(left):
        return f"{right}-{left}", hits[1], (hits[0],)
    return None


def _leaders_by_text(
    leaders: Sequence[Mapping[str, Any]],
) -> LeaderTextIndex:
    return build_leader_text_index(leaders)


def _object_end_in_circle(
    text: Mapping[str, Any],
    by_text: LeaderTextIndex,
    center: tuple[float, float],
    radius: float,
) -> bool:
    hits = leaders_for_text(text, by_text)
    if len(hits) != 1:
        return False
    end = hits[0].get("object_end")
    if not isinstance(end, Sequence) or isinstance(end, (str, bytes)) or len(end) < 2:
        return False
    dx = float(end[0]) - center[0]
    dy = float(end[1]) - center[1]
    return dx * dx + dy * dy <= radius * radius


def bubble_circle(item: Any) -> Mapping[str, Any] | None:
    """取出索引圈几何。圈心+半径是证据；图层名不是。"""

    if hasattr(item, "circle") and isinstance(item.circle, Mapping):
        return item.circle
    if not isinstance(item, Mapping):
        return None
    if item.get("radius") is not None and _xy(item) is not None:
        return item
    nested = item.get("circle")
    return nested if isinstance(nested, Mapping) else None


def text_sits_in_bubble(
    text: Mapping[str, Any],
    bubbles: Sequence[Any],
) -> bool:
    """字心落在已检出的索引圈内。不用对象端、不就近。"""

    for item in bubbles:
        circle = bubble_circle(item)
        if circle is None:
            continue
        try:
            radius = float(circle.get("radius") or 0.0)
        except (TypeError, ValueError):
            continue
        center = _xy(circle)
        if center is None or radius <= 0:
            continue
        if _text_in_circle(text, center, radius):
            return True
    return False


def _text_in_circle(
    text: Mapping[str, Any],
    center: tuple[float, float],
    radius: float,
) -> bool:
    point = _xy(text)
    if point is None:
        return False
    dx = point[0] - center[0]
    dy = point[1] - center[1]
    return dx * dx + dy * dy <= radius * radius


def _deduplicate_text_records(
    texts: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    grouped: dict[
        tuple[Any, ...],
        dict[tuple[Any, ...], Mapping[str, Any]],
    ] = {}
    for item in texts:
        identity = _text_identity_key(item)
        grouped.setdefault(identity, {})[_text_record_signature(item)] = item
    unique = [
        next(iter(signatures.values()))
        for signatures in grouped.values()
        if len(signatures) == 1
    ]
    return sorted(unique, key=_text_sort_key)


def _deduplicate_circle_records(
    circles: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    grouped: dict[
        tuple[Any, ...],
        dict[tuple[Any, ...], Mapping[str, Any]],
    ] = {}
    for item in circles:
        identity = _circle_identity_key(item)
        grouped.setdefault(identity, {})[_circle_record_signature(item)] = item
    unique = [
        next(iter(signatures.values()))
        for signatures in grouped.values()
        if len(signatures) == 1
    ]
    return sorted(unique, key=_circle_sort_key)


def _circle_record_variants(
    circles: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """精确重复幂等；同一物理圈的冲突几何保留作歧义遮罩。"""

    unique: dict[
        tuple[tuple[Any, ...], tuple[Any, ...]], Mapping[str, Any]
    ] = {}
    for item in circles:
        key = (_circle_identity_key(item), _circle_record_signature(item))
        unique.setdefault(key, item)
    return sorted(
        unique.values(),
        key=lambda item: (_circle_sort_key(item), _circle_record_signature(item)),
    )


def _text_identity_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    physical = physical_text_key(item)
    if physical:
        return ("physical_text", physical)
    return (
        "text_geometry",
        str(item.get("value") or "").strip(),
        _xy(item) or (),
        _bbox_signature(item),
    )


def _circle_identity_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    source = str(item.get("source_record_id") or "").strip()
    occurrence = str(item.get("occurrence_id") or "").strip()
    if occurrence:
        return ("physical_circle", source, occurrence)
    return (
        "circle_geometry",
        source,
        _xy(item) or (),
        _number_signature(item.get("radius")),
        _number_signature(item.get("paper_scale")),
    )


def _text_record_signature(item: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        str(item.get("value") or "").strip(),
        str(item.get("source_record_id") or "").strip(),
        str(item.get("occurrence_id") or "").strip(),
        _xy(item) or (),
        _bbox_signature(item),
    )


def _circle_record_signature(item: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        str(item.get("source_record_id") or "").strip(),
        str(item.get("occurrence_id") or "").strip(),
        _xy(item) or (),
        _number_signature(item.get("radius")),
        _number_signature(item.get("paper_scale")),
    )


def _text_sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    point = _xy(item)
    return (
        -round(point[1], 6) if point is not None else float("inf"),
        round(point[0], 6) if point is not None else float("inf"),
        _text_identity_key(item),
    )


def _circle_sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    point = _xy(item)
    return (
        -round(point[1], 6) if point is not None else float("inf"),
        round(point[0], 6) if point is not None else float("inf"),
        _circle_identity_key(item),
    )


def _bbox_signature(item: Mapping[str, Any]) -> tuple[float, ...]:
    value = item.get("bbox")
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 4
    ):
        return ()
    try:
        return tuple(round(float(value[index]), 6) for index in range(4))
    except (TypeError, ValueError):
        return ()


def _number_signature(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return round(float(value), 6)
    except (TypeError, ValueError):
        return None


def _xy(item: Mapping[str, Any]) -> tuple[float, float] | None:
    for key in ("center_local", "center"):
        value = item.get(key)
        if (
            isinstance(value, Sequence)
            and not isinstance(value, (str, bytes))
            and len(value) >= 2
        ):
            return float(value[0]), float(value[1])
    return None


_AXIS_MARK_RE = re.compile(r"^(?:\d{1,3}|[A-Za-z]{1,3})$")


def collect_structure_index_bubbles(destination: str | Path) -> dict[str, Any]:
    """结构收集闸：身份通道不跑本规则，这里按 PresenterView + paper_symbol 发布。

    对象端门槛不放宽。轴端延长线上的纯轴号交给 paper_symbol；
    5 mm 级钢筋/板号圈不升格为索引圈。
    """

    from cdm_ir.disciplines.common.cad_ir_view import leaders_from_texts
    from cdm_ir.disciplines.common.records import wrap_identity_records
    from cdm_ir.evidence.compat import (
        circles_from_sheet,
        enrich_identity_record,
        paths_from_sheet,
        sheet_drawings,
        texts_from_sheet,
        try_open_presenter,
        try_sheet,
    )
    from cdm_ir.primitives.paper_symbol import (
        ROLE_DETAIL_SYMBOL,
        ROLE_INDEX_CIRCLE,
        SAME_AS_MARKERS,
        paper_circle_role,
    )

    root = Path(destination).expanduser().resolve()
    presenter = try_open_presenter(root)
    if presenter is None:
        return {"candidates": [], "rejected": {}, "source": "presenter_missing"}
    axis_by_drawing = _axis_geometry_by_drawing(root)
    sheets = _document_sheets(root)
    revision = _revision_key(root)
    published: list[dict[str, Any]] = []
    rejected: dict[str, int] = {
        "axis_extension_bubble": 0,
        "rebar_tag": 0,
        "not_index_role": 0,
    }
    for drawing in sheet_drawings(presenter):
        sheet = try_sheet(presenter, drawing)
        if sheet is None:
            continue
        circles = circles_from_sheet(sheet)
        texts = texts_from_sheet(sheet)
        short = [
            item
            for item in texts
            if 0 < len(str(item.get("value") or "").strip()) <= MAX_LABEL_LEN
        ]
        leaders = (
            leaders_from_texts(short, paths_from_sheet(sheet, include_arcs=False))
            if short
            else ()
        )
        found = identify_index_bubbles(
            circles,
            texts,
            scale=sheet.scale_denom,
            leaders=leaders,
        )
        axis = axis_by_drawing.get(drawing) or {}
        lines = list(axis.get("lines") or ())
        view_bbox = axis.get("view_bbox") or sheet.view_bbox
        kept_records: list[dict[str, Any]] = []
        for item in found:
            record = item.as_record()
            paper = _paper_diameter_mm(record)
            role = (
                paper_circle_role(paper, on_axis_extension=False)
                if paper is not None
                else ""
            )
            mark = str(record.get("mark") or "").strip()
            center = record.get("center")
            if role == "rebar_tag":
                rejected["rebar_tag"] += 1
                continue
            if role not in {ROLE_INDEX_CIRCLE, ROLE_DETAIL_SYMBOL}:
                rejected["not_index_role"] += 1
                continue
            if (
                role == ROLE_INDEX_CIRCLE
                and _AXIS_MARK_RE.match(mark)
                and _center_on_axis_extension(center, lines, view_bbox, record)
            ):
                rejected["axis_extension_bubble"] += 1
                continue
            extras = _interior_marker_texts(texts, record)
            record["same_as"] = any(
                str(text.get("value") or "").strip() in SAME_AS_MARKERS
                for text in extras
            )
            kept_records.append(record)
        if not kept_records:
            continue
        meta = sheets.get(drawing) or {}
        wrapped = wrap_identity_records(
            kept_records,
            discipline="structure",
            observation={
                "observation_id": f"observation:{revision}:{drawing.lower()}:index_bubble"
            },
            context={
                "drawing_number": drawing,
                "sheet_id": meta.get("sheet_id"),
                "view_id": meta.get("view_ref"),
                "coordinate_frame_ref": meta.get("coordinate_frame_ref"),
            },
            revision_key=revision,
        )
        published.extend(enrich_identity_record(dict(row)) for row in wrapped)
    published.sort(
        key=lambda item: (
            str(item.get("drawing_number") or ""),
            _circle_sort_key(item.get("identity") or item),
            str(item.get("mark") or ""),
        )
    )
    return {
        "candidates": published,
        "rejected": rejected,
        "source": "presenter_paper_symbol",
        "revision_key": revision,
    }


def run_project_index_bubble(
    destination: str | Path,
    grouped: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """有候选则投影（建筑 125）；结构候选空则走收集闸。"""

    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        sha256_file,
        stamp_page_contract,
        write_artifact_manifest,
    )

    root = Path(destination).expanduser().resolve()
    folder = root / "components" / "index_bubble"
    folder.mkdir(parents=True, exist_ok=True)
    groups_path = root / "spatial-observations" / "candidate_groups.jsonl"
    consumed = consumed_presenter_fingerprint(root)
    by_drawing = {
        str(drawing): [dict(item) for item in rows]
        for drawing, rows in (grouped or {}).items()
        if rows
    }
    gate = {
        "source": "candidate_groups",
        "rejected": {},
        "note": "身份通道已发布，本波不重收。",
    }
    if not by_drawing:
        collected = collect_structure_index_bubbles(root)
        for row in collected.get("candidates") or ():
            drawing = str(row.get("drawing_number") or "")
            if drawing:
                by_drawing.setdefault(drawing, []).append(row)
        gate = {
            "source": collected.get("source"),
            "rejected": dict(collected.get("rejected") or {}),
            "note": (
                "结构身份通道不跑 identify_index_bubbles。"
                "纸面直径 + 轴端延长线消歧；5 mm 钢筋/板号圈不发布。"
            ),
        }
    rows: list[dict[str, Any]] = []
    for drawing in sorted(by_drawing):
        candidates = list(by_drawing[drawing])
        revision = ""
        if candidates:
            cid = str(candidates[0].get("candidate_group_id") or "")
            parts = cid.split(":")
            if len(parts) >= 2:
                revision = parts[1]
        if not revision:
            revision = _revision_key(root)
        row = {
            "drawing_number": drawing,
            "candidates": candidates,
        }
        rows.append(
            stamp_page_contract(
                row,
                drawing_number=drawing,
                revision_key=revision or "unknown",
                members=candidates,
                schema_id="cdm.identity_candidate/1.0.0",
            )
        )
    jsonl_path = folder / "observations.jsonl"
    leftover = folder / "rejected.jsonl"
    if leftover.is_file():
        leftover.unlink()
    _write_jsonl(jsonl_path, rows)
    total = sum(len(item["candidates"]) for item in rows)
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id="index_bubble",
        schema_ids=["cdm.identity_candidate/1.0.0"],
        artifact_path=jsonl_path,
        consumed=consumed,
        extra={
            "id": "index_bubble",
            "status": "projected" if gate["source"] == "candidate_groups" else "collected",
            "record_count": total,
            "drawing_count": len(rows),
            "collection_gate": gate,
        },
        role="projection" if gate["source"] == "candidate_groups" else "truth",
        projects_from=str(groups_path) if gate["source"] == "candidate_groups" else None,
        source_content_hash=(
            sha256_file(groups_path)
            if gate["source"] == "candidate_groups" and groups_path.is_file()
            else None
        ),
    )
    return {
        "id": "index_bubble",
        "status": "projected" if gate["source"] == "candidate_groups" else "collected",
        "record_count": total,
        "drawing_count": len(rows),
        "collection_gate": gate,
        "source": str(jsonl_path),
    }


def load_published_index_bubbles(destination: str | Path) -> list[dict[str, Any]]:
    """读已发布索引圈，保持页序。"""

    from pathlib import Path

    path = Path(destination).expanduser().resolve() / "components" / "index_bubble" / "observations.jsonl"
    if not path.is_file():
        return []
    found: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        drawing = str(row.get("drawing_number") or "")
        for item in row.get("candidates") or ():
            if not isinstance(item, Mapping):
                continue
            payload = dict(item)
            payload.setdefault("drawing_number", drawing)
            found.append(payload)
    return found


def _axis_geometry_by_drawing(root: Path) -> dict[str, dict[str, Any]]:
    path = root / "components" / "axis_extractor" / "observations.jsonl"
    if not path.is_file():
        return {}
    found: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        drawing = str(row.get("drawing_number") or "")
        if not drawing:
            continue
        lines = [
            dict(item)
            for item in (*(row.get("numeric_axes") or ()), *(row.get("letter_axes") or ()))
            if isinstance(item, Mapping)
        ]
        box = row.get("view_bbox")
        found[drawing] = {
            "lines": lines,
            "view_bbox": tuple(box) if isinstance(box, Sequence) and len(box) >= 4 else None,
        }
    return found


def _document_sheets(root: Path) -> dict[str, dict[str, Any]]:
    path = root / "documents" / "documents.jsonl"
    if not path.is_file():
        return {}
    found: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        if row.get("object_type") != "Sheet":
            continue
        drawing = str(row.get("drawing_number") or "").strip()
        if not drawing:
            continue
        views = row.get("view_refs") or ()
        found[drawing] = {
            "sheet_id": row.get("sheet_id"),
            "view_ref": views[0] if isinstance(views, Sequence) and views else None,
            "coordinate_frame_ref": row.get("coordinate_frame_ref"),
            "title": row.get("title"),
        }
    return found


def _revision_key(root: Path) -> str:
    path = root / "presenter-view" / "manifest.json"
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        rev = str(payload.get("revision_key") or "")
        if re.fullmatch(r"[0-9a-f]+", rev):
            return rev
    groups = root / "spatial-observations" / "candidate_groups.jsonl"
    if groups.is_file():
        for line in groups.read_text(encoding="utf-8").splitlines():
            text = line.strip()
            if not text:
                continue
            row = json.loads(text)
            cid = str(row.get("candidate_group_id") or "")
            parts = cid.split(":")
            if len(parts) >= 2 and re.fullmatch(r"[0-9a-f]+", parts[1]):
                return parts[1]
            break
    return "unknown"


def _center_on_axis_extension(
    center: Any,
    lines: Sequence[Mapping[str, Any]],
    view_bbox: Any,
    record: Mapping[str, Any],
) -> bool:
    from cdm_ir.spatial.axis_geometry import extension_window, point_on_axis_extension
    if (
        not isinstance(center, Sequence)
        or isinstance(center, (str, bytes))
        or len(center) < 2
        or not lines
        or not isinstance(view_bbox, Sequence)
        or len(view_bbox) < 4
    ):
        return False
    try:
        radius = float((record.get("circle") or {}).get("radius") or record.get("radius") or 0.0)
    except (TypeError, ValueError):
        radius = 0.0
    max_perp, max_beyond, max_inward = extension_window(
        (float(view_bbox[0]), float(view_bbox[1]), float(view_bbox[2]), float(view_bbox[3]))
    )
    point = (float(center[0]), float(center[1]))
    for line in lines:
        if point_on_axis_extension(
            point,
            line,
            max_perp=max(max_perp, radius + 50.0),
            max_beyond=max_beyond,
            max_inward=max_inward,
        ) is not None:
            return True
    return False


def _paper_diameter_mm(record: Mapping[str, Any]) -> float | None:
    nested = record.get("circle") if isinstance(record.get("circle"), Mapping) else {}
    for value in (nested.get("paper_diameter_mm"), record.get("paper_diameter_mm")):
        try:
            if value is None or value == "":
                continue
            paper = float(value)
        except (TypeError, ValueError):
            continue
        if paper > 0:
            return paper
    return None


def _interior_marker_texts(
    texts: Sequence[Mapping[str, Any]],
    record: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    center = _xy(record) or _xy(record.get("circle") or {})
    try:
        radius = float((record.get("circle") or {}).get("radius") or record.get("radius") or 0.0)
    except (TypeError, ValueError):
        radius = 0.0
    if center is None or radius <= 0:
        return []
    return [item for item in texts if _text_in_circle(item, center, radius * 1.15)]


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    import json as _json

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(
                _json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            )


def _refs(*items: Mapping[str, Any] | None) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        for key in ("source_record_id", "occurrence_id"):
            value = str(item.get(key) or "").strip()
            if (
                value
                and value not in seen
                and (
                    value.startswith("source-record:")
                    or value.startswith("occurrence:")
                    or value.startswith("cad:")
                )
            ):
                seen.add(value)
                refs.append(value)
    return refs


MANIFEST = {
    "id": "index_bubble",
    "title": "索引圈提取器",
    "discipline": "common",
    "grammar_layer": "gb_linework",
    "depends_on": ("cad_ir",),
    "consumes": ("cad_ir",),
    "emits": ("index_bubble",),
    "code_paths": ("cdm_ir/extractors/common/index_bubble.py",),
    "overlay": "index_bubble_overlay_items",
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "run_project_index_bubble",
}


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每个已提取索引圈一个世界坐标圆。不交圈内编号。"""

    from cdm_ir.extractors.common.preview import index_bubble_preview_geometry

    return index_bubble_preview_geometry(observation, sheet=sheet)
