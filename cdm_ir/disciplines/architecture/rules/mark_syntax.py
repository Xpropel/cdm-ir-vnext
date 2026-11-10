"""门窗类型编号的共享词法层。

本模块只证明文字满足“稳定字母族 + 可选连字符 + 数字 + 可选字母后缀”。
它不根据字母族判断门或窗，也不单独证明图面上存在门窗：平面仍须命中
开启弧/扇线的规定注写位，门窗表仍须命中编号列和表行拓扑。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Literal


MarkClassHint = Literal["door", "window", "combined"]

# 这些集合只表达常见编号族的填充类别提示，不参与 ``is_type_mark``。
# 未列出的稳定字母族仍是合法句法，并由唯一开启几何决定类别。
_DOOR_HINT_FAMILIES = frozenset(
    {
        "D",
        "DR",
        "FD",
        "FJM",
        "FM",
        "GFM",
        "M",
        "MM",
        "SD",
    }
)
_WINDOW_HINT_FAMILIES = frozenset({"BYC", "C", "GC", "LC", "W", "WD"})
_COMBINED_HINT_FAMILIES = frozenset({"CM", "MC", "MLC"})
# 防火门必须有门弧等门几何；单独一条窗扇线不足以把它强转成门。
_SASH_ONLY_DOOR_HINT_BLOCKLIST = frozenset({"FJM", "FM", "GFM"})


TYPE_MARK_RE = re.compile(
    r"^(?P<family>[A-Z]+)\s*(?P<separator>-?)\s*"
    r"(?P<body>\d+)(?P<suffix>[A-Z]?)$",
    re.IGNORECASE,
)


def match_type_mark(value: Any) -> re.Match[str] | None:
    """返回纯句法匹配；调用方必须另行提供门窗上下文。"""

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return None
    return TYPE_MARK_RE.fullmatch(text)


def normalize_type_mark(value: Any) -> str | None:
    """把已命中的编号归一为大写紧凑写法，并保留显式连字符。"""

    match = match_type_mark(value)
    if match is None:
        return None
    separator = "-" if match.group("separator") else ""
    return (
        f"{match.group('family').upper()}{separator}{match.group('body')}"
        f"{match.group('suffix').upper()}"
    )


def is_type_mark_syntax(value: Any) -> bool:
    """是否满足门窗类型编号词法；不表示已识别为门窗对象。"""

    return match_type_mark(value) is not None


def type_mark_family(value: Any) -> str | None:
    """返回归一化字母族；未知族同样返回，不做闭集过滤。"""

    match = match_type_mark(value)
    return match.group("family").upper() if match is not None else None


def class_hint(value: Any) -> MarkClassHint | None:
    """返回常见编号族的非排他类别提示，未知族返回 ``None``。"""

    family = type_mark_family(value)
    if family in _DOOR_HINT_FAMILIES:
        return "door"
    if family in _WINDOW_HINT_FAMILIES:
        return "window"
    if family in _COMBINED_HINT_FAMILIES:
        return "combined"
    return None


def allows_sash_door_hint(value: Any) -> bool:
    """是否允许唯一窗扇线按常见非防火门族表达推拉门。"""

    family = type_mark_family(value)
    return class_hint(value) == "door" and family not in _SASH_ONLY_DOOR_HINT_BLOCKLIST


__all__ = [
    "MarkClassHint",
    "TYPE_MARK_RE",
    "allows_sash_door_hint",
    "class_hint",
    "is_type_mark_syntax",
    "match_type_mark",
    "normalize_type_mark",
    "type_mark_family",
]
