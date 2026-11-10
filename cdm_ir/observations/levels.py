"""语义标高：实现已迁 ``cdm_ir.extractors.common.level_elevation``。"""

from cdm_ir.extractors.common.level_elevation import *  # noqa: F403
from cdm_ir.extractors.common import level_elevation as _canonical


def __getattr__(name: str):
    return getattr(_canonical, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_canonical)))
