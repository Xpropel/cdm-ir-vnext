"""兼容再导出。实现已迁至 ``cdm_ir.disciplines.architecture.extractors.door_window_schedule``。"""

from cdm_ir.disciplines.architecture.extractors.door_window_schedule import *  # noqa: F403
import cdm_ir.disciplines.architecture.extractors.door_window_schedule as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
