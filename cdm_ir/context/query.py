"""Deterministic retrieval and optional fixed-provider answering over L8 cards."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.llm import LLMProvider, LLMProviderError

from .access import ContextAccess
from .models import ContextPack, QueryPlan


DRAWING_NUMBER_RE = re.compile(r"(?<![A-Z0-9])([A-Z]\d{2})(?![A-Z0-9])", re.IGNORECASE)
MEMBER_MARK_RE = re.compile(
    r"(?<![A-Z0-9])((?:KZ|XZ|GZ|AZ|Z)\d+[A-Z]?)(?![A-Z0-9])",
    re.IGNORECASE,
)
PILE_MARK_RE = re.compile(
    r"(?<![A-Z0-9])((?:ZH|PHC|PRC|PC|P)[A-Z0-9-]*\d[A-Z0-9-]*)(?![A-Z0-9])",
    re.IGNORECASE,
)
PILE_CAP_MARK_RE = re.compile(
    r"(?<![A-Z0-9])((?:CT)[A-Z0-9-]+)(?![A-Z0-9])",
    re.IGNORECASE,
)


def compile_context_pack(
    question: str,
    context_dir: str | Path,
    *,
    max_cards: int = 16,
    max_evidence: int = 32,
) -> dict[str, Any]:
    """Select only cards and evidence required for one project question."""

    root = Path(context_dir).expanduser().resolve()
    cards = list(_read_jsonl(root / "cards.jsonl"))
    terms = list(_read_jsonl(root / "card_terms.jsonl"))
    evidence = {
        str(item.get("evidence_id") or ""): item
        for item in _read_jsonl(root / "evidence_cards.jsonl")
        if item.get("evidence_id")
    }
    selected, query_type, filters = _select_cards(question, cards, terms, max_cards)
    selected_refs = tuple(str(item["card_id"]) for item in selected)
    plan_id = "query-plan:" + _digest(question + "|" + "|".join(selected_refs))
    plan = QueryPlan(
        query_plan_id=plan_id,
        question=question,
        query_type=query_type,
        filters=filters,
        selected_card_refs=selected_refs,
        include_evidence=True,
        max_evidence=max_evidence,
    ).to_record()
    evidence_refs = _strings(
        ref for card in selected for ref in card.get("evidence_refs") or []
    )
    selected_evidence = tuple(
        evidence[reference]
        for reference in evidence_refs[:max_evidence]
        if reference in evidence
    )
    information_status = "available" if selected else "insufficient_information"
    pack = ContextPack(
        context_pack_id="context-pack:" + _digest(plan_id),
        question=question,
        query_plan=plan,
        cards=tuple(selected),
        evidence=selected_evidence,
        omitted={
            "cards": max(0, len(cards) - len(selected)),
            "selected_evidence_over_limit": max(0, len(evidence_refs) - len(selected_evidence)),
        },
        information_status=information_status,
    )
    return pack.to_record()


def answer_question(
    question: str,
    context_dir: str | Path,
    *,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Return a cited structured answer; LLM use is bounded by one ContextPack."""

    pack = compile_context_pack(question, context_dir)
    if use_llm and pack["cards"]:
        prompt = _answer_prompt(pack)
        try:
            response = LLMProvider().complete(prompt, output_schema=_answer_schema())
            if isinstance(response.data, Mapping):
                return {
                    "schema_version": "0.1.0",
                    "object_type": "ProjectAnswer",
                    "question": question,
                    "answer_origin": "fixed_llm_provider",
                    "context_pack_ref": pack["context_pack_id"],
                    **dict(response.data),
                }
        except LLMProviderError:
            pass
    return _deterministic_answer(
        question,
        pack,
        access=ContextAccess(context_dir),
    )


