"""Assign extracted params to an in-paragraph (or sibling-continued) member."""

from __future__ import annotations

from typing import Any

from .chapter_tree import ParsedPlan, PlanParagraph
from .normalize import collect_drawing_mentions
from .rules.patterns import (
    CONFIDENCE_FLOOR,
    GLOBAL_PARAM_TYPES,
    QUOTE_LIMIT,
    SLAB_FAMILY,
    SLASH_DUAL_SECTION_RE,
    STOREY_ALIASES,
    iter_enabled_rules,
    section_has_slab_mark,
)


def extract_plan_params(plan: ParsedPlan) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = list(plan.warnings)
    mentions = collect_drawing_mentions(plan.normalized_text)
    plan.drawing_mentions = mentions
    by_parent: dict[str, str | None] = {}
    params: list[dict[str, Any]] = []
    paragraphs_by_section: dict[str, list[str]] = {}
    for paragraph in plan.paragraphs:
        paragraphs_by_section.setdefault(paragraph.section_path, []).append(paragraph.text)
    slab_sections = {
        path
        for path, texts in paragraphs_by_section.items()
        if section_has_slab_mark(texts)
    }
    for paragraph in plan.paragraphs:
        parent = _parent_path(paragraph.section_path)
        inherited = by_parent.get(parent)
        rows, warning, owner = _extract_paragraph(
            paragraph,
            inherited=inherited,
            section_has_slab=paragraph.section_path in slab_sections
            or _parent_path(paragraph.section_path) in {
                item for item in slab_sections if _parent_path(item) == parent
            }
            or any(
                path == parent or _parent_path(path) == parent
                for path in slab_sections
            ),
        )
        if warning:
            warnings.append(warning)
        params.extend(rows)
        if owner:
            by_parent[parent] = owner
        elif paragraph.section_path:
            by_parent.setdefault(parent, inherited)
    return params, warnings


