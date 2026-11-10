"""门窗表文字的行、列语义解析。

本规则只消费同一门窗表 / 门窗详图视图中的文字。表头列给出字段
语义，同一基线给出行归属；不用图层名、图号、项目坐标或全页最近文字。

短号 ``M1`` / ``C1`` 只有落在“编号 / 门窗编号 / 代号 / 型号”表头列时
才返回。尺寸对和明确防火值可在该行内读取；数量和材料还必须落在
对应表头列。任一字段命中多个候选时，该字段保持未解。
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from statistics import median
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.rules.mark_syntax import is_type_mark_syntax
from cdm_ir.disciplines.common.physical_evidence import physical_text_key

RULE_ID = "schedule_table_text"

_MARK_HEADERS = frozenset({"编号", "门窗编号", "代号", "型号"})
_SIZE_HEADERS = frozenset(
    {
        "尺寸",
        "洞口尺寸",
        "门窗洞口尺寸",
        "规格",
        "规格尺寸",
        "宽X高",
        "宽度X高度",
        "尺寸宽X高",
        "尺寸宽度X高度",
        "洞口尺寸宽X高",
        "洞口尺寸宽度X高度",
        "门窗洞口尺寸宽X高",
        "门窗洞口尺寸宽度X高度",
        "规格宽X高",
        "规格宽度X高度",
        "规格尺寸宽X高",
        "规格尺寸宽度X高度",
    }
)
_QUANTITY_HEADERS = frozenset({"总计", "合计", "数量", "樘数"})
_MATERIAL_HEADERS = frozenset({"材料", "材质", "材料材质"})
_FIRE_HEADERS = frozenset(
    {
        "防火",
        "防火等级",
        "防火类别",
        "耐火",
        "耐火等级",
        "耐火极限",
        "耐火时长",
        "耐火时间",
    }
)

_HEADER_STRIP_RE = re.compile(r"[\s:：()（）\[\]【】_\-/\\]+")
_TABLE_FIRE_GRADE_MARK_RE = re.compile(
    r"^[A-Z]+\s*-?\s*[甲乙丙]\s*-?\s*\d+[A-Z]?$",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(
    r"^(?:宽(?:度)?[:：]?)?"
    r"(?P<width>\d+(?:\.\d+)?)"
    r"(?P<width_unit>MM|毫米|M|米)?"
    r"[X×✕*]"
    r"(?:高(?:度)?[:：]?)?"
    r"(?P<height>\d+(?:\.\d+)?)"
    r"(?P<height_unit>MM|毫米|M|米)?$",
    re.IGNORECASE,
)
_INTEGER_RE = re.compile(r"^\d+$")
_FIRE_GRADE_RE = re.compile(
    r"^(?:(?:防火|耐火)(?:等级)?[:：]?)?([甲乙丙])级(?:防火门)?$"
)
_FIRE_DURATION_RE = re.compile(
    r"^(?:(?:耐火|防火)(?:极限|时间|时长|等级)?"
    r"(?:不低于|不少于|为|≥|>=)?[:：]?)?"
    r"(?P<number>\d+(?:\.\d+)?)"
    r"(?P<unit>H|HR|HRS|小时|MIN|分钟)$",
    re.IGNORECASE,
)
_BARE_FIRE_GRADE_RE = re.compile(r"^[甲乙丙]$")
_EMPTY_MATERIALS = frozenset({"-", "--", "—", "——", "/", "无"})

_REFERENCE_KEYS = (
    "source_record_id",
    "occurrence_id",
    "cad_object_ref",
    "geometry_ref",
    "geometry_refs",
    "evidence_refs",
    "source_refs",
)


@dataclass(frozen=True)
class ScheduleTextRow:
    """经过表头列和同行几何双重约束的一条表行。"""

    mark: str
    mark_item: Mapping[str, Any]
    header_item: Mapping[str, Any]
    extras: tuple[Mapping[str, Any], ...] = ()
    basis: str = RULE_ID

    def as_mark(self) -> dict[str, Any]:
        """返回可直接交给 ``identify_schedule_rows`` 的编号文字。"""

        record = dict(self.mark_item)
        record["value"] = self.mark
        record["semantic_role"] = "mark"
        record["row_source_record_id"] = self.mark_item.get("source_record_id")
        record["row_occurrence_id"] = self.mark_item.get("occurrence_id")
        record["row_physical_key"] = physical_text_key(self.mark_item)
        record["basis"] = self.basis
        record["evidence_refs"] = _evidence_refs(
            self.mark_item,
            self.header_item,
        )
        return record


@dataclass(frozen=True)
class _Cell:
    index: int
    item: Mapping[str, Any]
    value: str
    center: tuple[float, float]
    bbox: tuple[float, float, float, float] | None
    width: float
    height: float


@dataclass(frozen=True)
class _Metrics:
    typical_height: float
    scale: float | None

    @property
    def header_band(self) -> float:
        return max(
            4.0 * self.typical_height,
            6.0 * self.scale if self.scale is not None else 0.0,
        )

    @property
    def first_row_gap(self) -> float:
        return max(
            20.0 * self.typical_height,
            25.0 * self.scale if self.scale is not None else 0.0,
        )

    @property
    def row_gap(self) -> float:
        return max(
            8.0 * self.typical_height,
            10.0 * self.scale if self.scale is not None else 0.0,
        )


def identify_schedule_text_rows(
    texts: Sequence[Mapping[str, Any]],
    *,
    scale: Any = None,
) -> list[ScheduleTextRow]:
    """从一个门窗表 / 门窗详图视图的文字中读取结构化表行。

    ``scale`` 是图纸比例分母（如 ``100`` 或 ``"1:100"``），只用于在文字
    bbox 缺失或退化时提供纸面容差。有效 bbox 始终是主要尺度依据。
    """

    cells = _text_cells(texts)
    if not cells:
        return []
    metrics = _metrics(cells, scale)
    cells.extend(_composed_header_cells(cells, metrics))
    headers = [cell for cell in cells if _header_role(cell.value) is not None]
    mark_headers = [
        cell
        for cell in headers
        if _header_role(cell.value) == "mark" and cell.item.get("source_record_id")
    ]
    if not mark_headers:
        return []

    rows_by_header: dict[int, list[_Cell]] = {}
    for header in mark_headers:
        rows_by_header[header.index] = _mark_rows_for_header(
            header,
            cells,
            metrics,
        )

    owners: dict[int, list[_Cell]] = {}
    by_index = {cell.index: cell for cell in cells}
    for header in mark_headers:
        for cell in rows_by_header[header.index]:
            owners.setdefault(cell.index, []).append(header)

    found: list[ScheduleTextRow] = []
    for cell_index, candidate_headers in owners.items():
        # 一个号同时落入两个编号列作用域，没有表格线证明它属于谁。
        if len(candidate_headers) != 1:
            continue
        mark_cell = by_index[cell_index]
        header = candidate_headers[0]
        table_headers = [
            item
            for item in headers
            if abs(item.center[1] - header.center[1]) <= metrics.header_band
        ]
        row_cells = [
            item
            for item in cells
            if item.index != mark_cell.index
            and item.item.get("source_record_id")
            and _header_role(item.value) is None
            and _same_row(mark_cell, item, metrics)
        ]
        extras = _row_extras(
            mark_cell,
            header,
            row_cells,
            table_headers,
            metrics,
        )
        found.append(
            ScheduleTextRow(
                mark=_normalize_mark(mark_cell.value),
                mark_item=mark_cell.item,
                header_item=header.item,
                extras=tuple(extras),
            )
        )

    found.sort(
        key=lambda row: (
            row.mark,
            str(row.mark_item.get("source_record_id") or ""),
        )
    )
    return found


def _mark_rows_for_header(
    header: _Cell,
    cells: Sequence[_Cell],
    metrics: _Metrics,
) -> list[_Cell]:
    aligned = [
        cell
        for cell in cells
        if cell.index != header.index
        and cell.item.get("source_record_id")
        and _is_table_mark(cell.value)
        and not _same_row(header, cell, metrics)
        and _column_aligned(header, cell, metrics)
    ]
    above = _contiguous_mark_run(header, aligned, direction=1, metrics=metrics)
    below = _contiguous_mark_run(header, aligned, direction=-1, metrics=metrics)
    if above and below:
        if len(above) == len(below):
            return []
        selected = above if len(above) > len(below) else below
    else:
        selected = above or below

    # 同一列同一行出现两个可用编号，不猜哪个是真正单元格。
    return [
        cell
        for cell in selected
        if not any(
            other.index != cell.index and _same_row(cell, other, metrics)
            for other in selected
        )
    ]


def _contiguous_mark_run(
    header: _Cell,
    cells: Sequence[_Cell],
    *,
    direction: int,
    metrics: _Metrics,
) -> list[_Cell]:
    side = [
        cell for cell in cells if direction * (cell.center[1] - header.center[1]) > 0.0
    ]
    side.sort(key=lambda cell: abs(cell.center[1] - header.center[1]))
    if not side:
        return []
    if abs(side[0].center[1] - header.center[1]) > metrics.first_row_gap:
        return []
    run = [side[0]]
    previous = side[0]
    for cell in side[1:]:
        if abs(cell.center[1] - previous.center[1]) > metrics.row_gap:
            break
        run.append(cell)
        previous = cell
    return run


def _row_extras(
    mark: _Cell,
    mark_header: _Cell,
    row_cells: Sequence[_Cell],
    headers: Sequence[_Cell],
    metrics: _Metrics,
) -> list[dict[str, Any]]:
    extras: list[dict[str, Any]] = []

    size_headers = [
        header for header in headers if _header_role(header.value) == "size"
    ]
    sizes = []
    for cell in row_cells:
        pair = _size_pair_mm(cell.value)
        if pair is None:
            continue
        matching = _matching_headers(cell, size_headers, "size", metrics)
        # 合页中的详图标注可能恰好与表行同基线。表头已给出
        # 尺寸列时，只读该列；完全没有尺寸表头时，才允许同行唯一
        # 的自描述“宽×高”。
        if size_headers and not matching:
            continue
        sizes.append((cell, pair, matching))
    if len(sizes) == 1:
        cell, (width, height), matching = sizes[0]
        evidence_headers = matching or [mark_header]
        extras.append(_extra("width", width, cell, mark, mark_header, evidence_headers))
        extras.append(
            _extra("height", height, cell, mark, mark_header, evidence_headers)
        )

    quantities: list[tuple[_Cell, int, list[_Cell]]] = []
    for cell in row_cells:
        value = _integer(cell.value)
        matching = _matching_headers(cell, headers, "quantity", metrics)
        if value is not None and matching:
            quantities.append((cell, value, matching))
    if len(quantities) == 1:
        cell, value, matching = quantities[0]
        extras.append(_extra("quantity", value, cell, mark, mark_header, matching))

    fire_values: list[tuple[_Cell, str, list[_Cell]]] = []
    for cell in row_cells:
        matching = _matching_headers(cell, headers, "fire_rating", metrics)
        value = _fire_rating(cell.value, allow_bare_grade=bool(matching))
        if value is not None:
            fire_values.append((cell, value, matching))
    if len(fire_values) == 1:
        cell, value, matching = fire_values[0]
        extras.append(
            _extra(
                "fire_rating",
                value,
                cell,
                mark,
                mark_header,
                matching or [mark_header],
            )
        )

    materials: list[tuple[_Cell, str, list[_Cell]]] = []
    for cell in row_cells:
        matching = _matching_headers(cell, headers, "material", metrics)
        value = _material(cell.value)
        if value is not None and matching:
            materials.append((cell, value, matching))
    if len(materials) == 1:
        cell, value, matching = materials[0]
        extras.append(_extra("material", value, cell, mark, mark_header, matching))

    return extras


def _composed_header_cells(
    cells: Sequence[_Cell],
    metrics: _Metrics,
) -> list[_Cell]:
    """把同基线、紧相邻的炸开表头拼成一个语义表头。

    只有拼接后能精确命中已知表头语义才产生合成单元格；不做任意
    文字的页内就近拼接。
    """

    fragments = [cell for cell in cells if _header_role(cell.value) is None]
    ordered = sorted(
        fragments,
        key=lambda cell: (cell.center[1], _left_edge(cell), cell.index),
    )
    found: list[_Cell] = []
    next_index = max((cell.index for cell in cells), default=-1) + 1
    seen: set[tuple[int, ...]] = set()
    for start in ordered:
        line = sorted(
            (
                cell
                for cell in ordered
                if cell.index != start.index
                and _left_edge(cell) >= _left_edge(start)
                and _same_header_baseline(start, cell, metrics)
            ),
            key=lambda cell: (_left_edge(cell), cell.index),
        )
        chain = [start]
        previous = start
        for cell in line:
            if _left_edge(cell) < _right_edge(previous) - max(
                previous.width,
                cell.width,
                metrics.typical_height,
            ):
                continue
            if _header_fragment_gap(previous, cell) > 2.5 * max(
                previous.height,
                cell.height,
                metrics.typical_height,
            ):
                break
            chain.append(cell)
            previous = cell
            if len(chain) > 4:
                break
            joined = "".join(_plain_text(item.value) for item in chain)
            if _header_role(joined) is None:
                continue
            key = tuple(item.index for item in chain)
            if key in seen:
                break
            seen.add(key)
            found.append(_composed_header_cell(chain, joined, next_index))
            next_index += 1
            break
    return found


def _composed_header_cell(
    cells: Sequence[_Cell],
    value: str,
    index: int,
) -> _Cell:
    boxes = [cell.bbox for cell in cells if cell.bbox is not None]
    bbox = None
    if boxes:
        bbox = (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )
        center = ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)
        width = bbox[2] - bbox[0]
        height = bbox[3] - bbox[1]
    else:
        center = (
            sum(cell.center[0] for cell in cells) / len(cells),
            sum(cell.center[1] for cell in cells) / len(cells),
        )
        width = max(cell.center[0] for cell in cells) - min(
            cell.center[0] for cell in cells
        )
        height = max(cell.height for cell in cells)
    first = cells[0].item
    item = {
        "value": value,
        "center": center,
        "center_local": center,
        "bbox": list(bbox) if bbox is not None else None,
        "source_record_id": first.get("source_record_id"),
        "occurrence_id": first.get("occurrence_id"),
        "evidence_refs": _evidence_refs(*(cell.item for cell in cells)),
        "composed_header": True,
    }
    return _Cell(
        index=index,
        item=item,
        value=value,
        center=center,
        bbox=bbox,
        width=max(width, 0.0),
        height=max(height, 0.0),
    )


def _same_header_baseline(
    left: _Cell,
    right: _Cell,
    metrics: _Metrics,
) -> bool:
    tolerance = 0.65 * max(
        left.height,
        right.height,
        metrics.typical_height,
    )
    return abs(left.center[1] - right.center[1]) <= tolerance


def _header_fragment_gap(left: _Cell, right: _Cell) -> float:
    return max(0.0, _left_edge(right) - _right_edge(left))


def _left_edge(cell: _Cell) -> float:
    return cell.bbox[0] if cell.bbox is not None else cell.center[0] - cell.width / 2.0


def _right_edge(cell: _Cell) -> float:
    return cell.bbox[2] if cell.bbox is not None else cell.center[0] + cell.width / 2.0


def _matching_headers(
    cell: _Cell,
    headers: Sequence[_Cell],
    role: str,
    metrics: _Metrics,
) -> list[_Cell]:
    return [
        header
        for header in headers
        if header.item.get("source_record_id")
        and _header_role(header.value) == role
        and _column_aligned(header, cell, metrics)
    ]


def _extra(
    role: str,
    value: Any,
    cell: _Cell,
    row: _Cell,
    mark_header: _Cell,
    field_headers: Sequence[_Cell],
) -> dict[str, Any]:
    refs = _evidence_refs(
        cell.item,
        row.item,
        mark_header.item,
        *(header.item for header in field_headers),
    )
    return {
        "row_source_record_id": row.item.get("source_record_id"),
        "row_occurrence_id": row.item.get("occurrence_id"),
        "row_physical_key": physical_text_key(row.item),
        "semantic_role": role,
        "value": value,
        "bbox": list(cell.bbox) if cell.bbox is not None else None,
        "center": list(cell.center),
        "center_local": list(cell.center),
        "source_record_id": cell.item.get("source_record_id"),
        "occurrence_id": cell.item.get("occurrence_id"),
        "evidence_refs": refs,
        "basis": RULE_ID,
    }


def _header_role(value: str) -> str | None:
    normalized = _normalize_header(value)
    if normalized in _MARK_HEADERS:
        return "mark"
    if normalized in _SIZE_HEADERS:
        return "size"
    if normalized in _QUANTITY_HEADERS:
        return "quantity"
    if normalized in _MATERIAL_HEADERS:
        return "material"
    if normalized in _FIRE_HEADERS:
        return "fire_rating"
    return None


def _normalize_header(value: str) -> str:
    normalized = _HEADER_STRIP_RE.sub("", _plain_text(value)).upper()
    return re.sub(r"[×✕*]", "X", normalized)


def _is_table_mark(value: str) -> bool:
    text = _plain_text(value)
    return bool(text) and (
        is_type_mark_syntax(text)
        or _TABLE_FIRE_GRADE_MARK_RE.fullmatch(text) is not None
    )


def _normalize_mark(value: str) -> str:
    return re.sub(r"\s+", "", _plain_text(value)).upper()


def _size_pair_mm(value: str) -> tuple[int | float, int | float] | None:
    compact = re.sub(r"\s+", "", _plain_text(value))
    match = _SIZE_RE.fullmatch(compact)
    if match is None:
        return None
    try:
        width = float(match.group("width"))
        height = float(match.group("height"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(width) or not math.isfinite(height):
        return None
    if width <= 0.0 or height <= 0.0:
        return None
    width_unit = match.group("width_unit")
    height_unit = match.group("height_unit")
    # ``900×2100mm`` 这种表格写法的尾部单位同时修饰两个数。
    if width_unit is None and height_unit is not None:
        width_unit = height_unit
    if height_unit is None and width_unit is not None:
        height_unit = width_unit
    width = _to_mm(width, width_unit)
    height = _to_mm(height, height_unit)
    return _clean_number(width), _clean_number(height)


def _to_mm(value: float, unit: str | None) -> float:
    normalized = str(unit or "").upper()
    if normalized in {"M", "米"}:
        return value * 1000.0
    return value


def _clean_number(value: float) -> int | float:
    return int(value) if value.is_integer() else value


def _integer(value: str) -> int | None:
    compact = re.sub(r"\s+", "", _plain_text(value))
    if _INTEGER_RE.fullmatch(compact) is None:
        return None
    try:
        return int(compact)
    except ValueError:
        return None


def _fire_rating(value: str, *, allow_bare_grade: bool) -> str | None:
    compact = re.sub(r"\s+", "", _plain_text(value))
    grade = _FIRE_GRADE_RE.fullmatch(compact)
    if grade is not None:
        return f"{grade.group(1)}级"
    if allow_bare_grade and _BARE_FIRE_GRADE_RE.fullmatch(compact):
        return f"{compact}级"
    duration = _FIRE_DURATION_RE.fullmatch(compact)
    if duration is None:
        return None
    number = duration.group("number")
    unit = duration.group("unit").upper()
    if unit in {"H", "HR", "HRS", "小时"}:
        return f"{number}h"
    return f"{number}min"


def _material(value: str) -> str | None:
    text = _plain_text(value)
    if not text or text in _EMPTY_MATERIALS:
        return None
    if _header_role(text) is not None:
        return None
    return text


def _plain_text(value: Any) -> str:
    """只做 CAD 文字编码层的归一化，不做业务同义词扩展。"""

    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("\\P", " ")
    text = re.sub(r"^(?:\\A\d;|%%[UuOo])+", "", text)
    return text.strip()


def _same_row(left: _Cell, right: _Cell, metrics: _Metrics) -> bool:
    tolerance = max(
        0.65 * max(left.height, right.height, metrics.typical_height),
        1.0 * metrics.scale if metrics.scale is not None else 0.0,
    )
    if abs(left.center[1] - right.center[1]) <= tolerance:
        return True
    if left.bbox is None or right.bbox is None:
        return False
    gap = max(
        0.0,
        max(left.bbox[1], right.bbox[1]) - min(left.bbox[3], right.bbox[3]),
    )
    return gap <= 0.25 * tolerance


def _column_aligned(header: _Cell, cell: _Cell, metrics: _Metrics) -> bool:
    """列归属跟表头列宽。页内立面大字不得把邻列整数吞进总计。"""

    tolerance = 0.75 * header.width + 0.25 * cell.width
    if header.width <= 1e-9:
        tolerance = max(
            tolerance,
            2.5 * metrics.typical_height,
            4.0 * metrics.scale if metrics.scale is not None else 0.0,
        )
    return abs(header.center[0] - cell.center[0]) <= tolerance


def _metrics(cells: Sequence[_Cell], scale: Any) -> _Metrics:
    scale_value = _scale_value(scale)
    heights = [cell.height for cell in cells if cell.height > 1e-9]
    if heights:
        typical_height = float(median(heights))
        # 文字世界 bbox /字高已给出实际尺度；再叠加比例分母会
        # 把相邻列和相邻行一起吞进容差。比例只兜底退化几何。
        scale_value = None
    elif scale_value is not None:
        typical_height = 2.5 * scale_value
    else:
        typical_height = 1.0
    return _Metrics(typical_height=max(typical_height, 1e-9), scale=scale_value)


def _scale_value(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) and number > 0.0 else None
    text = str(value or "").strip()
    match = re.search(r"1\s*[:：]\s*(\d+(?:\.\d+)?)", text)
    if match is None:
        match = re.fullmatch(r"\d+(?:\.\d+)?", text)
    if match is None:
        return None
    number = float(match.group(1) if match.lastindex else match.group(0))
    return number if math.isfinite(number) and number > 0.0 else None


def _text_cells(texts: Sequence[Mapping[str, Any]]) -> list[_Cell]:
    found: list[_Cell] = []
    seen: set[tuple[Any, ...]] = set()
    for index, item in enumerate(texts):
        if not isinstance(item, Mapping):
            continue
        value = str(item.get("value") or "").strip()
        if not value:
            continue
        bbox = _bbox(item.get("bbox"))
        center = _center(item, bbox)
        if center is None:
            continue
        width = abs(bbox[2] - bbox[0]) if bbox is not None else 0.0
        height = abs(bbox[3] - bbox[1]) if bbox is not None else 0.0
        declared_height = _finite_number(item.get("height"))
        if height <= 1e-9 and declared_height is not None and declared_height > 0.0:
            height = declared_height
        key = (
            str(item.get("source_record_id") or ""),
            str(item.get("occurrence_id") or ""),
            value,
            round(center[0], 9),
            round(center[1], 9),
        )
        if key in seen:
            continue
        seen.add(key)
        found.append(
            _Cell(
                index=index,
                item=item,
                value=value,
                center=center,
                bbox=bbox,
                width=width,
                height=height,
            )
        )
    return found


def _bbox(value: Any) -> tuple[float, float, float, float] | None:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 4
    ):
        return None
    numbers = [_finite_number(value[index]) for index in range(4)]
    if any(number is None for number in numbers):
        return None
    x1, y1, x2, y2 = (float(number) for number in numbers if number is not None)
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def _center(
    item: Mapping[str, Any],
    bbox: tuple[float, float, float, float] | None,
) -> tuple[float, float] | None:
    for key in ("center_local", "center"):
        value = item.get(key)
        if (
            isinstance(value, Sequence)
            and not isinstance(value, (str, bytes))
            and len(value) >= 2
        ):
            x = _finite_number(value[0])
            y = _finite_number(value[1])
            if x is not None and y is not None:
                return x, y
    if bbox is None:
        return None
    return (bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _evidence_refs(*items: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            refs.append(text)

    def collect(value: Any) -> None:
        if isinstance(value, Mapping):
            for key in _REFERENCE_KEYS:
                if key in value:
                    collect(value.get(key))
            return
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for nested in value:
                collect(nested)
            return
        add(value)

    for item in items:
        collect(item)
    return refs


__all__ = [
    "RULE_ID",
    "ScheduleTextRow",
    "identify_schedule_text_rows",
]
