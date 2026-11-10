"""层高表收割：实现已迁 ``cdm_ir.extractors.common.storey_height``。"""

from cdm_ir.extractors.common.storey_height import *  # noqa: F403
from cdm_ir.extractors.common import storey_height as _canonical


def __getattr__(name: str):
    return getattr(_canonical, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_canonical)))
