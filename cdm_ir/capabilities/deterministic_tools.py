"""Closed-schema adapters for deterministic primitive and spatial operations."""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.primitives.line_kind import line_kind
from cdm_ir.primitives.paper_symbol import (
    confirmed_index_circle,
    paper_circle_role,
)
from cdm_ir.spatial.annotation_kinds import classify_annotation_kind
from cdm_ir.spatial.axis_geometry import (
    apply_matrix,
    distance,
    line_intersection,
    point_in_bbox,
)
from cdm_ir.spatial.cells import axis_segment, rectilinear_cells
from cdm_ir.spatial.dimension_assembly import assemble_dimension_chains
from cdm_ir.spatial.loops import SegmentInput, find_atomic_planar_faces

from .models import CapabilitySpec
from .registry import CapabilityRegistry


SCHEMA = "https://json-schema.org/draft/2020-12/schema"
MAX_SEGMENTS = 500
ALL_SCOPES = (
    "project_ref",
    "drawing_ref",
    "sheet_ref",
    "region_ref",
    "building_ref",
    "storey_ref",
    "discipline",
)
DETERMINISTIC_CAPABILITY_IDS = (
    "deterministic.classify.line_kind",
    "deterministic.classify.paper_symbol",
    "deterministic.classify.annotation_kind",
    "deterministic.compute.geometry",
    "deterministic.compute.rectilinear_cells",
    "deterministic.compute.atomic_faces",
    "deterministic.compute.dimension_chain_consensus",
)

POINT_2 = {
    "type": "array",
    "prefixItems": [{"type": "number"}, {"type": "number"}],
    "items": False,
    "minItems": 2,
    "maxItems": 2,
}
POINT_3 = {
    "type": "array",
    "prefixItems": [
        {"type": "number"},
        {"type": "number"},
        {"type": "number"},
    ],
    "items": False,
    "minItems": 3,
    "maxItems": 3,
}
POINT_2_OR_3 = {"oneOf": [POINT_2, POINT_3]}
BBOX = {
    "type": "array",
    "prefixItems": [
        {"type": "number"},
        {"type": "number"},
        {"type": "number"},
        {"type": "number"},
    ],
    "items": False,
    "minItems": 4,
    "maxItems": 4,
}
MATRIX_4X4 = {
    "type": "array",
    "items": {
        "type": "array",
        "items": {"type": "number"},
        "minItems": 4,
        "maxItems": 4,
    },
    "minItems": 4,
    "maxItems": 4,
}
SOURCE_REF = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"fact_ref": {"type": "string", "minLength": 1}},
}
SEGMENT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["start", "end"],
    "properties": {
        "fact_ref": {"type": "string", "minLength": 1},
        "start": POINT_2,
        "end": POINT_2,
    },
}
EDGE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["start", "end", "length", "source_refs"],
    "properties": {
        "start": POINT_2,
        "end": POINT_2,
        "length": {"type": "number"},
        "source_refs": {"type": "array", "items": SOURCE_REF},
    },
}
FACE = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "object_type",
        "vertices",
        "holes",
        "area",
        "perimeter",
        "bbox",
        "boundary_edges",
        "source_refs",
    ],
    "properties": {
        "schema_version": {"type": "string"},
        "object_type": {"const": "AtomicPlanarFace"},
        "vertices": {"type": "array", "items": POINT_2, "minItems": 3},
        "holes": {
            "type": "array",
            "items": {"type": "array", "items": POINT_2, "minItems": 3},
        },
        "area": {"type": "number"},
        "perimeter": {"type": "number"},
        "bbox": BBOX,
        "boundary_edges": {"type": "array", "items": EDGE},
        "source_refs": {"type": "array", "items": SOURCE_REF},
    },
}
ATOMIC_RESULT = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "object_type",
        "status",
        "face_count",
        "edge_count",
        "input_edge_count",
        "candidate_pair_count",
        "dangling_node_count",
        "pruned_edge_count",
        "pruned_edges",
        "invalid_walk_count",
        "invalid_component_count",
        "dropped_degenerate",
        "snap_tol",
        "faces",
    ],
    "properties": {
        "schema_version": {"type": "string"},
        "object_type": {"const": "AtomicFaceResult"},
        "status": {
            "enum": [
                "resolved",
                "resolved_with_pruned_open_chains",
                "partial_invalid_planar_components",
            ]
        },
        "face_count": {"type": "integer", "minimum": 0},
        "edge_count": {"type": "integer", "minimum": 0},
        "input_edge_count": {"type": "integer", "minimum": 0},
        "candidate_pair_count": {"type": "integer", "minimum": 0},
        "dangling_node_count": {"type": "integer", "minimum": 0},
        "pruned_edge_count": {"type": "integer", "minimum": 0},
        "pruned_edges": {"type": "array", "items": EDGE},
        "invalid_walk_count": {"type": "integer", "minimum": 0},
        "invalid_component_count": {"type": "integer", "minimum": 0},
        "dropped_degenerate": {"type": "integer", "minimum": 0},
        "snap_tol": {"type": "number", "exclusiveMinimum": 0},
        "faces": {"type": "array", "items": FACE},
    },
}


