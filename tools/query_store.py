#!/usr/bin/env python3
"""Query the normalized CDM-IR reference database."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.storage import (
    find_objects_in_bbox,
    object_neighbors,
    read_indexed_object,
    read_indexed_relation,
    read_reference_chunk,
    search_indexed_objects,
    search_property_index,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    subparsers = parser.add_subparsers(dest="operation", required=True)

    get_parser = subparsers.add_parser("get")
    get_parser.add_argument("object_id")

    search_parser = subparsers.add_parser("search")
    search_parser.add_argument("text")
    search_parser.add_argument("--object-type", action="append", default=[])
    search_parser.add_argument("--limit", type=int, default=20)

    neighbor_parser = subparsers.add_parser("neighbors")
    neighbor_parser.add_argument("object_id")
    neighbor_parser.add_argument("--relation-type")
    neighbor_parser.add_argument("--limit", type=int, default=100)

    relation_parser = subparsers.add_parser("relation")
    relation_parser.add_argument("relation_id")

    property_parser = subparsers.add_parser("property")
    property_parser.add_argument("property_name")
    property_parser.add_argument("--value")
    property_parser.add_argument("--limit", type=int, default=20)

    spatial_parser = subparsers.add_parser("spatial")
    spatial_parser.add_argument("bbox", nargs="+", type=float)
    spatial_parser.add_argument("--coordinate-frame")
    spatial_parser.add_argument("--limit", type=int, default=100)

    chunk_parser = subparsers.add_parser("chunk")
    chunk_parser.add_argument("reference_chunk_id")

    arguments = parser.parse_args()
    if arguments.operation == "get":
        result = read_indexed_object(arguments.database, arguments.object_id)
    elif arguments.operation == "search":
        result = search_indexed_objects(
            arguments.database,
            arguments.text,
            object_types=arguments.object_type,
            limit=arguments.limit,
        )
    elif arguments.operation == "neighbors":
        result = object_neighbors(
            arguments.database,
            arguments.object_id,
            relation_type=arguments.relation_type,
            limit=arguments.limit,
        )
    elif arguments.operation == "relation":
        result = read_indexed_relation(
            arguments.database,
            arguments.relation_id,
        )
    elif arguments.operation == "property":
        result = search_property_index(
            arguments.database,
            arguments.property_name,
            property_value=arguments.value,
            limit=arguments.limit,
        )
    elif arguments.operation == "spatial":
        result = find_objects_in_bbox(
            arguments.database,
            arguments.bbox,
            coordinate_frame_ref=arguments.coordinate_frame,
            limit=arguments.limit,
        )
    else:
        result = read_reference_chunk(
            arguments.database,
            arguments.reference_chunk_id,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