def _select_cards(
    question: str,
    cards: Sequence[Mapping[str, Any]],
    term_records: Sequence[Mapping[str, Any]],
    limit: int,
) -> tuple[list[Mapping[str, Any]], str, dict[str, Any]]:
    normalized = question.upper()
    project_cards = [item for item in cards if item.get("object_type") == "ProjectCard"]
    sheet_cards = [item for item in cards if item.get("object_type") == "SheetCard"]
    region_cards = [item for item in cards if item.get("object_type") == "RegionCard"]
    table_cards = [item for item in cards if item.get("object_type") == "TableCard"]
    column_cards = [item for item in cards if item.get("object_type") == "ColumnObjectCard"]
    pile_cards = [item for item in cards if item.get("object_type") == "PileObjectCard"]
    pile_cap_cards = [
        item for item in cards if item.get("object_type") == "PileCapObjectCard"
    ]
    wall_cards = [item for item in cards if item.get("object_type") == "WallObjectCard"]
    door_cards = [item for item in cards if item.get("object_type") == "DoorObjectCard"]
    window_cards = [item for item in cards if item.get("object_type") == "WindowObjectCard"]
    drawing_match = DRAWING_NUMBER_RE.search(normalized)
    drawing_number = drawing_match.group(1).upper() if drawing_match else None
    mark_match = MEMBER_MARK_RE.search(normalized)
    pile_match = PILE_MARK_RE.search(normalized)
    pile_cap_match = PILE_CAP_MARK_RE.search(normalized)
    missing_query = any(value in question for value in ("不完整", "未解析", "缺少", "缺失"))
    conflict_query = "冲突" in question
    evidence_query = "证据" in question or "来源" in question

    if "多少张" in question or ("图纸" in question and "数量" in question):
        return project_cards[:1], "drawing_count", {}
    if "多少根桩" in question or ("桩" in question and "数量" in question):
        selected = _cards_for_drawing(pile_cards, drawing_number)
        return selected[:limit], "pile_count", {"drawing_number": drawing_number}
    if "多少个承台" in question or ("承台" in question and "数量" in question):
        selected = _cards_for_drawing(pile_cap_cards, drawing_number)
        return selected[:limit], "pile_cap_count", {"drawing_number": drawing_number}
    if "多少道墙" in question or ("墙" in question and "数量" in question and "门" not in question):
        selected = _cards_for_drawing(wall_cards, drawing_number)
        return selected[:limit], "wall_count", {"drawing_number": drawing_number}
    if "多少樘门" in question or ("门" in question and "数量" in question and "窗" not in question):
        selected = _cards_for_drawing(door_cards, drawing_number)
        return selected[:limit], "door_count", {"drawing_number": drawing_number}
    if "多少樘窗" in question or ("窗" in question and "数量" in question):
        selected = _cards_for_drawing(window_cards, drawing_number)
        return selected[:limit], "window_count", {"drawing_number": drawing_number}
    if "缺少宿主" in question or "未绑" in question:
        selected = [
            item
            for item in (*door_cards, *window_cards)
            if not (item.get("facts") or {}).get("related_object_refs")
            or (item.get("facts") or {}).get("completeness_status") == "partial"
        ]
        return selected[:limit], "openings_missing_host", {}
    if "柱平面图" in question or ("柱" in question and "哪些图纸" in question):
        selected = [
            item
            for item in sheet_cards
            if "柱" in str((item.get("facts") or {}).get("title") or "")
            or (item.get("facts") or {}).get("sheet_category") == "structural_plan"
            and "柱" in str(item.get("summary") or "")
        ]
        return selected[:limit], "column_plan_sheets", {}
    if mark_match:
        mark = mark_match.group(1).upper()
        selected = [
            item
            for item in column_cards
            if mark in {
                str(value).upper() for value in (item.get("facts") or {}).get("member_marks") or []
            }
        ]
        return selected[:limit], "column_by_member_mark", {"member_mark": mark}

    if pile_cap_match:
        identifier = pile_cap_match.group(1).upper()
        selected = _foundation_identifier_cards(pile_cap_cards, identifier)
        selected = _status_cards(
            selected,
            missing=missing_query,
            conflict=conflict_query,
        )
        query_type = _family_query_type(
            "pile_cap",
            missing=missing_query,
            conflict=conflict_query,
            evidence=evidence_query,
        )
        return selected[:limit], query_type, {"identifier": identifier}
    if pile_match:
        identifier = pile_match.group(1).upper()
        selected = _foundation_identifier_cards(pile_cards, identifier)
        selected = _status_cards(
            selected,
            missing=missing_query,
            conflict=conflict_query,
        )
        query_type = _family_query_type(
            "pile",
            missing=missing_query,
            conflict=conflict_query,
            evidence=evidence_query,
        )
        return selected[:limit], query_type, {"identifier": identifier}

    table_query = any(
        value in question for value in ("表格", "表中", "哪些表", "柱表", "桩表", "构件表")
    )
    if table_query:
        selected = _cards_for_drawing(table_cards, drawing_number)
        selected = _search_cards(question, selected, term_records, limit) or selected[:limit]
        query_type = "table_evidence" if evidence_query else "table_search"
        return selected, query_type, {"drawing_number": drawing_number}

    region_query = any(
        value in question for value in ("区域", "图签", "说明区", "设计说明", "规则", "规范条款")
    )
    if region_query:
        selected = _cards_for_drawing(region_cards, drawing_number)
        if "图签" in question:
            selected = [
                item
                for item in selected
                if (item.get("facts") or {}).get("region_type") == "title_block"
            ]
        elif any(value in question for value in ("说明", "规则", "规范条款")):
            selected = [item for item in selected if _is_semantic_region(item)]
        selected = _search_cards(question, selected, term_records, limit) or selected[:limit]
        query_type = "region_evidence" if evidence_query else "region_search"
        return selected, query_type, {"drawing_number": drawing_number}

    if "承台" in question:
        selected = _cards_for_drawing(pile_cap_cards, drawing_number)
        selected = _status_cards(
            selected,
            missing=missing_query,
            conflict=conflict_query,
        )
        searched = _search_cards(question, selected, term_records, limit)
        query_type = _family_query_type(
            "pile_cap",
            missing=missing_query,
            conflict=conflict_query,
            evidence=evidence_query,
        )
        return searched or selected[:limit], query_type, {"drawing_number": drawing_number}

    if "桩" in question:
        selected = _cards_for_drawing(pile_cards, drawing_number)
        selected = _status_cards(
            selected,
            missing=missing_query,
            conflict=conflict_query,
        )
        searched = _search_cards(question, selected, term_records, limit)
        query_type = _family_query_type(
            "pile",
            missing=missing_query,
            conflict=conflict_query,
            evidence=evidence_query,
        )
        return searched or selected[:limit], query_type, {"drawing_number": drawing_number}

    if missing_query:
        selected = [
            item
            for item in column_cards
            if item.get("information_status") not in {"complete", "resolved"}
        ]
        return selected[:limit], "incomplete_columns", {}
    if conflict_query:
        selected = [
            item
            for item in column_cards
            if (item.get("facts") or {}).get("conflict_refs")
        ]
        return selected[:limit], "conflicting_columns", {}
    if drawing_number:
        selected = [
            item
            for item in sheet_cards
            if str((item.get("facts") or {}).get("drawing_number") or "").upper()
            == drawing_number
        ]
        return selected[:limit], "sheet_lookup", {"drawing_number": drawing_number}
    if "楼层" in question or "标高" in question:
        if "多少根" in question:
            selected = _search_cards(question, column_cards, term_records, limit)
            return selected, "column_count_by_level", {"level_text": question}
        return project_cards[:1], "building_levels", {}

    selected = _search_cards(question, cards, term_records, limit)
    if not selected:
        selected = project_cards[:1]
    return selected, "semantic_card_search", {}


