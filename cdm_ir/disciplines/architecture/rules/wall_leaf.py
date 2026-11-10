"""兼容再导出。实现已迁至 ``cdm_ir.disciplines.architecture.extractors.wall_leaf``。"""

from cdm_ir.disciplines.architecture.extractors.wall_leaf import *  # noqa: F403
import cdm_ir.disciplines.architecture.extractors.wall_leaf as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
