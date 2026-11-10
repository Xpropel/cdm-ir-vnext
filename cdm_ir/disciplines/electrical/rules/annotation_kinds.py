"""电气文字标注词表（记号语法，不是 Y-7 的字符串枚举）。

立法依据：docs/11-机电文字形态普查.md（Y-7-electrical 普查）+
GB/T 50786-2012《建筑电气制图标准》。只写国标记号语法；具体回路名、
箱名不进规则。分流铁律（纯数字/轴号不收）在骨架层。

桥架/线槽尺寸对 200x100 只认形态、标 dimension_pair 语义，不做几何
配对；参数注写（Pn=6kW）识别语义但不配对、不做区域保护（多在表区）。
"""

from __future__ import annotations

import re

from cdm_ir.spatial.annotation_kinds import KindRule, classify_with_rules

RULE_ID = "electrical_annotation_kinds"
DISCIPLINE = "electrical"

KIND_CABLE_SPEC = "cable_spec"
KIND_CIRCUIT_MARK = "circuit_mark"
KIND_PANEL_MARK = "panel_mark"
KIND_PHASE_MARK = "phase_mark"
KIND_RATING_NOTE = "rating_note"
KIND_DIMENSION_PAIR = "dimension_pair"

#: 芯数x截面（4x25、2x2.5）。回路编号用 [1-9] 起头：图号 N01/WL01
#: 这类零填充编号不是回路号，天然排除。
_CORE_SECTION = r"\d{1,2}\s*[x×]\s*\d{1,3}(?:\.\d{1,2})?"

STANDARD_RULES: tuple[KindRule, ...] = (
    KindRule(
        KIND_CABLE_SPEC,
        # 线缆标注语法「型号-芯数x截面(+并列段)-穿管代号管径-敷设部位」：
        # YJV-4x25、WDZ-YJY-5x6-PC32-CT/WC、ZRRVS-2x2.5-JDG20、
        # WDZN-RVS-2x1.5+WDZN-BYJ-3x2.5-SC25-WC/FC。型号/穿管（SC/PC/
        # JDG…）/敷设部位（WC/CC/FC/CT…）都是国标代号闭集的语法位，
        # 具体取值不枚举。
        re.compile(
            rf"^[A-Z][A-Z0-9]{{1,7}}(?:-[A-Z][A-Z0-9]{{0,7}})*"
            rf"-{_CORE_SECTION}"
            rf"(?:\s*\+\s*(?:[A-Z][A-Z0-9-]*-)?{_CORE_SECTION})*"
            rf"(?:-[A-Z]{{2,3}}\d{{2,3}})?"
            rf"(?:-?[A-Z]{{2,3}}(?:/[A-Z]{{2,3}})*)?$"
        ),
        "GB/T 50786-2012 11.2（线路标注格式）",
    ),
    KindRule(
        KIND_CIRCUIT_MARK,
        # 回路编号 = 回路类别代号 + 序号：WL1 照明、WP1 动力、WE1 应急、
        # WS1 信号、WC1 控制、N1 出线回路。序号不零填充。
        re.compile(r"^(?:WL|WP|WE|WS|WC|WF|N)[1-9]\d{0,2}$"),
        "GB/T 50786-2012 11.2（回路编号）",
    ),
    KindRule(
        KIND_PANEL_MARK,
        # 配电箱/柜位号 = 可选楼层前缀 + 设备文字符号 + 可选序号：
        # AL、1AL、AP2、1AW1、1ALE1、AR。文字符号闭集出自国标附录：
        # AL 照明配电箱、ALE 应急照明、AP 动力、APE、AW 电能表箱、
        # AT 电源切换、AC 控制、AH、AM、AK、AR。
        re.compile(
            r"^\d{0,2}(?:ALE|APE|AL|AP|AW|AT|AC|AH|AM|AK|AR)"
            r"(?:-?\d{1,3})?$"
        ),
        "GB/T 50786-2012 附录 A（设备文字符号）",
    ),
    KindRule(
        KIND_PHASE_MARK,
        # 相序 L1/L2/L3。L4 以上是结施梁号地盘，不收。
        re.compile(r"^L[123]$"),
        "GB/T 4026-2019（相线字母数字标识）",
    ),
    KindRule(
        KIND_RATING_NOTE,
        # 参数注写：Pn=6kW、Pc=56.7kW、Ic=10.7A、Up≤2.5kV、In≥20kA。
        # 识别语义，不配对、不做区域保护（多在系统图表区）。
        re.compile(
            r"^(?:Pn|Pe|Pc|Ic|In|Iimp|Up|Uc|Un|Ue)\s*[=≥≤]\s*"
            r"\d+(?:\.\d+)?\s*(?:kW|KW|W|kA|KA|A|mA|kV|KV|V)$"
        ),
        "GB/T 50786-2012 11.3（设备参数注写）",
    ),
    KindRule(
        KIND_DIMENSION_PAIR,
        # 桥架/线槽 宽x高：200x100。只认形态，不配几何。
        re.compile(r"^\d{2,4}\s*[x×X]\s*\d{2,4}$"),
        "GB/T 50786-2012 11.5（桥架标注 宽×高）",
    ),
)

#: 院内方言组（可整组停用）：PD 配电箱编法 1PD1、1PD1:n1（箱号:回路）。
#: PD 不在国标附录文字符号表内，换院重标定。
DIALECT_RULES: tuple[KindRule, ...] = (
    KindRule(
        KIND_PANEL_MARK,
        re.compile(r"^\d{0,2}PD\d{0,3}(?::n\d{1,2})?$"),
        "院内方言（PD 配电箱编法，非国标条文）",
    ),
)
DIALECT_RULES_ENABLED = True

PAIRABLE_KINDS = frozenset(
    {KIND_CABLE_SPEC, KIND_CIRCUIT_MARK, KIND_PANEL_MARK, KIND_PHASE_MARK}
)
PROTECTED_KINDS = PAIRABLE_KINDS | {KIND_DIMENSION_PAIR}


def classify_annotation_kind(value: str) -> str:
    return classify_with_rules(
        value,
        STANDARD_RULES,
        DIALECT_RULES,
        dialect_enabled=DIALECT_RULES_ENABLED,
    )