def _foundation_identifier_cards(
    cards: Sequence[Mapping[str, Any]], identifier: str
) -> list[Mapping[str, Any]]:
    requested = identifier.upper()
    return [
        item
        for item in cards
        if requested
        in {
            str(value).upper()
            for value in [
                *((item.get("facts") or {}).get("member_marks") or []),
                *((item.get("facts") or {}).get("designations") or []),
            ]
        }
    ]


def _family_query_type(
    family: str,
    *,
    missing: bool,
    conflict: bool,
    evidence: bool,
) -> str:
    if missing:
        return "incomplete_" + ("piles" if family == "pile" else "pile_caps")
    if conflict:
        return "conflicting_" + ("piles" if family == "pile" else "pile_caps")
    if evidence:
        return family + "_evidence"
    return family + "_search"


def _cards_for_drawing(
    cards: Sequence[Mapping[str, Any]], drawing_number: str | None
) -> list[Mapping[str, Any]]:
    if not drawing_number:
        return list(cards)
    requested = drawing_number.upper()
    selected = []
    for item in cards:
        facts = item.get("facts") or {}
        drawing_numbers = {str(facts.get("drawing_number") or "").upper()}
        drawing_numbers.update(
            str(sheet.get("drawing_number") or "").upper()
            for sheet in facts.get("source_sheets") or []
            if isinstance(sheet, Mapping)
        )
        if requested in drawing_numbers:
            selected.append(item)
    return selected


