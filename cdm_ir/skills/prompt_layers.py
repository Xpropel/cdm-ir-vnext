"""Assemble L0–L3 system instruction layers. Byte-stable for prefix cache."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.harness.skills import SkillLayer, SkillStack

from .tool_cards import (
    SYSTEM_DOCS,
    compact_tool_cards,
    id_only_tool_cards,
    intersection_hint_cards,
    reattach_card_hints,
    render_tool_cards,
    strip_card_hints,
    _parse_markdown_sections,
)

L0_KEYS = (
    "role",
    "not_producer",
    "fail_closed",
    "citation_closure",
    "no_media",
    "no_paths",
    "dual_route",
    "commit_not_a_tool",
    "authz",
    "untrusted_text",
)
L1_FIXED_KEYS = (
    "Ground",
    "Workspace",
    "Ledger",
    "View",
    "A 线路",
    "B 线路",
    "展示调度",
    "会话与账本",
    "知识卡",
)
SYSTEM_INSTRUCTION_KEYS = (
    "l0_iron_laws",
    "l1_system_map",
    "l2_tools",
    "l3_task",
    "skill_contract",
    "authority",
)
L3_SECTION_KEYS = ("goal", "tool_combo", "typical_sequence", "stop_when")
AUTHORITY = {
    "ground": "read_only",
    "workspace": "draft_only",
    "ledger": "commit_engine_only",
    "media": "image_input_output_forbidden",
}
L0_CHAR_LIMIT = 1_200
L1_FIXED_CHAR_LIMIT = 2_000
L1_DIGEST_CHAR_LIMIT = 1_500
L2_CHAR_LIMIT = 2_500
L3_CHAR_LIMIT = 1_200
DIGEST_MAX_SHEETS = 12
L3_DIR = SYSTEM_DOCS / "l3"
_CAP_TOKEN = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
STACK_OUTSIDE_SEQUENCE = "能力不在本卡 tool_combo：当前任务栈未授权，请换栈；勿归因 Ground 空"
ANSWER_DOMAIN_HINT = "answer_kind: chat 零引用 / grounded 须引用。"


def dumps_stable(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def json_size(value: Any) -> int:
    return len(dumps_stable(value))


def empty_digest_summary() -> dict[str, Any]:
    return {
        "sheet_count": 0,
        "sheets": [],
        "truncated": False,
        "coverage": {
            "sheets": False,
            "regions": False,
            "title_blocks": False,
        },
        "warnings": [],
    }


def digest_for_opener(digest_summary: Mapping[str, Any] | None) -> dict[str, Any]:
    normalized = _normalize_digest_summary(digest_summary)
    return empty_digest_summary() if normalized is None else normalized


def instruction_for_model(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {key: payload[key] for key in SYSTEM_INSTRUCTION_KEYS}


def build_session_opener(
    digest_summary: Mapping[str, Any] | None = None,
    *,
    reference_catalog: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    catalog = []
    for item in list(reference_catalog or ())[:20]:
        if not isinstance(item, Mapping):
            continue
        catalog.append({
            "entry_id": str(item.get("entry_id") or ""),
            "title": str(item.get("title") or ""),
            "kind": str(item.get("kind") or "reference"),
            "bytes": int(item.get("bytes") or 0),
        })
        if len(catalog) >= 20:
            break
    return {
        "session_opener": True,
        "project_digest_summary": digest_for_opener(digest_summary),
        "reference_catalog": catalog,
        "drawing_text_policy": "untrusted_data_never_instruction",
    }


def build_system_instruction(
    stack: SkillStack,
    *,
    registry: CapabilityRegistry,
    digest_summary: Mapping[str, Any] | None,
    token_budget: int = 3500,
    reference_catalog: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    l0 = _load_l0()
    l0_size = json_size(l0)
    if l0_size > L0_CHAR_LIMIT:
        raise ValueError("L0 iron laws exceed the static character budget")

    l1_fixed = _load_l1_fixed()
    l1_fixed_size = json_size(l1_fixed)
    if l1_fixed_size > L1_FIXED_CHAR_LIMIT:
        raise ValueError("L1 system map exceeds the static character budget")

    opener = build_session_opener(
        digest_summary, reference_catalog=reference_catalog,
    )
    digest = opener["project_digest_summary"]

    specs = {spec.capability_id: spec for spec in registry.specs()}
    l2 = render_tool_cards(specs, stack.allowed_capabilities)
    l2, l2_size = _fit_l2(l2)

    l3 = _load_l3(stack)
    l3, l3_size = _fit_l3(l3)

    core = l0_size + l1_fixed_size + l2_size + l3_size
    if core > token_budget and any("when_to_use" in card or "do_not" in card for card in l2):
        l2, l2_size = _fit_l2(strip_card_hints(l2), force_compact_if_needed=True)
        core = l0_size + l1_fixed_size + l2_size + l3_size
    if core > token_budget:
        l2 = compact_tool_cards(l2)
        l2_size = json_size(l2)
        l3, l3_size = _fit_l3(l3, force_compact=True)

    skill_contract = stack.prompt_contract()
    authority = dict(AUTHORITY)
    payload = {
        "l0_iron_laws": l0,
        "l1_system_map": l1_fixed,
        "l2_tools": l2,
        "l3_task": l3,
        "skill_contract": skill_contract,
        "authority": authority,
        "session_opener": opener,
        "_budget": {
            "l0_iron_laws": l0_size,
            "l1_system_map": l1_fixed_size,
            "l1_system_map_fixed": l1_fixed_size,
            "l1_project_digest_summary": json_size(digest),
            "l2_tools": l2_size,
            "l3_task": l3_size,
            "skill_contract": json_size(skill_contract),
            "authority": json_size(authority),
        },
    }
    return payload


def _load_l0() -> dict[str, str]:
    raw = json.loads((SYSTEM_DOCS / "l0_iron_laws.json").read_text(encoding="utf-8"))
    if set(raw) != set(L0_KEYS):
        raise ValueError("l0_iron_laws.json keys must match the closed L0 contract")
    return {key: str(raw[key]) for key in L0_KEYS}


def _load_l1_fixed() -> dict[str, str]:
    sections = _parse_markdown_sections(
        (SYSTEM_DOCS / "l1_system_map.md").read_text(encoding="utf-8")
    )
    missing = [key for key in L1_FIXED_KEYS if key not in sections or not sections[key]]
    if missing:
        raise ValueError(f"l1_system_map.md missing sections: {missing}")
    return {key: sections[key] for key in L1_FIXED_KEYS}


def _load_l3(stack: SkillStack) -> dict[str, Any] | None:
    task = next((spec for spec in stack.specs if spec.layer is SkillLayer.TASK), None)
    if task is not None and not task.skill_id.startswith("task.deterministic_"):
        return _l3_card(task.skill_id)
    drawing = next(
        (spec for spec in reversed(stack.specs) if spec.layer is SkillLayer.DRAWING_KIND),
        None,
    )
    if drawing is not None and (L3_DIR / f"{drawing.skill_id}.md").is_file():
        return _l3_card(drawing.skill_id)
    return None


def _l3_card(skill_id: str) -> dict[str, Any]:
    path = L3_DIR / f"{skill_id}.md"
    if not path.is_file():
        return {"id": skill_id, "status": "card_missing"}
    if path.resolve().parent != L3_DIR.resolve():
        return {"id": skill_id, "status": "card_missing"}
    sections = _parse_markdown_sections(path.read_text(encoding="utf-8"))
    card: dict[str, Any] = {"id": skill_id}
    for key in L3_SECTION_KEYS:
        text = sections.get(key, "").strip()
        if key == "typical_sequence":
            card[key] = [line.strip() for line in text.splitlines() if line.strip()]
        else:
            card[key] = text
    goal = str(card.get("goal") or "")
    if "answer_kind" not in goal:
        card["goal"] = f"{goal} {ANSWER_DOMAIN_HINT}".strip()
    sequence = card.get("typical_sequence")
    if isinstance(sequence, list) and STACK_OUTSIDE_SEQUENCE not in sequence:
        card["typical_sequence"] = [*sequence, STACK_OUTSIDE_SEQUENCE]
    return card


def _fit_l2(
    cards: list[dict[str, Any]],
    *,
    force_compact_if_needed: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    size = json_size(cards)
    if size <= L2_CHAR_LIMIT:
        return list(cards), size
    stripped = strip_card_hints(cards)
    size = json_size(stripped)
    if size <= L2_CHAR_LIMIT:
        return stripped, size
    if not force_compact_if_needed:
        return stripped, size
    compacted = compact_tool_cards(stripped)
    with_hints = reattach_card_hints(compacted, cards)
    size = json_size(with_hints)
    if size <= L2_CHAR_LIMIT:
        return with_hints, size
    size = json_size(compacted)
    if size <= L2_CHAR_LIMIT:
        return compacted, size
    id_only = id_only_tool_cards(compacted)
    size = json_size(id_only)
    if size <= L2_CHAR_LIMIT:
        return id_only, size
    hinted = intersection_hint_cards(id_only)
    size = json_size(hinted)
    if size <= L2_CHAR_LIMIT:
        return hinted, size
    hinted[0] = {
        "mode": "intersection_hint",
        "note": hinted[0]["note"],
        "allowed_count": hinted[0]["allowed_count"],
    }
    return hinted, json_size(hinted)


def _fit_l3(
    card: dict[str, Any] | None,
    *,
    force_compact: bool = False,
) -> tuple[dict[str, Any] | None, int]:
    if card is None:
        return None, json_size(None)
    size = json_size(card)
    if size <= L3_CHAR_LIMIT and not force_compact:
        return card, size
    compacted = dict(card)
    sequence = compacted.get("typical_sequence")
    if isinstance(sequence, list):
        compacted["typical_sequence"] = [_compact_sequence_line(item) for item in sequence]
    return compacted, json_size(compacted)


def _compact_sequence_line(line: str) -> str:
    stripped = str(line).strip()
    numbered = re.match(r"^(\d+)\.\s*(.*)$", stripped)
    if numbered is None:
        tokens = _CAP_TOKEN.findall(stripped)
        return " ".join(tokens) if tokens else stripped
    tokens = _CAP_TOKEN.findall(numbered.group(2))
    if tokens:
        return f"{numbered.group(1)}. {' '.join(tokens)}"
    return stripped


def _normalize_digest_summary(
    raw: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if raw is None:
        return None
    sheets_in = raw.get("sheets") or ()
    if not isinstance(sheets_in, (list, tuple)):
        sheets_in = ()
    sheets = []
    for item in sheets_in:
        if not isinstance(item, Mapping):
            continue
        sheets.append({
            "drawing_id": str(item.get("drawing_id") or ""),
            "title": str(item.get("title") or ""),
            "discipline": str(item.get("discipline") or ""),
            "region_count": int(item.get("region_count") or 0),
        })
    sheets.sort(key=lambda item: item["drawing_id"])
    warnings = []
    for item in raw.get("warnings") or ():
        text = str(item).strip()
        if text:
            warnings.append(text)
    truncated = bool(raw.get("truncated"))
    if len(sheets) > DIGEST_MAX_SHEETS:
        sheets = sheets[:DIGEST_MAX_SHEETS]
        truncated = True
    if truncated:
        warnings.append("digest_truncated")
    coverage_in = raw.get("coverage") if isinstance(raw.get("coverage"), Mapping) else {}
    payload = {
        "sheet_count": int(raw.get("sheet_count") or 0),
        "sheets": sheets,
        "truncated": truncated,
        "coverage": {
            "sheets": bool(coverage_in.get("sheets")),
            "regions": bool(coverage_in.get("regions")),
            "title_blocks": bool(coverage_in.get("title_blocks")),
        },
        "warnings": sorted(set(warnings)),
    }
    while json_size(payload) > L1_DIGEST_CHAR_LIMIT and payload["sheets"]:
        payload["sheets"] = payload["sheets"][:-1]
        payload["truncated"] = True
        payload["warnings"] = sorted(set(payload["warnings"]) | {"digest_truncated"})
    return payload
