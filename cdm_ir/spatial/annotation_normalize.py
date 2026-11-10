"""标注字面规范化：共用读图层的转义表，不再另写一份。"""

from __future__ import annotations

from cdm_ir.reading.cad_escapes import canonical_text


def normalize_annotation_text(value: str) -> str:
    """展示用归一：保留空格，转义还原，清控制字符。"""

    return canonical_text(value, keep_spaces=True)


def compact_annotation_text(value: str) -> str:
    return canonical_text(value, keep_spaces=False)
