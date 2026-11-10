"""图线分类的兼容导出。

唯一实现位于 :mod:`cdm_ir.primitives.line_kind`，使 spatial 层无需
反向依赖 observations。
"""

from cdm_ir.primitives.line_kind import (
    KIND_CENTER,
    KIND_DASHED,
    KIND_PHANTOM,
    KIND_SOLID,
    RULE_ID,
    is_hidden,
    line_kind,
)

__all__ = [
    "KIND_CENTER",
    "KIND_DASHED",
    "KIND_PHANTOM",
    "KIND_SOLID",
    "RULE_ID",
    "is_hidden",
    "line_kind",
]
