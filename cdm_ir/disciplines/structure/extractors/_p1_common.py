"""P1 结构事实提取器的轻量公共工具。

这些工具只负责文本载荷、来源定位、作用域和事实候选封装。它们不读取
当前工程的文件，也不包含任何设计院或图号特例；专业模块只向这里传入
正则命中的原文事实。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .contracts import make_candidate, make_source, make_subject
from .scope_binding import parse_structural_scope

_TEXT_KEYS = ("raw_text", "text", "value", "content")
_SOURCE_KEYS = ("source_refs", "evidence_refs")

def record_text(record: Mapping[str, Any]) -> str:
    """读取一条 OCR/CAD/文档文本记录，不改变原文。"""

    for key in _TEXT_KEYS:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if key == "value" and isinstance(value, Mapping):
            for nested_key in _TEXT_KEYS:
                nested = value.get(nested_key)
                if isinstance(nested, str) and nested.strip():
                    return nested.strip()
    payload = record.get("payload")
    if isinstance(payload, Mapping):
        for key in _TEXT_KEYS:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def record_source_refs(record: Mapping[str, Any]) -> list[str]:
    """原样保留输入中的来源引用，并稳定去重。"""

    values: list[Any] = []
    for key in _SOURCE_KEYS:
        raw = record.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            values.extend(raw)
        elif raw not in (None, ""):
            values.append(raw)
    source = record.get("source")
    if isinstance(source, Mapping):
        for key in _SOURCE_KEYS:
            raw = source.get(key)
            if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
                values.extend(raw)
            elif raw not in (None, ""):
                values.append(raw)
    for key in ("source_record_id", "record_id", "occurrence_id", "handle"):
        if record.get(key) not in (None, ""):
            values.append(record[key])
    return _unique(
        json.dumps(item, ensure_ascii=False, sort_keys=True)
        if isinstance(item, Mapping)
        else str(item)
        for item in values
    )


def record_bbox(record: Mapping[str, Any]) -> list[float] | None:
    """保留显式 bbox；无 bbox 时不从插入点伪造范围。"""

    raw = record.get("bbox")
    if raw is None and isinstance(record.get("payload"), Mapping):
        raw = record["payload"].get("bbox")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or len(raw) < 4:
        return None
    try:
        return [float(raw[index]) for index in range(4)]
    except (TypeError, ValueError):
        return None


def infer_scope(text: str) -> dict[str, Any]:
    """复用 P0 统一结构作用域；无显式范围时不提升为全工程。"""

    return parse_structural_scope(text)


def infer_conditions(text: str) -> list[dict[str, str]]:
    """保留可见的条件和例外短语，不尝试补全省略主语。"""

    conditions: list[dict[str, str]] = []
    for match in re.finditer(r"(?:当|若|如)(?P<body>[^，。；;]{1,48}?)(?:时|则)", text):
        conditions.append({"kind": "when", "raw": match.group(0), "expression": match.group("body")})
    for match in re.finditer(r"除(?P<body>[^，。；;]{1,48}?)外", text):
        conditions.append({"kind": "except", "raw": match.group(0), "expression": match.group("body")})
    for match in re.finditer(r"(?P<body>[^，。；;]{1,48}?)(?:情况下|条件下)", text):
        conditions.append({"kind": "when", "raw": match.group(0), "expression": match.group("body")})
    return _unique(conditions)


def infer_operator(context: str, *, default: str = "eq") -> str:
    """将明确比较/规范词转为稳定运算符。"""

    if re.search(r"不得低于|不应低于|不低于|不小于|不少于|至少|≥|>=", context):
        return "min"
    if re.search(r"不得高于|不应高于|不高于|不大于|不超过|至多|≤|<=", context):
        return "max"
    if re.search(r"大于|超过|>", context):
        return "min"
    if re.search(r"小于|低于|<", context):
        return "max"
    if re.search(r"不得|严禁|禁止", context):
        return "prohibited"
    if re.search(r"仅|只(?:限|用于|适用)", context):
        return "only"
    if re.search(r"宜|建议", context):
        return "eq"
    if re.search(r"可采用|允许|可用|可以", context):
        return "in"
    return default


def infer_modality(context: str) -> str:
    """将规范语气与数值比较运算符分离。"""

    if re.search(r"严禁|禁止|不得(?:采用|使用|设置|留置|穿越|出现)", context):
        return "prohibited"
    if re.search(
        r"必须|应当|应采用|应使用|应设置|应留置|应为|均应|均采用|须|"
        r"不得低于|不得高于|不得小于|不得大于|不得超过|不应低于|不应高于|"
        r"不应小于|不应大于|不应超过",
        context,
    ):
        return "required"
    if re.search(r"优先", context):
        return "preferred"
    if re.search(r"宜|建议", context):
        return "recommended"
    if re.search(r"可采用|允许|可用|可以", context):
        return "permitted"
    if re.search(r"详见|参见", context):
        return "referenced"
    return "observed"


def local_clause(text: str, start: int, end: int) -> str:
    """返回分号、句号、换行或 OCR 单元格边界内的局部子句。"""

    left, right = local_clause_bounds(text, start, end)
    return text[left:right].strip(" ，,")


def local_clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    delimiters = ("。", "；", ";", "\n", "\r", "|")
    left = max(text.rfind(token, 0, start) for token in delimiters) + 1
    rights = [
        position
        for token in delimiters
        if (position := text.find(token, end)) >= 0
    ]
    return left, min(rights) if rights else len(text)


def same_local_clause(text: str, first: tuple[int, int], second: tuple[int, int]) -> bool:
    """两个命中必须处于同一句/同一单元格，才能直接建立对象值绑定。"""

    first_bounds = local_clause_bounds(text, first[0], first[1])
    second_bounds = local_clause_bounds(text, second[0], second[1])
    return first_bounds == second_bounds


def subject(
    subject_type: str,
    *,
    raw: str | None = None,
    subject_id: str | None = None,
    subtype: str | None = None,
    part: str | None = None,
) -> dict[str, Any]:
    result = make_subject(
        subtype or subject_type,
        object_id=subject_id,
        object_mark=raw,
        part=part,
    )
    return result


def value(raw: str, normalized: Any, *, unit: str | None = None, **extra: Any) -> dict[str, Any]:
    result = {"raw": raw, "normalized": normalized}
    if unit:
        result["unit"] = unit
    result.update({key: item for key, item in extra.items() if item is not None})
    return result


def fact_candidate(
    record: Mapping[str, Any],
    *,
    domain: str,
    fact_kind: str,
    subject_value: Mapping[str, Any],
    property_name: str,
    operator: str,
    value_value: Mapping[str, Any] | None,
    match: re.Match[str] | None = None,
    matched_text: str | None = None,
    scope: Mapping[str, Any] | None = None,
    conditions: Sequence[Mapping[str, Any]] | None = None,
    confidence: float,
    unresolved: Sequence[Mapping[str, Any] | str] = (),
    extra: Mapping[str, Any] | None = None,
    context: str | None = None,
    modality: str | None = None,
) -> dict[str, Any]:
    """统一封装一条证据可追溯的事实候选。"""

    text = record_text(record)
    if match is not None:
        span = [int(match.start()), int(match.end())]
        selected = match.group(0)
    else:
        span = None
        selected = matched_text or text
    refs = record_source_refs(record)
    unresolved_tokens = [
        item
        if isinstance(item, str)
        else f"{item.get('field', 'unknown')}:{item.get('reason', 'unresolved')}"
        for item in unresolved
    ]
    if not refs:
        unresolved_tokens.append("source.reference:missing_source_reference")
    source_payload = make_source(
        drawing_id=_source_value(record, "drawing_id", "sheet_id"),
        drawing_number=_source_value(record, "drawing_number", "sheet_number"),
        drawing_title=_source_value(record, "drawing_title", "sheet_title"),
        section=_source_value(record, "section", "chapter"),
        source_refs=refs,
        bbox=record_bbox(record),
        handle=str(record.get("handle") or "") or None,
        locator={
            "matched_text": selected,
            "span": span,
            **dict(record.get("locator") or {}),
        },
    )
    kind_map = {
        "property_fact": "property",
        "applicability_rule": "rule",
        "relation": "relationship",
        "object": "object",
        "claim": "claim",
    }
    resolved_modality = modality or (
        infer_modality(context) if context is not None else {
        "required": "required",
        "prohibited": "prohibited",
        "reference": "referenced",
        }.get(operator, "observed")
    )
    if context is not None:
        resolved_scope = infer_scope(context)
        if scope is not None:
            for field in ("direction", "position", "member_part", "environment", "stage"):
                if scope.get(field) not in (None, "", []):
                    resolved_scope[field] = scope[field]
    else:
        resolved_scope = scope if scope is not None else infer_scope(text)
    resolved_conditions = infer_conditions(context) if context is not None else (
        conditions if conditions is not None else infer_conditions(text)
    )
    if context is not None:
        source_payload["locator"] = {
            **dict(source_payload.get("locator") or {}),
            "clause_text": context,
        }
    item = make_candidate(
        f"structure_{domain}_extractor",
        record_kind=kind_map.get(fact_kind, fact_kind),
        subject=subject_value,
        property_name=property_name,
        value=dict(value_value) if value_value is not None else None,
        raw_text=text,
        source=source_payload,
        operator=operator,
        unit=(value_value or {}).get("unit") if isinstance(value_value, Mapping) else None,
        scope=resolved_scope,
        conditions=resolved_conditions,
        modality=resolved_modality,
        confidence=max(0.0, min(1.0, float(confidence))),
        unresolved=unresolved_tokens,
    )
    if extra:
        item["extensions"] = dict(extra)
    return item


def dedupe_candidates(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """只去掉同一来源、同一命中区间和同一属性的机械重复。"""

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        key = json.dumps(
            {
                "extractor": item.get("extractor_id"),
                "kind": item.get("record_kind"),
                "subject": item.get("subject"),
                "property": item.get("property"),
                "operator": item.get("operator"),
                "value": item.get("value"),
                "source": item.get("source"),
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def iter_records(records: Any) -> Iterable[Mapping[str, Any]]:
    """兼容单条、嵌套记录和按行恢复的 OCR 表格。"""

    if records is None:
        return
    if isinstance(records, str):
        if records.strip():
            yield {"raw_text": records.strip()}
        return
    if isinstance(records, Mapping):
        direct_text = record_text(records)
        if direct_text:
            yield records

        cells = records.get("cells")
        if isinstance(cells, Sequence) and not isinstance(cells, (str, bytes)):
            yield from _table_row_records(records, cells)

        if not direct_text and not cells:
            for key in ("records", "items", "texts", "observations", "rows", "tables"):
                if records.get(key) is not None:
                    yield from iter_records(records[key])
        return
    if isinstance(records, Iterable):
        for item in records:
            yield from iter_records(item)


def decimal(token: str) -> int | float:
    return _decimal(token)


def _decimal(token: str) -> int | float:
    number = float(str(token).strip().replace("−", "-"))
    return int(number) if number.is_integer() else number


def _unique(values: Iterable[Any]) -> list[Any]:
    result: list[Any] = []
    keys: set[str] = set()
    for item in values:
        key = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        if key in keys:
            continue
        keys.add(key)
        result.append(item)
    return result


def _source_value(record: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        if record.get(key) not in (None, ""):
            return str(record[key])
    source = record.get("source")
    if isinstance(source, Mapping):
        for key in keys:
            if source.get(key) not in (None, ""):
                return str(source[key])
    return None


def _table_row_records(
    table: Mapping[str, Any], cells: Sequence[Any]
) -> Iterable[Mapping[str, Any]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for index, raw_cell in enumerate(cells):
        if not isinstance(raw_cell, Mapping) or not record_text(raw_cell):
            continue
        row = next(
            (
                raw_cell[key]
                for key in ("row", "row_index", "r")
                if raw_cell.get(key) not in (None, "")
            ),
            index,
        )
        grouped.setdefault(str(row), []).append(raw_cell)

    for row, row_cells in grouped.items():
        ordered = sorted(
            row_cells,
            key=lambda cell: next(
                (
                    float(cell[key])
                    for key in ("col", "column", "column_index", "c")
                    if cell.get(key) not in (None, "")
                ),
                0.0,
            ),
        )
        text = " | ".join(record_text(cell) for cell in ordered)
        refs = _unique(
            [*record_source_refs(table), *(ref for cell in ordered for ref in record_source_refs(cell))]
        )
        boxes = [box for cell in ordered if (box := record_bbox(cell)) is not None]
        bbox = (
            [
                min(box[0] for box in boxes),
                min(box[1] for box in boxes),
                max(box[2] for box in boxes),
                max(box[3] for box in boxes),
            ]
            if boxes
            else record_bbox(table)
        )
        combined: dict[str, Any] = {
            "raw_text": text,
            "source_refs": refs,
            "bbox": bbox,
            "locator": {**dict(table.get("locator") or {}), "table_row": row},
        }
        for key in (
            "drawing_id",
            "drawing_number",
            "drawing_title",
            "sheet_id",
            "sheet_number",
            "sheet_title",
            "section",
            "chapter",
        ):
            if table.get(key) not in (None, ""):
                combined[key] = table[key]
        yield combined