def _is_semantic_region(card: Mapping[str, Any]) -> bool:
    facts = card.get("facts") or {}
    if facts.get("region_type") == "notes":
        return True
    counts = facts.get("contained_object_counts") or {}
    return any(
        int(counts.get(object_type) or 0) > 0
        for object_type in (
            "NoteSectionObservation",
            "NoteItemObservation",
            "SpecificationRuleCandidate",
        )
    )


def _status_cards(
    cards: Sequence[Mapping[str, Any]],
    *,
    missing: bool,
    conflict: bool,
) -> list[Mapping[str, Any]]:
    selected = list(cards)
    if missing:
        selected = [
            item
            for item in selected
            if (item.get("facts") or {}).get("missing_parameters")
            or item.get("information_status")
            not in {"complete", "resolved", "described"}
        ]
    if conflict:
        selected = [
            item
            for item in selected
            if (item.get("facts") or {}).get("conflict_refs")
        ]
    return selected


def _search_cards(
    question: str,
    cards: Sequence[Mapping[str, Any]],
    term_records: Sequence[Mapping[str, Any]],
    limit: int,
) -> list[Mapping[str, Any]]:
    allowed = {str(item.get("card_id") or "") for item in cards}
    query_terms = {
        token.lower()
        for token in re.findall(r"[A-Za-z]+\d*|\d+(?:\.\d+)?|[\u4e00-\u9fff]{2,}", question)
        if len(token) >= 2
    }
    scores: list[tuple[int, str]] = []
    for item in term_records:
        card_ref = str(item.get("card_ref") or "")
        if card_ref not in allowed:
            continue
        score = len(query_terms.intersection(set(item.get("terms") or [])))
        if score:
            scores.append((score, card_ref))
    scores.sort(key=lambda value: (-value[0], value[1]))
    by_id = {str(item["card_id"]): item for item in cards}
    return [by_id[card_ref] for _, card_ref in scores[:limit]]


