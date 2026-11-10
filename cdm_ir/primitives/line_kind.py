"""图线种类（国标图面语法，不是某院颜色表）。

线型名、图层名只是编码。本模块把字面归成四种画法类，当作证据，
不当唯一门槛，也不给构件贴身份。

- 实线：看得见或剖到的轮廓。
- 虚线：不可见。虚线不是“这是板”。
- 点划：轴线 / 中心线。须先于“DASH”判断，避免把 DASHDOT 当成虚线。
- 双点划：预应力束或改建图里的原有结构；先绑图种再解释。
"""

from __future__ import annotations

import re

RULE_ID = "line_kind"

KIND_SOLID = "solid"
KIND_DASHED = "dashed"
KIND_CENTER = "center"
KIND_PHANTOM = "phantom"

_PHANTOM_TOKENS = ("PHANTOM", "DASHDOTDOT", "双点")
_CENTER_TOKENS = ("CENTER", "DASHDOT", "点划", "CENTERLINE")
_DASHED_TOKENS = ("HIDDEN", "DASHED", "虚")
_BARE_DASH = re.compile(r"(?<![A-Z])DASH(?!DOT)")


def line_kind(*tokens: str) -> str:
    """把线型/图层字面归成画法类。分类器，不是身份函数。"""

    raw = " ".join(str(token or "") for token in tokens).upper()
    if any(token in raw for token in _PHANTOM_TOKENS):
        return KIND_PHANTOM
    if any(token in raw for token in _CENTER_TOKENS):
        return KIND_CENTER
    if any(token in raw for token in _DASHED_TOKENS) or _BARE_DASH.search(raw):
        return KIND_DASHED
    return KIND_SOLID


def is_hidden(*tokens: str) -> bool:
    return line_kind(*tokens) == KIND_DASHED
