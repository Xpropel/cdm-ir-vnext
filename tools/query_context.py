#!/usr/bin/env python3
"""Query compact L8 cards, evidence, and deterministic ContextPacks."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONTEXT_DIR = PROJECT_ROOT / "outputs" / "测试图" / "context"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.context import (
    ContextAccess,
    answer_question,
    compile_context_pack,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context-dir", type=Path, default=DEFAULT_CONTEXT_DIR)
    commands = parser.add_subparsers(dest="command", required=True)

    tables = commands.add_parser("list-tables")
    tables.add_argument("--drawing-number")
    tables.add_argument("--title")
    tables.add_argument("--table-type")
    tables.add_argument("--information-status")
    _add_page_arguments(tables)

    regions = commands.add_parser("list-regions")
    regions.add_argument("--drawing-number")
    regions.add_argument("--region-type")
    regions.add_argument("--contains-object-type")
    regions.add_argument("--information-status")
    _add_page_arguments(regions)

    for command_name in ("list-piles", "list-pile-caps"):
        command = commands.add_parser(command_name)
        command.add_argument("--identifier")
        command.add_argument("--type-ref")
        command.add_argument("--drawing-number")
        command.add_argument("--missing-only", action="store_true")
        command.add_argument("--conflicts-only", action="store_true")
        _add_page_arguments(command)

    get_card = commands.add_parser("get-card")
    get_card.add_argument("card_or_subject_ref")

    evidence = commands.add_parser("evidence")
    evidence.add_argument("card_or_subject_ref")
    evidence.add_argument("--limit", type=int, default=32)

    context_pack = commands.add_parser("context-pack")
    context_pack.add_argument("question")
    context_pack.add_argument("--max-cards", type=int, default=16)
    context_pack.add_argument("--max-evidence", type=int, default=32)

    answer = commands.add_parser("answer")
    answer.add_argument("question")

    arguments = parser.parse_args()
    result = _dispatch(arguments)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _dispatch(arguments: argparse.Namespace) -> Any:
    if arguments.command == "context-pack":
        return compile_context_pack(
            arguments.question,
            arguments.context_dir,
            max_cards=arguments.max_cards,
            max_evidence=arguments.max_evidence,
        )
    if arguments.command == "answer":
        return answer_question(
            arguments.question,
            arguments.context_dir,
            use_llm=False,
        )

    access = ContextAccess(arguments.context_dir)
    if arguments.command == "list-tables":
        return access.list_table_cards(
            drawing_number=arguments.drawing_number,
            title=arguments.title,
            table_type=arguments.table_type,
            information_status=arguments.information_status,
            offset=arguments.offset,
            limit=arguments.limit,
        )
    if arguments.command == "list-regions":
        return access.list_region_cards(
            drawing_number=arguments.drawing_number,
            region_type=arguments.region_type,
            contains_object_type=arguments.contains_object_type,
            information_status=arguments.information_status,
            offset=arguments.offset,
            limit=arguments.limit,
        )
    if arguments.command == "list-piles":
        return access.list_pile_cards(**_foundation_arguments(arguments))
    if arguments.command == "list-pile-caps":
        return access.list_pile_cap_cards(**_foundation_arguments(arguments))
    if arguments.command == "get-card":
        result = access.get_card(arguments.card_or_subject_ref)
    else:
        result = access.evidence_for_card(
            arguments.card_or_subject_ref,
            limit=arguments.limit,
        )
    if result is not None:
        return result
    return {
        "object_type": "ContextQueryResult",
        "status": "not_found",
        "reference": arguments.card_or_subject_ref,
    }


def _foundation_arguments(arguments: argparse.Namespace) -> dict[str, Any]:
    return {
        "identifier": arguments.identifier,
        "type_ref": arguments.type_ref,
        "drawing_number": arguments.drawing_number,
        "missing_only": arguments.missing_only,
        "conflicts_only": arguments.conflicts_only,
        "offset": arguments.offset,
        "limit": arguments.limit,
    }


def _add_page_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=100)


if __name__ == "__main__":
    raise SystemExit(main())
