"""兼容再导出。表内格子文字仍属门窗表提取器私有，不升格 common。"""

from cdm_ir.disciplines.architecture.extractors._schedule_table_text import *  # noqa: F403
import cdm_ir.disciplines.architecture.extractors._schedule_table_text as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
