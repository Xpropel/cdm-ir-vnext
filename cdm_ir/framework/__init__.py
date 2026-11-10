"""Framework-level module catalog for CDM-IR."""

from .catalog import (
    MODULES,
    ModuleSpec,
    catalog_stats,
    children_of,
    get_module,
    iter_leaves,
    lineage,
    modules_in_band,
)

__all__ = [
    "MODULES",
    "ModuleSpec",
    "catalog_stats",
    "children_of",
    "get_module",
    "iter_leaves",
    "lineage",
    "modules_in_band",
]
