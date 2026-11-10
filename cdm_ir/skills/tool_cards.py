"""Render L2 tool cards from CapabilitySpec only; never from a parallel handbook."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.capabilities.models import CapabilitySpec

COMPACT_CARD_FIELDS = ("id", "purpose", "required_arguments")
HINT_KEYS = ("when_to_use", "do_not")
SYSTEM_DOCS = Path(__file__).resolve().parent / "system_docs"
HINTS_DIR = SYSTEM_DOCS / "l2_hints"


def render_tool_cards(
    specs: Mapping[str, CapabilitySpec],
    allowed_ids: Sequence[str],
) -> list[dict[str, Any]]:
    cards = []
    for capability_id in sorted(allowed_ids):
        spec = specs.get(capability_id)
        if spec is None:
            cards.append({"id": capability_id, "status": "spec_missing"})
            continue
        card = _card_from_spec(spec)
        hint = _hint_for_granted(capability_id)
        if hint.get("when_to_use"):
            card["when_to_use"] = hint["when_to_use"]
        if hint.get("do_not"):
            card["do_not"] = hint["do_not"]
        cards.append(card)
    return cards


def strip_card_hints(cards: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {key: value for key, value in card.items() if key not in HINT_KEYS}
        for card in cards
    ]


def compact_tool_cards(cards: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    compacted = []
    for card in cards:
        if card.get("status") == "spec_missing":
            compacted.append({"id": card["id"], "status": "spec_missing"})
            continue
        compacted.append({
            key: card[key] for key in COMPACT_CARD_FIELDS if key in card
        })
    return compacted


def reattach_card_hints(
    cards: Sequence[Mapping[str, Any]],
    source_cards: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {str(card.get("id") or ""): card for card in source_cards}
    attached = []
    for card in cards:
        row = dict(card)
        source = by_id.get(str(card.get("id") or ""))
        if source:
            for key in HINT_KEYS:
                if source.get(key):
                    row[key] = source[key]
        attached.append(row)
    return attached


def id_only_tool_cards(cards: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    narrowed = []
    for card in cards:
        row: dict[str, Any] = {"id": card["id"]}
        if card.get("status") == "spec_missing":
            row["status"] = "spec_missing"
        narrowed.append(row)
    return narrowed


def intersection_hint_cards(cards: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    ids = [str(card.get("id") or "") for card in cards if card.get("id")]
    return [{
        "mode": "intersection_hint",
        "note": "当前栈无更窄任务交集，L2 改为交集提示。请换带 task.* 的任务栈查看完整工具卡。",
        "allowed_count": len(ids),
        "ids": ids,
    }]


def _card_from_spec(spec: CapabilitySpec) -> dict[str, Any]:
    properties = spec.input_schema.get("properties")
    if not isinstance(properties, Mapping):
        properties = {}
    required = spec.input_schema.get("required")
    if not isinstance(required, (list, tuple)):
        required = ()
    return {
        "id": spec.capability_id,
        "version": spec.version,
        "category": spec.category,
        "purpose": spec.purpose,
        "read_only": spec.read_only,
        "risk": spec.risk,
        "timeout_seconds": spec.timeout_seconds,
        "emits": list(spec.emits),
        "consumes": list(spec.consumes),
        "failure_modes": list(spec.failure_modes),
        "required_arguments": sorted(str(item) for item in required),
        "argument_keys": sorted(str(item) for item in properties),
        "output": _output_shape(spec),
    }


def _output_shape(spec: CapabilitySpec) -> dict[str, Any]:
    schema = spec.output_schema if isinstance(spec.output_schema, Mapping) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
    required = schema.get("required") or ()
    if "ok" in props and "status" in props and "summary" in required:
        return {"envelope": True, "status": ["ok", "empty", "truncated", "error"]}
    return {"type": str(schema.get("type") or "object")}


def _hint_for_granted(capability_id: str) -> dict[str, str]:
    if any(token in capability_id for token in ("/", "\\", "..")):
        return {}
    path = HINTS_DIR / f"{capability_id}.md"
    if not path.is_file() or path.resolve().parent != HINTS_DIR.resolve():
        return {}
    sections = _parse_markdown_sections(path.read_text(encoding="utf-8"))
    hint: dict[str, str] = {}
    for key in HINT_KEYS:
        text = sections.get(key, "").strip()
        if text:
            hint[key] = text
    return hint


def _parse_markdown_sections(text: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []
    for line in text.splitlines():
        if line.startswith("# "):
            if current is not None:
                sections[current] = "\n".join(lines).strip()
            current = line[2:].strip()
            lines = []
        else:
            lines.append(line)
    if current is not None:
        sections[current] = "\n".join(lines).strip()
    return sections