def _object_schema(
    *, required: tuple[str, ...], properties: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "$schema": SCHEMA,
        "type": "object",
        "additionalProperties": False,
        "required": list(required),
        "properties": dict(properties),
    }


LINE_KIND_INPUT = _object_schema(
    required=("tokens",),
    properties={
        "tokens": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 32,
        }
    },
)
LINE_KIND_OUTPUT = _object_schema(
    required=("line_kind",),
    properties={
        "line_kind": {"enum": ["solid", "dashed", "center", "phantom"]}
    },
)
PAPER_SYMBOL_INPUT = _object_schema(
    required=("paper_diameter_mm", "on_axis_extension", "interior_texts"),
    properties={
        "paper_diameter_mm": {"type": "number", "minimum": 0},
        "on_axis_extension": {"type": "boolean"},
        "interior_texts": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 64,
        },
    },
)
PAPER_SYMBOL_OUTPUT = _object_schema(
    required=("role", "confirmed_index_circle"),
    properties={
        "role": {
            "enum": [
                "rebar_tag",
                "axis_bubble",
                "index_circle",
                "detail_symbol",
                "unknown",
            ]
        },
        "confirmed_index_circle": {"type": "boolean"},
    },
)
ANNOTATION_KIND_INPUT = _object_schema(
    required=("value", "discipline"),
    properties={
        "value": {"type": "string"},
        "discipline": {
            "type": ["string", "null"],
            "enum": [
                None,
                "structure",
                "architecture",
                "electrical",
                "hvac",
                "plumbing",
            ],
        },
    },
)
ANNOTATION_KIND_OUTPUT = _object_schema(
    required=("annotation_kind",),
    properties={"annotation_kind": {"type": "string", "minLength": 1}},
)
GEOMETRY_INPUT = _object_schema(
    required=("operation",),
    properties={
        "operation": {
            "enum": [
                "distance",
                "line_intersection",
                "point_in_bbox",
                "apply_matrix",
            ]
        },
        "first": POINT_2,
        "second": POINT_2,
        "a": POINT_2,
        "b": POINT_2,
        "c": POINT_2,
        "d": POINT_2,
        "point": POINT_2_OR_3,
        "bbox": BBOX,
        "matrix": MATRIX_4X4,
    },
)
GEOMETRY_OUTPUT = _object_schema(
    required=("operation", "result"),
    properties={
        "operation": {
            "enum": [
                "distance",
                "line_intersection",
                "point_in_bbox",
                "apply_matrix",
            ]
        },
        "result": {
            "oneOf": [
                {"type": "number"},
                {"type": "boolean"},
                POINT_2,
                POINT_3,
                {"type": "null"},
            ]
        },
    },
)
RECTILINEAR_INPUT = _object_schema(
    required=("segments", "tolerances"),
    properties={
        "segments": {
            "type": "array",
            "items": SEGMENT,
            "maxItems": MAX_SEGMENTS,
        },
        "tolerances": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "axis_tol",
                "cluster_tol",
                "max_gap",
                "min_coverage",
                "min_cell_size",
            ],
            "properties": {
                "axis_tol": {"type": "number", "minimum": 0},
                "cluster_tol": {"type": "number", "minimum": 0},
                "max_gap": {"type": "number", "minimum": 0},
                "min_coverage": {"type": "number", "minimum": 0, "maximum": 1},
                "min_cell_size": {"type": "number", "minimum": 0},
            },
        },
    },
)
RECTILINEAR_OUTPUT = _object_schema(
    required=("accepted_segment_count", "dropped_segment_count", "cells"),
    properties={
        "accepted_segment_count": {"type": "integer", "minimum": 0},
        "dropped_segment_count": {"type": "integer", "minimum": 0},
        "cells": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "schema_version",
                    "object_type",
                    "bbox",
                    "width",
                    "depth",
                    "area",
                    "center",
                    "edge_coverage",
                    "source_refs",
                ],
                "properties": {
                    "schema_version": {"type": "string"},
                    "object_type": {"const": "RectCell"},
                    "bbox": BBOX,
                    "width": {"type": "number"},
                    "depth": {"type": "number"},
                    "area": {"type": "number"},
                    "center": POINT_2,
                    "edge_coverage": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["bottom", "top", "left", "right"],
                        "properties": {
                            name: {"type": "number"}
                            for name in ("bottom", "top", "left", "right")
                        },
                    },
                    "source_refs": {"type": "array", "items": SOURCE_REF},
                },
            },
        },
    },
)
ATOMIC_INPUT = _object_schema(
    required=("segments", "tolerances"),
    properties={
        "segments": {
            "type": "array",
            "items": SEGMENT,
            "maxItems": MAX_SEGMENTS,
        },
        "tolerances": {
            "type": "object",
            "additionalProperties": False,
            "required": ["snap_tol"],
            "properties": {
                "snap_tol": {"type": "number", "exclusiveMinimum": 0}
            },
        },
    },
)
ATOMIC_OUTPUT = _object_schema(
    required=("result",), properties={"result": ATOMIC_RESULT}
)
DIMENSION_ITEM = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "chain_id",
        "orientation",
        "value",
        "chain_role",
        "chain_status",
        "usage",
    ],
    "properties": {
        "chain_id": {"type": "string"},
        "orientation": {"type": "string"},
        "value": {"type": ["number", "string", "null"]},
        "chain_role": {"type": "string"},
        "chain_status": {"type": ["string", "null"]},
        "usage": {"type": ["string", "null"]},
    },
}
DIMENSION_INPUT = _object_schema(
    required=("observations",),
    properties={
        "observations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["drawing_number", "dimensions"],
                "properties": {
                    "drawing_number": {"type": "string"},
                    "dimensions": {"type": "array", "items": DIMENSION_ITEM},
                },
            },
        }
    },
)
CHAIN_MEMBER = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "drawing_number",
        "chain_id",
        "chain_status",
        "usage",
    ],
    "properties": {
        "drawing_number": {"type": "string"},
        "chain_id": {"type": "string"},
        "chain_status": {"type": ["string", "null"]},
        "usage": {"type": ["string", "null"]},
    },
}
DIMENSION_OUTPUT = _object_schema(
    required=("status", "chain_count", "corroborated_count", "chains"),
    properties={
        "status": {"enum": ["assembled", "empty"]},
        "chain_count": {"type": "integer", "minimum": 0},
        "corroborated_count": {"type": "integer", "minimum": 0},
        "chains": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "signature",
                    "orientation",
                    "values",
                    "page_count",
                    "pages",
                    "members",
                    "status",
                ],
                "properties": {
                    "signature": {
                        "type": "array",
                        "prefixItems": [{"type": "string"}],
                        "items": {"type": "integer"},
                        "minItems": 2,
                    },
                    "orientation": {"type": "string"},
                    "values": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 1,
                    },
                    "page_count": {"type": "integer", "minimum": 1},
                    "pages": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "uniqueItems": True,
                    },
                    "members": {
                        "type": "array",
                        "items": CHAIN_MEMBER,
                        "minItems": 1,
                    },
                    "status": {"enum": ["corroborated", "local"]},
                },
            },
        },
    },
)