def _deterministic_answer(
    question: str,
    pack: Mapping[str, Any],
    *,
    access: ContextAccess | None = None,
) -> dict[str, Any]:
    cards = list(pack.get("cards") or [])
    query_type = (pack.get("query_plan") or {}).get("query_type")
    cited_cards = [str(item.get("card_id")) for item in cards if item.get("card_id")]
    cited_evidence = _strings(
        ref for item in cards for ref in item.get("evidence_refs") or []
    )
    status = "answered" if cards else "insufficient_information"
    if query_type == "drawing_count" and cards:
        count = (cards[0].get("facts") or {}).get("drawing_count")
        answer = f"项目中共识别出{count}张结构图。"
    elif query_type in {"pile_count", "pile_cap_count"}:
        label = "桩" if query_type == "pile_count" else "承台"
        unit = "根" if query_type == "pile_count" else "个"
        filters = (pack.get("query_plan") or {}).get("filters") or {}
        drawing_number = filters.get("drawing_number")
        count = len(cards)
        if access is not None:
            if query_type == "pile_count":
                result = access.list_pile_cards(
                    drawing_number=drawing_number,
                    limit=0,
                )
            else:
                result = access.list_pile_cap_cards(
                    drawing_number=drawing_number,
                    limit=0,
                )
            count = int(result.get("total") or 0)
        if count:
            scope = f"图纸{drawing_number}中" if drawing_number else "项目中"
            answer = f"{scope}共有{count}{unit}{label}对象。"
        else:
            answer = f"当前数据中没有可引用的{label}对象卡片，无法确定其数量。"
    elif query_type == "sheet_lookup" and cards:
        facts = cards[0].get("facts") or {}
        answer = f"{facts.get('drawing_number')}对应《{facts.get('title')}》。"
    elif query_type == "column_plan_sheets":
        labels = [
            f"{(item.get('facts') or {}).get('drawing_number')}《{(item.get('facts') or {}).get('title')}》"
            for item in cards
        ]
        answer = "柱平面相关图纸为：" + "、".join(labels) if labels else "当前数据中没有可确定的柱平面图。"
    elif query_type == "building_levels" and cards:
        levels = (cards[0].get("facts") or {}).get("levels") or []
        answer = "已识别楼层或标高基准包括：" + "、".join(
            str(item.get("name")) for item in levels
        ) if levels else "当前数据中尚无可引用的楼层或标高基准。"
    elif query_type in {"column_by_member_mark", "column_count_by_level"}:
        if query_type == "column_count_by_level":
            answer = f"当前有限上下文中匹配到{len(cards)}条柱线。"
        elif cards:
            answer = "；".join(_column_answer_line(item) for item in cards)
        else:
            answer = "当前数据中没有找到该柱编号对应的已物化柱线。"
    elif query_type == "incomplete_columns":
        answer = f"当前检索到{len(cards)}条信息不完整或未解析的柱线。"
    elif query_type == "conflicting_columns":
        answer = f"当前检索到{len(cards)}条带有显式冲突引用的柱线。"
    elif query_type in {"table_search", "table_evidence"}:
        answer = _document_cards_answer(cards, object_label="表格")
        if query_type == "table_evidence":
            answer += _evidence_suffix(cards)
    elif query_type in {"region_search", "region_evidence"}:
        answer = _document_cards_answer(cards, object_label="区域")
        if query_type == "region_evidence":
            answer += _evidence_suffix(cards)
    elif query_type in {"pile_search", "pile_evidence"}:
        answer = (
            "；".join(_foundation_answer_line(item, "桩") for item in cards)
            if cards
            else "当前数据中没有找到匹配的桩对象卡片。"
        )
        if query_type == "pile_evidence":
            answer += _evidence_suffix(cards)
    elif query_type in {"pile_cap_search", "pile_cap_evidence"}:
        answer = (
            "；".join(_foundation_answer_line(item, "承台") for item in cards)
            if cards
            else "当前数据中没有找到匹配的承台对象卡片。"
        )
        if query_type == "pile_cap_evidence":
            answer += _evidence_suffix(cards)
    elif query_type in {"incomplete_piles", "incomplete_pile_caps"}:
        label = "桩" if query_type == "incomplete_piles" else "承台"
        answer = f"当前有限上下文中检索到{len(cards)}个缺失信息的{label}对象。"
    elif query_type in {"conflicting_piles", "conflicting_pile_caps"}:
        label = "桩" if query_type == "conflicting_piles" else "承台"
        answer = f"当前有限上下文中检索到{len(cards)}个带显式冲突的{label}对象。"
    elif cards:
        answer = "；".join(str(item.get("summary") or "") for item in cards)
    else:
        answer = "当前项目数据不足以回答该问题。"
    return {
        "schema_version": "0.1.0",
        "object_type": "ProjectAnswer",
        "question": question,
        "answer": answer,
        "answer_origin": "deterministic_structured_query",
        "information_status": status,
        "cited_card_refs": cited_cards,
        "cited_evidence_refs": list(cited_evidence),
        "context_pack_ref": pack.get("context_pack_id"),
        "query_plan": pack.get("query_plan"),
    }


