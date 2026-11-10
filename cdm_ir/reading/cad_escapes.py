"""DWG 文字流转义：知识卡《平法-梁》第 0 节的代码侧镜像。

语法教学只在卡里。读图层防伪与标注提取器共用这一份，禁止再抄一张表。
"""

from __future__ import annotations

import re
import unicodedata


GRADE_ESCAPE_RE = re.compile(r"%%13([0-3])")
GRADE_CANON = {"0": "A", "1": "B", "2": "C", "3": "D"}
GRADE_CHAR_CANON = {
    "\ue530": "A",
    "\ue531": "B",
    "\ue532": "C",
    "\ue533": "D",
    "\x84": "U",
}
CAD_PERCENT_CODES = {
    "%%c": "Ø",
    "%%C": "Ø",
    "%%d": "°",
    "%%D": "°",
    "%%p": "±",
    "%%P": "±",
}
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def apply_grade_escapes(value: str) -> str:
    text = GRADE_ESCAPE_RE.sub(lambda match: GRADE_CANON[match.group(1)], str(value))
    return "".join(GRADE_CHAR_CANON.get(character, character) for character in text)


def apply_cad_percent_codes(value: str) -> str:
    text = str(value)
    for source, target in CAD_PERCENT_CODES.items():
        text = text.replace(source, target)
    return text


def canonical_text(value: str, *, keep_spaces: bool = False) -> str:
    """转义→级别字母，×/X→x，全角→半角。

    ``keep_spaces=True`` 保留空格作分隔，供展示与跨页对账。
    """

    text = unicodedata.normalize("NFKC", str(value or ""))
    text = apply_cad_percent_codes(text)
    text = apply_grade_escapes(text)
    text = CONTROL_CHAR_RE.sub("", text)
    text = re.sub(r"(?<=\d)\s*[X×]\s*(?=\d)", "x", text)
    text = text.replace("；", ";").replace("：", ":").replace("×", "x")
    text = text.replace("−", "-").replace("—", "-").replace("＋", "+")
    if keep_spaces:
        return re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+", "", text)
