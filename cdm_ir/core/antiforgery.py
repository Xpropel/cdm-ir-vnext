"""文本防伪：结论必须逐字出现在证据文本里，数值必须能在证据中找到。

原在 reading/common.py；llm.task_runner 与 reading 各通道共用，
下沉到 core 以消除 llm ↔ reading 的循环引用。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

# AutoCAD 文字控制码 → 渲染字符。%%% 是转义的百分号本身；
# %%U/%%O 是下划线/上划线开关，渲染时不产生字符。
_ACAD_CONTROL_CODES = {
    "%": "%",
    "p": "±",
    "P": "±",
    "d": "°",
    "D": "°",
    "c": "Ø",
    "C": "Ø",
    "u": "",
    "U": "",
    "o": "",
    "O": "",
}
_ACAD_CONTROL_RE = re.compile(r"%%([%pPdDcCuUoO])")


def normalise_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value))
    text = _ACAD_CONTROL_RE.sub(
        lambda match: _ACAD_CONTROL_CODES[match.group(1)], text
    )
    return re.sub(r"\s+", " ", text).strip()


def compact_text(value: str) -> str:
    """关键词匹配用：归一化后去除所有空白。"""

    return re.sub(r"\s+", "", normalise_text(value))


SIGNED_DECIMAL_RE = re.compile(r"[-−±+＋]?\d+(?:\.\d+)?")
RANGE_SEPARATOR = r"[-—–~～至到]"
BARE_NUMERIC_RANGE_RE = re.compile(
    rf"(?<![A-Za-z0-9.])[-+±＋−]?\d+(?:\.\d+)?\s*{RANGE_SEPARATOR}\s*[-+±＋−]?\d+(?:\.\d+)?"
)
# 构件/楼层词后接任何范围符（含连字符）都是范围（"基础顶-8.400"）；
# 但"标高/高程"后接连字符是负号（"梁顶标高-0.700"是负标高），
# 只有显式范围符（~至到等）才按范围剥离。
PREFIXED_ELEVATION_RE = re.compile(
    rf"(?:基础顶|基础底|屋面|地下室|楼面|层|梁顶|柱顶|板顶|桩顶|承台顶)"
    rf"\s*{RANGE_SEPARATOR}\s*[-+±＋−]?\d+(?:\.\d+)?"
)
ELEVATION_WORD_RANGE_RE = re.compile(
    r"(?:标高|高程)\s*[—–~～至到]\s*[-+±＋−]?\d+(?:\.\d+)?"
)
# 「4.450标高~8.950」/「4.450标高-8.950标高」整段是范围，两端都不是单点。
LABELED_NUMERIC_RANGE_RE = re.compile(
    rf"[-+±＋−]?\d+(?:\.\d+)?\s*(?:标高|高程)\s*{RANGE_SEPARATOR}"
    rf"\s*[-+±＋−]?\d+(?:\.\d+)?(?:\s*(?:标高|高程))?"
)
STOREY_HEIGHT_RE = re.compile(
    r"(?:层高|(?:[一二三四五六七八九十两零\d]+层)(?:为|高))"
    r"\s*[-+±＋−]?\d+(?:\.\d+)?\s*(?:m|M|米)?"
)


def strip_range_expressions(text: str) -> str:
    """抹掉标高范围与层高数字，避免把范围端点或层高读成单点标高。"""

    cleaned = LABELED_NUMERIC_RANGE_RE.sub(" ", str(text))
    cleaned = BARE_NUMERIC_RANGE_RE.sub(" ", cleaned)
    cleaned = PREFIXED_ELEVATION_RE.sub(" ", cleaned)
    cleaned = ELEVATION_WORD_RANGE_RE.sub(" ", cleaned)
    return STOREY_HEIGHT_RE.sub(" ", cleaned)


def _numbers_from_token(token: str, text: str, start: int) -> tuple[float, ...]:
    token = token.replace("−", "-").replace("＋", "+")
    sign_only = token[:1] in {"-", "+", "±"}
    try:
        magnitude = float(token.lstrip("+-±"))
    except ValueError:
        return ()
    if token.startswith("-"):
        previous = text[start - 1] if start > 0 else ""
        if previous and (
            previous.isalnum() or "\u4e00" <= previous <= "\u9fff"
        ):
            # 汉字/字母后的连字符默认当范围分隔（"基础顶-8.400"非负值）。
            # 例外："标高/高程"一词后紧跟的负号是符号本身（"梁顶标高-0.700"
            # 是负标高），除非数字后又接"标高/高程"——那是范围的第二端点
            # （"4.450标高-8.950标高"）。
            end = start + len(token)
            follows = text[end : end + 2]
            if (
                text[max(0, start - 2) : start] in ("标高", "高程")
                and follows not in ("标高", "高程")
            ):
                return (-magnitude,)
            return (magnitude,)
        return (-magnitude,)
    if token.startswith("±"):
        return (magnitude, -magnitude)
    if sign_only:
        return (magnitude,)
    return (magnitude,)


def number_supported_by_texts(value: float, texts: Iterable[str]) -> bool:
    """数值防伪：数值必须能在给定证据文本中逐字找到（允许符号归一化）。

    无符号 token 只认证正值；``±`` 认证双边。汉字/字母后的连字符当作
    范围分隔，不把 ``基础顶-8.400`` 读成 −8.400。
    """

    for raw in texts:
        text = strip_range_expressions(str(raw))
        for match in SIGNED_DECIMAL_RE.finditer(text):
            numbers = _numbers_from_token(match.group(0), text, match.start())
            if any(abs(value - number) <= 1e-6 for number in numbers):
                return True
    return False


def text_supported_by_texts(value: str, texts: Iterable[str]) -> bool:
    """文本防伪：结论文本必须逐字出现在某条证据里。

    字母数字串要求词界，避免 ``C30`` 支撑 ``C300``、``30`` 支撑 ``C30``。
    非汉字、非数字且长度小于 2 的针不通过。
    """

    needle = compact_text(value)
    if not needle:
        return False
    if len(needle) < 2 and not needle.isdigit() and not _has_cjk(needle):
        return False
    if _is_alnum_token(needle):
        pattern = re.compile(rf"(?<![0-9A-Za-z]){re.escape(needle)}(?![0-9A-Za-z])")
        return any(pattern.search(compact_text(str(text))) for text in texts)
    return any(needle in compact_text(str(text)) for text in texts)


def _is_alnum_token(value: str) -> bool:
    """仅纯 ASCII 字母数字串需要词界防护（如 C30 不得支撑 C300）。

    汉字在 Python 里也算 ``isalnum``，若误入词界路径，紧跟条款编号的
    中文针脚（如 ``8.1用于本工程``）会被数字前缀误杀。"""

    return bool(value) and all(
        ch.isascii() and ch.isalnum() for ch in value
    )


def _has_cjk(value: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in value)
