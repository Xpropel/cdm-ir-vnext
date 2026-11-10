"""出版前审查契约：代码已裁定的身份不改写；其余对照知识卡闭集提问。

LLM 不产生坐标、不补造构件。本模块只提供卡路径和已裁定规则目录，
不在这里新开管线级。
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence

REVIEW_CARD = Path(__file__).resolve().parent / "knowledge_cards" / "出版审查.md"

CODE_RULES: tuple[Mapping[str, str], ...] = (
    {
        "id": "slab_identity",
        "module": "cdm_ir.observations.slab_rule",
        "layer": "平法+国标",
    },
    {
        "id": "annotation_polarity",
        "module": "cdm_ir.observations.annotation_analyzer",
        "layer": "国标",
    },
    {
        "id": "legend_variants",
        "module": "cdm_ir.observations.symbol_variants",
        "layer": "国标",
    },
    {
        "id": "line_kind",
        "module": "cdm_ir.observations.line_kind",
        "layer": "国标",
    },
    {
        "id": "paper_symbol",
        "module": "cdm_ir.observations.paper_symbol",
        "layer": "国标",
    },
    {
        "id": "beam_band",
        "module": "cdm_ir.observations.frames",
        "layer": "国标",
    },
    {
        "id": "wall_band",
        "module": "cdm_ir.observations.wall_rule",
        "layer": "国标",
    },
)


def code_rule_ids() -> tuple[str, ...]:
    return tuple(item["id"] for item in CODE_RULES)


def load_review_card() -> str:
    return REVIEW_CARD.read_text(encoding="utf-8")


def review_context(*, extra: Sequence[str] = ()) -> Mapping[str, object]:
    """给出版前审查用的只读上下文：已裁定规则 + 知识卡正文。"""

    return {
        "code_rule_ids": list(code_rule_ids()),
        "code_rules": [dict(item) for item in CODE_RULES],
        "review_card": load_review_card(),
        "extra": list(extra),
        "llm_may_invent_geometry": False,
        "llm_may_override_code_rules": False,
    }
