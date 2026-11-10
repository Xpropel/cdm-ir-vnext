#!/usr/bin/env python3
"""Append an auditable HumanDecision to one assertion package."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.assertions.decisions import (
    DECISION_VALUE_UNSET,
    KEEP_UNRESOLVED,
    record_human_decision,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assertions-dir", type=Path, required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--predicate", required=True)
    parser.add_argument("--actor", required=True)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--selected-assertion")
    choice.add_argument("--value-json")
    choice.add_argument("--keep-unresolved", action="store_true")
    parser.add_argument("--rationale")
    parser.add_argument("--supersedes")
    arguments = parser.parse_args()
    explicit_value = DECISION_VALUE_UNSET
    if arguments.value_json is not None:
        explicit_value = json.loads(arguments.value_json)
    record = record_human_decision(
        arguments.assertions_dir,
        subject_ref=arguments.subject,
        predicate=arguments.predicate,
        actor=arguments.actor,
        selected_assertion_ref=arguments.selected_assertion,
        explicit_value=explicit_value,
        decision_action=KEEP_UNRESOLVED if arguments.keep_unresolved else None,
        rationale=arguments.rationale,
        supersedes_ref=arguments.supersedes,
    )
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
