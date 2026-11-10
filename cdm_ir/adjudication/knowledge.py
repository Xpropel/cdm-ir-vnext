"""从出版审查卡抽出可引用条目正文，嵌入案件包。

主卡为底，本专业入口卡覆盖；他专业卡一律不并入。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Mapping

CARDS_ROOT = Path(__file__).resolve().parents[1] / "reading" / "knowledge_cards"
COMPILER_ROOT = Path(__file__).resolve().parents[2]
REVIEW_CARD = CARDS_ROOT / "出版审查.md"
PINGFA_BEAM_CARD = CARDS_ROOT / "平法-梁.md"
STRUCTURE_CARD = (
    Path(__file__).resolve().parents[1]
    / "disciplines"
    / "structure"
    / "knowledge_cards"
    / "出版审查.md"
)
ARCHITECTURE_CARD = (
    Path(__file__).resolve().parents[1]
    / "disciplines"
    / "architecture"
    / "knowledge_cards"
    / "出版审查.md"
)

ENTRY_RE = re.compile(
    r"<!-- entry_id:\s*([^\s]+)\s*-->\s*(.*?)\s*<!-- /entry_id -->",
    re.DOTALL,
)

CASE_ENTRY_IDS: dict[str, tuple[str, ...]] = {
    "kz_assign": (
        "1.2.column_schedule_to_plan",
        "1.4.column_hatch_dialect",
        "2.column_plan",
        "1.2.schedule_not_on_plan",
    ),
    "cross_page_reconcile": ("1.2.cross_page_same_mark",),
    "notes_structure": ("1.2.notes_verbatim",),
}

DISCIPLINE_CARDS: dict[str, Path] = {
    "structure": STRUCTURE_CARD,
    "architecture": ARCHITECTURE_CARD,
}

MAIN_CARD_REL = "cdm_ir/reading/knowledge_cards/出版审查.md"


@lru_cache(maxsize=8)
def _parse_card(path: str) -> dict[str, str]:
    text = Path(path).read_text(encoding="utf-8")
    found: dict[str, str] = {}
    for match in ENTRY_RE.finditer(text):
        found[match.group(1)] = re.sub(r"\s+", " ", match.group(2)).strip()
    return found


def card_rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(COMPILER_ROOT))
    except ValueError:
        return str(path)


def excerpt_text(value: object) -> str:
    if isinstance(value, Mapping):
        return str(value.get("text") or "")
    return str(value or "")


def excerpt_path(value: object) -> str:
    if isinstance(value, Mapping):
        return str(value.get("path") or "")
    return ""


def _cards_for(discipline: str) -> list[Path]:
    cards = [REVIEW_CARD]
    overlay = DISCIPLINE_CARDS.get(str(discipline or "").strip().lower())
    if overlay is not None and overlay.resolve() != REVIEW_CARD.resolve():
        cards.append(overlay)
    return cards


def excerpts_for(
    case_type: str, *, discipline: str = "structure"
) -> dict[str, Mapping[str, str]]:
    """返回 entry_id → {path, text}。主卡为底，本专业覆盖，他专业不并入。"""

    catalog: dict[str, dict[str, str]] = {}
    for path in _cards_for(discipline):
        if not path.is_file():
            continue
        rel = card_rel(path)
        for entry_id, text in _parse_card(str(path)).items():
            catalog[entry_id] = {"path": rel, "text": text}
    wanted = CASE_ENTRY_IDS.get(case_type, ())
    out: dict[str, Mapping[str, str]] = {}
    for entry_id in wanted:
        found = catalog.get(entry_id) or {}
        out[entry_id] = {
            "path": str(found.get("path") or MAIN_CARD_REL),
            "text": str(found.get("text") or ""),
        }
    return out


def knowledge_card_block(
    case_type: str, *, discipline: str = "structure"
) -> dict[str, object]:
    excerpts = excerpts_for(case_type, discipline=discipline)
    return {
        "path": MAIN_CARD_REL,
        "entry_ids": list(excerpts),
        "excerpts": dict(excerpts),
    }


def missing_entries(
    case_type: str, *, discipline: str = "structure"
) -> tuple[str, ...]:
    excerpts = excerpts_for(case_type, discipline=discipline)
    return tuple(entry_id for entry_id, body in excerpts.items() if not excerpt_text(body))
