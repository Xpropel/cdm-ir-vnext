"""Lossless-enough CAD text normalization for reinforcement notation.

Unlike display rendering, this module keeps steel grade information.  A bare ``Φ``
only states diameter and therefore normalizes to ``U`` (unknown grade), while
``%%132`` deterministically normalizes to ``C``/HRB400.
"""

from __future__ import annotations

import re
import unicodedata


GRADE_CODE_TO_NAME: dict[str, str | None] = {
    "A": "HPB300",
    "B": "HRB335",
    "C": "HRB400",
    "D": "HRB500",
    "U": None,
}
GRADE_NAME_TO_CODE = {
    name: code for code, name in GRADE_CODE_TO_NAME.items() if name is not None
}
GRADE_ESCAPE_TO_CODE = {
    "0": "A",
    "1": "B",
    "2": "C",
    "3": "D",
}
GRADE_CHAR_TO_CODE = {
    "\ue530": "A",
    "\ue531": "B",
    "\ue532": "C",
    "\ue533": "D",
    "\x84": "U",
    "Φ": "U",
    "φ": "U",
    "Ø": "U",
    "ø": "U",
}

_GRADE_ESCAPE_RE = re.compile(r"%%13([0-3])")
_GRADE_NAME_RE = re.compile(
    r"(?i)(?<![A-Z0-9])(HPB300|HRB335|HRB400|HRB500)(?![A-Z0-9])"
)
_CAD_HEIGHT_RE = re.compile(r"\\H[^;]*;")
_CAD_FONT_RE = re.compile(r"\\[Ff][^;]*;")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def normalize_cad_rebar_text(value: str, *, keep_spaces: bool = True) -> str:
    """Normalize CAD escapes, Unicode variants and punctuation.

    The output uses ``A/B/C/D/U`` only at positions that originally carried a grade
    or diameter symbol.  Unknown CAD formatting switches are not broadly stripped;
    unsupported content must remain visible to the parser and ultimately be reported
    as unparsed.
    """

    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("\\P", ";").replace("\\p", ";")
    text = text.replace("\\L", "").replace("\\l", "")
    text = text.replace("\\O", "").replace("\\o", "")
    text = _CAD_HEIGHT_RE.sub("", text)
    text = _CAD_FONT_RE.sub("", text)
    text = _GRADE_ESCAPE_RE.sub(
        lambda match: GRADE_ESCAPE_TO_CODE[match.group(1)], text
    )
    text = "".join(GRADE_CHAR_TO_CODE.get(character, character) for character in text)
    text = _GRADE_NAME_RE.sub(
        lambda match: GRADE_NAME_TO_CODE[match.group(1).upper()], text
    )
    text = text.replace("%%c", "U").replace("%%C", "U")
    text = text.replace("；", ";").replace("：", ":")
    text = text.replace("（", "(").replace("）", ")")
    text = text.replace("，", ",").replace("、", ",")
    text = text.replace("＠", "@").replace("／", "/")
    text = text.replace("＋", "+").replace("＝", "=")
    text = text.replace("≥", ">=").replace("≤", "<=")
    text = text.replace("＞", ">").replace("＜", "<")
    text = text.replace("−", "-").replace("—", "-").replace("–", "-")
    text = text.replace("×", "x")
    text = _CONTROL_RE.sub("", text)
    text = text.strip("{}")
    if keep_spaces:
        return re.sub(r"[\t\r\n ]+", " ", text).strip()
    return re.sub(r"\s+", "", text)


def grade_name(code: str | None) -> str | None:
    """Return the grade name encoded by a normalized symbol."""

    if code is None:
        return None
    return GRADE_CODE_TO_NAME.get(str(code).upper())


__all__ = [
    "GRADE_CHAR_TO_CODE",
    "GRADE_CODE_TO_NAME",
    "GRADE_ESCAPE_TO_CODE",
    "GRADE_NAME_TO_CODE",
    "grade_name",
    "normalize_cad_rebar_text",
]