def _column_answer_line(card: Mapping[str, Any]) -> str:
    facts = card.get("facts") or {}
    marks = "/".join(str(item) for item in facts.get("member_marks") or []) or "未编号柱"
    grid = facts.get("grid_location") or {}
    axis_labels = [str(ref).rsplit(":", 1)[-1].upper() for ref in grid.get("axis_refs") or []]
    grid_text = "/".join(axis_labels) if axis_labels else "轴网未解析"
    offset = grid.get("offset") or {}
    if offset and any(float(offset.get(key) or 0.0) != 0.0 for key in ("x", "y")):
        grid_text += (
            f"，偏移({offset.get('x', 0)},{offset.get('y', 0)})"
            f"{grid.get('unit') or ''}"
        )
    segment_texts = []
    material_missing = False
    for segment in facts.get("segments") or []:
        profile = segment.get("profile") or {}
        if isinstance(profile, Mapping):
            width = profile.get("width")
            depth = profile.get("depth") or profile.get("height")
            diameter = profile.get("diameter")
            unit = profile.get("unit") or ""
            if width is not None and depth is not None:
                profile_text = f"{width:g}×{depth:g}{unit}" if all(
                    isinstance(value, (int, float)) for value in (width, depth)
                ) else f"{width}×{depth}{unit}"
            elif diameter is not None:
                profile_text = f"直径{diameter}{unit}"
            else:
                profile_text = "截面未解析"
        else:
            profile_text = str(profile) if profile else "截面未解析"
        scope = segment.get("level_scope") or {}
        scope_text = scope.get("source_expression") or "楼层范围未解析"
        material = segment.get("material")
        material_missing = material_missing or material is None
        segment_texts.append(f"{scope_text}：{profile_text}" + (f"，材料{material}" if material else ""))
    sources = [
        f"{item.get('drawing_number')}《{item.get('title')}》"
        for item in facts.get("source_sheets") or []
        if item.get("drawing_number")
    ]
    result = f"{marks}位于{grid_text}；" + "、".join(segment_texts)
    if sources:
        result += "；来源" + "、".join(sources)
    if material_missing:
        result += "；材料信息暂无证据"
    if facts.get("conflict_refs"):
        result += "；存在显式冲突"
    return result


def _document_cards_answer(
    cards: Sequence[Mapping[str, Any]], *, object_label: str
) -> str:
    if not cards:
        return f"当前数据中没有找到匹配的{object_label}卡片。"
    labels = []
    for card in cards:
        facts = card.get("facts") or {}
        label = (
            f"{facts.get('drawing_number') or '未知图号'}《"
            f"{card.get('title') or '未命名'}》"
        )
        if card.get("object_type") == "TableCard":
            label += f"({facts.get('row_count', 0)}行×{facts.get('column_count', 0)}列)"
        elif card.get("object_type") == "RegionCard":
            label += f"({facts.get('region_type') or 'unknown'})"
        labels.append(label)
    return f"检索到{len(cards)}个{object_label}：" + "、".join(labels)


