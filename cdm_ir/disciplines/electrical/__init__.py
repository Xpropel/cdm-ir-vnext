"""电气专业入口。规则由本包 rules/ 提供，观察由 candidates 收集。"""

from cdm_ir.disciplines.electrical.rules.circuit_symbol import RULE_ID as CIRCUIT_SYMBOL_RULE_ID
from cdm_ir.disciplines.electrical.rules.circuit_symbol import identify_circuit_symbols
from cdm_ir.disciplines.electrical.rules.device_blocks import RULE_ID as DEVICE_BLOCKS_RULE_ID

DISCIPLINE_ID = "electrical"
CODE_RULE_IDS = (CIRCUIT_SYMBOL_RULE_ID, DEVICE_BLOCKS_RULE_ID)

__all__ = ["CODE_RULE_IDS", "DISCIPLINE_ID", "identify_circuit_symbols"]