def register_deterministic_capabilities(registry: CapabilityRegistry) -> None:
    """Register the first deterministic, read-only capability wave."""

    for spec, executor in _capabilities():
        registry.register(spec, executor)


def _spec(
    capability_id: str,
    *,
    category: str,
    purpose: str,
    input_schema: Mapping[str, Any],
    output_schema: Mapping[str, Any],
    consumes: tuple[str, ...],
) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version="1.0.0",
        category=category,
        discipline="common",
        purpose=purpose,
        input_schema=input_schema,
        output_schema=output_schema,
        scopes=ALL_SCOPES,
        prerequisites=(),
        consumes=consumes,
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=10.0,
        validators=("input_schema", "output_schema"),
        invalidation=("capability", "schema", "deterministic_rules"),
        failure_modes=("invalid_input", "computation_rejected"),
        evidence_requirements=("caller_supplied_closed_values",),
        derivation_outputs=("none",),
    )


def _capabilities() -> tuple[tuple[CapabilitySpec, Any], ...]:
    return (
        (
            _spec(
                DETERMINISTIC_CAPABILITY_IDS[0],
                category="deterministic_compute",
                purpose="classify drawing line kind from explicit literal tokens",
                input_schema=LINE_KIND_INPUT,
                output_schema=LINE_KIND_OUTPUT,
                consumes=("literal_tokens",),
            ),
            _execute_line_kind,
        ),
        (
            _spec(
                DETERMINISTIC_CAPABILITY_IDS[1],
                category="deterministic_compute",
                purpose="classify a paper circle and confirm index-circle syntax",
                input_schema=PAPER_SYMBOL_INPUT,
                output_schema=PAPER_SYMBOL_OUTPUT,
                consumes=("paper_symbol_measurements",),
            ),
            _execute_paper_symbol,
        ),
        (
            _spec(
                DETERMINISTIC_CAPABILITY_IDS[2],
                category="deterministic_compute",
                purpose="classify normalized annotation syntax by discipline",
                input_schema=ANNOTATION_KIND_INPUT,
                output_schema=ANNOTATION_KIND_OUTPUT,
                consumes=("annotation_text",),
            ),
            _execute_annotation_kind,
        ),
        (
            _spec(
                DETERMINISTIC_CAPABILITY_IDS[3],
                category="deterministic_compute",
                purpose="run an allowlisted deterministic geometry operation",
                input_schema=GEOMETRY_INPUT,
                output_schema=GEOMETRY_OUTPUT,
                consumes=("geometry_values",),
            ),
            _execute_geometry,
        ),
        (
            _spec(
                DETERMINISTIC_CAPABILITY_IDS[4],
                category="deterministic_extract",
                purpose="extract minimal rectilinear cells from bounded segments",
                input_schema=RECTILINEAR_INPUT,
                output_schema=RECTILINEAR_OUTPUT,
                consumes=("line_segments",),
            ),
            _execute_rectilinear_cells,
        ),
        (
            _spec(
                DETERMINISTIC_CAPABILITY_IDS[5],
                category="deterministic_extract",
                purpose="extract atomic bounded faces from a planar segment arrangement",
                input_schema=ATOMIC_INPUT,
                output_schema=ATOMIC_OUTPUT,
                consumes=("line_segments",),
            ),
            _execute_atomic_faces,
        ),
        (
            _spec(
                DETERMINISTIC_CAPABILITY_IDS[6],
                category="deterministic_compute",
                purpose="assemble cross-sheet consensus for repeated dimension chains",
                input_schema=DIMENSION_INPUT,
                output_schema=DIMENSION_OUTPUT,
                consumes=("dimension_observations",),
            ),
            _execute_dimension_chain_consensus,
        ),
    )


