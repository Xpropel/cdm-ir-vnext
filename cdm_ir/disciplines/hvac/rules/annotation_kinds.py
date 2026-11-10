"""暖通文字标注词表（记号语法，不是 Y-7 的字符串枚举）。

立法依据：docs/11-机电文字形态普查.md（Y-7-hvac 普查）+
GB/T 50114-2010《暖通空调制图标准》。Y-7 暖通是 _t3 导出，
天正风管已炸成线，平面身份字稀少；词表仍按国标语法立法，
不按本图缺什么砍什么。

风管截面 630x320 是尺寸对：只认形态、标 dimension_pair 语义，
不做几何配对（配对归距离/尺寸通道），故不进 PAIRABLE_KINDS。
"""

from __future__ import annotations

import re

from cdm_ir.spatial.annotation_kinds import KindRule, classify_with_rules

RULE_ID = "hvac_annotation_kinds"
DISCIPLINE = "hvac"

KIND_PIPE_DIAMETER = "pipe_diameter"
KIND_SYSTEM_MARK = "system_mark"
KIND_SLOPE_MARK = "slope_mark"
KIND_DIMENSION_PAIR = "dimension_pair"
KIND_EQUIPMENT_MARK = "equipment_mark"

#: 系统代号闭集（GB/T 50114-2010 表 4.0.2）：K 空调、X 新风、S 送风、
#: H 回风、P 排风、PY 排烟、JY 加压送风、B 补风、SF/PF/XF/HF 风机类。
_SYSTEM_CODE = r"(?:PY|JY|SF|PF|XF|HF|KT|K|X|S|H|P|B)"

STANDARD_RULES: tuple[KindRule, ...] = (
    KindRule(
        KIND_DIMENSION_PAIR,
        # 矩形风管截面 宽x高：630x320、2500x1200、2400*1100。
        # 分隔符 GB 用 ×，CAD 键盘变体 x/X/*。只认形态，不配几何。
        re.compile(r"^\d{2,4}\s*[x×X*]\s*\d{2,4}$"),
        "GB/T 50114-2010 6.2.2（矩形风管 宽×高）",
    ),
    KindRule(
        KIND_PIPE_DIAMETER,
        # 圆形风管 Ø 直径；空调水管沿用给排水管径表示法 DN/De。
        re.compile(
            r"^(?:DN|De|dn|Ø|Φ|φ)\s*\d{2,4}"
            r"(?:\s*[x×]\s*\d{1,2}(?:\.\d+)?)?$"
        ),
        "GB/T 50114-2010 6.2.2（圆形风管 Ø）/ GB/T 50106-2010 4.1.2",
    ),
    KindRule(
        KIND_SYSTEM_MARK,
        # 系统编号 = 系统代号 + - + 数字：P-1、PY-2、JY-1、K-1。
        re.compile(rf"^{_SYSTEM_CODE}\s*-\s*\d{{1,3}}$"),
        "GB/T 50114-2010 4.0.2（系统代号与编号）",
    ),
    KindRule(
        KIND_SLOPE_MARK,
        # 坡度注写 i=0.003 / i=1%（凝结水管等）。
        re.compile(r"^[iI]\s*=\s*\d+(?:\.\d+)?\s*%?$"),
        "GB/T 50001-2017 11.8（坡度注写）",
    ),
)

#: 院内方言组（可整组停用）：设备位号「字母段-字母段-数字」，
#: 如 JVF-AP-10。字母段是厂商/院内编法，语义待图例坐实。
DIALECT_RULES: tuple[KindRule, ...] = (
    KindRule(
        KIND_EQUIPMENT_MARK,
        re.compile(r"^[A-Z]{2,4}(?:-[A-Z]{1,4})?-\d{1,3}$"),
        "院内方言（设备位号编法，非国标条文）",
    ),
)
DIALECT_RULES_ENABLED = True

PAIRABLE_KINDS = frozenset(
    {KIND_PIPE_DIAMETER, KIND_SYSTEM_MARK, KIND_SLOPE_MARK, KIND_EQUIPMENT_MARK}
)
PROTECTED_KINDS = PAIRABLE_KINDS | {KIND_DIMENSION_PAIR}


def classify_annotation_kind(value: str) -> str:
    return classify_with_rules(
        value,
        STANDARD_RULES,
        DIALECT_RULES,
        dialect_enabled=DIALECT_RULES_ENABLED,
    )
