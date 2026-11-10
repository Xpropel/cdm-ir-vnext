"""电气专业命名规则。能钉死的写在这里，宜/方言进审查卡。"""

from cdm_ir.disciplines.electrical.rules.circuit_symbol import (
    RULE_ID,
    identify_circuit_symbols,
    kind_for_symbol,
    legend_kinds,
    signature_covers,
)
from cdm_ir.disciplines.electrical.rules.device_kinds import kind_from_device_name

__all__ = [
    "RULE_ID",
    "identify_circuit_symbols",
    "kind_for_symbol",
    "kind_from_device_name",
    "legend_kinds",
    "signature_covers",
]
