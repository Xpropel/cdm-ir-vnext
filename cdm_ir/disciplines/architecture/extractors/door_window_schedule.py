"""门窗表行（图种是表，不是平面洞口）。

表上的类型号是表行观察。禁止把表行抄到平面洞口。
同一单元格 / 同一注写行上的尺寸写入该行证据。钉不上的表内尺寸保持 sorted_only。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.extractors.door import (
    _evidence_from,
)
from cdm_ir.disciplines.architecture.extractors._schedule_table_text import (
    identify_schedule_text_rows,
)
from cdm_ir.disciplines.architecture.rules.mark_syntax import (
    match_type_mark,
    normalize_type_mark,
)
from cdm_ir.disciplines.common.physical_evidence import physical_text_key

RULE_ID = "schedule_row"

MANIFEST = {
    "id": "door_window_schedule_extractor",
    "title": "门窗表行",
    "discipline": "architecture",
    "grammar_layer": "discipline_notation",
    "depends_on": ("table_extractor",),
    "consumes": ("table_extractor", "documents"),
    "emits": ("schedule_row",),
    "code_paths": (
        "cdm_ir.disciplines.architecture.extractors.door_window_schedule",
        "cdm_ir.disciplines.architecture.extractors._schedule_table_text",
    ),
    "overlay": "door_window_schedule_overlay_items",
    "in_default_pipeline": True,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_schedule_rows",
}

#: 与面积注 / 防火拼组同一量级：共线容差、空隙贴着。不是页内就近。
_LINE_TOL = 400.0
_GAP_MAX = 500.0
_DIMENSION_JOIN_TOL = 5.0
_MARK_TAIL_TOL_MM = 5.0
_ROLE_FIELDS = {
    "width": "width_mm",
    "height": "height_mm",
    "quantity": "quantity",
    "material": "material",
    "fire_rating": "fire_rating",
}
_NUMERIC_ROLES = frozenset({"width", "height", "quantity"})


@dataclass(frozen=True)
class ScheduleRow:
    mark: str
    item: Mapping[str, Any]
    extras: tuple[Mapping[str, Any], ...] = ()
    basis: str = RULE_ID

    def as_record(self) -> dict[str, Any]:
        refs = _evidence_from(self.item, *self.extras)
        center = self.item.get("center_local") or self.item.get("center")
        candidates = _dimension_candidates(self.extras)
        record = {
            "kind": "schedule_row",
            "mark": self.mark,
            "basis": self.basis,
            "center": list(center) if isinstance(center, (list, tuple)) else None,
            "source_record_id": refs[0] if refs else None,
            "occurrence_id": self.item.get("occurrence_id"),
            "evidence_refs": refs,
            "width_mm": None,
            "height_mm": None,
            "quantity": None,
            "material": None,
            "fire_rating": None,
            "dimension_candidates": candidates,
        }
        for role, field in _ROLE_FIELDS.items():
            record[field] = _resolved_role_value(
                _role_candidate_values(candidates, role)
            )
        record["conflicts"] = _size_vs_mark_tail_conflicts(self.mark, record)
        return record


def is_schedule_mark(value: Any, *, verified_mark_column: bool = False) -> bool:
    text = str(value or "").strip()
    return verified_mark_column and match_type_mark(text) is not None


def identify_schedule_rows(
    marks: Sequence[Mapping[str, Any]],
    dimensions: Sequence[Mapping[str, Any]] = (),
) -> list[ScheduleRow]:
    """门窗表/门窗详图上的类型号。不绑平面洞口。

    尺寸只在与已认定表行同一单元格或同一注写行（共线且空隙贴着）时写入证据。
    一条尺寸命中两行就放弃。禁止把表内尺寸抄到平面门窗。
    """

    found: list[ScheduleRow] = []
    for item in marks:
        mark = str(item.get("value") or "").strip()
        if not is_schedule_mark(
            mark,
            verified_mark_column=_verified_mark_column(item),
        ):
            continue
        if not item.get("source_record_id"):
            continue
        normalized = normalize_type_mark(mark)
        if normalized is None:
            continue
        found.append(ScheduleRow(mark=normalized, item=item))
    found.sort(key=_row_sort_key)
    extras = _dimensions_on_rows(found, dimensions)
    return [
        ScheduleRow(mark=row.mark, item=row.item, extras=tuple(extras[index]))
        for index, row in enumerate(found)
    ]


def _verified_mark_column(item: Mapping[str, Any]) -> bool:
    """只接受表头拓扑模块已经证明的编号列单元格。"""

    source_ref = str(item.get("source_record_id") or "")
    if (
        str(item.get("semantic_role") or "").lower() != "mark"
        or str(item.get("basis") or "") != "schedule_table_text"
        or not source_ref
        or str(item.get("row_source_record_id") or "") != source_ref
    ):
        return False
    own_refs = {
        source_ref,
        str(item.get("occurrence_id") or ""),
    }
    return any(
        str(ref or "") and str(ref) not in own_refs
        for ref in item.get("evidence_refs") or ()
    )


def _dimensions_on_rows(
    rows: Sequence[ScheduleRow],
    dimensions: Sequence[Mapping[str, Any]],
) -> list[list[Mapping[str, Any]]]:
    assigned: list[list[Mapping[str, Any]]] = [[] for _ in rows]
    row_indexes = _row_indexes(rows)
    for component in _dimension_components(dimensions):
        component = _annotate_overall_dimension_roles(component)
        if not component:
            continue
        explicit_hits = {
            index
            for dim in component
            for index in _explicit_row_hits(dim, row_indexes)
        }
        hits = explicit_hits or {
            index
            for dim in component
            for index, row in enumerate(rows)
            if _same_cell_or_writing_line(row.item, dim)
        }
        if len(hits) != 1:
            continue
        assigned[next(iter(hits))].extend(component)
    return assigned


def _row_sort_key(row: ScheduleRow) -> tuple[Any, ...]:
    point = _xy(row.item)
    return (
        row.mark,
        str(row.item.get("source_record_id") or ""),
        str(row.item.get("occurrence_id") or ""),
        point if point is not None else (math.inf, math.inf),
    )


def _row_indexes(
    rows: Sequence[ScheduleRow],
) -> dict[str, dict[Any, list[int]]]:
    by_physical: dict[Any, list[int]] = {}
    by_exact: dict[Any, list[int]] = {}
    by_source: dict[Any, list[int]] = {}
    for index, row in enumerate(rows):
        source = str(row.item.get("source_record_id") or "").strip()
        occurrence = str(row.item.get("occurrence_id") or "").strip()
        physical = str(
            row.item.get("row_physical_key")
            or physical_text_key(row.item)
            or ""
        ).strip()
        if physical:
            by_physical.setdefault(physical, []).append(index)
        if source and occurrence:
            by_exact.setdefault((source, occurrence), []).append(index)
        if source:
            by_source.setdefault(source, []).append(index)
    return {
        "physical": by_physical,
        "exact": by_exact,
        "source": by_source,
    }


def _explicit_row_hits(
    dimension: Mapping[str, Any],
    indexes: Mapping[str, Mapping[Any, Sequence[int]]],
) -> tuple[int, ...]:
    """显式表行关联先用物理实例；source-only 只在本页唯一时成立。"""

    physical = str(dimension.get("row_physical_key") or "").strip()
    if physical:
        hits = tuple(indexes.get("physical", {}).get(physical, ()))
        if len(hits) == 1:
            return hits

    source = str(dimension.get("row_source_record_id") or "").strip()
    occurrence = str(dimension.get("row_occurrence_id") or "").strip()
    if source and occurrence:
        hits = tuple(indexes.get("exact", {}).get((source, occurrence), ()))
        return hits if len(hits) == 1 else ()
    if not source:
        return ()
    hits = tuple(indexes.get("source", {}).get(source, ()))
    return hits if len(hits) == 1 else ()


def _dimension_components(
    dimensions: Sequence[Mapping[str, Any]],
) -> list[list[Mapping[str, Any]]]:
    """尺寸链按界线端点和总分尺寸的包含关系成组。"""

    usable = [item for item in dimensions if item.get("source_record_id")]
    parent = list(range(len(usable)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left_index, left in enumerate(usable):
        for right_index in range(left_index + 1, len(usable)):
            if _dimensions_connected(left, usable[right_index]):
                parent[find(right_index)] = find(left_index)
    grouped: dict[int, list[Mapping[str, Any]]] = {}
    for index, item in enumerate(usable):
        grouped.setdefault(find(index), []).append(item)
    return list(grouped.values())


def _dimensions_connected(
    left: Mapping[str, Any], right: Mapping[str, Any]
) -> bool:
    left_points = _dimension_endpoints(left)
    right_points = _dimension_endpoints(right)
    if not left_points or not right_points:
        return False
    if min(
        math.dist(first, second)
        for first in left_points
        for second in right_points
    ) <= _DIMENSION_JOIN_TOL:
        return True
    left_axis = _axis_code(left)
    right_axis = _axis_code(right)
    if left_axis is None or left_axis != right_axis:
        return False
    primary = 0 if left_axis == "h" else 1
    secondary = 1 - primary
    left_span = sorted(point[primary] for point in left_points)
    right_span = sorted(point[primary] for point in right_points)
    overlap = max(
        0.0, min(left_span[1], right_span[1]) - max(left_span[0], right_span[0])
    )
    shorter = min(left_span[1] - left_span[0], right_span[1] - right_span[0])
    if shorter <= 0.0 or overlap < 0.50 * shorter:
        return False
    offset = abs(left_points[0][secondary] - right_points[0][secondary])
    longest = max(
        left_span[1] - left_span[0], right_span[1] - right_span[0]
    )
    return offset <= max(100.0, min(1000.0, 0.25 * longest))


def _dimension_endpoints(
    item: Mapping[str, Any],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    start, end = _xy_value(item.get("start")), _xy_value(item.get("end"))
    if start is None or end is None or math.dist(start, end) <= 1e-9:
        return None
    return start, end


def _axis_code(item: Mapping[str, Any]) -> str | None:
    raw = item.get("axis") if item.get("axis") is not None else item.get("orientation")
    text = str(raw or "").strip().lower()
    if text in {"h", "horizontal"}:
        return "h"
    if text in {"v", "vertical"}:
        return "v"
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)) and len(raw) >= 2:
        try:
            return "h" if abs(float(raw[0])) >= abs(float(raw[1])) else "v"
        except (TypeError, ValueError):
            return None
    points = _dimension_endpoints(item)
    if points is None:
        return None
    return (
        "h"
        if abs(points[1][0] - points[0][0]) >= abs(points[1][1] - points[0][1])
        else "v"
    )


def _annotate_overall_dimension_roles(
    component: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    annotated = [dict(item) for item in component]
    for axis, role in (("h", "width"), ("v", "height")):
        candidates = [
            item
            for item in annotated
            if not item.get("semantic_role") and _axis_code(item) == axis
        ]
        values = [
            _finite_number(
                item.get("act_measurement")
                if item.get("act_measurement") is not None
                else item.get("measurement")
                if item.get("measurement") is not None
                else item.get("value")
            )
            for item in candidates
        ]
        positive = [value for value in values if value is not None and value > 0]
        if len(positive) < 2:
            continue
        overall = max(positive)
        tolerance = max(0.01, 1e-6 * overall)
        overall_items = [
            item
            for item, value in zip(candidates, values)
            if value is not None
            and abs(value - overall) <= tolerance
            and _has_partition_evidence(item, candidates, axis)
        ]
        # 孤立尺寸或两个并列分尺寸都不能证明谁是洞口总尺寸。
        # 只有唯一最长尺寸严格包含同轴分尺寸时才投影宽/高。
        if len(overall_items) != 1:
            continue
        selected = overall_items[0]
        for item, value in zip(candidates, values):
            if item is selected:
                item["semantic_role"] = role
                item["dimension_chain_role"] = "overall"
            else:
                item.setdefault("dimension_chain_role", "segment")
    return annotated


def _has_partition_evidence(
    outer: Mapping[str, Any],
    component: Sequence[Mapping[str, Any]],
    axis: str,
) -> bool:
    outer_points = _dimension_endpoints(outer)
    if outer_points is None:
        return False
    primary = 0 if axis == "h" else 1
    outer_span = sorted(point[primary] for point in outer_points)
    tolerance = max(
        _DIMENSION_JOIN_TOL,
        1e-6 * max(abs(value) for value in outer_span),
    )
    inner_spans: list[list[float]] = []
    for item in component:
        if item is outer:
            continue
        points = _dimension_endpoints(item)
        if points is None:
            continue
        span = sorted(point[primary] for point in points)
        if (
            outer_span[0] <= span[0] + tolerance
            and outer_span[1] >= span[1] - tolerance
            and outer_span[1] - outer_span[0] > span[1] - span[0] + tolerance
        ):
            inner_spans.append(span)
    if len(inner_spans) < 2:
        return False
    merged: list[list[float]] = []
    for start, end in sorted(inner_spans):
        if merged and start <= merged[-1][1] + tolerance:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    covered = sum(end - start for start, end in merged)
    outer_length = outer_span[1] - outer_span[0]
    return outer_length > tolerance and covered >= 0.95 * outer_length


def _dimension_candidates(
    dimensions: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for item in dimensions:
        role = _semantic_role(item)
        value = _candidate_value(item, role)
        if value is None:
            continue
        candidate = {
            "value": value,
            "direction": _direction(item),
            "source_record_id": item.get("source_record_id"),
            "occurrence_id": item.get("occurrence_id"),
            "evidence_refs": _evidence_from(item),
        }
        if role is not None:
            candidate["semantic_role"] = role
        if item.get("dimension_chain_role"):
            candidate["dimension_chain_role"] = item.get("dimension_chain_role")
        candidates.append(candidate)
    return candidates


def _role_candidate_values(
    candidates: Sequence[Mapping[str, Any]],
    role: str,
) -> list[Any]:
    matching = [
        item for item in candidates if item.get("semantic_role") == role
    ]
    explicit = [
        item.get("value")
        for item in matching
        if item.get("dimension_chain_role") != "overall"
    ]
    if explicit:
        return explicit
    return [item.get("value") for item in matching]


def _semantic_role(item: Mapping[str, Any]) -> str | None:
    raw = item.get("semantic_role")
    if raw is None:
        return None
    role = str(raw).strip().lower()
    return role or None


def _candidate_value(item: Mapping[str, Any], role: str | None) -> Any:
    raw: Any = None
    found = False
    for key in ("act_measurement", "measurement", "value"):
        if key in item and item.get(key) is not None:
            raw = item.get(key)
            found = True
            break
    if not found:
        return None
    if role in _NUMERIC_ROLES or role not in {"material", "fire_rating"}:
        return _finite_number(raw)
    text = str(raw).strip()
    return text or None


def _finite_number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _mark_tail_size_mm(mark: str) -> tuple[int, int] | None:
    """号尾四位只作对账：两位宽(dm)×两位高(dm)。永不回填宽高。"""

    match = match_type_mark(mark)
    if match is None:
        return None
    body = match.group("body")
    if len(body) != 4 or not body.isdigit():
        return None
    width = int(body[:2]) * 100
    height = int(body[2:]) * 100
    if width <= 0 or height <= 0:
        return None
    return width, height


def _size_vs_mark_tail_conflicts(
    mark: str,
    record: Mapping[str, Any],
) -> list[dict[str, Any]]:
    tail = _mark_tail_size_mm(mark)
    width = record.get("width_mm")
    height = record.get("height_mm")
    if tail is None or width is None or height is None:
        return []
    width_mm = float(width)
    height_mm = float(height)
    tail_w, tail_h = (float(tail[0]), float(tail[1]))
    width_diff = abs(width_mm - tail_w) > _MARK_TAIL_TOL_MM
    height_diff = abs(height_mm - tail_h) > _MARK_TAIL_TOL_MM
    if not width_diff and not height_diff:
        return []
    if width_diff and height_diff:
        field = "size"
    elif width_diff:
        field = "width"
    else:
        field = "height"
    refs: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            refs.append(text)

    add(record.get("source_record_id"))
    for item in record.get("dimension_candidates") or ():
        if item.get("semantic_role") not in {"width", "height"}:
            continue
        add(item.get("source_record_id"))
        for ref in item.get("evidence_refs") or ():
            add(ref)
    return [
        {
            "kind": "schedule_size_vs_mark_tail",
            "field": field,
            "schedule_mm": [width, height],
            "mark_tail_mm": [tail[0], tail[1]],
            "evidence_refs": refs,
        }
    ]


def _resolved_role_value(values: Sequence[Any]) -> Any:
    """同一字段只在全部显式值一致时升格；冲突保持缺失。"""

    if not values:
        return None
    numeric: list[float] = []
    for value in values:
        if isinstance(value, bool):
            numeric = []
            break
        try:
            number = float(value)
        except (TypeError, ValueError):
            numeric = []
            break
        if not math.isfinite(number):
            numeric = []
            break
        numeric.append(number)
    if len(numeric) == len(values):
        first = numeric[0]
        tolerance = max(0.01, 1e-6 * max(abs(value) for value in numeric))
        if all(abs(value - first) <= tolerance for value in numeric[1:]):
            return int(round(first)) if abs(first - round(first)) <= 0.01 else first
        return None
    text = [str(value).strip() for value in values if str(value).strip()]
    return text[0] if text and all(value == text[0] for value in text[1:]) else None


def _direction(item: Mapping[str, Any]) -> Any:
    for key in ("axis", "direction", "orientation"):
        if item.get(key) is not None:
            value = item.get(key)
            return list(value) if isinstance(value, tuple) else value
    return None


def _same_cell_or_writing_line(
    mark: Mapping[str, Any],
    dim: Mapping[str, Any],
) -> bool:
    mark_box = _box(mark)
    dim_box = _box(dim)
    if mark_box is None or dim_box is None:
        return False
    gap_x, gap_y = _axis_gaps(mark_box, dim_box)
    if gap_x == 0.0 and gap_y == 0.0:
        return True
    mark_xy = _xy(mark)
    dim_xy = _xy(dim)
    if mark_xy is None or dim_xy is None:
        return False
    if abs(mark_xy[1] - dim_xy[1]) <= _LINE_TOL and gap_x <= _GAP_MAX:
        return True
    if abs(mark_xy[0] - dim_xy[0]) <= _LINE_TOL and gap_y <= _GAP_MAX:
        return True
    return False


def _box(item: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    value = item.get("bbox")
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 4
    ):
        return None
    try:
        return (
            float(value[0]),
            float(value[1]),
            float(value[2]),
            float(value[3]),
        )
    except (TypeError, ValueError):
        return None


def _axis_gaps(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> tuple[float, float]:
    gap_x = max(0.0, max(left[0], right[0]) - min(left[2], right[2]))
    gap_y = max(0.0, max(left[1], right[1]) - min(left[3], right[3]))
    return gap_x, gap_y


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


def _xy_value(value: Any) -> tuple[float, float] | None:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 2
    ):
        return None
    try:
        point = float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None
    return point if all(math.isfinite(number) for number in point) else None


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每条已写出包围盒的门窗表行一个世界坐标矩形。不交表内文字。"""

    from cdm_ir.disciplines.architecture.extractors.preview import (
        schedule_row_preview_geometry,
    )

    return schedule_row_preview_geometry(observation, sheet=sheet)
