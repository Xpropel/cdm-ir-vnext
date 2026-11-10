"""给排水文字标注词表（记号语法，不是 Y-7 的字符串枚举）。

立法依据：docs/11-机电文字形态普查.md（Y-7-plumbing 普查）+
GB/T 50106-2010《建筑给水排水制图标准》。只写国标记号语法；
本图特有编号不进规则。分流铁律（纯数字/轴号不收）在
``cdm_ir/spatial/annotation_kinds.py`` 骨架，本词表看不到纯数字。

尺寸对（200x100 沟槽/套管断面）只认形态、标 dimension_pair 语义，
不做几何配对，故不进 PAIRABLE_KINDS。
"""

from __future__ import annotations

import re

from cdm_ir.spatial.annotation_kinds import KindRule, classify_with_rules

RULE_ID = "plumbing_annotation_kinds"
DISCIPLINE = "plumbing"

KIND_PIPE_DIAMETER = "pipe_diameter"
KIND_RISER_MARK = "riser_mark"
KIND_SYSTEM_MARK = "system_mark"
KIND_SLOPE_MARK = "slope_mark"
KIND_DIMENSION_PAIR = "dimension_pair"

#: 管道类别代号闭集（GB/T 50106-2010 表 3.3.3 / 6.1.3）：
#: J 给水、RJ/R 热水、W 污水、F 废水、Y 雨水、X 消火栓、ZP 自动喷水、
#: T 通气、K 空调凝结水、N 内排水。代号是国标闭集，不是图层名。
_SYSTEM_CODE = r"(?:RJ|ZP|XH|J|R|W|F|Y|X|T|K|N)"

STANDARD_RULES: tuple[KindRule, ...] = (
    KindRule(
        KIND_PIPE_DIAMETER,
        # 管径 = 单位前缀 + 2–4 位数字，可带 ×壁厚：DN100、De110x3.2、
        # dn63、d230、Ø108x4（%%C 归一为 Ø）。带前缀是身份标注，
        # 裸数字归距离通道（骨架分流）。
        re.compile(
            r"^(?:DN|De|dn|d|Ø|Φ|φ)\s*\d{2,4}"
            r"(?:\s*[x×]\s*\d{1,2}(?:\.\d+)?)?$"
        ),
        "GB/T 50106-2010 4.1.2（管径表示法）",
    ),
    KindRule(
        KIND_RISER_MARK,
        # 立管编号 = 系统代号 + L + - + 编号（数字或大写字母）：
        # JL-1、WL-2、YL-3、XL-4、ZPL-1、XL-A。连字符必写，
        # 与结施悬挑梁 XL1 划清界限。
        re.compile(rf"^{_SYSTEM_CODE}L\s*-\s*[0-9A-Z]{{1,3}}$"),
        "GB/T 50106-2010 6.1.5（立管编号）",
    ),
    KindRule(
        KIND_SYSTEM_MARK,
        # 管道系统编号 = 系统代号 + - + 数字：J-1、W-1、Y-2。
        re.compile(rf"^{_SYSTEM_CODE}\s*-\s*\d{{1,3}}$"),
        "GB/T 50106-2010 6.1.3（系统编号）",
    ),
    KindRule(
        KIND_SLOPE_MARK,
        # 坡度注写 i=0.003 / i=1%。
        re.compile(r"^[iI]\s*=\s*\d+(?:\.\d+)?\s*%?$"),
        "GB/T 50001-2017 11.8（坡度注写）",
    ),
    KindRule(
        KIND_DIMENSION_PAIR,
        # 宽x高尺寸对（沟槽、套管、留洞）。只认形态，不做几何配对。
        re.compile(r"^\d{2,4}\s*[x×X]\s*\d{2,4}$"),
        "GB/T 50001-2017 11.2（尺寸对注写）",
    ),
)

#: 院内方言组（换院重标定，可整组停用）。当前无条目：Y-7 给排水
#: 普查未发现国标语法覆盖不了的身份形态。
DIALECT_RULES: tuple[KindRule, ...] = ()
DIALECT_RULES_ENABLED = True

PAIRABLE_KINDS = frozenset(
    {KIND_PIPE_DIAMETER, KIND_RISER_MARK, KIND_SYSTEM_MARK, KIND_SLOPE_MARK}
)
PROTECTED_KINDS = PAIRABLE_KINDS | {KIND_DIMENSION_PAIR}


def classify_annotation_kind(value: str) -> str:
    return classify_with_rules(
        value,
        STANDARD_RULES,
        DIALECT_RULES,
        dialect_enabled=DIALECT_RULES_ENABLED,
    )
