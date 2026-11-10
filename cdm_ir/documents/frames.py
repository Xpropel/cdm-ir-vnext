"""S0 图纸分页框定：多策略图框识别级联，是 documents 层全部后续处理的地基。"""

from __future__ import annotations

import json
import math
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union


FORMAT_RE = re.compile(r"^A\d(?:\+\d+/\d+)?$")
TITLE_BLOCK_FIELDS = ("drawing_number", "scale", "title")
TITLE_BLOCK_FIELD_ALIASES = {
    "drawing_number": {
        "NUMB",
        "DRAWINGNO",
        "DRAWINGNUMBER",
        "DWGNO",
        "SHEETNO",
        "SHEETNUMBER",
        "图号",
        "图纸编号",
    },
    "scale": {"SCALE", "DRAWINGSCALE", "SHEETSCALE", "比例", "比例尺"},
    "title": {
        "NAME1",
        "DRAWINGNAME",
        "DRAWINGTITLE",
        "SHEETNAME",
        "SHEETTITLE",
        "TITLE",
        "图名",
        "图纸名称",
    },
}

BASE_PAPER_FORMATS: Dict[str, Tuple[float, float]] = {
    "A0": (1189.0, 841.0),
    "A1": (841.0, 594.0),
    "A2": (594.0, 420.0),
    "A3": (420.0, 297.0),
    "A4": (297.0, 210.0),
}
MAX_EXTENSION_QUARTERS = 8
PAPER_MATCH_TOLERANCE = 0.01
PLOT_SCALE_SNAP = (
    1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 30.0, 40.0, 50.0,
    75.0, 100.0, 125.0, 150.0, 200.0, 250.0, 300.0, 500.0, 1000.0,
)
PLOT_SCALE_TOLERANCE = 0.005
INNER_FRAME_MARGIN_MM = (5.0, 30.0)
IOU_DEDUP_THRESHOLD = 0.5
# A4 短边（mm，1:1）。更短的线段不可能围成标准图幅，预先剔除图签碎线。
MIN_SHEET_FRAME_SIDE = 200.0


@dataclass
class FrameCandidate:
    """One candidate sheet frame produced by a single detection strategy."""

    strategy: str
    bbox: Optional[List[float]]
    confidence: float
    paper: Optional[Dict[str, Any]]
    evidence_refs: List[Dict[str, Any]]
    insert_handle: Optional[str] = None
    layout_name: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "strategy": self.strategy,
            "bbox": self.bbox,
            "confidence": self.confidence,
            "paper": self.paper,
            "evidence_refs": self.evidence_refs,
            "details": self.details,
        }
        if self.insert_handle:
            result["insert_handle"] = self.insert_handle
        if self.layout_name is not None:
            result["layout_name"] = self.layout_name
        return result


# ---------------------------------------------------------------------------
# 策略A block_title_frame：图签/图框块 INSERT（自 builder.py 原样迁移的检测核心）
# ---------------------------------------------------------------------------


