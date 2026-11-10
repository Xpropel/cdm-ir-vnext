"""兼容再导出。实现已迁至 ``extractors.wall_leaf_resolver``（同一 ``wall_leaf_extractor`` 单元）。"""

from cdm_ir.disciplines.architecture.extractors.wall_leaf_resolver import *  # noqa: F403
import cdm_ir.disciplines.architecture.extractors.wall_leaf_resolver as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
