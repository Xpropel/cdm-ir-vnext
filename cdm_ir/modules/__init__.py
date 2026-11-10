"""Project module system: one registry, one runner, three run modes.

Packages declare the operations they own in ``<package>/module.py``.
The execution graph lives in ``cdm_ir.pipeline.units``; the runner composes it.
"""

from cdm_ir.pipeline.units import (
    COMPONENTS,
    UNITS,
    default_pipeline_ids,
    get_unit,
    inventory_payload,
)

__all__ = [
    "COMPONENTS",
    "UNITS",
    "default_pipeline_ids",
    "get_unit",
    "inventory_payload",
]
