#!/usr/bin/env python3
"""Query compact identities, hashes and relations from a source registry."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY_DIR = PROJECT_ROOT / "outputs" / "测试图" / "source-registry"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.source import READINESS_STATES, SourceFactAccess


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--registry-dir",
        type=Path,
        default=DEFAULT_REGISTRY_DIR,
        help="Directory containing the source-registry manifest.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    get_parser = commands.add_parser("get", help="Get one compact source identity.")
    _add_identity_arguments(get_parser)

    records_parser = commands.add_parser(
        "records", help="List both engines' record references and hashes."
    )
    _add_identity_arguments(records_parser)

    compare_parser = commands.add_parser(
        "compare", help="Compare content, semantic and geometry hashes."
    )
    _add_identity_arguments(compare_parser)

    fusion_parser = commands.add_parser(
        "fusion", help="List cross-engine identity and variant relations."
    )
    _add_identity_arguments(fusion_parser)
    fusion_parser.add_argument(
        "--relation-type",
        action="append",
        dest="relation_types",
        choices=(
            "SAME_SOURCE_OBJECT",
            "SEMANTICALLY_EQUIVALENT",
            "ENGINE_VARIANT",
        ),
    )

    single_parser = commands.add_parser(
        "single-engine", help="List records present in only one engine."
    )
    single_parser.add_argument(
        "--engine", choices=("libredwg", "objectarx"), default="objectarx"
    )
    single_parser.add_argument("--dxf-type")
    single_parser.add_argument("--offset", type=int, default=0)
    single_parser.add_argument("--limit", type=int, default=100)

    neighbor_parser = commands.add_parser(
        "neighbors", help="Traverse compact owner/layer/block relation edges."
    )
    _add_identity_arguments(neighbor_parser)
    neighbor_parser.add_argument(
        "--relation-type", action="append", dest="relation_types"
    )
    neighbor_parser.add_argument(
        "--relation-shortcut",
        action="append",
        dest="relation_shortcuts",
        choices=("owner", "layer", "block"),
    )
    neighbor_parser.add_argument(
        "--direction", choices=("outgoing", "incoming", "both"), default="outgoing"
    )
    neighbor_parser.add_argument("--limit", type=int, default=100)

    readiness_get_parser = commands.add_parser(
        "readiness-get", help="Get one compact SourceReadiness record."
    )
    _add_identity_arguments(readiness_get_parser)

    readiness_parser = commands.add_parser(
        "readiness", help="List SourceReadiness records by state and type."
    )
    readiness_parser.add_argument(
        "--state",
        action="append",
        dest="states",
        choices=READINESS_STATES,
    )
    readiness_parser.add_argument("--dxf-type")
    readiness_parser.add_argument("--unsupported", action="store_true")
    readiness_parser.add_argument("--primary-only", action="store_true")
    readiness_parser.add_argument("--offset", type=int, default=0)
    readiness_parser.add_argument("--limit", type=int, default=100)

    arguments = parser.parse_args()
    access = SourceFactAccess(arguments.registry_dir)
    identity = {
        "handle": getattr(arguments, "handle", None),
        "source_object_id": getattr(arguments, "source_object_id", None),
    }
    result: Any
    if arguments.command == "get":
        result = access.get_identity(**identity)
    elif arguments.command == "records":
        result = access.list_engine_records(**identity)
    elif arguments.command == "compare":
        result = access.compare_hashes(**identity)
    elif arguments.command == "fusion":
        result = access.get_fusion_relations(
            **identity,
            relation_types=arguments.relation_types,
        )
    elif arguments.command == "single-engine":
        result = access.list_single_engine(
            engine=arguments.engine,
            dxf_type=arguments.dxf_type,
            offset=arguments.offset,
            limit=arguments.limit,
        )
    elif arguments.command == "neighbors":
        result = access.neighbors(
            **identity,
            relation_types=arguments.relation_types,
            relation_shortcuts=arguments.relation_shortcuts,
            direction=arguments.direction,
            limit=arguments.limit,
        )
    elif arguments.command == "readiness-get":
        result = access.get_readiness(**identity)
    else:
        result = access.list_readiness(
            states=arguments.states,
            dxf_type=arguments.dxf_type,
            unsupported_only=arguments.unsupported,
            primary_only=arguments.primary_only,
            offset=arguments.offset,
            limit=arguments.limit,
        )
    if result is None:
        result = {
            "object_type": "SourceQueryResult",
            "status": "not_found",
            "handle": identity["handle"],
            "source_object_id": identity["source_object_id"],
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _add_identity_arguments(parser: argparse.ArgumentParser) -> None:
    identity = parser.add_mutually_exclusive_group(required=True)
    identity.add_argument("--handle")
    identity.add_argument("--source-object-id")


if __name__ == "__main__":
    raise SystemExit(main())
