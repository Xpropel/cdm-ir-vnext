"""通道A：文字语义通道（LLM 主导）与读图协奏器。

双通道读图架构 v2 中的文字系统读者：S0 编目、S1 立基准、S2 表格
结构化与条款提取。产物统一落盘项目输出的 knowledge/ 目录，供
observations（levels）与 assertions 层作为先验消费。
"""

from .datums import extract_project_datums, load_project_datums
from .entity_refs import (
    backfill_reading_entity_refs,
    load_document_source_index,
)
from .notes import extract_notes_rules
from .orchestrator import finalize_reading_trace, run_reading_stages
from .rebar_notation import collect_pingfa_candidates, parse_pingfa_annotations
from .schedules import (
    build_structured_tables,
    load_structured_tables,
    pile_schedule_top_elevations,
    storey_table_derived_elevations,
)

__all__ = [
    "backfill_reading_entity_refs",
    "build_structured_tables",
    "collect_pingfa_candidates",
    "extract_notes_rules",
    "extract_project_datums",
    "finalize_reading_trace",
    "load_document_source_index",
    "load_project_datums",
    "load_structured_tables",
    "parse_pingfa_annotations",
    "pile_schedule_top_elevations",
    "run_reading_stages",
    "storey_table_derived_elevations",
]
