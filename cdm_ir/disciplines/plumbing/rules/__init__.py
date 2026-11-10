"""给排水命名规则。能钉死的写在这里，宜/方言进出版审查卡。"""

from cdm_ir.disciplines.plumbing.rules.pipe_run import (
    RULE_ID,
    SYSTEM_DRAINAGE,
    SYSTEM_FIRE,
    SYSTEM_SPRINKLER,
    SYSTEM_WATER,
    identify_drainage_mains,
    identify_fire_protection_mains,
    identify_pipe_runs,
    identify_sprinkler_mains,
    identify_water_supply_mains,
)

__all__ = [
    "RULE_ID",
    "SYSTEM_DRAINAGE",
    "SYSTEM_FIRE",
    "SYSTEM_SPRINKLER",
    "SYSTEM_WATER",
    "identify_drainage_mains",
    "identify_fire_protection_mains",
    "identify_pipe_runs",
    "identify_sprinkler_mains",
    "identify_water_supply_mains",
]
