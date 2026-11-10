"""建筑文字标注词表（记号语法，不是某张图的字符串枚举）。

立法依据：GB/T 50001 门窗代号 + 本包 ``mark_syntax`` / ``door_window_mark``。
国标：门 ``M``、窗 ``C``，后接四位（或三位）洞口尺寸。一位/两位 ``C4`` /
``C5`` / ``C6`` 不是尺寸形式；它们常是索引泡图号，不得靠正则贴进
``door_window_mark``。对象端排除在标注提取器：已被轴网
``index_circles.text_refs`` 或 ``index_bubble`` 候选认领的文字一律不进该 kind。
无对象端的门窗号标 ``awaiting_opening_symbol``，入座通道仍当号源，禁止就近绑墙。

方言：``FM`` / ``FJM`` / ``GC`` / ``MLC`` 等院内前缀，换院重标定。
结施截面/钢筋字回落到默认词表，避免建施页上的 ``200x200`` 丢配对。
"""

from __future__ import annotations

import re

from cdm_ir.spatial.annotation_kinds import KindRule, classify_with_rules

RULE_ID = "architecture_annotation_kinds"
DISCIPLINE = "architecture"

KIND_DOOR_WINDOW = "door_window_mark"

STANDARD_RULES: tuple[KindRule, ...] = (
    KindRule(
        KIND_DOOR_WINDOW,
        # M1530 / C3221：平面门窗号是 3–4 位洞口尺寸。
        re.compile(r"^(?:M|C)\s*-?\s*\d{3,4}[A-Z]?$", re.IGNORECASE),
        "GB/T 50001 门窗代号（M/C + 三位或四位洞口尺寸）",
    ),
)

DIALECT_RULES: tuple[KindRule, ...] = (
    KindRule(
        KIND_DOOR_WINDOW,
        re.compile(
            r"^(?:GFM|FJM|FM|MM|MLC|CM|MC|GC|LC|BYC)\s*-?\s*\d+[A-Z]?$",
            re.IGNORECASE,
        ),
        "院内门窗前缀（防火/高窗/门连窗，非国标封闭枚举）",
    ),
)
DIALECT_RULES_ENABLED = True

PAIRABLE_KINDS = frozenset({KIND_DOOR_WINDOW})
PROTECTED_KINDS = PAIRABLE_KINDS


def classify_annotation_kind(value: str) -> str:
    kind = classify_with_rules(
        value,
        STANDARD_RULES,
        DIALECT_RULES,
        dialect_enabled=DIALECT_RULES_ENABLED,
    )
    if kind != "other":
        return kind
    from cdm_ir.spatial.annotation_kinds import (
        classify_annotation_kind as classify_default,
    )

    return classify_default(value)
