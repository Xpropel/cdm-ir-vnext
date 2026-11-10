"""S0 目录核对闸门：图纸目录声明与实际框定图纸的双向一致性检查。

图号不是唯一身份。图签写错（两个 N05）或目录写错（W03 写成 W02）时，
按图名对照，再按左上角阅读序（先行后列，从上到下、从左到右）配对。
闸门与建链共用同一套 pairing，避免 first-wins 错链。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence


DEFAULT_FIELD_MISSING_THRESHOLD = 0.2
REQUIRED_SHEET_FIELDS = ("drawing_number", "title", "scale")

_FULLWIDTH_OFFSET = 0xFEE0
_NUMBER_KEYS = ("drawing_number", "图号", "number")
_TITLE_KEYS = ("title", "图纸名称", "drawing_title", "name")
_FORMAT_KEYS = ("declared_format", "规格", "format")


def normalize_drawing_number(value: Any) -> str:
    """Fold full-width characters, spaces, and case so directory and frame ids compare."""

    text = str(value or "")
    folded = []
    for char in text:
        code = ord(char)
        if 0xFF01 <= code <= 0xFF5E:
            char = chr(code - _FULLWIDTH_OFFSET)
        elif code in (0x3000, 0x00A0):
            char = " "
        folded.append(char)
    return "".join(folded).replace(" ", "").upper()


@dataclass(frozen=True)
class DirectoryMatch:
    """One declared-row ↔ framed-sheet pairing."""

    declared_index: int
    framed_index: int
    method: str


@dataclass
class DirectoryPairing:
    """Complete matching of directory rows to framed sheets."""

    matches: List[DirectoryMatch] = field(default_factory=list)
    unmatched_declared: List[int] = field(default_factory=list)
    unmatched_framed: List[int] = field(default_factory=list)


@dataclass
class GateResult:
    """Outcome of the directory↔frame reconciliation gate."""

    status: str
    declared_count: int
    framed_count: int
    matched: List[Dict[str, Any]]
    missing_sheets: List[Dict[str, Any]]
    undeclared_sheets: List[Dict[str, Any]]
    duplicate_numbers: Dict[str, List[str]]
    field_completeness: Dict[str, Any]
    notes: List[str] = field(default_factory=list)
    pairing: Optional[DirectoryPairing] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "declared_count": self.declared_count,
            "framed_count": self.framed_count,
            "matched": self.matched,
            "missing_sheets": self.missing_sheets,
            "undeclared_sheets": self.undeclared_sheets,
            "duplicate_numbers": self.duplicate_numbers,
            "field_completeness": self.field_completeness,
            "notes": self.notes,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)


def pair_directory_frames(
    directory_rows: Sequence[Mapping[str, Any]],
    sheets: Sequence[Any],
) -> DirectoryPairing:
    """Pair directory rows to framed sheets: unique number, then title, then top-left order."""

    declared = [_declared_entry(row, index) for index, row in enumerate(directory_rows)]
    declared = [entry for entry in declared if entry["normalized_number"]]
    framed = []
    for index, sheet in enumerate(sheets):
        entry = _framed_entry(sheet, index)
        if entry is not None:
            framed.append(entry)

    unpaired_declared = {entry["index"] for entry in declared}
    unpaired_framed = {entry["index"] for entry in framed}
    declared_by_index = {entry["index"]: entry for entry in declared}
    framed_by_index = {entry["index"]: entry for entry in framed}
    matches: List[DirectoryMatch] = []

    def claim(declared_index: int, framed_index: int, method: str) -> None:
        if declared_index not in unpaired_declared or framed_index not in unpaired_framed:
            return
        unpaired_declared.discard(declared_index)
        unpaired_framed.discard(framed_index)
        matches.append(
            DirectoryMatch(
                declared_index=declared_index,
                framed_index=framed_index,
                method=method,
            )
        )

    _pair_unique_numbers(
        declared, framed, unpaired_declared, unpaired_framed, claim
    )
    _pair_unique_titles(
        [declared_by_index[index] for index in sorted(unpaired_declared)],
        [framed_by_index[index] for index in sorted(unpaired_framed)],
        claim,
    )
    _pair_reading_order(
        [declared_by_index[index] for index in sorted(unpaired_declared)],
        [framed_by_index[index] for index in sorted(unpaired_framed)],
        claim,
    )

    return DirectoryPairing(
        matches=matches,
        unmatched_declared=sorted(unpaired_declared),
        unmatched_framed=sorted(unpaired_framed),
    )


def reconcile_directory(
    directory_rows: Sequence[Mapping[str, Any]],
    sheets: Sequence[Any],
    *,
    field_missing_threshold: float = DEFAULT_FIELD_MISSING_THRESHOLD,
    pairing: Optional[DirectoryPairing] = None,
) -> GateResult:
    """Cross-check declared directory rows against actually framed sheets."""

    declared = [_declared_entry(row, index) for index, row in enumerate(directory_rows)]
    declared = [entry for entry in declared if entry["normalized_number"]]
    framed = []
    for index, sheet in enumerate(sheets):
        entry = _framed_entry(sheet, index)
        if entry is not None:
            framed.append(entry)
    declared_by_index = {entry["index"]: entry for entry in declared}
    framed_by_index = {entry["index"]: entry for entry in framed}

    used = pairing or pair_directory_frames(directory_rows, sheets)
    declared_by_number: Dict[str, List[Dict[str, Any]]] = {}
    for entry in declared:
        declared_by_number.setdefault(entry["normalized_number"], []).append(entry)
    framed_by_number: Dict[str, List[Dict[str, Any]]] = {}
    for entry in framed:
        framed_by_number.setdefault(entry["normalized_number"], []).append(entry)

    matched: List[Dict[str, Any]] = []
    for item in used.matches:
        entry = declared_by_index[item.declared_index]
        frame = framed_by_index[item.framed_index]
        matched.append(
            {
                "drawing_number": entry["drawing_number"],
                "framed_drawing_number": frame["drawing_number"],
                "declared_title": entry["title"],
                "framed_title": frame["title"],
                "sheet_id": frame["sheet_id"],
                "frame_strategy": frame["frame_strategy"],
                "title_compatible": _titles_compatible(entry["title"], frame["title"]),
                "number_agrees": (
                    entry["normalized_number"] == frame["normalized_number"]
                ),
                "match_method": item.method,
                "declared_sequence": entry["sequence"],
            }
        )

    missing = [
        {
            "drawing_number": declared_by_index[index]["drawing_number"],
            "title": declared_by_index[index]["title"],
            "declared_format": declared_by_index[index]["declared_format"],
            "sequence": declared_by_index[index]["sequence"],
        }
        for index in used.unmatched_declared
        if index in declared_by_index
    ]
    undeclared = [
        {
            "drawing_number": framed_by_index[index]["drawing_number"],
            "title": framed_by_index[index]["title"],
            "sheet_id": framed_by_index[index]["sheet_id"],
            "frame_strategy": framed_by_index[index]["frame_strategy"],
        }
        for index in used.unmatched_framed
        if index in framed_by_index
    ]
    duplicates = {
        "declared": sorted(
            entries[0]["drawing_number"]
            for entries in declared_by_number.values()
            if len(entries) > 1
        ),
        "framed": sorted(
            entries[0]["drawing_number"]
            for entries in framed_by_number.values()
            if len(entries) > 1
        ),
    }

    field_counts = {name: 0 for name in REQUIRED_SHEET_FIELDS}
    numbered_framed = [entry for entry in framed if entry["normalized_number"]]
    for entry in numbered_framed:
        for name in REQUIRED_SHEET_FIELDS:
            if not str(entry["fields"].get(name) or "").strip():
                field_counts[name] += 1
    total_slots = len(numbered_framed) * len(REQUIRED_SHEET_FIELDS)
    missing_rate = (sum(field_counts.values()) / total_slots) if total_slots else 0.0
    field_completeness = {
        "required_fields": list(REQUIRED_SHEET_FIELDS),
        "missing_by_field": field_counts,
        "missing_rate": round(missing_rate, 6),
        "threshold": field_missing_threshold,
    }

    title_mismatches = [
        item for item in matched if item.get("title_compatible") is False
    ]
    number_mismatches = [
        item for item in matched if item.get("number_agrees") is False
    ]
    notes: List[str] = []
    if missing:
        notes.append(f"{len(missing)} declared sheet(s) were not framed")
    if undeclared:
        notes.append(f"{len(undeclared)} framed sheet(s) are not in the directory")
    if duplicates["declared"] or duplicates["framed"]:
        notes.append("duplicate drawing numbers detected")
    if missing_rate > 0:
        notes.append(f"title-block field missing rate {missing_rate:.3f}")
    if title_mismatches:
        notes.append(
            f"{len(title_mismatches)} declared/framed title(s) are incompatible"
        )
    if number_mismatches:
        notes.append(
            f"{len(number_mismatches)} declared/framed drawing number(s) disagree; "
            "paired by title or top-left reading order"
        )

    if missing or missing_rate > field_missing_threshold:
        status = "fail"
    elif (
        undeclared
        or duplicates["declared"]
        or duplicates["framed"]
        or missing_rate > 0
        or title_mismatches
        or number_mismatches
    ):
        status = "warn"
    else:
        status = "pass"

    return GateResult(
        status=status,
        declared_count=len(declared),
        framed_count=len(framed),
        matched=matched,
        missing_sheets=missing,
        undeclared_sheets=undeclared,
        duplicate_numbers=duplicates,
        field_completeness=field_completeness,
        notes=notes,
        pairing=used,
    )


def _pair_unique_numbers(
    declared: Sequence[Mapping[str, Any]],
    framed: Sequence[Mapping[str, Any]],
    unpaired_declared: set[int],
    unpaired_framed: set[int],
    claim,
) -> None:
    declared_by_number: Dict[str, List[Mapping[str, Any]]] = {}
    framed_by_number: Dict[str, List[Mapping[str, Any]]] = {}
    for entry in declared:
        if entry["index"] in unpaired_declared:
            declared_by_number.setdefault(entry["normalized_number"], []).append(entry)
    for entry in framed:
        if entry["index"] in unpaired_framed:
            framed_by_number.setdefault(entry["normalized_number"], []).append(entry)
    for number, declared_entries in declared_by_number.items():
        framed_entries = framed_by_number.get(number) or []
        if len(declared_entries) != 1 or len(framed_entries) != 1:
            continue
        left = declared_entries[0]
        right = framed_entries[0]
        if left["title"] and right["title"] and not _titles_compatible(
            left["title"], right["title"]
        ):
            # 图号对得上但图名对不上：更像是图号写错，留给图名/空间序。
            continue
        claim(left["index"], right["index"], "unique_number")


def _pair_unique_titles(
    declared: Sequence[Mapping[str, Any]],
    framed: Sequence[Mapping[str, Any]],
    claim,
) -> None:
    claimed_declared: set[int] = set()
    claimed_framed: set[int] = set()
    declared_by_title: Dict[str, List[Mapping[str, Any]]] = {}
    framed_by_title: Dict[str, List[Mapping[str, Any]]] = {}
    for entry in declared:
        key = normalize_drawing_number(entry["title"])
        if key:
            declared_by_title.setdefault(key, []).append(entry)
    for entry in framed:
        key = normalize_drawing_number(entry["title"])
        if key:
            framed_by_title.setdefault(key, []).append(entry)
    for key, declared_entries in declared_by_title.items():
        framed_entries = framed_by_title.get(key) or []
        if len(declared_entries) != 1 or len(framed_entries) != 1:
            continue
        claim(declared_entries[0]["index"], framed_entries[0]["index"], "title")
        claimed_declared.add(declared_entries[0]["index"])
        claimed_framed.add(framed_entries[0]["index"])

    leftover_declared = [
        entry for entry in declared if entry["index"] not in claimed_declared
    ]
    leftover_framed = [
        entry for entry in framed if entry["index"] not in claimed_framed
    ]
    for left in leftover_declared:
        if left["index"] in claimed_declared:
            continue
        compatible = [
            right
            for right in leftover_framed
            if right["index"] not in claimed_framed
            and _titles_compatible(left["title"], right["title"])
        ]
        if len(compatible) != 1:
            continue
        right = compatible[0]
        reverse = [
            other
            for other in leftover_declared
            if other["index"] not in claimed_declared
            and _titles_compatible(other["title"], right["title"])
        ]
        if len(reverse) != 1:
            continue
        claim(left["index"], right["index"], "title")
        claimed_declared.add(left["index"])
        claimed_framed.add(right["index"])


def _pair_reading_order(
    declared: Sequence[Mapping[str, Any]],
    framed: Sequence[Mapping[str, Any]],
    claim,
) -> None:
    if not declared or not framed:
        return
    declared_ordered = sorted(declared, key=lambda item: item["sequence"])
    if any(_anchor(entry) is not None for entry in framed):
        framed_ordered = [framed[index] for index in _reading_order(framed)]
        method = "spatial_order"
    else:
        framed_ordered = list(framed)
        method = "sequence_order"
    used_framed: set[int] = set()
    for left in declared_ordered:
        for right in framed_ordered:
            if right["index"] in used_framed:
                continue
            if (
                left["title"]
                and right["title"]
                and not _titles_compatible(left["title"], right["title"])
            ):
                continue
            claim(left["index"], right["index"], method)
            used_framed.add(right["index"])
            break


def _reading_order(entries: Sequence[Mapping[str, Any]]) -> List[int]:
    """左上角阅读序：先按行（Y 从上到下），行内从左到右。"""

    anchored: List[tuple[int, float, float]] = []
    unanchored: List[int] = []
    heights: List[float] = []
    for offset, entry in enumerate(entries):
        anchor = _anchor(entry)
        if anchor is None:
            unanchored.append(offset)
            continue
        anchored.append((offset, anchor[0], anchor[1]))
        bbox = entry.get("bbox") or []
        if len(bbox) >= 4:
            heights.append(abs(float(bbox[3]) - float(bbox[1])))
    if not anchored:
        return list(range(len(entries)))
    if heights:
        heights = sorted(heights)
        row_gap = max(heights[len(heights) // 2] * 0.45, 1.0)
    else:
        span = max(item[2] for item in anchored) - min(item[2] for item in anchored)
        row_gap = max(span / max(len(anchored), 1) * 0.6, 1.0)
    anchored.sort(key=lambda item: -item[2])
    rows: List[List[tuple[int, float, float]]] = []
    for item in anchored:
        if not rows or abs(rows[-1][0][2] - item[2]) > row_gap:
            rows.append([item])
        else:
            rows[-1].append(item)
    order: List[int] = []
    for row in rows:
        row.sort(key=lambda item: item[1])
        order.extend(item[0] for item in row)
    order.extend(unanchored)
    return order


def _anchor(entry: Mapping[str, Any]) -> Optional[tuple[float, float]]:
    bbox = entry.get("bbox") or []
    if len(bbox) >= 4:
        return (float(bbox[0]), float(bbox[3]))
    point = entry.get("insertion_point") or []
    if len(point) >= 2:
        return (float(point[0]), float(point[1]))
    return None


def _titles_compatible(declared: Any, framed: Any) -> bool:
    left = normalize_drawing_number(declared)
    right = normalize_drawing_number(framed)
    if not left or not right:
        return True
    return left == right or left in right or right in left


def _declared_entry(row: Mapping[str, Any], index: int = 0) -> Dict[str, Any]:
    number = _first_value(row, _NUMBER_KEYS)
    sequence = row.get("sequence")
    return {
        "index": index,
        "sequence": int(sequence) if sequence not in (None, "") else index + 1,
        "drawing_number": str(number or "").strip(),
        "normalized_number": normalize_drawing_number(number),
        "title": str(_first_value(row, _TITLE_KEYS) or "").strip(),
        "declared_format": str(_first_value(row, _FORMAT_KEYS) or "").strip() or None,
    }


def _framed_entry(sheet: Any, index: int = 0) -> Optional[Dict[str, Any]]:
    if isinstance(sheet, Mapping):
        getter = sheet.get
    else:
        getter = lambda key, default=None: getattr(sheet, key, default)
    number = getter("drawing_number")
    normalized = normalize_drawing_number(number)
    bbox = getter("bbox") or getter("frame_bbox")
    insertion = getter("insertion_point")
    return {
        "index": index,
        "drawing_number": str(number or "").strip(),
        "normalized_number": normalized,
        "title": str(getter("title") or "").strip(),
        "sheet_id": getter("sheet_id"),
        "frame_strategy": getter("frame_strategy") or "block_title_frame",
        "bbox": list(bbox) if bbox else [],
        "insertion_point": list(insertion) if insertion else [],
        "fields": {
            "drawing_number": number,
            "title": getter("title"),
            "scale": getter("scale"),
        },
    }


def _first_value(row: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None