def extract_title_blocks(
    records: Sequence[Mapping[str, Any]],
    template_groups: Sequence[Mapping[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    by_handle = {str(record.get("handle") or ""): record for record in records}
    templates_by_owner = {
        str(group["owner_handle"]): group for group in template_groups
    }
    groups: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        if record["dxf"] == "ATTRIB" and record["owner_handle"]:
            groups[record["owner_handle"]].append(record)
    result: Dict[str, Dict[str, Any]] = {}
    for owner, attributes in groups.items():
        insert = by_handle.get(owner, {})
        template = templates_by_owner.get(str(insert.get("block_handle") or ""), {})
        roles_by_tag = template.get("roles_by_tag") or {}
        fields: Dict[str, Mapping[str, Any]] = {}
        for attribute in attributes:
            tag_key = title_block_semantic_token(attribute.get("tag"))
            role = title_block_field_role(attribute.get("tag")) or roles_by_tag.get(tag_key)
            if role and role not in fields:
                fields[role] = attribute
        if "drawing_number" not in fields or "title" not in fields:
            continue
        drawing_number = str(fields["drawing_number"].get("text") or "").strip()
        title = str(fields["title"].get("text") or "").strip()
        if drawing_number in {"", "-", "--"} or title in {"", "-", "--"}:
            continue
        result[owner] = {
            "fields": fields,
            "attributes": list(attributes),
            "mapping_evidence": list(template.get("mapping_evidence") or []),
        }
    return result


_SHEET_NUMBER_RE = re.compile(
    r"^(?:结施[-−–/]?\d{2,3}|[A-Z]{1,2}[-−–]?\d{2,3})$",
    re.IGNORECASE,
)
_SCALE_VALUE_RE = re.compile(r"^1\s*[:：]\s*\d+(?:\.\d+)?$")
_STAMP_VALUE_REJECT = frozenset(
    {
        "阶段",
        "日期",
        "设计",
        "校对",
        "审核",
        "审定",
        "专业",
        "施工图",
        "工程名称",
        "建设单位",
        "版次",
        "项目负责人",
        "专业负责人",
        "子项名称",
        "工程编号",
        "子项编号",
    }
)


def extract_title_blocks_from_text_labels(
    records: Sequence[Mapping[str, Any]],
    occurrence_bboxes: Mapping[str, Sequence[float]] | None = None,
) -> Dict[str, Dict[str, Any]]:
    """图签槽是固定字，值在槽右侧同行。目录列表头下方的号不是图签。"""

    texts = [
        record
        for record in records
        if record.get("dxf") in {"TEXT", "MTEXT"}
        and str(record.get("text") or "").strip()
        and _point2(record.get("point")) is not None
    ]
    labels: list[tuple[str, Mapping[str, Any]]] = []
    for record in texts:
        role = title_block_field_role(record.get("text"))
        if role in TITLE_BLOCK_FIELDS and _is_chinese_slot_label(record.get("text")):
            labels.append((role, record))
    if not labels:
        return {}

    filled: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
    for role, label in labels:
        height = _text_height(label)
        origin = _point2(label.get("point"))
        if origin is None:
            continue
        hits = [
            record
            for record in texts
            if record is not label
            and _value_in_title_slot(origin, _point2(record.get("point")), height)
            and _plausible_title_value(role, str(record.get("text") or "").strip())
        ]
        chosen = _choose_title_slot_value(role, hits)
        if chosen is None:
            continue
        filled.append((role, label, chosen))
    clusters = _cluster_title_slots(filled)
    bboxes = occurrence_bboxes or {}
    result: Dict[str, Dict[str, Any]] = {}
    for cluster in clusters:
        fields = {role: value for role, _label, value in cluster}
        if "drawing_number" not in fields or "title" not in fields:
            continue
        number = str(fields["drawing_number"].get("text") or "").strip()
        title = str(fields["title"].get("text") or "").strip()
        if number in {"", "-", "--"} or title in {"", "-", "--"}:
            continue
        number_point = _point2(fields["drawing_number"].get("point"))
        owner = _paper_insert_containing(records, bboxes, number_point)
        if owner is None:
            owner = str(fields["drawing_number"].get("handle") or "")
        if not owner or owner in result:
            continue
        scale_text = str((fields.get("scale") or {}).get("text") or "").strip()
        result[owner] = {
            "fields": fields,
            "attributes": [value for _role, _label, value in cluster],
            "mapping_evidence": [label for _role, label, _value in cluster],
            "frame_bbox": _title_cluster_sheet_bbox(
                records, bboxes, number_point, scale_text
            ),
        }
    return result


def _text_height(record: Mapping[str, Any]) -> float:
    for key in ("height", "text_height"):
        raw = record.get(key)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 250.0


def _point2(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 2:
        return None
    return float(value[0]), float(value[1])


def _value_in_title_slot(
    label: tuple[float, float],
    value: tuple[float, float] | None,
    height: float,
) -> bool:
    if value is None:
        return False
    dx = value[0] - label[0]
    dy = value[1] - label[1]
    return abs(dy) <= 1.6 * height and 0.4 * height <= dx <= 12.0 * height


def _is_chinese_slot_label(value: Any) -> bool:
    text = str(value or "")
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def _plausible_title_value(role: str, text: str) -> bool:
    if not text or title_block_field_role(text) is not None:
        return False
    token = title_block_semantic_token(text)
    if token in _STAMP_VALUE_REJECT or token in {"暖通", "结施", "建施", "电施", "水施", "暖施"}:
        return False
    if re.fullmatch(r"第?\d+版", text):
        return False
    if FORMAT_RE.fullmatch(text) or re.fullmatch(r"A\d(?:\+\d+(?:/\d+)?)?", text):
        return False
    if role == "drawing_number":
        return _SHEET_NUMBER_RE.fullmatch(text) is not None
    if role == "scale":
        return _SCALE_VALUE_RE.fullmatch(text) is not None
    return len(text) >= 2 and _SHEET_NUMBER_RE.fullmatch(text) is None


def _choose_title_slot_value(
    role: str, hits: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    if not hits:
        return None
    if role != "title":
        return hits[0] if len(hits) == 1 else None
    ordered = sorted(
        hits,
        key=lambda record: (
            -(_point2(record.get("point")) or (0.0, 0.0))[1],
            (_point2(record.get("point")) or (0.0, 0.0))[0],
        ),
    )
    texts = [str(record.get("text") or "").strip() for record in ordered]
    if not texts:
        return None
    if len(texts) == 1:
        return ordered[0]
    merged = dict(ordered[0])
    merged["text"] = "、".join(texts)
    return merged


def _cluster_title_slots(
    filled: Sequence[tuple[str, Mapping[str, Any], Mapping[str, Any]]],
) -> list[list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]]:
    clusters: list[list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]] = []
    for item in filled:
        point = _point2(item[1].get("point"))
        height = _text_height(item[1])
        if point is None:
            continue
        host = next(
            (
                cluster
                for cluster in clusters
                if any(
                    _near_title_slot(point, _point2(other[1].get("point")), height)
                    for other in cluster
                )
            ),
            None,
        )
        if host is None:
            clusters.append([item])
        else:
            host.append(item)
    return clusters


def _near_title_slot(
    left: tuple[float, float],
    right: tuple[float, float] | None,
    height: float,
) -> bool:
    if right is None:
        return False
    return math.hypot(left[0] - right[0], left[1] - right[1]) <= 20.0 * height


def _paper_insert_containing(
    records: Sequence[Mapping[str, Any]],
    bboxes: Mapping[str, Sequence[float]],
    point: tuple[float, float] | None,
) -> str | None:
    if point is None:
        return None
    hits: list[tuple[float, str]] = []
    for record in records:
        if record.get("dxf") != "INSERT":
            continue
        handle = str(record.get("handle") or "")
        box = bboxes.get(handle)
        if not box or len(box) < 4:
            continue
        if not (float(box[0]) <= point[0] <= float(box[2]) and float(box[1]) <= point[1] <= float(box[3])):
            continue
        paper = match_standard_paper(float(box[2]) - float(box[0]), float(box[3]) - float(box[1]))
        if paper is None:
            continue
        area = max(float(box[2]) - float(box[0]), 0.0) * max(float(box[3]) - float(box[1]), 0.0)
        hits.append((area, handle))
    if not hits:
        return None
    hits.sort()
    return hits[0][1]


def _title_cluster_sheet_bbox(
    records: Sequence[Mapping[str, Any]],
    bboxes: Mapping[str, Sequence[float]],
    number_point: tuple[float, float] | None,
    scale_text: str,
) -> list[float] | None:
    owner = _paper_insert_containing(records, bboxes, number_point)
    if owner is not None:
        box = bboxes.get(owner)
        if box and len(box) >= 4:
            return [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
    if number_point is None:
        return None
    match = re.search(r"1\s*[:：]\s*(\d+(?:\.\d+)?)", scale_text)
    factor = float(match.group(1)) if match else 100.0
    if factor <= 0:
        factor = 100.0
    width, height = 594.0 * factor, 420.0 * factor
    x, y = number_point
    return [x - 0.82 * width, y - 0.06 * height, x + 0.18 * width, y + 0.94 * height]


def extract_title_block_templates(
    records: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    definitions: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    labels: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        if record["dxf"] == "ATTDEF" and record["owner_handle"]:
            definitions[record["owner_handle"]].append(record)
        elif (
            record["dxf"] in {"TEXT", "MTEXT"}
            and record["owner_handle"]
            and record.get("text")
        ):
            labels[record["owner_handle"]].append(record)
    result: List[Dict[str, Any]] = []
    for owner, group in definitions.items():
        fields, mapping_evidence = map_title_block_definitions(
            group,
            labels.get(owner, []),
        )
        if not all(field_name in fields for field_name in TITLE_BLOCK_FIELDS):
            continue
        result.append(
            {
                "owner_handle": owner,
                "definition_records": list(group),
                "mapping_evidence": mapping_evidence,
                "roles_by_tag": {
                    title_block_semantic_token(record.get("tag")): role
                    for role, record in fields.items()
                },
            }
        )
    return result


def map_title_block_definitions(
    definitions: Sequence[Mapping[str, Any]],
    native_labels: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[str, Mapping[str, Any]], List[Mapping[str, Any]]]:
    fields: Dict[str, Mapping[str, Any]] = {}
    evidence: List[Mapping[str, Any]] = []
    unresolved: List[Mapping[str, Any]] = []
    semantic_labels = [
        (role, record)
        for record in native_labels
        if (role := title_block_field_role(record.get("text")))
    ]
    for definition in definitions:
        role = title_block_field_role(definition.get("tag")) or title_block_field_role(
            definition.get("prompt")
        )
        if role and role not in fields:
            fields[role] = definition
            label = _nearest_title_block_label(definition, semantic_labels, role)
            if label:
                evidence.append(label)
        else:
            unresolved.append(definition)
    pairs = []
    for definition in unresolved:
        point = definition.get("point") or []
        if len(point) < 2:
            continue
        for role, label in semantic_labels:
            label_point = label.get("point") or []
            if role in fields or len(label_point) < 2:
                continue
            pairs.append(
                (
                    abs(float(point[1]) - float(label_point[1])),
                    abs(float(point[0]) - float(label_point[0])),
                    str(definition.get("handle") or ""),
                    role,
                    definition,
                    label,
                )
            )
    used_definitions = set()
    for _, _, handle, role, definition, label in sorted(pairs, key=lambda item: item[:4]):
        if role in fields or handle in used_definitions:
            continue
        fields[role] = definition
        evidence.append(label)
        used_definitions.add(handle)
    return fields, unique_records(evidence)


def _nearest_title_block_label(
    definition: Mapping[str, Any],
    semantic_labels: Sequence[Tuple[str, Mapping[str, Any]]],
    role: str,
) -> Optional[Mapping[str, Any]]:
    point = definition.get("point") or []
    candidates = []
    if len(point) < 2:
        return None
    for label_role, label in semantic_labels:
        label_point = label.get("point") or []
        if label_role == role and len(label_point) >= 2:
            candidates.append(
                (
                    abs(float(point[1]) - float(label_point[1])),
                    abs(float(point[0]) - float(label_point[0])),
                    label,
                )
            )
    return min(candidates, key=lambda item: item[:2])[2] if candidates else None


def title_block_field_role(value: Any) -> Optional[str]:
    token = title_block_semantic_token(value)
    return next(
        (
            role
            for role, aliases in TITLE_BLOCK_FIELD_ALIASES.items()
            if token in aliases
        ),
        None,
    )


def title_block_semantic_token(value: Any) -> str:
    return re.sub(r"[^A-Z0-9\u4e00-\u9fff]+", "", str(value or "").upper())


# ---------------------------------------------------------------------------
# 图框自读图签：几何图框没有属性块可读，图名与页码是框内的散字
# ---------------------------------------------------------------------------

# 图签栏按图纸毫米排版，与建筑本身的出图比例无关，所以窗口用图纸毫米给出，
# 再乘图框自己量出的出图比例。1:1 摆在模型空间的 A0 与 1:100 画的图框
# 因此共用同一组数，不必按字高倍数猜——同一张图签里标签字高 2.08、
# 图名字高 3.6，字高倍数在两个方向上都对不齐。
TITLE_CELL_DX_MM = (0.5, 60.0)
TITLE_CELL_DY_MM = (-6.0, 14.0)
# 页码写在图签所在的右下角；这个窗口把目录页里成排的 n/33 排除在外。
PAGE_MARK_CORNER_MM = (150.0, 100.0)
PAGE_MARK_RE = re.compile(r"^(\d{1,3})\s*/\s*(\d{1,3})$")
# 同一行的两段文字基线之差不会超过半个字高。
TITLE_LINE_TOLERANCE = 0.6
# 读得完整的一行是一张图的图名；读不完整的是下一行的折行前半句。
_TITLE_LINE_ENDINGS = ("图", "表", "说明", "样", "录")
_MTEXT_FORMAT_RE = re.compile(r"\\[A-Za-z][^;]*;")


def plain_text(value: Any) -> str:
    """MTEXT 的排版码不是图名的一部分。"""

    return _MTEXT_FORMAT_RE.sub("", str(value or "")).replace("\\P", " ").strip()


def read_frame_title_block(
    records: Sequence[Mapping[str, Any]],
    bbox: Sequence[float],
    *,
    plot_scale: float = 1.0,
) -> Dict[str, Any]:
    """Read a geometric frame's own title block: its 图名 and its ``n/N`` mark.

    Strategy A reads a title block off an INSERT's attributes and strategy B's
    text-label fallback needs a labelled 图号 slot. A frame found by its paper
    size has neither: the page mark is a loose text in the bottom-right corner
    and the 图名 sits in the cell right of a 图纸名称 label. Both are read here
    against the frame itself, which is the only thing such a sheet is sure of.
    """

    if not bbox or len(bbox) < 4 or plot_scale <= 0:
        return {}
    texts = [
        item
        for item in (_frame_text(record, bbox) for record in records)
        if item is not None
    ]
    result: Dict[str, Any] = {}
    mark = _page_mark(texts, bbox, plot_scale)
    if mark is not None:
        numerator, denominator = PAGE_MARK_RE.fullmatch(mark["text"]).groups()
        result["drawing_number"] = f"{int(numerator)}/{int(denominator)}"
        result["drawing_number_text"] = mark["text"]
        result["drawing_number_record"] = mark["record"]
    title = _title_cell(texts, plot_scale)
    if title:
        result["title"] = _join_title_lines(title)
        result["title_records"] = [item["record"] for item in title]
    return result


def _frame_text(
    record: Mapping[str, Any], bbox: Sequence[float]
) -> Optional[Dict[str, Any]]:
    if record.get("dxf") not in {"TEXT", "MTEXT"}:
        return None
    text = plain_text(record.get("text"))
    point = _point2(record.get("point"))
    if not text or point is None:
        return None
    if not (bbox[0] <= point[0] <= bbox[2] and bbox[1] <= point[1] <= bbox[3]):
        return None
    return {
        "text": text,
        "x": point[0],
        "y": point[1],
        "height": _text_height(record),
        "record": record,
    }


def _page_mark(
    texts: Sequence[Mapping[str, Any]], bbox: Sequence[float], plot_scale: float
) -> Optional[Mapping[str, Any]]:
    width, height = (value * plot_scale for value in PAGE_MARK_CORNER_MM)
    corner = [bbox[2] - width, bbox[1], bbox[2], bbox[1] + height]
    marks = [
        item
        for item in texts
        if PAGE_MARK_RE.fullmatch(item["text"])
        and corner[0] <= item["x"] <= corner[2]
        and corner[1] <= item["y"] <= corner[3]
    ]
    if not marks:
        return None
    return min(marks, key=lambda item: math.hypot(bbox[2] - item["x"], item["y"] - bbox[1]))


def _title_cell(
    texts: Sequence[Mapping[str, Any]], plot_scale: float
) -> List[Mapping[str, Any]]:
    label = next(
        (
            item
            for item in texts
            if title_block_field_role(item["text"]) == "title"
            and _is_chinese_slot_label(item["text"])
        ),
        None,
    )
    if label is None:
        return []
    left, right = (value * plot_scale for value in TITLE_CELL_DX_MM)
    below, above = (value * plot_scale for value in TITLE_CELL_DY_MM)
    return sorted(
        (
            item
            for item in texts
            if item is not label
            and left <= item["x"] - label["x"] <= right
            and below <= item["y"] - label["y"] <= above
        ),
        key=lambda item: (-item["y"], item["x"]),
    )


def _join_title_lines(fragments: Sequence[Mapping[str, Any]]) -> str:
    """One cell, several drawings, and titles that wrap — three cases, one rule.

    Fragments sharing a baseline are separate entries on the same row. A row
    that already reads as a finished drawing name is its own title; one that
    does not is the first half of the row beneath it, wrapped.
    """

    lines: List[List[Mapping[str, Any]]] = []
    for fragment in fragments:
        tolerance = TITLE_LINE_TOLERANCE * fragment["height"]
        if lines and abs(lines[-1][0]["y"] - fragment["y"]) <= tolerance:
            lines[-1].append(fragment)
        else:
            lines.append([fragment])
    joined = ["、".join(item["text"] for item in line) for line in lines]
    title = ""
    for index, line in enumerate(joined):
        if not title:
            title = line
        elif joined[index - 1].endswith(_TITLE_LINE_ENDINGS):
            title = f"{title}、{line}"
        else:
            title = f"{title}{line}"
    return title


def link_xrecords_to_inserts(
    records: Sequence[Mapping[str, Any]], insert_handles: set
) -> Dict[str, List[Mapping[str, Any]]]:
    owner_by_handle = {
        record["handle"]: record["owner_handle"] for record in records if record["handle"]
    }
    linked: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        if record["dxf"] != "XRECORD":
            continue
        current = record["owner_handle"]
        visited = set()
        while current and current not in visited:
            if current in insert_handles:
                linked[current].append(record)
                break
            visited.add(current)
            current = owner_by_handle.get(current, "")
    return linked


def frame_spec_from_xrecords(
    xrecords: Sequence[Mapping[str, Any]], insert: Mapping[str, Any]
) -> Optional[Dict[str, Any]]:
    for record in xrecords:
        entries = record["xrecord_entries"]
        values = [entry.get("value") for entry in entries]
        if "图框宽" not in values or "图框高" not in values:
            continue
        frame_format: Optional[str] = None
        width: Optional[float] = None
        height: Optional[float] = None
        for index, entry in enumerate(entries):
            code = entry.get("code")
            value = entry.get("value")
            if code == 1 and isinstance(value, str) and FORMAT_RE.fullmatch(value):
                frame_format = value
            if value == "图框宽" and index + 1 < len(entries):
                width = _float(entries[index + 1].get("value"))
            if value == "图框高" and index + 1 < len(entries):
                height = _float(entries[index + 1].get("value"))
        scale = insert.get("scale") or []
        return {
            "format": frame_format,
            "width": width,
            "height": height,
            "scaled_width": width * scale[0] if width is not None and scale else None,
            "scaled_height": height * scale[1] if height is not None and len(scale) > 1 else None,
            "basis": "dynamic_block_xrecord",
        }
    return None


def unique_records(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    seen = set()
    result = []
    for record in records:
        handle = record.get("handle")
        if not handle or handle in seen:
            continue
        seen.add(handle)
        result.append(record)
    return result


def detect_block_title_frames(
    records: Sequence[Mapping[str, Any]],
    occurrence_bboxes: Mapping[str, Sequence[float]],
    *,
    title_groups: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> List[FrameCandidate]:
    """Strategy A: attribute-bearing title-block inserts plus paper-shaped inserts."""

    if title_groups is None:
        template_groups = extract_title_block_templates(records)
        title_groups = extract_title_blocks(records, template_groups)
    by_handle = {str(record.get("handle") or ""): record for record in records}
    candidates: List[FrameCandidate] = []
    attributed_handles = set()
    for insert_handle, group in title_groups.items():
        attributed_handles.add(insert_handle)
        insert = by_handle.get(insert_handle, {})
        bbox = list(occurrence_bboxes.get(insert_handle) or []) or None
        paper = match_standard_paper(bbox[2] - bbox[0], bbox[3] - bbox[1]) if bbox else None
        fields = group["fields"]
        candidates.append(
            FrameCandidate(
                strategy="block_title_frame",
                bbox=bbox,
                confidence=0.95,
                paper=paper,
                evidence_refs=[
                    _record_ref(insert),
                    *(_record_ref(attr) for attr in group["attributes"]),
                ],
                insert_handle=insert_handle,
                details={
                    "kind": "attributed_title_block",
                    "drawing_number": str(fields["drawing_number"].get("text") or "").strip(),
                    "title": str(fields["title"].get("text") or "").strip(),
                },
            )
        )
    for record in records:
        if record.get("dxf") != "INSERT":
            continue
        handle = str(record.get("handle") or "")
        if not handle or handle in attributed_handles:
            continue
        bbox = occurrence_bboxes.get(handle)
        if not bbox or len(bbox) < 4:
            continue
        paper = match_standard_paper(bbox[2] - bbox[0], bbox[3] - bbox[1])
        if paper is None:
            continue
        candidates.append(
            FrameCandidate(
                strategy="block_title_frame",
                bbox=list(bbox),
                confidence=0.5,
                paper=paper,
                evidence_refs=[_record_ref(record)],
                insert_handle=handle,
                details={"kind": "paper_shaped_insert", "block_name": record.get("owner_name")},
            )
        )
    return candidates


# ---------------------------------------------------------------------------
# 标准幅面匹配（GB/T 14689：基础幅面 + 长边 1/4 模数加长）
# ---------------------------------------------------------------------------


def match_standard_paper(
    width: float, height: float, *, require_plot_scale: bool = True
) -> Optional[Dict[str, Any]]:
    if not width or not height or width <= 0 or height <= 0:
        return None
    long_side, short_side = max(width, height), min(width, height)
    best: Optional[Dict[str, Any]] = None
    for format_name, (base_long, base_short) in BASE_PAPER_FORMATS.items():
        scale = short_side / base_short
        if scale <= 0:
            continue
        if require_plot_scale and not _near_plot_scale(scale):
            continue
        for quarters in range(0, MAX_EXTENSION_QUARTERS + 1):
            expected_long = round(base_long * (1 + quarters / 4.0))
            deviation = abs(long_side - expected_long * scale) / (expected_long * scale)
            if deviation > PAPER_MATCH_TOLERANCE:
                continue
            label = format_name if quarters == 0 else f"{format_name}+{quarters}/4"
            entry = {
                "format": label,
                "width_mm": float(expected_long),
                "height_mm": float(base_short),
                "scale": scale,
                "deviation": deviation,
            }
            if best is None or deviation < best["deviation"]:
                best = entry
    return best


def _near_plot_scale(scale: float) -> bool:
    return any(
        abs(scale - snap) <= snap * PLOT_SCALE_TOLERANCE for snap in PLOT_SCALE_SNAP
    )


# ---------------------------------------------------------------------------
# 策略B standard_rect_frame：模型空间标准幅面矩形（LWPOLYLINE 与 LINE 组合）
# ---------------------------------------------------------------------------


def detect_standard_rect_frames(
    raw_export: Union[str, Path, Mapping[str, Any]],
    *,
    max_block_depth: int = 2,
) -> List[FrameCandidate]:
    """Strategy B: closed rectangles whose size matches a standard paper format."""

    raw = _load_raw(raw_export)
    objects = raw.get("OBJECTS") or []
    by_handle: Dict[str, Mapping[str, Any]] = {}
    for item in objects:
        handle = _raw_handle(item)
        if handle:
            by_handle[handle] = item
    model_space = next(
        (
            item
            for item in objects
            if (item.get("object") or item.get("entity")) == "BLOCK_HEADER"
            # dwgread emits "*Model_Space" (R13+) or "*MODEL_SPACE" (R12)
            # depending on the source file; compare case-insensitively.
            and str(item.get("name") or "").upper() == "*MODEL_SPACE"
        ),
        None,
    )
    if model_space is None:
        return []

    rects: List[Dict[str, Any]] = []
    lines: List[Tuple[float, float, float, float, str]] = []

    def visit(entity_refs: Sequence[Any], transform: Tuple[float, float, float, float], depth: int) -> None:
        for ref in entity_refs or []:
            entity = by_handle.get(_raw_handle({"handle": ref}))
            if entity is None:
                continue
            kind = entity.get("entity")
            if kind == "LWPOLYLINE":
                rect = _polyline_rect(entity)
                if rect is not None:
                    rects.append(
                        {
                            "bbox": _apply_transform_bbox(rect, transform),
                            "handle": _raw_handle(entity),
                            "source": "lwpolyline",
                        }
                    )
            elif kind == "LINE":
                start, end = entity.get("start"), entity.get("end")
                if start and end:
                    (x0, y0), (x1, y1) = _apply_transform_point(start, transform), _apply_transform_point(end, transform)
                    lines.append((x0, y0, x1, y1, _raw_handle(entity) or ""))
            elif kind == "INSERT" and depth < max_block_depth:
                child_transform = _insert_transform(entity, transform)
                if child_transform is None:
                    continue
                block = by_handle.get(_raw_handle({"handle": entity.get("block_header")}))
                if block is not None:
                    visit(block.get("entities") or [], child_transform, depth + 1)

    visit(model_space.get("entities") or [], (0.0, 0.0, 1.0, 0.0), 0)
    rects.extend(_rects_from_lines(lines))

    candidates: List[FrameCandidate] = []
    matched_rects = []
    for rect in rects:
        bbox = rect["bbox"]
        paper = match_standard_paper(bbox[2] - bbox[0], bbox[3] - bbox[1])
        if paper is not None:
            matched_rects.append({**rect, "paper": paper})
    for outer in matched_rects:
        inner = _find_inner_frame(outer, rects)
        confidence = 0.85 if inner else 0.6
        details: Dict[str, Any] = {"source": outer["source"]}
        if inner:
            details["inner_frame"] = {
                "bbox": inner["bbox"],
                "handle": inner.get("handle"),
                "margins_mm": inner["margins_mm"],
            }
        candidates.append(
            FrameCandidate(
                strategy="standard_rect_frame",
                bbox=[round(value, 6) for value in outer["bbox"]],
                confidence=confidence,
                paper=outer["paper"],
                evidence_refs=[{"handle": outer["handle"]}] if outer.get("handle") else [],
                details=details,
            )
        )
    return _dedup_candidates(candidates)


def _polyline_rect(entity: Mapping[str, Any]) -> Optional[List[float]]:
    flag = entity.get("flag") or 0
    if not flag & 512:
        return None
    points = entity.get("points") or []
    if len(points) == 5 and _close(points[0], points[4]):
        points = points[:4]
    if len(points) != 4:
        return None
    xs = sorted(point[0] for point in points)
    ys = sorted(point[1] for point in points)
    if xs[-1] - xs[0] <= 0 or ys[-1] - ys[0] <= 0:
        return None
    tolerance = max(xs[-1] - xs[0], ys[-1] - ys[0]) * 1e-6 + 1e-6
    for point in points:
        near_x = abs(point[0] - xs[0]) <= tolerance or abs(point[0] - xs[-1]) <= tolerance
        near_y = abs(point[1] - ys[0]) <= tolerance or abs(point[1] - ys[-1]) <= tolerance
        if not (near_x and near_y):
            return None
    return [xs[0], ys[0], xs[-1], ys[-1]]


def _rects_from_lines(
    lines: Sequence[Tuple[float, float, float, float, str]],
) -> List[Dict[str, Any]]:
    """拼正交闭矩形。只保留可能构成标准图幅的长边，竖线按 x 索引避免 O(n²)。"""

    horizontals: Dict[Tuple[float, float], List[Tuple[float, str]]] = defaultdict(list)
    verticals_by_x: Dict[float, List[Tuple[float, float, str]]] = defaultdict(list)
    for x0, y0, x1, y1, handle in lines:
        if abs(y0 - y1) <= 1e-6 and abs(x0 - x1) >= MIN_SHEET_FRAME_SIDE:
            key = (round(min(x0, x1), 3), round(max(x0, x1), 3))
            horizontals[key].append((y0, handle))
        elif abs(x0 - x1) <= 1e-6 and abs(y0 - y1) >= MIN_SHEET_FRAME_SIDE:
            verticals_by_x[round(x0, 3)].append((min(y0, y1), max(y0, y1), handle))
    xs_sorted = sorted(verticals_by_x)
    results: List[Dict[str, Any]] = []
    for (x_min, x_max), entries in horizontals.items():
        if len(entries) < 2:
            continue
        ys = sorted({round(y, 3) for y, _ in entries})
        for low_index in range(len(ys)):
            for high_index in range(low_index + 1, len(ys)):
                y_min, y_max = ys[low_index], ys[high_index]
                if y_max - y_min < MIN_SHEET_FRAME_SIDE:
                    continue
                tolerance = max(x_max - x_min, y_max - y_min) * 1e-4 + 1e-3
                if not (
                    _covering_vertical(xs_sorted, verticals_by_x, x_min, y_min, y_max, tolerance)
                    and _covering_vertical(xs_sorted, verticals_by_x, x_max, y_min, y_max, tolerance)
                ):
                    continue
                handles = [handle for _, handle in entries]
                results.append(
                    {
                        "bbox": [x_min, y_min, x_max, y_max],
                        "handle": handles[0] if handles else None,
                        "source": "line_loop",
                    }
                )
    return results


def _covering_vertical(
    xs_sorted: Sequence[float],
    verticals_by_x: Mapping[float, Sequence[Tuple[float, float, str]]],
    x_target: float,
    y_min: float,
    y_max: float,
    tolerance: float,
) -> bool:
    left = bisect_left(xs_sorted, x_target - tolerance)
    right = bisect_right(xs_sorted, x_target + tolerance)
    for x in xs_sorted[left:right]:
        if abs(x - x_target) > tolerance:
            continue
        for y0, y1, _ in verticals_by_x[x]:
            if y0 <= y_min + tolerance and y1 >= y_max - tolerance:
                return True
    return False


def _find_inner_frame(
    outer: Mapping[str, Any], rects: Sequence[Mapping[str, Any]]
) -> Optional[Dict[str, Any]]:
    bbox = outer["bbox"]
    scale = float(outer["paper"]["scale"])
    low, high = INNER_FRAME_MARGIN_MM[0] * scale, INNER_FRAME_MARGIN_MM[1] * scale
    for rect in rects:
        other = rect["bbox"]
        if other == bbox:
            continue
        margins = [
            other[0] - bbox[0],
            other[1] - bbox[1],
            bbox[2] - other[2],
            bbox[3] - other[3],
        ]
        if all(low <= margin <= high for margin in margins):
            return {
                "bbox": [round(value, 6) for value in other],
                "handle": rect.get("handle"),
                "margins_mm": [round(margin / scale, 3) for margin in margins],
            }
    return None


# ---------------------------------------------------------------------------
# 策略C layout_space：DWG 纸空间布局枚举
# ---------------------------------------------------------------------------


def enumerate_layout_spaces(
    raw_export: Union[str, Path, Mapping[str, Any]],
) -> List[FrameCandidate]:
    """Strategy C: every non-Model paper-space layout is one page candidate."""

    raw = _load_raw(raw_export)
    objects = raw.get("OBJECTS") or []
    by_handle = {}
    for item in objects:
        handle = _raw_handle(item)
        if handle:
            by_handle[handle] = item
    candidates: List[FrameCandidate] = []
    for item in objects:
        if (item.get("object") or item.get("entity")) != "LAYOUT":
            continue
        name = str(item.get("layout_name") or "")
        block = by_handle.get(_raw_handle({"handle": item.get("block_header")}))
        is_model = name.lower() == "model" or (
            block is not None
            and str(block.get("name") or "").upper() == "*MODEL_SPACE"
        )
        if is_model:
            continue
        entity_refs = (block.get("entities") or []) if block is not None else []
        entity_kinds: Dict[str, int] = defaultdict(int)
        viewports = []
        for ref in entity_refs:
            entity = by_handle.get(_raw_handle({"handle": ref}))
            if entity is None:
                continue
            kind = str(entity.get("entity") or "")
            entity_kinds[kind] += 1
            if kind == "VIEWPORT":
                viewports.append(
                    {
                        "handle": _raw_handle(entity),
                        "center": entity.get("center"),
                        "width": entity.get("width"),
                        "height": entity.get("height"),
                    }
                )
        content_count = sum(
            count for kind, count in entity_kinds.items() if kind not in {"VIEWPORT", ""}
        )
        paper_width = _float(item.get("plotsettings.paper_width"))
        paper_height = _float(item.get("plotsettings.paper_height"))
        candidates.append(
            FrameCandidate(
                strategy="layout_space",
                bbox=None,
                confidence=0.7 if content_count else 0.2,
                paper=(
                    {"format": None, "width_mm": paper_width, "height_mm": paper_height, "scale": 1.0}
                    if paper_width and paper_height
                    else None
                ),
                evidence_refs=[{"handle": _raw_handle(item)}],
                layout_name=name,
                details={
                    "entity_counts": dict(entity_kinds),
                    "content_entity_count": content_count,
                    "viewports": viewports,
                    "tab_order": item.get("tab_order"),
                },
            )
        )
    return candidates


# ---------------------------------------------------------------------------
# 策略D llm_arbitration：仅在候选冲突时触发的 LLM 仲裁
# ---------------------------------------------------------------------------


ARBITRATION_TASK = "arbitrate_frame_candidate"
ARBITRATION_FIELDS = ("drawing_number", "drawing_title", "scale")


def arbitrate_frame_with_llm(
    candidate: Mapping[str, Any],
    texts: Sequence[Mapping[str, Any]],
    *,
    provider: Any = None,
) -> Dict[str, Any]:
    """Strategy D: ask the LLM whether one conflicted candidate region is a sheet.

    ``texts`` are the text records already located inside the candidate bbox;
    each needs ``text`` and ``evidence_ref``. The verdict only keeps proposals
    whose value literally appears in the cited evidence text (防伪纪律), so the
    LLM arbitrates placement while code keeps geometry and counting.
    """

    from ..llm.provider import LLMProvider
    from ..llm.proposals import SEMANTIC_PROPOSAL_OUTPUT_SCHEMA, decode_semantic_proposal

    text_records = [
        {"text": str(item.get("text") or ""), "evidence_ref": str(item.get("evidence_ref") or "")}
        for item in texts
        if item.get("text") and item.get("evidence_ref")
    ]
    payload = {
        "task": ARBITRATION_TASK,
        "candidate": {
            "strategy": candidate.get("strategy"),
            "bbox": candidate.get("bbox"),
            "paper": candidate.get("paper"),
        },
        "texts": text_records,
        "allowed_fields": list(ARBITRATION_FIELDS),
    }
    prompt = (
        "Decide whether the supplied CAD frame candidate region is one drawing sheet. "
        "Use only the supplied local texts; never invent values. Emit proposals only for "
        "allowed_fields, each value copied verbatim from one cited evidence text. If the "
        "region is not a sheet or the texts are insufficient, return status unknown with "
        "no proposals.\n\n" + json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    )
    active_provider = provider if provider is not None else LLMProvider()
    response = active_provider.complete(prompt, output_schema=SEMANTIC_PROPOSAL_OUTPUT_SCHEMA)
    decoded = decode_semantic_proposal(response.data) or {"status": "unknown", "proposals": []}
    texts_by_ref = {item["evidence_ref"]: item["text"] for item in text_records}
    verified = []
    for proposal in decoded.get("proposals") or []:
        if proposal.get("field") not in ARBITRATION_FIELDS:
            continue
        value = str(proposal.get("value") or "")
        refs = [ref for ref in proposal.get("evidence_refs") or [] if ref in texts_by_ref]
        if value and refs and any(value in texts_by_ref[ref] for ref in refs):
            verified.append({**proposal, "evidence_refs": refs})
    return {
        "task": ARBITRATION_TASK,
        "status": decoded.get("status"),
        "is_sheet": bool(verified),
        "proposals": verified,
        "rejected_proposal_count": len(decoded.get("proposals") or []) - len(verified),
    }


# ---------------------------------------------------------------------------
# 级联融合
# ---------------------------------------------------------------------------


def run_frame_cascade(
    *,
    records: Sequence[Mapping[str, Any]],
    occurrence_bboxes: Mapping[str, Sequence[float]],
    title_groups: Optional[Mapping[str, Mapping[str, Any]]] = None,
    raw_export_path: Optional[Union[str, Path]] = None,
    llm_provider: Any = None,
    llm_enabled: bool = False,
    candidate_texts: Optional[Mapping[int, Sequence[Mapping[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Run strategies A→B→C (D on conflict only) and fuse candidates by IoU.

    Returns a JSON-ready dict: fused candidates, per-strategy statistics, the
    supplemental candidates that strategy A did not cover, and the strategy-D
    trigger record. Strategy A candidates always win IoU dedup ties.
    """

    strategy_a = detect_block_title_frames(
        records, occurrence_bboxes, title_groups=title_groups
    )
    attributed = [
        candidate for candidate in strategy_a if candidate.details.get("kind") == "attributed_title_block"
    ]

    strategy_b: List[FrameCandidate] = []
    strategy_c: List[FrameCandidate] = []
    raw_available = False
    if raw_export_path is not None and Path(raw_export_path).is_file():
        raw_available = True
        raw = _load_raw(raw_export_path)
        strategy_b = detect_standard_rect_frames(raw)
        strategy_c = enumerate_layout_spaces(raw)

    fused: List[Dict[str, Any]] = [candidate.to_dict() for candidate in strategy_a]
    b_overlaps: List[Dict[str, Any]] = []
    supplemental: List[Dict[str, Any]] = []
    for candidate in strategy_b:
        best_iou, best_match = 0.0, None
        for existing in attributed:
            iou = bbox_iou(candidate.bbox, existing.bbox)
            if iou > best_iou:
                best_iou, best_match = iou, existing
        if best_match is not None and best_iou >= IOU_DEDUP_THRESHOLD:
            b_overlaps.append(
                {
                    "bbox": candidate.bbox,
                    "paper": candidate.paper,
                    "iou_with_strategy_a": round(best_iou, 6),
                    "matched_insert_handle": best_match.insert_handle,
                    "has_inner_frame": "inner_frame" in candidate.details,
                }
            )
        else:
            entry = candidate.to_dict()
            entry["iou_with_strategy_a"] = round(best_iou, 6)
            entry["promotable"] = "inner_frame" in candidate.details
            supplemental.append(entry)
            fused.append(entry)
    for candidate in strategy_c:
        entry = candidate.to_dict()
        if candidate.details.get("content_entity_count"):
            entry["promotable"] = True
            supplemental.append(entry)
        fused.append(entry)

    conflicts = [
        entry
        for entry in supplemental
        if entry["strategy"] == "standard_rect_frame"
        or (entry["strategy"] == "layout_space" and entry["details"].get("content_entity_count"))
    ]
    arbitration: Dict[str, Any] = {"triggered": False, "conflict_count": len(conflicts)}
    if conflicts and llm_enabled:
        arbitration["triggered"] = True
        arbitration["results"] = []
        for index, entry in enumerate(conflicts):
            texts = (candidate_texts or {}).get(index) or []
            if not texts:
                arbitration["results"].append(
                    {"candidate_index": index, "status": "skipped_no_local_text"}
                )
                continue
            arbitration["results"].append(
                {
                    "candidate_index": index,
                    **arbitrate_frame_with_llm(entry, texts, provider=llm_provider),
                }
            )
        for result in arbitration["results"]:
            if result.get("status") == "skipped_no_local_text":
                continue
            index = result.get("candidate_index")
            if not isinstance(index, int) or index >= len(conflicts):
                continue
            if not result.get("is_sheet"):
                conflicts[index]["promotable"] = False
    elif conflicts:
        arbitration["reason"] = "llm_disabled_conflicts_retained_as_supplemental"
    else:
        arbitration["reason"] = "no_conflicts_between_strategies"

    return {
        "strategies": {
            "block_title_frame": {
                "candidates": len(strategy_a),
                "attributed": len(attributed),
                "paper_shaped_inserts": len(strategy_a) - len(attributed),
            },
            "standard_rect_frame": {
                "available": raw_available,
                "candidates": len(strategy_b),
                "overlapping_strategy_a": len(b_overlaps),
                "overlaps": b_overlaps,
            },
            "layout_space": {
                "available": raw_available,
                "layouts": len(strategy_c),
                "layouts_with_content": sum(
                    1 for candidate in strategy_c if candidate.details.get("content_entity_count")
                ),
                "items": [candidate.to_dict() for candidate in strategy_c],
            },
            "llm_arbitration": arbitration,
        },
        "candidates": fused,
        "supplemental_candidates": supplemental,
    }


def bbox_iou(a: Optional[Sequence[float]], b: Optional[Sequence[float]]) -> float:
    if not a or not b or len(a) < 4 or len(b) < 4:
        return 0.0
    x_min, y_min = max(a[0], b[0]), max(a[1], b[1])
    x_max, y_max = min(a[2], b[2]), min(a[3], b[3])
    if x_max <= x_min or y_max <= y_min:
        return 0.0
    intersection = (x_max - x_min) * (y_max - y_min)
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


def _dedup_candidates(candidates: List[FrameCandidate]) -> List[FrameCandidate]:
    kept: List[FrameCandidate] = []
    for candidate in sorted(candidates, key=lambda item: -item.confidence):
        if any(bbox_iou(candidate.bbox, existing.bbox) >= 0.95 for existing in kept):
            continue
        kept.append(candidate)
    return kept


def _record_ref(record: Mapping[str, Any]) -> Dict[str, Any]:
    result = {
        "source_record_id": record.get("source_record_id"),
        "handle": record.get("handle"),
        "raw_ref": record.get("raw_ref"),
    }
    return {key: value for key, value in result.items() if value is not None}


def _load_raw(raw_export: Union[str, Path, Mapping[str, Any]]) -> Mapping[str, Any]:
    if isinstance(raw_export, Mapping):
        return raw_export
    with Path(raw_export).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _raw_handle(item: Mapping[str, Any]) -> Optional[str]:
    value = item.get("handle")
    if isinstance(value, list) and value:
        return format(int(value[-1]), "X")
    if isinstance(value, str):
        return value
    return None


def _insert_transform(
    entity: Mapping[str, Any], parent: Tuple[float, float, float, float]
) -> Optional[Tuple[float, float, float, float]]:
    point = entity.get("ins_pt") or [0.0, 0.0]
    scale = entity.get("scale") or [1.0, 1.0, 1.0]
    rotation = float(entity.get("rotation") or 0.0)
    quarter = rotation / (math.pi / 2.0)
    if abs(quarter - round(quarter)) > 1e-6:
        return None
    if abs(float(scale[0]) - float(scale[1])) > abs(float(scale[0])) * 1e-6:
        return None
    px, py, ps, pr = parent
    local = (float(point[0]), float(point[1]), float(scale[0]), rotation)
    lx, ly = _rotate_scale(local[0], local[1], ps, pr)
    return (px + lx, py + ly, ps * local[2], pr + local[3])


def _apply_transform_point(
    point: Sequence[float], transform: Tuple[float, float, float, float]
) -> Tuple[float, float]:
    tx, ty, scale, rotation = transform
    x, y = _rotate_scale(float(point[0]), float(point[1]), scale, rotation)
    return (tx + x, ty + y)


def _apply_transform_bbox(
    bbox: Sequence[float], transform: Tuple[float, float, float, float]
) -> List[float]:
    corners = [
        _apply_transform_point((bbox[0], bbox[1]), transform),
        _apply_transform_point((bbox[2], bbox[1]), transform),
        _apply_transform_point((bbox[2], bbox[3]), transform),
        _apply_transform_point((bbox[0], bbox[3]), transform),
    ]
    xs = [corner[0] for corner in corners]
    ys = [corner[1] for corner in corners]
    return [min(xs), min(ys), max(xs), max(ys)]


def _rotate_scale(x: float, y: float, scale: float, rotation: float) -> Tuple[float, float]:
    cos_r, sin_r = math.cos(rotation), math.sin(rotation)
    return (scale * (x * cos_r - y * sin_r), scale * (x * sin_r + y * cos_r))


def _close(a: Sequence[float], b: Sequence[float]) -> bool:
    return abs(a[0] - b[0]) <= 1e-6 and abs(a[1] - b[1]) <= 1e-6


def _float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