def _execute_line_kind(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    return {"line_kind": line_kind(*parameters["tokens"])}


def _execute_paper_symbol(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    diameter = float(parameters["paper_diameter_mm"])
    on_axis = bool(parameters["on_axis_extension"])
    texts = parameters["interior_texts"]
    return {
        "role": paper_circle_role(diameter, on_axis_extension=on_axis),
        "confirmed_index_circle": confirmed_index_circle(
            diameter,
            on_axis_extension=on_axis,
            interior_texts=texts,
        ),
    }


def _execute_annotation_kind(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    return {
        "annotation_kind": classify_annotation_kind(
            str(parameters["value"]), parameters["discipline"]
        )
    }


def _execute_geometry(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    operation = str(parameters["operation"])
    required = {
        "distance": {"first", "second"},
        "line_intersection": {"a", "b", "c", "d"},
        "point_in_bbox": {"point", "bbox"},
        "apply_matrix": {"point", "matrix"},
    }[operation]
    supplied = set(parameters) - {"operation"}
    if supplied != required:
        raise ValueError(
            f"{operation} requires exactly {sorted(required)}; got {sorted(supplied)}"
        )
    if operation == "distance":
        result: Any = distance(parameters["first"], parameters["second"])
    elif operation == "line_intersection":
        found = line_intersection(
            tuple(parameters["a"]),
            tuple(parameters["b"]),
            tuple(parameters["c"]),
            tuple(parameters["d"]),
        )
        result = list(found) if found is not None else None
    elif operation == "point_in_bbox":
        point = parameters["point"]
        result = point_in_bbox(
            float(point[0]), float(point[1]), tuple(parameters["bbox"])
        )
    else:
        result = list(apply_matrix(parameters["point"], parameters["matrix"]))
    return {"operation": operation, "result": result}


def _source_ref(segment: Mapping[str, Any]) -> dict[str, str]:
    reference = segment.get("fact_ref")
    return {"fact_ref": str(reference)} if reference else {}


def _execute_rectilinear_cells(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    raw_segments = parameters["segments"]
    if len(raw_segments) > MAX_SEGMENTS:
        raise ValueError(f"segments exceeds cap of {MAX_SEGMENTS}")
    tolerances = parameters["tolerances"]
    accepted = []
    for item in raw_segments:
        found = axis_segment(
            item["start"],
            item["end"],
            source_ref=_source_ref(item),
            axis_tol=float(tolerances["axis_tol"]),
        )
        if found is not None:
            accepted.append(found)
    cells = rectilinear_cells(
        accepted,
        cluster_tol=float(tolerances["cluster_tol"]),
        max_gap=float(tolerances["max_gap"]),
        min_coverage=float(tolerances["min_coverage"]),
        min_cell_size=float(tolerances["min_cell_size"]),
    )
    return {
        "accepted_segment_count": len(accepted),
        "dropped_segment_count": len(raw_segments) - len(accepted),
        "cells": [cell.to_record() for cell in cells],
    }


def _execute_atomic_faces(parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    del context
    raw_segments = parameters["segments"]
    if len(raw_segments) > MAX_SEGMENTS:
        raise ValueError(f"segments exceeds cap of {MAX_SEGMENTS}")
    segments = [
        SegmentInput(
            start=tuple(item["start"]),
            end=tuple(item["end"]),
            source_ref=_source_ref(item),
        )
        for item in raw_segments
    ]
    result = find_atomic_planar_faces(
        segments, snap_tol=float(parameters["tolerances"]["snap_tol"])
    )
    return {"result": result.to_record()}


def _execute_dimension_chain_consensus(
    parameters: Mapping[str, Any],
    context: Any = None,
) -> dict[str, Any]:
    del context
    return assemble_dimension_chains(parameters["observations"])


__all__ = [
    "DETERMINISTIC_CAPABILITY_IDS",
    "MAX_SEGMENTS",
    "register_deterministic_capabilities",
]
