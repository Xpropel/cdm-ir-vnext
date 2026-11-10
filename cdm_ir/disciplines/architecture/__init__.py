"""建筑专业入口。身份实现在 extractors/，旧 rules/ 路径再导出。"""

from cdm_ir.disciplines.architecture.extractors.door import identify_door_windows
from cdm_ir.disciplines.architecture.extractors.wall_leaf import identify_wall_leaves
from cdm_ir.disciplines.architecture.rules import CODE_RULE_IDS

DISCIPLINE_ID = "architecture"

__all__ = [
    "CODE_RULE_IDS",
    "DISCIPLINE_ID",
    "identify_door_windows",
    "identify_wall_leaves",
]
