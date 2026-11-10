"""索引圈：实现已迁 ``cdm_ir.extractors.common.index_bubble``（GB 图面语法）。"""

from cdm_ir.extractors.common.index_bubble import *  # noqa: F403
from cdm_ir.extractors.common import index_bubble as _canonical


def __getattr__(name: str):
    return getattr(_canonical, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_canonical)))
