"""Organize explicit note text into sections, items, and rule candidates."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from .models import Annotation, DocumentRelation, Region, Sheet, Table, TableCell


SCHEMA_VERSION = "0.1.0"
NOTE_DRAWING_RE = re.compile(r"^(?:结施)?N\d{2}$", re.IGNORECASE)
CHINESE_HEADING_RE = re.compile(r"^([一二三四五六七八九十]+)[、.．]\s*(.+)$")
DECIMAL_HEADING_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)*)[.．]\s*([^\d\s].+)$"
)
HIERARCHICAL_NUMBERED_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)+)(?:[.、．]\s*)?(.+)$"
)
SINGLE_NUMBERED_RE = re.compile(
    r"^\s*(\d+)(?:(?:[.、．])\s*|\s+)(.+)$"
)
LIST_ITEM_RE = re.compile(r"^\s*(\d+)\s*[)）]\s*(.*)$")
CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")
RULE_WORDS = (
    "应",
    "不得",
    "严禁",
    "宜",
    "必须",
    "采用",
    "设置",
    "施工",
    "满足",
    "不应",
    "可",
    "需",
    "按",
)


def build_note_semantics(
    *,
    revision_token: str,
    sheets: Sequence[Sheet],
    regions: Sequence[Region],
    tables: Sequence[Table],
    cells: Sequence[TableCell],
    annotations: Sequence[Annotation],
) -> Dict[str, Any]:
    """Build note semantics without adopting natural-language statements."""

    note_sheets = {
        sheet.sheet_id: sheet
        for sheet in sheets
        if NOTE_DRAWING_RE.fullmatch(sheet.drawing_number)
    }
    regions_by_sheet: Dict[str, List[Region]] = defaultdict(list)
    annotations_by_sheet: Dict[str, List[Annotation]] = defaultdict(list)
    cells_by_table: Dict[str, List[TableCell]] = defaultdict(list)
    for region in regions:
        if region.sheet_ref in note_sheets and region.region_type != "title_block":
            regions_by_sheet[region.sheet_ref].append(region)
    for annotation in annotations:
        if annotation.sheet_ref in note_sheets:
            annotations_by_sheet[annotation.sheet_ref].append(annotation)
    for cell in cells:
        cells_by_table[cell.table_ref].append(cell)

    sections: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    relations: List[DocumentRelation] = []
    root_section_by_sheet: Dict[str, Dict[str, Any]] = {}
    explicit_sections_by_sheet: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for sheet in note_sheets.values():
        root_region = _root_note_region(
            sheet.drawing_number,
            regions_by_sheet.get(sheet.sheet_id, []),
            annotations_by_sheet.get(sheet.sheet_id, []),
        )
        if root_region is None:
            continue
        root_id = f"note-section:{revision_token}:{sheet.drawing_number}:root"
        root = {
            "schema_version": SCHEMA_VERSION,
            "object_type": "NoteSectionObservation",
            "observation_id": root_id,
            "status": "explicit_region",
            "document_context": {
                "drawing_number": sheet.drawing_number,
                "sheet_ref": sheet.sheet_id,
                "view_ref": root_region.view_ref,
                "region_ref": root_region.region_id,
            },
            "title_raw": root_region.name,
            "hierarchy": {
                "level": 0,
                "number_raw": None,
                "number_path": [],
                "parent_section_ref": None,
            },
            "bbox": list(root_region.bbox),
            "source_refs": list(root_region.source_refs),
            "uncertainty_status": "none_explicit_region",
        }
        sections.append(root)
        root_section_by_sheet[sheet.sheet_id] = root
        relations.append(
            _relation("has_note_section", sheet.sheet_id, root_id, root["source_refs"])
        )

        heading_annotations = [
            annotation
            for annotation in annotations_by_sheet.get(sheet.sheet_id, [])
            if _is_section_heading(annotation.text, sheet.drawing_number)
        ]
        for annotation in heading_annotations:
            numbering = _numbering(annotation.text)
            section_id = (
                f"note-section:{revision_token}:{sheet.drawing_number}:"
                f"{_digest(annotation.annotation_id)}"
            )
            section = {
                "schema_version": SCHEMA_VERSION,
                "object_type": "NoteSectionObservation",
                "observation_id": section_id,
                "status": "explicit_heading",
                "document_context": {
                    "drawing_number": sheet.drawing_number,
                    "sheet_ref": sheet.sheet_id,
                    "view_ref": annotation.view_ref,
                    "region_ref": annotation.region_ref,
                },
                "title_raw": annotation.text,
                "hierarchy": {
                    "level": numbering["level"] or 1,
                    "number_raw": numbering["number_raw"],
                    "number_path": numbering["number_path"],
                    "parent_section_ref": root_id,
                },
                "bbox": list(annotation.bbox),
                "source_annotation_refs": [annotation.annotation_id],
                "source_refs": list(annotation.source_refs),
                "uncertainty_status": "none_explicit_heading",
            }
            sections.append(section)
            explicit_sections_by_sheet[sheet.sheet_id].append(section)

    for sheet_id, sheet_sections in explicit_sections_by_sheet.items():
        root = root_section_by_sheet[sheet_id]
        for section in sheet_sections:
            parent = _numbered_parent(section, sheet_sections) or root
            section["hierarchy"]["parent_section_ref"] = parent["observation_id"]
            relations.append(
                _relation(
                    "contains_note_section",
                    parent["observation_id"],
                    section["observation_id"],
                    section["source_refs"],
                )
            )

    heading_ids = {
        annotation_ref
        for section in sections
        for annotation_ref in section.get("source_annotation_refs") or []
    }
    for sheet_id, sheet in note_sheets.items():
        root = root_section_by_sheet.get(sheet_id)
        if root is None:
            continue
        note_groups = _annotation_groups(
            annotations_by_sheet.get(sheet_id, []),
            heading_ids,
        )
        for group in note_groups:
            anchor = group[0]
            numbering = _numbering(anchor.text)
            text_fragments = [annotation.text for annotation in group]
            original_text = "\n".join(text_fragments)
            parent = _item_parent(
                anchor,
                numbering["number_path"],
                explicit_sections_by_sheet.get(sheet_id, []),
                root,
            )
            item_id = (
                f"note-item:{revision_token}:{sheet.drawing_number}:"
                f"{_digest('|'.join(item.annotation_id for item in group))}"
            )
            scope_raw = _explicit_scope(original_text)
            item = {
                "schema_version": SCHEMA_VERSION,
                "object_type": "NoteItemObservation",
                "observation_id": item_id,
                "status": "explicit_text",
                "section_ref": parent["observation_id"],
                "document_context": {
                    "drawing_number": sheet.drawing_number,
                    "sheet_ref": sheet.sheet_id,
                    "view_ref": anchor.view_ref,
                    "region_ref": anchor.region_ref,
                },
                "item_role": (
                    "numbered_note" if numbering["number_raw"] else "standalone_note"
                ),
                "original_text": original_text,
                "text_fragments": text_fragments,
                "hierarchy": {
                    "level": numbering["level"],
                    "number_raw": numbering["number_raw"],
                    "number_path": numbering["number_path"],
                    "parent_section_ref": parent["observation_id"],
                },
                "bbox": _bbox_union([annotation.bbox for annotation in group]),
                "applicability_scope_raw": scope_raw,
                "source_annotation_refs": [
                    annotation.annotation_id for annotation in group
                ],
                "source_refs": _unique_refs(
                    ref for annotation in group for ref in annotation.source_refs
                ),
                "uncertainty_status": (
                    "adjacent_text_assembled" if len(group) > 1 else "single_text_record"
                ),
            }
            items.append(item)
            relations.append(
                _relation(
                    "has_note_item",
                    parent["observation_id"],
                    item_id,
                    item["source_refs"],
                )
            )
            candidate = _rule_candidate(revision_token, item)
            candidates.append(candidate)
            relations.append(
                _relation(
                    "has_rule_candidate",
                    item_id,
                    candidate["rule_candidate_id"],
                    candidate["source_refs"],
                )
            )

    for table in tables:
        sheet = note_sheets.get(table.sheet_ref)
        if sheet is None or table.table_type == "drawing_directory":
            continue
        root = root_section_by_sheet.get(sheet.sheet_id)
        if root is None:
            continue
        table_section_id = (
            f"note-section:{revision_token}:{sheet.drawing_number}:table:"
            f"{_digest(table.table_id)}"
        )
        table_section = {
            "schema_version": SCHEMA_VERSION,
            "object_type": "NoteSectionObservation",
            "observation_id": table_section_id,
            "status": "explicit_table",
            "document_context": {
                "drawing_number": sheet.drawing_number,
                "sheet_ref": sheet.sheet_id,
                "view_ref": table.view_ref,
                "region_ref": table.region_ref,
                "table_ref": table.table_id,
            },
            "title_raw": table.title,
            "hierarchy": {
                "level": 1,
                "number_raw": None,
                "number_path": [],
                "parent_section_ref": root["observation_id"],
            },
            "bbox": list(table.bbox),
            "source_refs": list(table.source_refs),
            "uncertainty_status": (
                "candidate_table_structure"
                if table.structure_status != "structured"
                else "none_structured_table"
            ),
        }
        sections.append(table_section)
        relations.append(
            _relation(
                "contains_note_section",
                root["observation_id"],
                table_section_id,
                table_section["source_refs"],
            )
        )
        rows: Dict[int, List[TableCell]] = defaultdict(list)
        for cell in cells_by_table.get(table.table_id, []):
            if cell.text.strip():
                rows[cell.row_index].append(cell)
        for row_index, row_cells in sorted(rows.items()):
            ordered = sorted(row_cells, key=lambda cell: cell.column_index)
            original_text = " | ".join(cell.text for cell in ordered)
            numbering = _numbering(original_text)
            item_id = (
                f"note-item:{revision_token}:{sheet.drawing_number}:table:"
                f"{_digest(f'{table.table_id}|{row_index}')}"
            )
            item = {
                "schema_version": SCHEMA_VERSION,
                "object_type": "NoteItemObservation",
                "observation_id": item_id,
                "status": "explicit_table_row",
                "section_ref": table_section_id,
                "document_context": {
                    "drawing_number": sheet.drawing_number,
                    "sheet_ref": sheet.sheet_id,
                    "view_ref": table.view_ref,
                    "region_ref": table.region_ref,
                    "table_ref": table.table_id,
                    "row_index": row_index,
                },
                "item_role": "risk_list_row" if table.table_type == "risk_schedule" else "table_row",
                "original_text": original_text,
                "text_fragments": [cell.text for cell in ordered],
                "hierarchy": {
                    "level": numbering["level"],
                    "number_raw": numbering["number_raw"],
                    "number_path": numbering["number_path"],
                    "parent_section_ref": table_section_id,
                },
                "bbox": _bbox_union([cell.bbox for cell in ordered]),
                "applicability_scope_raw": _explicit_scope(original_text),
                "source_table_cell_refs": [cell.table_cell_id for cell in ordered],
                "source_refs": _unique_refs(
                    ref for cell in ordered for ref in cell.source_refs
                ),
                "uncertainty_status": (
                    "candidate_table_structure"
                    if table.structure_status != "structured"
                    else "structured_table_row"
                ),
            }
            items.append(item)
            relations.append(
                _relation(
                    "has_note_item",
                    table_section_id,
                    item_id,
                    item["source_refs"],
                )
            )
            candidate = _rule_candidate(revision_token, item)
            candidates.append(candidate)
            relations.append(
                _relation(
                    "has_rule_candidate",
                    item_id,
                    candidate["rule_candidate_id"],
                    candidate["source_refs"],
                )
            )

    return {
        "sections": sections,
        "items": items,
        "rule_candidates": candidates,
        "relations": relations,
    }


def _root_note_region(
    drawing_number: str,
    regions: Sequence[Region],
    annotations: Sequence[Annotation],
) -> Region | None:
    annotation_counts: Dict[str, int] = defaultdict(int)
    for annotation in annotations:
        annotation_counts[annotation.region_ref] += 1
    candidates = [
        region
        for region in regions
        if region.region_type in {"notes", "sheet_content", "risk_schedule"}
        and region.region_type != "drawing_directory"
    ]
    if re.fullmatch(r"^(?:结施)?N07$", str(drawing_number), re.IGNORECASE):
        risk = [region for region in candidates if region.region_type == "risk_schedule"]
        if risk:
            candidates = risk
    if not candidates:
        return None
    return max(candidates, key=lambda region: annotation_counts.get(region.region_id, 0))


def _is_section_heading(text: str, drawing_number: str) -> bool:
    compact = text.strip()
    if not compact or len(compact) > 100:
        return False
    if CHINESE_HEADING_RE.match(compact):
        return True
    if compact.endswith(("：", ":")) and len(compact) <= 80:
        return True
    return bool(
        drawing_number == "N07"
        and len(compact) <= 80
        and DECIMAL_HEADING_RE.match(compact)
    )


def _annotation_groups(
    annotations: Sequence[Annotation],
    heading_ids: set[str],
) -> List[List[Annotation]]:
    eligible = [
        annotation
        for annotation in annotations
        if annotation.annotation_id not in heading_ids
        and _is_note_text(annotation.text)
    ]
    numbered = [
        annotation
        for annotation in eligible
        if _numbering(annotation.text)["number_raw"]
        and len(CHINESE_RE.findall(annotation.text)) >= 2
    ]
    consumed: set[str] = set()
    groups: List[List[Annotation]] = []
    for anchor in sorted(numbered, key=_annotation_sort_key):
        if anchor.annotation_id in consumed:
            continue
        group = _adjacent_chain(anchor, eligible, consumed)
        groups.append(group)
    remaining = [
        annotation
        for annotation in eligible
        if annotation.annotation_id not in consumed
        and (
            len(annotation.text.strip()) >= 18
            or any(word in annotation.text for word in RULE_WORDS)
        )
    ]
    for anchor in sorted(remaining, key=_annotation_sort_key):
        if anchor.annotation_id in consumed:
            continue
        groups.append(_adjacent_chain(anchor, eligible, consumed))
    return groups


def _adjacent_chain(
    anchor: Annotation,
    eligible: Sequence[Annotation],
    consumed: set[str],
) -> List[Annotation]:
    group = [anchor]
    consumed.add(anchor.annotation_id)
    current = anchor
    for _ in range(7):
        candidates: List[Tuple[float, Annotation]] = []
        for candidate in eligible:
            if candidate.annotation_id in consumed or candidate.region_ref != current.region_ref:
                continue
            if _numbering(candidate.text)["number_raw"]:
                continue
            gap = float(current.bbox[1]) - float(candidate.bbox[3])
            x_gap = abs(float(current.bbox[0]) - float(candidate.bbox[0]))
            if -100.0 <= gap <= 650.0 and x_gap <= 3000.0:
                candidates.append((abs(gap) + x_gap * 0.05, candidate))
        if not candidates:
            break
        current = min(candidates, key=lambda value: value[0])[1]
        group.append(current)
        consumed.add(current.annotation_id)
    return group


def _numbered_parent(
    section: Mapping[str, Any],
    sections: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    path = section["hierarchy"]["number_path"]
    if not path:
        return None
    candidates = [
        candidate
        for candidate in sections
        if candidate["observation_id"] != section["observation_id"]
        and candidate["document_context"]["region_ref"]
        == section["document_context"]["region_ref"]
        and _is_prefix(candidate["hierarchy"]["number_path"], path)
    ]
    return max(candidates, key=lambda value: len(value["hierarchy"]["number_path"])) if candidates else None


def _item_parent(
    anchor: Annotation,
    number_path: Sequence[str],
    sections: Sequence[Mapping[str, Any]],
    root: Mapping[str, Any],
) -> Mapping[str, Any]:
    numbered = [
        section
        for section in sections
        if section["document_context"]["region_ref"] == anchor.region_ref
        and _is_prefix(section["hierarchy"]["number_path"], number_path)
    ]
    if numbered:
        return max(numbered, key=lambda value: len(value["hierarchy"]["number_path"]))
    spatial: List[Tuple[float, Mapping[str, Any]]] = []
    for section in sections:
        if section["document_context"]["region_ref"] != anchor.region_ref:
            continue
        bbox = section["bbox"]
        gap = float(bbox[1]) - float(anchor.bbox[3])
        x_gap = abs(float(bbox[0]) - float(anchor.bbox[0]))
        if gap >= -100.0 and x_gap <= 8000.0:
            spatial.append((abs(gap) + x_gap * 0.02, section))
    return min(spatial, key=lambda value: value[0])[1] if spatial else root


def _rule_candidate(revision_token: str, item: Mapping[str, Any]) -> Dict[str, Any]:
    text = str(item["original_text"])
    types = _candidate_rule_types(text, item["item_role"])
    scope_raw = item.get("applicability_scope_raw")
    if len(types) > 1:
        uncertainty = "multiple_candidate_rule_types"
    elif scope_raw is None:
        uncertainty = "applicability_not_stated"
    else:
        uncertainty = "candidate_semantics_not_adopted"
    candidate_id = (
        f"specification-rule-candidate:{revision_token}:"
        f"{_digest(item['observation_id'])}"
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "SpecificationRuleCandidate",
        "rule_candidate_id": candidate_id,
        "note_item_ref": item["observation_id"],
        "document_context": dict(item["document_context"]),
        "original_text": text,
        "hierarchy": dict(item["hierarchy"]),
        "applicability_scope_raw": scope_raw,
        "primary_candidate_rule_type": types[0],
        "candidate_rule_types": types,
        "status": "unresolved_candidate",
        "uncertainty_status": uncertainty,
        "source_refs": list(item["source_refs"]),
        "derivation": {
            "method": "explicit_note_text_keyword_classification",
            "creates_final_assertion": False,
        },
    }


def _candidate_rule_types(text: str, item_role: str) -> List[str]:
    rules = [
        ("risk_threshold", ("危大工程", "群死群伤", "开挖深度", "施工总载荷", "起吊重量")),
        ("reinforcement_requirement", ("钢筋", "纵筋", "箍筋", "配筋", "锚固", "搭接")),
        ("material_requirement", ("混凝土", "砼", "砂浆", "砌体", "骨料", "外加剂", "水泥")),
        ("construction_requirement", ("施工", "浇筑", "养护", "开挖", "回填", "模板", "支撑")),
        ("geometry_requirement", ("厚度", "尺寸", "截面", "间距", "跨度", "高度", "直径")),
        ("reference_requirement", ("详见", "图集", "规范", "GB", "JGJ")),
        ("performance_requirement", ("抗震", "耐久", "承载力", "强度", "膨胀率")),
        ("coordination_requirement", ("专业", "设备", "预留", "孔洞", "安装")),
        ("scope_definition", ("本工程", "本子项", "适用于", "用于", "部位")),
    ]
    result = [name for name, words in rules if any(word in text for word in words)]
    if item_role == "risk_list_row" and "risk_threshold" not in result:
        result.insert(0, "risk_list_requirement")
    if item_role == "table_row" and not result:
        result.append("table_definition_candidate")
    return result or ["general_specification_candidate"]


def _explicit_scope(text: str) -> List[str] | None:
    patterns = (
        r"本工程[^。；;\n]{0,100}",
        r"本子项[^。；;\n]{0,100}",
        r"当[^，,。；;\n]{1,100}时",
        r"用于[^，,。；;\n]{1,100}",
        r"适用于[^，,。；;\n]{1,100}",
        r"除[^，,。；;\n]{1,100}外",
    )
    values: List[str] = []
    for pattern in patterns:
        values.extend(match.group(0) for match in re.finditer(pattern, text))
    return list(dict.fromkeys(values)) or None


def _numbering(text: str) -> Dict[str, Any]:
    compact = text.strip()
    chinese = CHINESE_HEADING_RE.match(compact)
    if chinese:
        return {
            "number_raw": chinese.group(1),
            "number_path": [chinese.group(1)],
            "level": 1,
            "tail": chinese.group(2),
        }
    listed = LIST_ITEM_RE.match(compact)
    if listed:
        return {
            "number_raw": listed.group(1),
            "number_path": [listed.group(1)],
            "level": 1,
            "tail": listed.group(2),
        }
    numbered = HIERARCHICAL_NUMBERED_RE.match(compact)
    if numbered:
        path = numbered.group(1).split(".")
        return {
            "number_raw": numbered.group(1),
            "number_path": path,
            "level": len(path),
            "tail": numbered.group(2),
        }
    numbered = SINGLE_NUMBERED_RE.match(compact)
    if numbered:
        return {
            "number_raw": numbered.group(1),
            "number_path": [numbered.group(1)],
            "level": 1,
            "tail": numbered.group(2),
        }
    return {"number_raw": None, "number_path": [], "level": 0, "tail": compact}


def _is_note_text(text: str) -> bool:
    compact = text.strip()
    return len(compact) >= 4 and len(CHINESE_RE.findall(compact)) >= 2


def _is_prefix(prefix: Sequence[str], value: Sequence[str]) -> bool:
    return bool(prefix) and len(prefix) < len(value) and list(prefix) == list(value[: len(prefix)])


def _annotation_sort_key(annotation: Annotation) -> Tuple[str, float, float]:
    return (
        annotation.region_ref,
        -float(annotation.bbox[3]),
        float(annotation.bbox[0]),
    )


def _bbox_union(values: Sequence[Sequence[float]]) -> List[float]:
    return [
        min(value[0] for value in values),
        min(value[1] for value in values),
        max(value[2] for value in values),
        max(value[3] for value in values),
    ]


def _relation(
    relation_type: str,
    source_ref: str,
    target_ref: str,
    evidence_refs: Iterable[Mapping[str, Any]],
) -> DocumentRelation:
    return DocumentRelation(
        relation_id="document-relation:" + _digest(
            f"{relation_type}|{source_ref}|{target_ref}"
        ),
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


def _digest(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:20]
