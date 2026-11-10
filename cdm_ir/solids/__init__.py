"""3D 实体查询面。不替代 L7 ``cdm_ir.geometry`` 网格器。"""

from .view import (
    COMPLETE_LIKE,
    GEOMETRY_STATUSES,
    SCHEMA_ID,
    SCHEMA_VERSION,
    SOLID_LAYER_KEY,
    SOLID_TYPES,
    STOOD_UP,
    Z_STATUSES,
    SolidObject,
    SolidView,
    absolute_z_overlay,
    is_zero_height,
    solid_object_schema,
    validate_solid_object,
)

__all__ = [
    "COMPLETE_LIKE",
    "GEOMETRY_STATUSES",
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "SOLID_LAYER_KEY",
    "SOLID_TYPES",
    "STOOD_UP",
    "Z_STATUSES",
    "SolidObject",
    "SolidView",
    "absolute_z_overlay",
    "is_zero_height",
    "solid_object_schema",
    "validate_solid_object",
]