def _extract_paragraph(
    paragraph: PlanParagraph,
    *,
    inherited: str | None,
    section_has_slab: bool,
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    text = paragraph.text
    hits: list[dict[str, Any]] = []
    for _layer, _name, rule in iter_enabled_rules():
        hits.extend(rule(text, section_has_slab=section_has_slab))
    hits.sort(key=lambda item: (item["span"][0], item["span"][1], item["param_type"]))
    marks = [item for item in hits if item["param_type"] == "member_mark"]
    owner = marks[0]["member_id_norm"] if marks else inherited
    last_owner = owner
    assigned: list[dict[str, Any]] = []
    dropped = False
    scalars: dict[tuple[str, str], list[dict[str, Any]]] = {}
    current_run: list[dict[str, Any]] = []
    seen_scalar = False
    for hit in hits:
        if hit["param_type"] == "member_mark":
            last_owner = str(hit["member_id_norm"])
            if seen_scalar:
                current_run = [hit]
                seen_scalar = False
            else:
                current_run.append(hit)
            assigned.append(
                _decorate(hit, paragraph, hit["member_id_norm"], hit.get("member_raw") or hit["value_raw"])
            )
            continue
        owners = [str(item["member_id_norm"]) for item in current_run]
        if not owners and inherited:
            if paragraph.source == "table" and inherited not in text:
                owners = []
            else:
                owners = [inherited]
        if not owners and ("未编号柱" in text or "构造柱" in text):
            owners = ["未编号柱"]
        if not owners and hit["param_type"] in GLOBAL_PARAM_TYPES:
            owners = [_global_owner(hit, text)]
        if not owners:
            continue
        seen_scalar = True
        for walk_owner in owners:
            key = (walk_owner, hit["param_type"])
            scalars.setdefault(key, []).append(hit)
            assigned.append(
                _decorate(hit, paragraph, walk_owner, _raw_for_owner(marks, walk_owner))
            )
    warning = None
    kept: list[dict[str, Any]] = []
    ambiguous: set[tuple[str, str]] = set()
    for key, group in scalars.items():
        if len(group) > 1:
            norms = [_norm_key(item["value_norm"]) for item in group]
            if len(set(norms)) > 1:
                if _keep_multi_section(text, group):
                    continue
                ambiguous.add(key)
                dropped = True
    for item in assigned:
        if item["confidence"] < CONFIDENCE_FLOOR:
            continue
        if item["param_type"] != "member_mark":
            key = (item["member_id_norm"], item["param_type"])
            if key in ambiguous:
                continue
        kept.append(item)
    if dropped:
        warning = "ambiguous_param_owner"
    if inherited is None and not marks and any(
        item["param_type"] != "member_mark" for item in hits
    ):
        if "未编号柱" in text or "构造柱" in text:
            warning = warning or "unmarked_column"
        else:
            warning = warning or "unmarked_quantity"
            kept = [
                item for item in kept
                if item["param_type"] == "member_mark" or item["param_type"] in GLOBAL_PARAM_TYPES
            ]
    return kept, warning, last_owner


def _decorate(
    hit: dict[str, Any],
    paragraph: PlanParagraph,
    member_id: str,
    member_raw: str,
) -> dict[str, Any]:
    start, end = hit["span"]
    abs_start = paragraph.char_start + start
    abs_end = paragraph.char_start + end
    quote = paragraph.text[max(0, start - 8):min(len(paragraph.text), end + 24)]
    row = {
        "section_path": paragraph.section_path,
        "paragraph_id": paragraph.paragraph_id,
        "char_start": abs_start,
        "char_end": abs_end,
        "quote": quote[:QUOTE_LIMIT],
        "member_raw": member_raw,
        "member_id_norm": member_id,
        "member_family": hit.get("member_family") or _family_guess(member_id),
        "param_type": hit["param_type"],
        "value_raw": hit["value_raw"],
        "value_norm": hit["value_norm"],
        "confidence": hit["confidence"],
        "rule_id": hit["rule_id"],
        "grammar_layer": hit["grammar_layer"],
        "unit": hit.get("unit"),
    }
    storey = hit.get("storey_id") or (member_id if member_id in STOREY_ALIASES.values() else "")
    if storey:
        row["storey_id"] = storey
    return row


def _global_owner(hit: dict[str, Any], text: str) -> str:
    storey = str(hit.get("storey_id") or "").strip()
    if not storey:
        storey = _nearest_storey(text, hit["span"][0])
    if storey:
        return storey
    return {
        "storey_height": "STOREY",
        "formwork_height": "FORMWORK",
        "prop_spacing": "PROP",
        "prop_step": "PROP",
        "top_elevation": "屋面" if "屋面" in text else "PLAN",
        "design_load": "PLAN",
        "monitor_threshold": "MONITOR",
    }.get(str(hit.get("param_type") or ""), "PLAN")


def _nearest_storey(text: str, at: int) -> str:
    prefix = text[: max(0, at)]
    found = ""
    found_at = -1
    for raw, norm in STOREY_ALIASES.items():
        index = prefix.rfind(raw)
        if index > found_at:
            found = norm
            found_at = index
    return found


def _raw_for_owner(marks: list[dict[str, Any]], owner: str) -> str:
    for mark in marks:
        if mark.get("member_id_norm") == owner:
            return str(mark.get("member_raw") or owner)
    return owner


def _family_guess(member_id: str) -> str:
    from .normalize import KNOWN_FAMILIES

    text = str(member_id or "").upper()
    for family in KNOWN_FAMILIES:
        if text.startswith(family) and text[len(family):len(family) + 1].isdigit():
            return family
    return "unknown"


def _keep_multi_section(text: str, group: list[dict[str, Any]]) -> bool:
    if len(group) < 2:
        return False
    if any(item.get("param_type") != "section_mm" for item in group):
        return False
    if SLASH_DUAL_SECTION_RE.search(text):
        return True
    return ("未编号柱" in text or "构造柱" in text) and ("、" in text or "," in text)


def _parent_path(path: str) -> str:
    if not path or "." not in path:
        return path
    return path.rsplit(".", 1)[0]


def _norm_key(value: Any) -> str:
    return repr(value)
