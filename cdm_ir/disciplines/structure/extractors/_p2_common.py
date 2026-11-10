"""Shared, evidence-preserving helpers for the P2 structure extractors.

The extractors in this wave emit *candidates*, not committed Ground facts.  A
candidate always carries a source address.  When the caller only supplies a
plain string, a content fingerprint is used as a deterministic fallback and
the missing document location remains explicit in ``unresolved``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.structure.extractors.contracts import (
    make_candidate as make_contract_candidate,
    make_scope,
    make_source,
    make_subject,
)


TEXT_KEYS = ("text", "value", "raw_text", "content", "plain_text")
SOURCE_REF_KEYS = (
    "source_record_id",
    "occurrence_id",
    "evidence_id",
    "cell_id",
    "handle",
    "cad_handle",
    "id",
)
SOURCE_LOCATION_KEYS = (
    "source_record_id",
    "occurrence_id",
    "handle",
    "cad_handle",
    "bbox",
    "page",
    "page_number",
    "sheet_id",
    "drawing_number",
    "drawing_name",
    "table_id",
    "row",
    "col",
)
NESTED_KEYS = ("items", "texts", "records", "observations", "rows", "tables")


@dataclass(frozen=True)
class SourceFragment:
    text: str
    source_refs: tuple[str, ...]
    source: Mapping[str, Any]
    missing_document_location: bool = False


def iter_source_fragments(payload: Any) -> Iterable[SourceFragment]:
    """Yield text/table-row fragments without losing source addresses."""

    if payload is None:
        return
    if isinstance(payload, str):
        text = _clean_text(payload)
        if text:
            yield _plain_text_fragment(text)
        return
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes, Mapping)):
        for item in payload:
            yield from iter_source_fragments(item)
        return
    if not isinstance(payload, Mapping):
        return

    cells = payload.get("cells")
    if isinstance(cells, Sequence) and not isinstance(cells, (str, bytes)):
        yielded = False
        for fragment in _table_row_fragments(payload):
            yielded = True
            yield fragment
        # Some OCR/table adapters expose a table-level caption as text.  Keep
        # it in addition to rows because it often identifies the table kind.
        direct = _mapping_text(payload)
        if direct:
            yield _fragment_from_mapping(payload, direct)
        if yielded:
            return

    direct = _mapping_text(payload)
    if direct:
        yield _fragment_from_mapping(payload, direct)
        return

    for key in NESTED_KEYS:
        value = payload.get(key)
        if value is not None:
            yield from iter_source_fragments(value)


def split_statements(text: str) -> list[str]:
    """Split only at hard sentence boundaries; commas retain local scope."""

    return [
        item.strip(" ，,；;。\t")
        for item in re.split(r"[；;。\n\r]+", text)
        if item.strip(" ，,；;。\t")
    ]


def iter_local_fragments(fragment: SourceFragment) -> Iterable[SourceFragment]:
    """Split prose into independent rule scopes while preserving addresses.

    A recovered table row is already the smallest correlated record: its
    label, value, unit, and applicability are separate cells but must stay
    together.  Prose is split at semicolons, full stops, and line breaks so a
    neighbouring rule cannot leak scope, condition, or modality.
    """

    locator = (fragment.source or {}).get("locator") or {}
    if locator.get("table_id") is not None and locator.get("row") is not None:
        yield fragment
        return

    matches = list(re.finditer(r"[^；;。\n\r]+", fragment.text))
    if not matches:
        return
    for index, match in enumerate(matches):
        text = match.group(0).strip(" ，,；;。\t")
        if not text:
            continue
        source = dict(fragment.source)
        local_locator = dict(source.get("locator") or {})
        local_locator.update(
            {
                "local_segment_index": index,
                "local_char_span": [match.start(), match.end()],
            }
        )
        source["locator"] = local_locator
        yield SourceFragment(
            text=text,
            source_refs=fragment.source_refs,
            source=source,
            missing_document_location=fragment.missing_document_location,
        )


def modality_from_text(text: str) -> str:
    if re.search(r"严禁|禁止|不得采用|不得使用|不应采用|不应使用", text):
        return "prohibited"
    if re.search(
        r"不得超过|不得小于|不应超过|不应小于|不大于|不小于|"
        r"必须|应当|应采用|应按|应为|均应|须",
        text,
    ):
        return "required"
    if re.search(r"宜|优先", text):
        return "recommended"
    if re.search(r"可采用|可以|允许|可按", text):
        return "permitted"
    return "observed"


def operator_from_token(token: str | None, *, default: str = "eq") -> str:
    value = str(token or "").strip()
    if re.search(r"不得超过|不应超过|不大于|至多|≤|≦", value):
        return "max"
    if re.search(r"不得小于|不应小于|不小于|至少|≥|≧", value):
        return "min"
    if re.search(r"小于|<", value):
        return "max"
    if re.search(r"大于|>", value):
        return "min"
    if re.search(r"按|根据|详见|参见", value):
        return "reference"
    return default


def conditions_from_text(text: str) -> list[str]:
    """Preserve explicit applicability conditions without interpreting them."""

    found: list[str] = []
    patterns = (
        r"(?:当|若|如)([^，,；;。]{1,80}?)(?:时|情况下)",
        r"在([^，,；;。]{1,80}?)(?:时|情况下)",
        r"施工阶段(?:[^，,；;。]{0,80})",
        r"正常使用阶段(?:[^，,；;。]{0,80})",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            token = match.group(0).strip(" ，,")
            if token and token not in found:
                found.append(token)
    return found


def scope_from_text(text: str, *, component_types: Sequence[str] = ()) -> dict[str, Any]:
    floors = _unique(
        match.group(0)
        for match in re.finditer(
            r"(?:地下\d+层|地上\d+层|第?[一二三四五六七八九十百\d]+层|"
            r"首层|标准层|顶层|屋面层?|机房层|楼面|地下室|基础)",
            text,
        )
    )
    zones = _unique(
        match.group(0)
        for match in re.finditer(
            r"(?:主楼|裙房|地下室|水池|厂房|厂廊|机房|楼梯间|电梯井|"
            r"电梯基坑|室外|室内|上人屋面|不上人屋面)",
            text,
        )
    )
    elevations = _unique(
        match.group(0)
        for match in re.finditer(
            r"(?:基础顶|±?\s*0\.000|[-−+]?\d+(?:\.\d+)?)\s*"
            r"(?:~|～|至|—|-)\s*(?:屋面|基础顶|[-−+]?\d+(?:\.\d+)?)\s*m?",
            text,
        )
    )
    axes = _unique(
        match.group(0)
        for match in re.finditer(
            r"(?:[A-Za-z0-9]+\s*[~～至—-]\s*[A-Za-z0-9]+\s*轴|"
            r"[A-Za-z0-9]+\s*轴(?:至|~|～|—|-)[A-Za-z0-9]+\s*轴)",
            text,
        )
    )
    stage = None
    if "施工阶段" in text:
        stage = "施工阶段"
    elif "正常使用阶段" in text:
        stage = "正常使用阶段"
    return make_scope(
        project_zone="、".join(zones) or None,
        storey="、".join(floors) or None,
        elevation={"raw_ranges": elevations} if elevations else None,
        axis_refs=axes,
        member_part="、".join(_unique(component_types)) or None,
        stage=stage,
    )


def make_p2_candidate(
    *,
    family: str,
    fragment: SourceFragment,
    subject_kind: str,
    subject_label: str,
    subject_identifier: str | None,
    property_name: str,
    operator: str,
    value: Any,
    unit: str | None,
    scope: Mapping[str, Any] | None = None,
    conditions: Sequence[str] = (),
    modality: str = "observed",
    confidence: float,
    unresolved: Sequence[Mapping[str, Any] | str] = (),
    raw_text: str | None = None,
    rule_id: str,
) -> dict[str, Any]:
    unresolved_items: list[str] = []
    for item in unresolved:
        if isinstance(item, Mapping):
            slot = str(item.get("slot") or "unspecified")
            reason = str(item.get("reason") or "unresolved")
            unresolved_items.append(f"{slot}:{reason}")
        else:
            unresolved_items.append(str(item))
    if fragment.missing_document_location:
        unresolved_items.append("source_location:plain_text_has_no_document_position")
    evidence_text = str(raw_text or fragment.text).strip()
    source = dict(fragment.source)
    locator = dict(source.get("locator") or {})
    locator.update({"family": family, "rule_id": rule_id})
    source["locator"] = locator
    return make_contract_candidate(
        f"structure_{family}_extractor",
        record_kind="rule" if modality != "observed" or operator != "eq" else "property",
        subject=make_subject(
            subject_kind,
            object_id=subject_identifier,
            object_mark=subject_identifier,
            part=subject_label if subject_label != subject_identifier else None,
        ),
        property_name=property_name,
        value=value,
        raw_text=evidence_text,
        source=source,
        operator=operator,
        unit=unit,
        scope=dict(scope or make_scope()),
        conditions=conditions,
        modality=modality,
        confidence=max(0.0, min(1.0, float(confidence))),
        unresolved=_unique(unresolved_items),
    )


def normalized_number(value: str) -> int | float:
    number = float(str(value).replace(",", ""))
    return int(number) if number.is_integer() else number


def normalized_unit(value: str | None) -> str | None:
    token = re.sub(r"\s+", "", str(value or ""))
    token = token.replace("㎡", "m²").replace("m2", "m²").replace("M2", "m²")
    token = token.replace("KN", "kN").replace("kn", "kN")
    token = token.replace("㎜", "mm")
    return token or None


def _table_row_fragments(table: Mapping[str, Any]) -> Iterable[SourceFragment]:
    raw_cells = table.get("cells") or ()
    cells = [item for item in raw_cells if isinstance(item, Mapping)]
    if not cells:
        return
    by_row: dict[int, list[Mapping[str, Any]]] = {}
    for cell in cells:
        row = _int_or_none(cell.get("row"))
        if row is None:
            continue
        by_row.setdefault(row, []).append(cell)
    if not by_row:
        return
    first_row = min(by_row)
    header_cells = sorted(by_row[first_row], key=_cell_col)
    headers = [_cell_text(cell) for cell in header_cells]
    has_header = any(
        re.search(r"荷载|标准值|构件|编号|名称|规格|截面|材质|材料|数量|备注", text)
        for text in headers
    )
    for row_index in sorted(by_row):
        if has_header and row_index == first_row:
            continue
        row_cells = sorted(by_row[row_index], key=_cell_col)
        values = [_cell_text(cell) for cell in row_cells]
        if not any(values):
            continue
        if has_header:
            pieces = [
                f"{headers[index]}:{value}"
                for index, value in enumerate(values)
                if value and index < len(headers) and headers[index]
            ]
            if len(values) > len(headers):
                pieces.extend(value for value in values[len(headers) :] if value)
            text = "；".join(pieces)
        else:
            text = "；".join(value for value in values if value)
        merged = dict(table)
        merged.pop("cells", None)
        merged["row"] = row_index
        refs: list[str] = []
        for cell in row_cells:
            refs.extend(_source_refs(cell))
        refs.extend(_source_refs(table))
        merged["source_refs"] = _unique(refs)
        yield _fragment_from_mapping(merged, text)


def _fragment_from_mapping(item: Mapping[str, Any], text: str) -> SourceFragment:
    refs = _source_refs(item)
    source_values = {
        key: item[key]
        for key in SOURCE_LOCATION_KEYS
        if key in item and item[key] is not None
    }
    missing_location = not any(
        key in source_values
        for key in (
            "source_record_id",
            "occurrence_id",
            "handle",
            "cad_handle",
            "bbox",
            "page",
            "page_number",
            "sheet_id",
            "drawing_number",
            "table_id",
        )
    )
    if not refs:
        refs = [_text_ref(text)]
    locator = {
        key: source_values[key]
        for key in ("occurrence_id", "page", "page_number", "sheet_id", "table_id", "row", "col")
        if key in source_values
    }
    source = make_source(
        drawing_id=source_values.get("sheet_id") or item.get("drawing_id"),
        drawing_number=source_values.get("drawing_number"),
        drawing_title=source_values.get("drawing_name") or item.get("drawing_title"),
        section=item.get("section"),
        source_refs=refs,
        bbox=source_values.get("bbox"),
        handle=source_values.get("handle") or source_values.get("cad_handle"),
        locator={**locator, "text_fingerprint": _text_ref(text)},
    )
    return SourceFragment(
        text=text,
        source_refs=tuple(refs),
        source=source,
        missing_document_location=missing_location,
    )


def _plain_text_fragment(text: str) -> SourceFragment:
    ref = _text_ref(text)
    return SourceFragment(
        text=text,
        source_refs=(ref,),
        source=make_source(source_refs=(ref,), locator={"text_fingerprint": ref}),
        missing_document_location=True,
    )


def _source_refs(item: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ("source_refs", "evidence_refs"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            refs.append(value.strip())
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            refs.extend(str(token) for token in value if str(token).strip())
    for key in SOURCE_REF_KEYS:
        value = item.get(key)
        if value is not None and str(value).strip():
            refs.append(str(value).strip())
    return _unique(refs)


def _mapping_text(item: Mapping[str, Any]) -> str:
    for key in TEXT_KEYS:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return _clean_text(value)
    return ""


def _cell_text(cell: Mapping[str, Any]) -> str:
    return _mapping_text(cell)


def _cell_col(cell: Mapping[str, Any]) -> tuple[int, str]:
    return (_int_or_none(cell.get("col")) or 0, _cell_text(cell))


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_text(value: str) -> str:
    return re.sub(r"[ \t\u3000]+", " ", str(value or "")).strip()


def _text_ref(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    return f"text-sha256:{digest}"


def _unique(values: Iterable[Any]) -> list[Any]:
    result: list[Any] = []
    seen: set[str] = set()
    for value in values:
        key = repr(value)
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result
