"""Structure-aware construction-plan claim extraction.

``plan.extractors`` remains the narrow parameter harvester used by the current
Plan-Check feature.  This module wraps those values in the same object/scope/
operator/source contract used by drawing extractors and also retains
source-anchored normative statements that are not simple numeric parameters.

OCR is intentionally an input, not an implicit model call.  A DOCX/PDF image
pipeline can pass reconstructed cells through :class:`ImageCellClaimSource`;
the resulting claim keeps the page, image index, and cell box.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.structure.extractors.contracts import (
    make_candidate,
    make_scope,
    make_source,
    make_subject,
)

from .chapter_tree import ParsedPlan, PlanParagraph
from .extractors import extract_plan_params


EXTRACTOR_ID = "plan_structure_claims"

_OBJECT_TERMS: tuple[tuple[str, str], ...] = (
    ("剪力墙", "shear_wall"),
    ("框架柱", "frame_column"),
    ("构造柱", "construction_column"),
    ("柱", "column"),
    ("框架梁", "frame_beam"),
    ("连梁", "coupling_beam"),
    ("梁", "beam"),
    ("筏板", "raft_foundation"),
    ("独立基础", "isolated_foundation"),
    ("联合基础", "combined_foundation"),
    ("基础", "foundation"),
    ("楼板", "slab"),
    ("板", "slab"),
    ("楼梯", "stair"),
    ("洞口", "opening"),
    ("后浇带", "postcast_strip"),
    ("施工缝", "construction_joint"),
    ("预埋件", "embedded_item"),
    ("钢筋", "reinforcing_steel"),
    ("混凝土", "concrete"),
)

_PARAM_PROPERTY = {
    "member_mark": "identity.mark",
    "concrete_grade": "material.concrete.grade",
    "section_mm": "geometry.section",
    "slab_thickness": "geometry.thickness",
    "stirrup": "reinforcement.stirrup",
    "bar_grade": "reinforcement.grade",
    "top_elevation": "geometry.top_elevation",
    "span": "geometry.span",
    "axis_ref": "scope.axis",
    "storey_height": "vertical.storey_height",
    "formwork_height": "temporary.formwork_height",
    "prop_spacing": "temporary.prop_spacing",
    "prop_step": "temporary.prop_step",
    "design_load": "load.design",
    "monitor_threshold": "monitor.threshold",
}

_PROPERTY_TERMS: tuple[tuple[str, str], ...] = (
    ("保护层", "durability.concrete_cover"),
    ("抗渗", "durability.impermeability_grade"),
    ("连接", "reinforcement.connection.method"),
    ("焊", "reinforcement.connection.method"),
    ("锚固", "reinforcement.anchorage"),
    ("搭接", "reinforcement.lap"),
    ("接头", "reinforcement.joint"),
    ("加密区", "reinforcement.dense_zone"),
    ("带E", "reinforcement.seismic_grade_scope"),
    ("强度等级", "material.strength_grade"),
    ("抗震等级", "seismic.grade"),
    ("后浇带", "construction.postcast_strip"),
    ("施工缝", "construction.joint"),
    ("养护", "construction.curing"),
)

_ENGINEERING_TERMS = tuple(term for term, _ in _OBJECT_TERMS + _PROPERTY_TERMS)
_LEVEL_RE = re.compile(r"(?:标高)?\s*([-−]?\d+(?:\.\d+)?)\s*(?:m|米)?")
_LEVEL_RANGE_RE = re.compile(
    r"(?P<start>基础顶面|[-−]?\d+(?:\.\d+)?)\s*(?:m)?\s*"
    r"(?:至|到|～|~|—|-)\s*(?:标高)?\s*(?P<end>[-−]?\d+(?:\.\d+)?)\s*(?:m)?"
)
_AXIS_RE = re.compile(r"([A-Za-z0-9]+)\s*[-–—至]\s*([A-Za-z0-9]+)\s*轴")
_CONCRETE_GRADE_RE = re.compile(r"(?<![A-Za-z0-9])C(15|20|25|30|35|40|45|50|55|60)(?!\d)", re.IGNORECASE)
_IMPERMEABILITY_RE = re.compile(r"(?<![A-Za-z0-9])P(4|6|8|10|12)(?!\d)", re.IGNORECASE)
_COVER_RE = re.compile(r"保护层(?:厚度)?\s*(?:为|取)?\s*(\d{1,3})\s*mm", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ImageCellClaimSource:
    text: str
    page_number: int
    image_index: int
    cell_bbox: tuple[float, float, float, float]
    officecli_path: str
    row_index: int | None = None
    column_index: int | None = None


def _source_ref(entry_id: str, token: str) -> str:
    digest = hashlib.sha256(f"{entry_id}:{token}".encode("utf-8")).hexdigest()[:24]
    return f"plan-source:{digest}"


def _operator_modality(text: str) -> tuple[str, str]:
    raw = str(text or "")
    if "不得" in raw or "严禁" in raw or "禁止" in raw:
        return "prohibited", "prohibited"
    if "仅" in raw or "只限" in raw or "仅限" in raw:
        return "only", "required"
    if "不小于" in raw or "不得小于" in raw or "≥" in raw:
        return "min", "required"
    if "不大于" in raw or "不得大于" in raw or "≤" in raw:
        return "max", "required"
    if "除" in raw and "外" in raw:
        return "except", "required"
    if "必须" in raw or "应" in raw or "需" in raw:
        return "required", "required"
    if "宜" in raw or "建议" in raw:
        return "in", "recommended"
    if "可" in raw or "允许" in raw:
        return "in", "permitted"
    if "优先" in raw:
        return "in", "preferred"
    if "参见" in raw or "按" in raw:
        return "reference", "referenced"
    return "eq", "observed"


def _subject_from_text(text: str, member_mark: str | None = None) -> dict[str, Any]:
    if member_mark:
        family = re.match(r"[A-Za-z]+", member_mark)
        prefix = family.group(0).upper() if family else ""
        object_class = {
            "KZ": "column",
            "GZ": "column",
            "KL": "beam",
            "WKL": "beam",
            "LL": "beam",
            "L": "beam",
            "LB": "slab",
            "WB": "slab",
            "ATB": "stair_slab",
        }.get(prefix, "structural_member")
        return make_subject(object_class, object_mark=member_mark)
    for token, object_class in _OBJECT_TERMS:
        if token in text:
            return make_subject(object_class)
    return make_subject("structure_scope")


def _property_from_text(text: str) -> str:
    for token, property_name in _PROPERTY_TERMS:
        if token in text:
            return property_name
    return "rule.raw"


def _scope_from_text(text: str) -> dict[str, Any]:
    project_zone = next(
        (token for token in ("地下室", "水池", "厂廊", "主楼", "屋面", "楼梯间", "电梯井") if token in text),
        None,
    )
    storey = next(
        (token for token in ("地下一层", "首层", "一层", "二层", "三层", "四层", "五层", "六层", "屋面") if token in text),
        None,
    )
    range_match = _LEVEL_RANGE_RE.search(text)
    elevation: dict[str, Any] | None = None
    if range_match:
        start_raw = range_match.group("start").replace("−", "-")
        end_raw = range_match.group("end").replace("−", "-")
        elevation = {
            "start": None if start_raw == "基础顶面" else float(start_raw),
            "start_label": start_raw if start_raw == "基础顶面" else None,
            "end": float(end_raw),
            "unit": "m",
            "start_inclusive": "不含" not in text,
            "end_inclusive": "不含" not in text,
        }
    elif "标高" in text:
        match = _LEVEL_RE.search(text)
        if match:
            elevation = {"value": float(match.group(1).replace("−", "-")), "unit": "m"}
    axes: list[str] = []
    for match in _AXIS_RE.finditer(text):
        axes.extend((match.group(1).upper(), match.group(2).upper()))
    return make_scope(
        project_zone=project_zone,
        storey=storey,
        elevation=elevation,
        axis_refs=axes,
    )


def _paragraph_source(entry_id: str, paragraph: PlanParagraph) -> dict[str, Any]:
    ref = _source_ref(entry_id, paragraph.paragraph_id)
    return make_source(
        source_refs=[ref],
        locator={
            "kind": "docx_text",
            "paragraph_id": paragraph.paragraph_id,
            "section_path": paragraph.section_path,
            "char_start": paragraph.char_start,
            "char_end": paragraph.char_end,
            "source": paragraph.source,
        },
    )


def extract_structure_plan_claims(
    plan: ParsedPlan,
    *,
    entry_id: str,
    image_cells: Sequence[ImageCellClaimSource] = (),
) -> list[dict[str, Any]]:
    """Extract source-anchored structured claims without making model calls."""

    params, _warnings = extract_plan_params(plan)
    paragraphs = {item.paragraph_id: item for item in plan.paragraphs}
    claims: list[dict[str, Any]] = []
    claimed_paragraphs: set[str] = set()
    for item in params:
        paragraph_id = str(item.get("paragraph_id") or "")
        paragraph = paragraphs.get(paragraph_id)
        if paragraph is None:
            continue
        text = paragraph.text
        member_mark = str(item.get("member_id_norm") or "") or None
        operator, modality = _operator_modality(text)
        param_type = str(item.get("param_type") or "")
        claims.append(make_candidate(
            EXTRACTOR_ID,
            record_kind="claim",
            subject=_subject_from_text(text, member_mark),
            property_name=_PARAM_PROPERTY.get(param_type, f"parameter.{param_type}"),
            operator=operator,
            value=item.get("value_norm"),
            unit=item.get("unit"),
            scope=_scope_from_text(text),
            conditions=[],
            modality=modality,
            raw_text=str(item.get("quote") or text),
            source=_paragraph_source(entry_id, paragraph),
            confidence=float(item.get("confidence") or 0.0),
            unresolved=[] if member_mark else ["subject_binding"],
        ))
        claimed_paragraphs.add(paragraph_id)

    existing_by_paragraph = {
        (
            str((item.get("source") or {}).get("locator", {}).get("paragraph_id") or ""),
            str(item.get("property") or ""),
        )
        for item in claims
    }
    for paragraph in plan.paragraphs:
        scalar_hits: list[tuple[str, Any, str | None, float]] = []
        scalar_hits.extend(
            ("material.concrete.grade", match.group(0).upper(), None, 0.95)
            for match in _CONCRETE_GRADE_RE.finditer(paragraph.text)
        )
        scalar_hits.extend(
            ("durability.impermeability_grade", match.group(0).upper(), None, 0.95)
            for match in _IMPERMEABILITY_RE.finditer(paragraph.text)
        )
        scalar_hits.extend(
            ("durability.concrete_cover", int(match.group(1)), "mm", 0.90)
            for match in _COVER_RE.finditer(paragraph.text)
        )
        for property_name, value, unit, confidence in scalar_hits:
            if (paragraph.paragraph_id, property_name) in existing_by_paragraph:
                continue
            operator, modality = _operator_modality(paragraph.text)
            claims.append(make_candidate(
                EXTRACTOR_ID,
                record_kind="claim",
                subject=_subject_from_text(paragraph.text),
                property_name=property_name,
                operator=operator,
                value=value,
                unit=unit,
                scope=_scope_from_text(paragraph.text),
                conditions=[],
                modality=modality,
                raw_text=paragraph.text,
                source=_paragraph_source(entry_id, paragraph),
                confidence=confidence,
                unresolved=["subject_binding"] if not any(token in paragraph.text for token, _ in _OBJECT_TERMS) else [],
            ))
            existing_by_paragraph.add((paragraph.paragraph_id, property_name))

    for paragraph in plan.paragraphs:
        text = paragraph.text
        if paragraph.paragraph_id in claimed_paragraphs:
            continue
        if not any(token in text for token in _ENGINEERING_TERMS):
            continue
        operator, modality = _operator_modality(text)
        if modality == "observed" and operator == "eq":
            continue
        claims.append(make_candidate(
            EXTRACTOR_ID,
            record_kind="claim",
            subject=_subject_from_text(text),
            property_name=_property_from_text(text),
            operator=operator,
            value={"text": text},
            unit=None,
            scope=_scope_from_text(text),
            conditions=[],
            modality=modality,
            raw_text=text,
            source=_paragraph_source(entry_id, paragraph),
            confidence=0.75,
            unresolved=["normalized_value"],
        ))

    for cell in image_cells:
        text = str(cell.text or "").strip()
        if not text:
            continue
        operator, modality = _operator_modality(text)
        source_ref = _source_ref(
            entry_id,
            f"image:{cell.page_number}:{cell.image_index}:{cell.row_index}:{cell.column_index}:{cell.cell_bbox}",
        )
        claims.append(make_candidate(
            EXTRACTOR_ID,
            record_kind="claim",
            subject=_subject_from_text(text),
            property_name=_property_from_text(text),
            operator=operator,
            value={"text": text},
            unit=None,
            scope=_scope_from_text(text),
            conditions=[],
            modality=modality,
            raw_text=text,
            source=make_source(
                source_refs=[source_ref],
                bbox=cell.cell_bbox,
                locator={
                    "kind": "docx_image_cell",
                    "officecli_path": cell.officecli_path,
                    "page_number": cell.page_number,
                    "image_index": cell.image_index,
                    "row_index": cell.row_index,
                    "column_index": cell.column_index,
                    "cell_bbox": list(cell.cell_bbox),
                },
            ),
            confidence=0.70,
            unresolved=["ocr_confirmation", "normalized_value"],
        ))
    return _dedupe_claims(claims)


def _dedupe_claims(claims: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for item in claims:
        found.setdefault(str(item.get("candidate_id") or ""), dict(item))
    return list(found.values())


def find_internal_claim_conflicts(
    claims: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return exact same-scope claims whose structured values disagree."""

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for claim in claims:
        key_payload = {
            "subject": claim.get("subject"),
            "property": claim.get("property"),
            "scope": claim.get("scope"),
        }
        key = json.dumps(key_payload, ensure_ascii=False, sort_keys=True, default=str)
        groups.setdefault(key, []).append(claim)
    conflicts: list[dict[str, Any]] = []
    for key, rows in groups.items():
        values = {
            json.dumps(
                {"operator": row.get("operator"), "value": row.get("value")},
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
            for row in rows
        }
        if len(rows) < 2 or len(values) < 2:
            continue
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        conflicts.append({
            "finding_id": f"plan-internal-conflict:{digest}",
            "classification": "scheme_internal_conflict",
            "claim_ids": [str(row.get("candidate_id") or "") for row in rows],
            "subject": rows[0].get("subject"),
            "property": rows[0].get("property"),
            "scope": rows[0].get("scope"),
            "values": [
                {"operator": row.get("operator"), "value": row.get("value"), "source": row.get("source")}
                for row in rows
            ],
            "needs_model_review": True,
        })
    return conflicts


__all__ = [
    "EXTRACTOR_ID",
    "ImageCellClaimSource",
    "extract_structure_plan_claims",
    "find_internal_claim_conflicts",
]
