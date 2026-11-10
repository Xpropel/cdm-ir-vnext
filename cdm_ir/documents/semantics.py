"""Derive reference-oriented table semantics from the L2 document graph."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from .models import DocumentRelation, Sheet, Table, TableCell


SCHEMA_VERSION = "0.1.0"
PROFILE_RE = re.compile(r"^(\d+)\s*[xX×]\s*(\d+)$")
CONCRETE_GRADE_RE = re.compile(r"^C\d{2,3}$", re.IGNORECASE)
MEMBER_MARK_RE = re.compile(
    r"^(?=.*\d)(?:[A-Za-z]{1,8}|[柱墙梁板][A-Za-z]{0,4})[A-Za-z0-9_-]*$"
)


def build_document_semantics(
    *,
    revision_token: str,
    sheets: Sequence[Sheet],
    tables: Sequence[Table],
    cells: Sequence[TableCell],
) -> Dict[str, Any]:
    """Create generic table and evidence-bounded schedule semantics."""

    sheet_by_id = {sheet.sheet_id: sheet for sheet in sheets}
    cells_by_table: Dict[str, List[TableCell]] = defaultdict(list)
    for cell in cells:
        cells_by_table[cell.table_ref].append(cell)

    table_observations: List[Dict[str, Any]] = []
    field_observations: List[Dict[str, Any]] = []
    table_observation_by_table: Dict[str, Dict[str, Any]] = {}
    field_observation_by_cell: Dict[str, Dict[str, Any]] = {}
    relations: List[DocumentRelation] = []

    for table in tables:
        sheet = sheet_by_id[table.sheet_ref]
        table_cells = sorted(
            cells_by_table.get(table.table_id, []),
            key=lambda item: (item.row_index, item.column_index),
        )
        observation_id = f"table-observation:{revision_token}:{_digest(table.table_id)}"
        field_refs: List[str] = []
        for cell in table_cells:
            field_id = f"field-observation:{revision_token}:{_digest(cell.table_cell_id)}"
            field = {
                "schema_version": SCHEMA_VERSION,
                "object_type": "FieldObservation",
                "observation_type": "TableFieldObservation",
                "observation_id": field_id,
                "status": "observed" if cell.text.strip() else "blank",
                "table_observation_ref": observation_id,
                "table_ref": table.table_id,
                "table_cell_ref": cell.table_cell_id,
                "document_context": {
                    "drawing_number": sheet.drawing_number,
                    "sheet_ref": sheet.sheet_id,
                    "view_ref": table.view_ref,
                    "region_ref": table.region_ref,
                },
                "field": {
                    "row_index": cell.row_index,
                    "column_index": cell.column_index,
                    "column_name": cell.column_name,
                    "raw_text": cell.text,
                    "normalized_text": cell.text.strip(),
                    "bbox": list(cell.bbox),
                },
                "source_refs": list(cell.source_refs),
                "derivation": {
                    "method": "table_cell_projection",
                    "creates_building_object": False,
                },
            }
            field_observations.append(field)
            field_observation_by_cell[cell.table_cell_id] = field
            field_refs.append(field_id)
            relations.append(
                _relation(
                    "has_field_observation",
                    observation_id,
                    field_id,
                    cell.source_refs,
                )
            )

        table_observation = {
            "schema_version": SCHEMA_VERSION,
            "object_type": "TableObservation",
            "observation_id": observation_id,
            "status": (
                "structured"
                if table.structure_status == "structured"
                else "candidate_structure"
            ),
            "table_ref": table.table_id,
            "document_context": {
                "drawing_number": sheet.drawing_number,
                "sheet_ref": sheet.sheet_id,
                "view_ref": table.view_ref,
                "region_ref": table.region_ref,
            },
            "table_type": table.table_type,
            "title": table.title,
            "bbox": list(table.bbox),
            "shape": {
                "row_count": table.row_count,
                "column_count": table.column_count,
            },
            "field_observation_refs": field_refs,
            "source_refs": list(table.source_refs),
            "derivation": {
                "method": "document_table_projection",
                "creates_building_object": False,
            },
        }
        table_observations.append(table_observation)
        table_observation_by_table[table.table_id] = table_observation
        relations.append(
            _relation(
                "expresses_observation",
                table.table_id,
                observation_id,
                table.source_refs,
            )
        )

    schedules = _build_schedule_semantics(
        revision_token=revision_token,
        sheets=sheets,
        tables=tables,
        cells_by_table=cells_by_table,
        table_observation_by_table=table_observation_by_table,
        field_observation_by_cell=field_observation_by_cell,
    )
    relations.extend(schedules["relations"])
    return {
        "table_observations": table_observations,
        "field_observations": field_observations,
        "semantic_observations": schedules["observations"],
        "semantic_assertions": schedules["assertions"],
        "semantic_candidates": schedules["candidates"],
        "relations": relations,
    }


def _build_schedule_semantics(
    *,
    revision_token: str,
    sheets: Sequence[Sheet],
    tables: Sequence[Table],
    cells_by_table: Mapping[str, Sequence[TableCell]],
    table_observation_by_table: Mapping[str, Mapping[str, Any]],
    field_observation_by_cell: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    sheet_by_id = {sheet.sheet_id: sheet for sheet in sheets}
    observations: List[Dict[str, Any]] = []
    assertions: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    relations: List[DocumentRelation] = []

    for table in tables:
        sheet = sheet_by_id[table.sheet_ref]
        table_cells = list(cells_by_table.get(table.table_id, []))
        table_observation = table_observation_by_table[table.table_id]
        is_column_schedule = _is_column_schedule(sheet, table, table_cells)
        if is_column_schedule:
            column_result = _build_column_schedule_semantics(
                revision_token=revision_token,
                sheet=sheet,
                table=table,
                table_cells=table_cells,
                table_observation=table_observation,
            )
            observations.extend(column_result["observations"])
            candidates.extend(column_result["candidates"])
            relations.extend(column_result["relations"])

        material_result = _build_material_semantics(
            revision_token=revision_token,
            sheet=sheet,
            table=table,
            table_cells=table_cells,
            table_observation=table_observation,
            field_observation_by_cell=field_observation_by_cell,
            prefer_column_category=is_column_schedule,
        )
        assertions.extend(material_result["assertions"])
        candidates.extend(material_result["candidates"])
        relations.extend(material_result["relations"])

    return {
        "observations": observations,
        "assertions": assertions,
        "candidates": candidates,
        "relations": relations,
    }


def _build_column_schedule_semantics(
    *,
    revision_token: str,
    sheet: Sheet,
    table: Table,
    table_cells: Sequence[TableCell],
    table_observation: Mapping[str, Any],
) -> Dict[str, Any]:
    table_observation_id = str(table_observation["observation_id"])
    rows: Dict[int, List[TableCell]] = defaultdict(list)
    for cell in table_cells:
        rows[cell.row_index].append(cell)

    column_observations: List[Dict[str, Any]] = []
    profile_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    scope_groups: Dict[str, Dict[str, Any]] = {}
    relations: List[DocumentRelation] = []

    for row_index, row_cells in sorted(rows.items()):
        ordered = sorted(row_cells, key=lambda item: item.column_index)
        profile_cell = next(
            (cell for cell in ordered if PROFILE_RE.fullmatch(cell.text.strip())),
            None,
        )
        if profile_cell is None:
            continue
        profile_match = PROFILE_RE.fullmatch(profile_cell.text.strip())
        if profile_match is None:
            continue
        scope_cell = next(
            (cell for cell in ordered if _is_scope_text(cell.text)),
            None,
        )
        member_mark_cell = next(
            (
                cell
                for cell in ordered
                if cell is not profile_cell
                and cell is not scope_cell
                and _is_member_mark(cell.text)
            ),
            None,
        )
        reinforcement = _reinforcement_fields(profile_cell, ordered)
        observation_id = (
            f"column-type-observation:{revision_token}:"
            f"{sheet.drawing_number}:"
            f"{_digest(f'{table.table_id}|{row_index}')}"
        )
        source_refs = _unique_refs(
            ref for cell in ordered for ref in cell.source_refs
        )
        observation = {
            "schema_version": SCHEMA_VERSION,
            "object_type": "ColumnTypeObservation",
            "observation_id": observation_id,
            "status": (
                "observed_schedule_row"
                if scope_cell is not None and any(reinforcement.values())
                else "candidate_schedule_row"
            ),
            "table_observation_ref": table_observation_id,
            "table_ref": table.table_id,
            "document_context": {
                "drawing_number": sheet.drawing_number,
                "sheet_ref": sheet.sheet_id,
                "view_ref": table.view_ref,
                "region_ref": table.region_ref,
                "row_index": row_index,
            },
            "member_mark": member_mark_cell.text if member_mark_cell else None,
            "profile": {
                "shape": "rectangle",
                "width_mm": int(profile_match.group(1)),
                "depth_mm": int(profile_match.group(2)),
                "raw_text": profile_cell.text,
            },
            "reinforcement": reinforcement,
            "scope_raw": scope_cell.text if scope_cell else None,
            "row_cell_refs": [cell.table_cell_id for cell in ordered],
            "source_refs": source_refs,
            "binding": {
                "status": (
                    "bound_by_explicit_member_mark"
                    if member_mark_cell is not None
                    else "unbound_no_member_mark"
                ),
                "alternative_group_ref": None,
            },
            "derivation": {
                "method": "column_schedule_row_from_title_and_fields",
                "creates_building_object": False,
            },
        }
        column_observations.append(observation)
        relations.append(
            _relation(
                "has_semantic_observation",
                table_observation_id,
                observation_id,
                source_refs,
            )
        )

        if member_mark_cell is None:
            profile_key = "|".join(
                (
                    profile_cell.text.strip().upper(),
                    _compact(scope_cell.text) if scope_cell else "",
                )
            )
            profile_groups[profile_key].append(observation)
        if scope_cell is not None:
            scope_key = _compact(scope_cell.text)
            group = scope_groups.setdefault(
                scope_key,
                {"raw": scope_cell.text.strip(), "cells": [], "observations": []},
            )
            group["cells"].append(scope_cell)
            group["observations"].append(observation)

    candidates: List[Dict[str, Any]] = []
    for profile_key, group in profile_groups.items():
        reinforcement_signatures = {
            str(item["reinforcement"]) for item in group
        }
        if len(group) < 2 or len(reinforcement_signatures) < 2:
            continue
        alternative_group_ref = (
            f"alternative-group:{revision_token}:{sheet.drawing_number}:"
            f"{_digest(f'{table.table_id}|{profile_key}')}"
        )
        candidate_ids = [
            f"column-type-binding-candidate:{revision_token}:"
            f"{sheet.drawing_number}:{_digest(item['observation_id'])}"
            for item in group
        ]
        for observation, candidate_id in zip(group, candidate_ids):
            observation["binding"] = {
                "status": "unresolved_alternative",
                "alternative_group_ref": alternative_group_ref,
            }
            candidate = {
                "schema_version": SCHEMA_VERSION,
                "object_type": "ColumnTypeBindingCandidate",
                "candidate_id": candidate_id,
                "alternative_group_ref": alternative_group_ref,
                "column_type_observation_ref": observation["observation_id"],
                "document_context": dict(observation["document_context"]),
                "selection_status": "unresolved",
                "reason_code": (
                    "same_profile_and_scope_multiple_reinforcement_rows_"
                    "without_member_mark"
                ),
                "competing_candidate_refs": [
                    value for value in candidate_ids if value != candidate_id
                ],
                "source_refs": list(observation["source_refs"]),
            }
            candidates.append(candidate)
            relations.append(
                _relation(
                    "has_binding_candidate",
                    observation["observation_id"],
                    candidate_id,
                    observation["source_refs"],
                )
            )

    scope_observations: List[Dict[str, Any]] = []
    for scope_key, group in scope_groups.items():
        scope_cells = _unique_cells(group["cells"])
        scoped_observations = group["observations"]
        scope_raw = str(group["raw"])
        parsed_scope = _parse_scope(scope_raw)
        scope_id = (
            f"scope-rule-observation:{revision_token}:{sheet.drawing_number}:"
            f"{_digest(f'{table.table_id}|{scope_key}')}"
        )
        scope = {
            "schema_version": SCHEMA_VERSION,
            "object_type": "ScopeRuleObservation",
            "observation_id": scope_id,
            "status": (
                "interpreted_from_table_text"
                if parsed_scope["scope_kind"] != "unparsed"
                else "observed_unparsed_scope_text"
            ),
            "table_observation_ref": table_observation_id,
            "document_context": {
                "drawing_number": sheet.drawing_number,
                "sheet_ref": sheet.sheet_id,
                "view_ref": table.view_ref,
                "region_ref": table.region_ref,
            },
            "scope_raw": scope_raw,
            "parsed_scope": parsed_scope,
            "applies_to_observation_refs": [
                item["observation_id"] for item in scoped_observations
            ],
            "source_refs": _unique_refs(
                ref for cell in scope_cells for ref in cell.source_refs
            ),
            "derivation": {
                "method": "repeated_schedule_scope_text",
                "creates_building_object": False,
            },
        }
        scope_observations.append(scope)
        relations.append(
            _relation(
                "has_semantic_observation",
                table_observation_id,
                scope_id,
                scope["source_refs"],
            )
        )
        for observation in scoped_observations:
            observation["scope_rule_ref"] = scope_id
            relations.append(
                _relation(
                    "applies_to_observation",
                    scope_id,
                    observation["observation_id"],
                    scope["source_refs"],
                )
            )

    return {
        "observations": [*column_observations, *scope_observations],
        "candidates": candidates,
        "relations": relations,
    }


def _build_material_semantics(
    *,
    revision_token: str,
    sheet: Sheet,
    table: Table,
    table_cells: Sequence[TableCell],
    table_observation: Mapping[str, Any],
    field_observation_by_cell: Mapping[str, Mapping[str, Any]],
    prefer_column_category: bool,
) -> Dict[str, Any]:
    header_cells = [cell for cell in table_cells if _is_concrete_header(cell.text)]
    grade_cells = [
        cell
        for cell in table_cells
        if CONCRETE_GRADE_RE.fullmatch(cell.text.strip())
    ]
    if not header_cells or not grade_cells:
        return {"assertions": [], "candidates": [], "relations": []}

    category_cells = [
        cell for cell in table_cells if _is_component_category(cell.text)
    ]
    if prefer_column_category:
        column_categories = [
            cell for cell in category_cells if "柱" in _compact(cell.text)
        ]
        if column_categories:
            category_cells = column_categories
    storey_cells = [cell for cell in table_cells if _is_storey_text(cell.text)]
    grade_values = list(dict.fromkeys(cell.text.strip().upper() for cell in grade_cells))
    table_observation_id = str(table_observation["observation_id"])
    document_context = {
        "drawing_number": sheet.drawing_number,
        "sheet_ref": sheet.sheet_id,
        "view_ref": table.view_ref,
        "region_ref": table.region_ref,
    }

    if len(grade_values) == 1 and category_cells:
        grade_cell = next(
            cell
            for cell in grade_cells
            if cell.text.strip().upper() == grade_values[0]
        )
        category_cell = category_cells[0]
        storey_cell = storey_cells[0] if storey_cells else None
        evidence_cells = _unique_cells(
            [header_cells[0], grade_cell, category_cell]
            + ([storey_cell] if storey_cell else [])
        )
        assertion_id = (
            f"material-assertion:{revision_token}:{sheet.drawing_number}:"
            f"{_digest(f'{table.table_id}|{grade_cell.table_cell_id}|{category_cell.table_cell_id}')}"
        )
        assertion = {
            "schema_version": SCHEMA_VERSION,
            "object_type": "MaterialAssertion",
            "assertion_id": assertion_id,
            "subject_ref": sheet.sheet_id,
            "source_table_observation_ref": table_observation_id,
            "document_context": document_context,
            "predicate": "material.concrete_strength_grade",
            "value": {
                "material": "concrete",
                "strength_grade": grade_values[0],
            },
            "applicability": {
                "component_category_raw": category_cell.text,
                "storey_raw": storey_cell.text if storey_cell else None,
            },
            "status": "proposed",
            "basis": "concrete_strength_schedule_fields",
            "observation_refs": [
                field_observation_by_cell[cell.table_cell_id]["observation_id"]
                for cell in evidence_cells
            ],
            "source_refs": _unique_refs(
                ref for cell in evidence_cells for ref in cell.source_refs
            ),
        }
        return {
            "assertions": [assertion],
            "candidates": [],
            "relations": [
                _relation(
                    "supports_assertion",
                    table_observation_id,
                    assertion_id,
                    assertion["source_refs"],
                )
            ],
        }

    evidence_cells = _unique_cells(
        [*header_cells, *grade_cells, *category_cells, *storey_cells]
    )
    candidate_id = (
        f"material-assertion-candidate:{revision_token}:{sheet.drawing_number}:"
        f"{_digest(table.table_id)}"
    )
    candidate = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "MaterialAssertionCandidate",
        "candidate_id": candidate_id,
        "source_table_observation_ref": table_observation_id,
        "document_context": document_context,
        "predicate": "material.concrete_strength_grade",
        "candidate_values": grade_values,
        "component_category_candidates_raw": [
            cell.text for cell in category_cells
        ],
        "selection_status": "unresolved",
        "reason_code": (
            "multiple_concrete_grades_without_unique_field_binding"
            if len(grade_values) > 1
            else "concrete_grade_without_component_category"
        ),
        "observation_refs": [
            field_observation_by_cell[cell.table_cell_id]["observation_id"]
            for cell in evidence_cells
        ],
        "source_refs": _unique_refs(
            ref for cell in evidence_cells for ref in cell.source_refs
        ),
    }
    return {
        "assertions": [],
        "candidates": [candidate],
        "relations": [
            _relation(
                "has_material_candidate",
                table_observation_id,
                candidate_id,
                candidate["source_refs"],
            )
        ],
    }


def _is_column_schedule(
    sheet: Sheet,
    table: Table,
    table_cells: Sequence[TableCell],
) -> bool:
    compact_title = _compact(table.title)
    compact_sheet_title = _compact(sheet.title)
    compact_fields = [_compact(cell.text) for cell in table_cells if cell.text.strip()]
    profile_count = sum(
        bool(PROFILE_RE.fullmatch(cell.text.strip())) for cell in table_cells
    )
    if profile_count == 0:
        return False
    title_signal = "柱" in compact_title and any(
        token in compact_title for token in ("配筋", "截面表", "柱表")
    )
    sheet_signal = "柱" in compact_sheet_title and any(
        token in compact_sheet_title for token in ("平面", "布置", "配筋")
    )
    profile_header_signal = any(
        token in field
        for field in compact_fields
        for token in ("bxh", "b×h", "截面")
    )
    reinforcement_header_signal = any(
        token in field
        for field in compact_fields
        for token in ("箍筋", "纵筋", "角筋", "中部筋")
    )
    reinforcement_value_signal = any(
        "%%13" in cell.text or "@" in cell.text or "Φ" in cell.text or "φ" in cell.text
        for cell in table_cells
    )
    return bool(
        title_signal
        or (
            sheet_signal
            and profile_header_signal
            and reinforcement_header_signal
            and reinforcement_value_signal
        )
    )


def _reinforcement_fields(
    profile_cell: TableCell,
    row_cells: Sequence[TableCell],
) -> Dict[str, str | None]:
    values = [
        cell.text
        for cell in sorted(row_cells, key=lambda item: item.column_index)
        if cell.column_index > profile_cell.column_index
    ]
    values.extend([None] * (5 - len(values)))
    return {
        "corner_bars_raw": values[0],
        "b_side_middle_bars_raw": values[1],
        "h_side_middle_bars_raw": values[2],
        "hoop_type_raw": values[3],
        "hoop_reinforcement_raw": values[4],
    }


def _is_scope_text(value: str) -> bool:
    compact = _compact(value)
    if not compact or PROFILE_RE.fullmatch(compact):
        return False
    has_separator = any(token in compact for token in ("~", "～", "至", "—", "–"))
    has_scope_word = any(
        token in compact
        for token in ("层", "标高", "基础顶", "基础底", "屋面", "地下室", "楼面")
    )
    numeric_range = bool(
        re.fullmatch(
            r"[+-]?\d+(?:\.\d+)?(?:~|～|至|—|–)[+-]?\d+(?:\.\d+)?(?:m|层)?",
            compact,
            re.IGNORECASE,
        )
    )
    return (has_separator and has_scope_word) or numeric_range


def _is_member_mark(value: str) -> bool:
    compact = _compact(value)
    return bool(
        compact
        and not CONCRETE_GRADE_RE.fullmatch(compact)
        and not PROFILE_RE.fullmatch(compact)
        and MEMBER_MARK_RE.fullmatch(compact)
    )


def _parse_scope(scope_raw: str) -> Dict[str, Any]:
    compact = scope_raw.strip()
    match = re.match(r"^(.*?)\s*(?:~|～|至|—|–)\s*(.*?)$", compact)
    if match is None:
        return {
            "scope_kind": "unparsed",
            "start_raw": None,
            "end_raw": None,
            "start_value": None,
            "end_value": None,
            "unit": None,
            "bottom_label": None,
            "top_elevation_m": None,
        }
    start_raw = match.group(1).strip()
    end_raw = match.group(2).strip()
    start_value = _number_from_text(start_raw)
    end_value = _number_from_text(end_raw)
    is_storey = "层" in compact
    is_elevation = not is_storey and any(
        token in compact for token in ("标高", "顶", "底", "楼面", "屋面")
    )
    scope_kind = (
        "storey_range"
        if is_storey
        else "elevation_range"
        if is_elevation or end_value is not None
        else "text_range"
    )
    return {
        "scope_kind": scope_kind,
        "start_raw": start_raw,
        "end_raw": end_raw,
        "start_value": start_value,
        "end_value": end_value,
        "unit": "storey" if is_storey else "m" if is_elevation else None,
        "bottom_label": start_raw if start_value is None else None,
        "top_elevation_m": end_value if is_elevation else None,
    }


def _number_from_text(value: str) -> float | None:
    match = re.search(r"[+-]?\d+(?:\.\d+)?", value)
    return float(match.group(0)) if match else None


def _is_concrete_header(value: str) -> bool:
    compact = _compact(value)
    return any(
        token in compact
        for token in ("混凝土强度等级", "混凝土等级", "砼强度等级", "构件砼等级")
    )


def _is_component_category(value: str) -> bool:
    compact = _compact(value)
    return bool(
        compact
        and len(compact) <= 12
        and "表" not in compact
        and not _is_concrete_header(compact)
        and any(token in compact for token in ("墙", "柱", "梁", "板", "基础"))
    )


def _is_storey_text(value: str) -> bool:
    compact = _compact(value)
    return bool(
        re.fullmatch(r"(?:B\d+|地下\d+|地上\d+|\d+)(?:层)?", compact, re.IGNORECASE)
    )


def _unique_cells(values: Iterable[TableCell]) -> List[TableCell]:
    result: List[TableCell] = []
    seen = set()
    for value in values:
        if value.table_cell_id not in seen:
            seen.add(value.table_cell_id)
            result.append(value)
    return result


def _relation(
    relation_type: str,
    source_ref: str,
    target_ref: str,
    evidence_refs: Iterable[Mapping[str, Any]],
) -> DocumentRelation:
    relation_id = "document-relation:" + _digest(
        f"{relation_type}|{source_ref}|{target_ref}"
    )
    return DocumentRelation(
        relation_id=relation_id,
        relation_type=relation_type,
        source_ref=source_ref,
        target_ref=target_ref,
        evidence_refs=[dict(item) for item in evidence_refs],
    )


def _unique_refs(values: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen = set()
    for value in values:
        key = value.get("source_record_id") or value.get("handle")
        if key and key not in seen:
            seen.add(key)
            result.append(dict(value))
    return result


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _digest(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:20]
