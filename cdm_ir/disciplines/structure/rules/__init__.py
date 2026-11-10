"""结构专业已落地的代码规则。身份实现在 extractors，此处再导出。"""

from cdm_ir.disciplines.structure import (
    CODE_RULE_IDS,
    identify_slabs,
    identify_wall_bands,
)

__all__ = ["CODE_RULE_IDS", "identify_slabs", "identify_wall_bands"]