def _foundation_answer_line(card: Mapping[str, Any], object_label: str) -> str:
    facts = card.get("facts") or {}
    identifiers = [
        *[str(value) for value in facts.get("member_marks") or []],
        *[str(value) for value in facts.get("designations") or []],
    ]
    label = "/".join(dict.fromkeys(identifiers)) or str(card.get("subject_ref") or "未编号")
    parts = [f"{object_label}{label}"]
    if facts.get("type_ref"):
        parts.append(f"类型引用{facts['type_ref']}")
    parts.append(_foundation_grid_text(facts.get("grid_location")))
    profile_text = _profile_text(facts.get("profile"))
    if profile_text:
        parts.append(profile_text)
    material = facts.get("material")
    if material:
        if isinstance(material, Mapping):
            material_text = (
                material.get("grade")
                or material.get("name")
                or material.get("code")
                or material.get("kind")
                or material.get("type")
            )
        else:
            material_text = material
        if material_text:
            parts.append(f"材料{material_text}")
    missing = [str(value) for value in facts.get("missing_parameters") or []]
    if missing:
        parts.append("缺少参数" + "/".join(missing))
    if facts.get("drawing_number"):
        parts.append(f"来源图号{facts['drawing_number']}")
    if facts.get("related_object_refs"):
        parts.append(f"关联{len(facts['related_object_refs'])}个结构对象引用")
    if facts.get("conflict_refs"):
        parts.append("存在显式冲突")
    if facts.get("decision_applications"):
        parts.append("含人工决策应用记录")
    return "，".join(part for part in parts if part)


def _foundation_grid_text(value: Any) -> str:
    if not isinstance(value, Mapping):
        return "轴网位置未解析"
    labels = []
    for reference in value.get("axis_refs") or []:
        if isinstance(reference, Mapping):
            label = reference.get("label") or reference.get("axis_ref")
        else:
            label = str(reference).rsplit(":", 1)[-1]
        if label:
            labels.append(str(label))
    return "位于" + "/".join(labels) + "轴网" if labels else "轴网位置未解析"


def _profile_text(value: Any) -> str | None:
    if not value:
        return None
    if not isinstance(value, Mapping):
        return f"平面轮廓{value}"
    dimensions = value.get("dimensions") if isinstance(value.get("dimensions"), Mapping) else {}
    width = (
        value.get("width")
        if value.get("width") is not None
        else value.get("width_mm")
        if value.get("width_mm") is not None
        else dimensions.get("width")
    )
    depth = (
        value.get("depth")
        if value.get("depth") is not None
        else value.get("height")
        if value.get("height") is not None
        else value.get("depth_mm")
        if value.get("depth_mm") is not None
        else dimensions.get("depth") or dimensions.get("height")
    )
    diameter = (
        value.get("diameter")
        if value.get("diameter") is not None
        else dimensions.get("diameter")
    )
    unit = value.get("unit") or dimensions.get("unit") or (
        "mm" if value.get("width_mm") is not None or value.get("depth_mm") is not None else ""
    )
    if width is not None and depth is not None:
        return f"平面轮廓{width}×{depth}{unit}"
    if diameter is not None:
        return f"平面轮廓直径{diameter}{unit}"
    profile_kind = value.get("shape") or value.get("kind") or value.get("profile_type")
    return f"平面轮廓类型{profile_kind}" if profile_kind else None


def _evidence_suffix(cards: Sequence[Mapping[str, Any]]) -> str:
    evidence_refs = _strings(
        reference for card in cards for reference in card.get("evidence_refs") or []
    )
    if not evidence_refs:
        return "；当前卡片没有可展开的正式证据引用。"
    return f"；共引用{len(evidence_refs)}条正式证据。"


def _answer_prompt(pack: Mapping[str, Any]) -> str:
    return (
        "任务：仅根据下面的CDM-IR ContextPack回答用户问题。\n"
        "要求：不得补充未提供的设计事实；数量只能使用卡片中的结构化计数；"
        "必须引用card_id，必要时引用evidence_id；存在缺失或冲突时明确说明。\n"
        "ContextPack：\n"
        + json.dumps(pack, ensure_ascii=False, separators=(",", ":"))
    )


def _answer_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["answer", "information_status", "cited_card_refs", "cited_evidence_refs"],
        "properties": {
            "answer": {"type": "string"},
            "information_status": {
                "type": "string",
                "enum": ["answered", "partial", "ambiguous", "insufficient_information"],
            },
            "cited_card_refs": {"type": "array", "items": {"type": "string"}},
            "cited_evidence_refs": {"type": "array", "items": {"type": "string"}},
        },
    }


def _strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(value) for value in values if value not in (None, "")}))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


from cdm_ir.core.io import iter_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）
