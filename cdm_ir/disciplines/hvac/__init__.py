"""暖通专业入口。规则由本包 rules/ 提供，观察由 candidates 收集。"""

from cdm_ir.disciplines.hvac.rules.duct_run import RULE_ID as DUCT_RUN_RULE_ID
from cdm_ir.disciplines.hvac.rules.duct_run import identify_duct_runs

DISCIPLINE_ID = "hvac"
CODE_RULE_IDS = (DUCT_RUN_RULE_ID,)

__all__ = ["CODE_RULE_IDS", "DISCIPLINE_ID", "DUCT_RUN_RULE_ID", "identify_duct_runs"]
