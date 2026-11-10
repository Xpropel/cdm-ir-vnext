"""装配层查询面。不替代 L4.5 ``cdm_ir.bindings`` 槽位核。"""

from .view import (
    ASSEMBLY_LAYER_KEY,
    BASIS_LEVELS,
    EDGE_STATUSES,
    EDGE_TYPES,
    FORBIDDEN_BASIS,
    IDENTITY_KEYS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    AssemblyEdge,
    AssemblyView,
    assembly_edge_schema,
    endpoint_has_identity,
    validate_assembly_edge,
)

__all__ = [
    "ASSEMBLY_LAYER_KEY",
    "BASIS_LEVELS",
    "EDGE_STATUSES",
    "EDGE_TYPES",
    "FORBIDDEN_BASIS",
    "IDENTITY_KEYS",
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "AssemblyEdge",
    "AssemblyView",
    "assembly_edge_schema",
    "endpoint_has_identity",
    "validate_assembly_edge",
]
