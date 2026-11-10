"""结构专业身份提取器。wave-3 再登记到 ``cdm_ir.extractors``。

本包 ``__init__`` 不急加载子模块，避免 ``observations.frames`` 再导出
与 ``disciplines.structure`` 入口互相进口。
"""

from __future__ import annotations

from typing import Any

EXTRACTOR_IDS = (
    "slab_extractor",
    "beam_extractor",
    "column_extractor",
    "structure_wall_band_extractor",
    "structure_schedule_row_extractor",
    "structure_general_rules",
    "structure_scope_binding",
    "structure_reinforcement_extractor",
    "structure_concrete_durability_extractor",
    "structure_foundation_extractor",
    "structure_detail_opening_extractor",
    "structure_load_seismic_extractor",
    "structure_steel_industrial_extractor",
)

__all__ = [
    "EXTRACTOR_IDS",
    "EXTRACTOR_MANIFESTS",
    "bind_leaders",
    "identify_slabs",
    "identify_wall_bands",
    "pair_beam_runs",
]


def __getattr__(name: str) -> Any:
    if name == "identify_slabs":
        from .slab import identify_slabs as value
    elif name == "identify_wall_bands":
        from .wall_band import identify_wall_bands as value
    elif name == "pair_beam_runs":
        from .beam import pair_beam_runs as value
    elif name == "bind_leaders":
        from .beam import bind_leaders as value
    elif name == "EXTRACTOR_MANIFESTS":
        from .beam import MANIFEST as BEAM_MANIFEST
        from .column import MANIFEST as COLUMN_MANIFEST
        from .concrete_durability import MANIFEST as CONCRETE_DURABILITY_MANIFEST
        from .detail_opening import MANIFEST as DETAIL_OPENING_MANIFEST
        from .foundation import MANIFEST as FOUNDATION_MANIFEST
        from .general_rules import MANIFEST as GENERAL_RULES_MANIFEST
        from .load_seismic import MANIFEST as LOAD_SEISMIC_MANIFEST
        from .reinforcement import MANIFEST as REINFORCEMENT_MANIFEST
        from .schedule_row import MANIFEST as SCHEDULE_ROW_MANIFEST
        from .scope_binding import MANIFEST as SCOPE_BINDING_MANIFEST
        from .slab import MANIFEST as SLAB_MANIFEST
        from .steel_industrial import MANIFEST as STEEL_INDUSTRIAL_MANIFEST
        from .wall_band import MANIFEST as WALL_BAND_MANIFEST

        value = (
            SLAB_MANIFEST,
            BEAM_MANIFEST,
            COLUMN_MANIFEST,
            WALL_BAND_MANIFEST,
            SCHEDULE_ROW_MANIFEST,
            GENERAL_RULES_MANIFEST,
            SCOPE_BINDING_MANIFEST,
            REINFORCEMENT_MANIFEST,
            CONCRETE_DURABILITY_MANIFEST,
            FOUNDATION_MANIFEST,
            DETAIL_OPENING_MANIFEST,
            LOAD_SEISMIC_MANIFEST,
            STEEL_INDUSTRIAL_MANIFEST,
        )
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return value
