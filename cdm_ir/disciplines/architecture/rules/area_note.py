"""兼容再导出。实现已迁至 ``cdm_ir.disciplines.architecture.extractors.area_note``。"""

from cdm_ir.disciplines.architecture.extractors.area_note import *  # noqa: F403
import cdm_ir.disciplines.architecture.extractors.area_note as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
