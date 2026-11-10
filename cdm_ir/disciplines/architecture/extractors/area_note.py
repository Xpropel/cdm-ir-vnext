"""建筑面积注写（GB/T 50104 面积标注，不是图层名）。

一条面积注写成立，当且仅当文字是面积名（建筑面积 / 计容 / 占地 / 用地 / 轮廓）。
有引出线时只绑对象端轮廓，不就近抓一根封闭线。层高 1.5m 不是面积。
之比 / 比率 / 计入不是面积注。量只在同一注写行或同一表行拼。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.common.physical_evidence import (
    build_leader_text_index,
    leaders_for_text,
    physical_text_key,
)

RULE_ID = "area_note"

MANIFEST = {
    "id": "area_note_extractor",
    "title": "面积注写",
    "discipline": "architecture",
    "grammar_layer": "gb_linework",
    "depends_on": ("annotation_extractor",),
    "consumes": ("annotation_extractor",),
    "emits": ("area_note",),
    "code_paths": ("cdm_ir.disciplines.architecture.extractors.area_note",),
    "overlay": "area_note_overlay_items",
    "in_default_pipeline": True,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_area_notes",
}

AREA_LABEL_RE = re.compile(
    r"(建筑面积|计容面积|占地面积|用地面积|面积统计|面积计算|完成面轮廓|主体轮廓|占地面积轮廓)"
)
#: 说明长句不是面积注写。
MAX_NOTE_LEN = 24
#: 指标比、会计说明不是面积注写。
AREA_REJECT_RE = re.compile(r"(之比|比率|计入)")
#: 面积名后的量。DWG 里 ``m²`` 常会被炸成 ``310.24m`` + 上标 ``2``。
#: 只在同一注写行/表列上拼，不就近。
AREA_QTY_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:m(?:2|²)?|㎡|平方米)$",
    re.IGNORECASE,
)
AREA_VALUE_RE = re.compile(r"^(?P<value>\d+(?:\.\d+)?)")
BARE_AREA_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)?$")
#: 面积表行头：层数栏，不是就近房间名。
AREA_STUB_RE = re.compile(r"^(?:\d+F|B\d+F|RF|总计|合计|小计|层数)$", re.IGNORECASE)
#: 表列头短名。旁边有「层数」「面积」时不当楼面积注。
_COLUMN_HEADER_LABELS = frozenset(
    {
        "建筑面积",
        "计容面积",
        "占地面积",
        "用地面积",
        "面积统计",
        "面积计算",
    }
)
_COLUMN_HEADER_PARTNERS = frozenset({"层数", "面积"})
_LINE_TOL = 400.0
#: 角隅注写行水平空隙（P02/N01 约 2.3–2.9 m）。不是整页 y 带。
_GAP_MAX = 3000.0
#: 上标 2、独立 ``m``、亩只贴在量旁边，不沿整行 3 m 抢。
_UNIT_GAP_MAX = 600.0
_COLUMN_GAP_MAX = 2500.0
#: 面积表行头与表内量同一行，格距比注写行宽。
_STUB_GAP_MAX = 2800.0


@dataclass(frozen=True)
class AreaNote:
    value: str
    item: Mapping[str, Any]
    contour: Mapping[str, Any] | None = None
    extras: tuple[Mapping[str, Any], ...] = ()
    basis: str = RULE_ID

    def as_record(self) -> dict[str, Any]:
        refs = _refs(self.item, self.contour, *self.extras)
        center = self.item.get("center_local") or self.item.get("center")
        object_end = _point(self.contour, "object_end")
        anchor = object_end or _xy(self.item)
        values = _area_values(self.extras)
        leader = _leader_record(self.contour)
        return {
            "kind": "area_note",
            "mark": self.value,
            "basis": self.basis,
            "center": list(center) if isinstance(center, (list, tuple)) else None,
            "area_semantics": _area_semantics(self.value),
            "area_values_m2": values,
            "area_value_status": (
                "resolved_unique"
                if len(values) == 1
                else "multiple_table_values"
                if values
                else "missing"
            ),
            "anchor": list(anchor) if anchor is not None else None,
            "anchor_basis": (
                "unique_leader_object_end" if object_end is not None else "text_anchor"
            ),
            "leader": leader,
            "room_binding_eligible": False,
            "source_record_id": refs[0] if refs else None,
            "occurrence_id": self.item.get("occurrence_id"),
            "evidence_refs": refs,
        }


def is_area_note(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    compact = text.replace(" ", "")
    body = compact.lstrip("，,")
    if not body or len(body) > MAX_NOTE_LEN:
        return False
    if "。" in body:
        return False
    if AREA_REJECT_RE.search(body):
        return False
    return bool(AREA_LABEL_RE.search(body))


def is_area_quantity(value: Any) -> bool:
    text = str(value or "").strip().replace(" ", "")
    return bool(text) and AREA_QTY_RE.match(text) is not None


def is_area_table_stub(value: Any) -> bool:
    text = str(value or "").strip().replace(" ", "")
    return bool(text) and AREA_STUB_RE.match(text) is not None


def is_bare_area_number(value: Any) -> bool:
    text = str(value or "").strip().replace(" ", "")
    if not text or text == "2":
        return False
    return BARE_AREA_NUMBER_RE.match(text) is not None


def is_metre_unit_token(value: Any) -> bool:
    text = str(value or "").strip().replace(" ", "")
    return text in {"m", "㎡", "平方米", "m2", "m²"} or text.lower() == "m"


def is_mu_unit_token(value: Any) -> bool:
    return str(value or "").strip().replace(" ", "") == "亩"


def _area_semantics(value: Any) -> str:
    compact = str(value or "").replace(" ", "").lstrip("，,")
    if "计容" in compact:
        return "floor_area_ratio_area"
    if "轮廓" in compact:
        return "area_contour"
    if any(token in compact for token in ("占地", "基底", "用地")):
        return "building_footprint_area"
    if "建筑面积" in compact:
        return "gross_floor_area"
    return "area_schedule"


def _note_mark(value: Any) -> str:
    return str(value or "").strip().lstrip("，,")


def _is_clause_split(value: Any) -> bool:
    compact = str(value or "").strip().replace(" ", "")
    return compact.startswith("，") or compact.startswith(",")


def _area_values(items: Sequence[Mapping[str, Any]]) -> list[float]:
    values: list[float] = []
    extras = [item for item in items if isinstance(item, Mapping)]
    for item in extras:
        text = str(item.get("value") or "").strip().replace(" ", "")
        if is_area_quantity(text):
            match = AREA_VALUE_RE.match(text)
        elif is_bare_area_number(text) and _square_metre_parts_beside(item, extras):
            match = AREA_VALUE_RE.match(text)
        else:
            continue
        if match is None:
            continue
        value = float(match.group("value"))
        if value not in values:
            values.append(value)
    return values


def _leader_record(item: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    record: dict[str, Any] = {}
    for key in ("start", "end", "text_end", "object_end"):
        point = _point(item, key)
        if point is not None:
            record[key] = list(point)
    record["polarity"] = str(item.get("polarity") or "") or None
    record["source_record_id"] = item.get("source_record_id")
    record["occurrence_id"] = item.get("occurrence_id")
    return record


def identify_area_notes(
    texts: Sequence[Mapping[str, Any]],
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[AreaNote]:
    """面积名成立。同一注写行上的量写入证据。引出线只在唯一路径时绑对象端。"""

    normalized_texts = _deduplicate_text_records(texts)
    by_text = build_leader_text_index(leaders)
    proposals: list[
        tuple[
            tuple[Any, ...],
            Mapping[str, Any],
            str,
            Mapping[str, Any] | None,
            list[Mapping[str, Any]],
        ]
    ] = []
    for item in normalized_texts:
        value = str(item.get("value") or "").strip()
        if not is_area_note(value):
            continue
        if not item.get("source_record_id"):
            continue
        if _is_column_header(item, normalized_texts):
            continue
        hits = leaders_for_text(item, by_text)
        contour = hits[0] if len(hits) == 1 else None
        label_key = _text_identity_key(item)
        extras, from_table_row = _quantities_on_writing_line(item, normalized_texts)
        if from_table_row:
            contour = None
        proposals.append((label_key, item, _note_mark(value), contour, extras))

    owners: dict[tuple[Any, ...], set[tuple[Any, ...]]] = {}
    for label_key, _item, _value, _contour, extras in proposals:
        for extra in extras:
            owners.setdefault(_text_identity_key(extra), set()).add(label_key)

    found: list[AreaNote] = []
    for label_key, item, value, contour, extras in proposals:
        unique_extras = [
            extra
            for extra in extras
            if owners.get(_text_identity_key(extra)) == {label_key}
        ]
        unique_extras = _unique_sorted_text_records(unique_extras)
        found.append(
            AreaNote(
                value=value,
                item=item,
                contour=contour,
                extras=tuple(unique_extras),
            )
        )
    found.sort(key=lambda item: (_text_sort_key(item.item), item.value))
    return found


def _quantities_on_writing_line(
    label: Mapping[str, Any],
    texts: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], bool]:
    """收与面积名同一注写行/同一表列的全部量与行头。禁止页内就近。"""

    extras: list[Mapping[str, Any]] = []
    quantities = _quantities_for_label(
        label,
        [
            item
            for item in texts
            if item is not label and is_area_quantity(item.get("value"))
        ],
        texts,
    )
    table_parts = []
    from_table_row = False
    if not quantities:
        table_parts = _table_row_quantity_parts(label, texts)
        from_table_row = bool(table_parts)
    stubs = _stubs_on_table(
        label,
        [
            item
            for item in texts
            if item is not label and is_area_table_stub(item.get("value"))
        ],
        quantities or table_parts,
    )
    for qty in quantities or table_parts:
        extras.append(qty)
        if is_bare_area_number(qty.get("value")) or is_metre_unit_token(qty.get("value")):
            continue
        sup = _superscript_beside(
            qty,
            [
                item
                for item in texts
                if item is not qty and str(item.get("value") or "").strip() == "2"
            ],
        )
        if sup is not None:
            extras.append(sup)
    for stub in stubs:
        extras.append(stub)
    return _unique_sorted_text_records(extras), from_table_row


def _quantities_for_label(
    label: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    texts: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """子句逗号名只取右侧量；中间被子句切开的量不归前一名。"""

    clauses = [
        item
        for item in texts
        if item is not label
        and _is_clause_split(item.get("value"))
        and is_area_note(item.get("value"))
    ]

    def blocked(qty: Mapping[str, Any]) -> bool:
        return any(
            _same_writing_line(label, clause) and _x_between(label, clause, qty)
            for clause in clauses
        )

    if _is_clause_split(label.get("value")):
        return [
            item
            for item in candidates
            if _same_writing_line(label, item)
            and _is_right_of(label, item)
            and not blocked(item)
        ]
    line = [
        item
        for item in candidates
        if _same_writing_line(label, item) and not blocked(item)
    ]
    if line:
        return line
    return _column_walk(label, candidates, _COLUMN_GAP_MAX)


def _is_column_header(
    label: Mapping[str, Any],
    texts: Sequence[Mapping[str, Any]],
) -> bool:
    body = str(label.get("value") or "").replace(" ", "").lstrip("，,").rstrip("：:")
    if body not in _COLUMN_HEADER_LABELS:
        return False
    return any(
        str(item.get("value") or "").strip().replace(" ", "") in _COLUMN_HEADER_PARTNERS
        and _same_y(label, item)
        for item in texts
        if item is not label
    )


def _table_row_quantity_parts(
    label: Mapping[str, Any],
    texts: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """同一表行：名在左，裸数字与其 ``m``+上标 2 或亩各贴各的。不是页内就近。"""

    labels = [
        item
        for item in texts
        if is_area_note(item.get("value")) and item.get("source_record_id")
    ]
    row = [
        item
        for item in texts
        if item is not label
        and _same_y(label, item)
        and _is_right_of(label, item)
        and not _name_between(label, item, labels)
    ]
    extras: list[Mapping[str, Any]] = []
    for number in row:
        if not is_bare_area_number(number.get("value")):
            continue
        parts = _square_metre_parts_beside(number, row)
        mu = _unique_beside(number, row, is_mu_unit_token)
        if parts is None and mu is None:
            continue
        extras.append(number)
        if parts is not None:
            extras.extend(parts)
        if mu is not None:
            extras.append(mu)
    return extras


def _square_metre_parts_beside(
    number: Mapping[str, Any],
    row: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]] | None:
    glued = _unique_beside(
        number,
        row,
        lambda value: str(value or "").strip().replace(" ", "")
        in {"㎡", "平方米", "m2", "m²"},
    )
    if glued is not None:
        return [glued]
    metre = _unique_beside(
        number,
        row,
        lambda value: str(value or "").strip().replace(" ", "").lower() == "m",
    )
    if metre is None:
        return None
    twos = [
        item
        for item in row
        if item is not number and str(item.get("value") or "").strip() == "2"
    ]
    sup = _superscript_beside(number, twos) or _superscript_beside(metre, twos)
    if sup is None:
        return None
    return [metre, sup]


def _name_between(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    labels: Sequence[Mapping[str, Any]],
) -> bool:
    return any(
        item is not left
        and item is not right
        and _same_y(left, item)
        and _x_between(left, item, right)
        for item in labels
    )


def _stubs_on_table(
    label: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    quantities: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """表头行头，或与已挂量同一行的层数栏，再沿该列下走。"""

    anchors = [label, *quantities]
    found = [
        item
        for item in candidates
        if any(_same_stub_line(anchor, item) for anchor in anchors)
    ]
    remaining = [item for item in candidates if item not in found]
    if found:
        found.extend(_column_walk(found[0], remaining, _COLUMN_GAP_MAX))
        return found
    return _column_walk(label, candidates, _COLUMN_GAP_MAX)


def _column_walk(
    anchor: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    gap_max: float,
) -> list[Mapping[str, Any]]:
    attached: list[Mapping[str, Any]] = []
    seeds: list[Mapping[str, Any]] = [anchor]
    remaining = list(candidates)
    changed = True
    while changed:
        changed = False
        next_remaining: list[Mapping[str, Any]] = []
        for item in remaining:
            if any(
                _same_table_column(seed, item) and _bbox_gap(seed, item) <= gap_max
                for seed in seeds
            ):
                attached.append(item)
                seeds.append(item)
                changed = True
            else:
                next_remaining.append(item)
        remaining = next_remaining
    return attached


def _same_stub_line(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    a = _xy(left)
    b = _xy(right)
    if a is None or b is None:
        return False
    return abs(a[1] - b[1]) <= _LINE_TOL and _bbox_gap(left, right) <= _STUB_GAP_MAX


def _superscript_beside(
    quantity: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """量右侧紧贴的上标 2。同一行有两格时各贴各的，不就近抢。"""

    origin = _xy(quantity)
    if origin is None:
        return None
    hits = []
    for item in candidates:
        point = _xy(item)
        if point is None or point[0] < origin[0]:
            continue
        if abs(origin[1] - point[1]) > _LINE_TOL:
            continue
        if _horizontal_gap(quantity, item) <= _UNIT_GAP_MAX:
            hits.append(item)
    return _one_or_stacked_duplicate(hits)


def _unique_beside(
    anchor: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    predicate,
) -> Mapping[str, Any] | None:
    hits = []
    origin = _xy(anchor)
    if origin is None:
        return None
    for item in candidates:
        if item is anchor or not predicate(item.get("value")):
            continue
        point = _xy(item)
        if point is None:
            continue
        if abs(origin[1] - point[1]) > _LINE_TOL:
            continue
        if _horizontal_gap(anchor, item) <= _UNIT_GAP_MAX:
            hits.append(item)
    return _one_or_stacked_duplicate(hits)


def _one_or_stacked_duplicate(
    hits: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """同一格叠放的相同字是炸开重复，不是两个单位。相距开的多个命中仍放弃。"""

    if len(hits) == 1:
        return hits[0]
    if len(hits) < 2:
        return None
    values = {str(item.get("value") or "").strip().replace(" ", "") for item in hits}
    if len(values) != 1:
        return None
    first = hits[0]
    if all(_horizontal_gap(first, item) <= _UNIT_GAP_MAX and _same_y(first, item) for item in hits[1:]):
        return first
    return None


def _horizontal_gap(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    a = left.get("bbox")
    b = right.get("bbox")
    if (
        isinstance(a, Sequence)
        and isinstance(b, Sequence)
        and not isinstance(a, (str, bytes))
        and not isinstance(b, (str, bytes))
        and len(a) >= 4
        and len(b) >= 4
    ):
        return max(0.0, max(float(a[0]), float(b[0])) - min(float(a[2]), float(b[2])))
    ca, cb = _xy(left), _xy(right)
    if ca is None or cb is None:
        return 1e9
    return abs(ca[0] - cb[0])


def _unique_on_line(
    anchor: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    *,
    allow_column: bool = True,
) -> Mapping[str, Any] | None:
    """先同一水平注写行，再同一表列。多命中就放弃。"""

    line = [item for item in candidates if _same_writing_line(anchor, item)]
    if len(line) == 1:
        return line[0]
    if not allow_column:
        return None
    column = [item for item in candidates if _same_table_column(anchor, item)]
    if len(column) == 1:
        return column[0]
    return None


def _same_writing_line(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    a = _xy(left)
    b = _xy(right)
    if a is None or b is None:
        return False
    return abs(a[1] - b[1]) <= _LINE_TOL and _horizontal_gap(left, right) <= _GAP_MAX


def _same_y(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    a = _xy(left)
    b = _xy(right)
    if a is None or b is None:
        return False
    return abs(a[1] - b[1]) <= _LINE_TOL


def _is_right_of(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    a = _xy(left)
    b = _xy(right)
    if a is None or b is None:
        return False
    return b[0] > a[0]


def _x_between(
    left: Mapping[str, Any],
    mid: Mapping[str, Any],
    right: Mapping[str, Any],
) -> bool:
    a = _xy(left)
    b = _xy(mid)
    c = _xy(right)
    if a is None or b is None or c is None:
        return False
    lo, hi = (a[0], c[0]) if a[0] <= c[0] else (c[0], a[0])
    return lo < b[0] < hi


def _same_table_column(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return _bbox_overlap_x(left, right) and _bbox_gap(left, right) <= _COLUMN_GAP_MAX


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
    # 同一物理文字若出现相互冲突的值或几何，整组保留未决，
    # 不按输入顺序挑一条。
    unique = [
        next(iter(signatures.values()))
        for signatures in grouped.values()
        if len(signatures) == 1
    ]
    return sorted(unique, key=_text_sort_key)


def _unique_sorted_text_records(
    texts: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    unique: dict[tuple[Any, ...], Mapping[str, Any]] = {}
    for item in texts:
        unique.setdefault(_text_identity_key(item), item)
    return sorted(unique.values(), key=_text_sort_key)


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


def _text_record_signature(item: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        str(item.get("value") or "").strip(),
        str(item.get("source_record_id") or "").strip(),
        str(item.get("occurrence_id") or "").strip(),
        _xy(item) or (),
        _bbox_signature(item),
    )


def _text_sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    point = _xy(item)
    return (
        -round(point[1], 6) if point is not None else float("inf"),
        round(point[0], 6) if point is not None else float("inf"),
        _text_identity_key(item),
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


def _bbox_overlap_x(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    a = left.get("bbox")
    b = right.get("bbox")
    if (
        isinstance(a, Sequence)
        and isinstance(b, Sequence)
        and not isinstance(a, (str, bytes))
        and not isinstance(b, (str, bytes))
        and len(a) >= 4
        and len(b) >= 4
    ):
        return min(float(a[2]), float(b[2])) >= max(float(a[0]), float(b[0]))
    ca, cb = _xy(left), _xy(right)
    if ca is None or cb is None:
        return False
    return abs(ca[0] - cb[0]) <= _LINE_TOL


def _xy(item: Mapping[str, Any]) -> tuple[float, float] | None:
    for key in ("center_local", "center"):
        point = _point(item, key)
        if point is not None:
            return point
    return None


def _point(
    item: Mapping[str, Any] | None,
    key: str,
) -> tuple[float, float] | None:
    if not isinstance(item, Mapping):
        return None
    value = item.get(key)
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 2
    ):
        return None
    try:
        return float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None


def _bbox_gap(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    a = left.get("bbox")
    b = right.get("bbox")
    if (
        isinstance(a, Sequence)
        and isinstance(b, Sequence)
        and not isinstance(a, (str, bytes))
        and not isinstance(b, (str, bytes))
        and len(a) >= 4
        and len(b) >= 4
    ):
        gap_x = max(0.0, max(float(a[0]), float(b[0])) - min(float(a[2]), float(b[2])))
        gap_y = max(0.0, max(float(a[1]), float(b[1])) - min(float(a[3]), float(b[3])))
        if gap_x == 0.0 and gap_y == 0.0:
            return 0.0
        if gap_x == 0.0:
            return gap_y
        if gap_y == 0.0:
            return gap_x
        return min(gap_x, gap_y)
    ca, cb = _xy(left), _xy(right)
    if ca is None or cb is None:
        return 1e9
    return ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5


def _refs(*items: Mapping[str, Any] | None) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        for key in ("source_record_id", "occurrence_id"):
            value = str(item.get(key) or "").strip()
            if value and value not in seen and (
                value.startswith("source-record:")
                or value.startswith("occurrence:")
                or value.startswith("cad:")
            ):
                seen.add(value)
                refs.append(value)
    return refs


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每条已绑对象端的面积引出线一段世界坐标线段。不交面积名。"""

    from cdm_ir.disciplines.architecture.extractors.preview import area_note_preview_geometry

    return area_note_preview_geometry(observation, sheet=sheet)
