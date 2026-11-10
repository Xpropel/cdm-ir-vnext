"""Shared strict-mode output envelope for LLM semantic proposal tasks.

OpenAI structured outputs reject open-ended value schemas, so the wire format
carries each proposal value as a JSON-encoded string (``value_json``).  This
module owns the schema path and the decoder that restores the project-facing
``value`` field used by the SemanticProposal contract.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEMANTIC_PROPOSAL_OUTPUT_SCHEMA = (
    PROJECT_ROOT / "schemas" / "llm-semantic-proposal-output.schema.json"
)


def decode_semantic_proposal(data: Any) -> dict[str, Any] | None:
    """Convert a strict-mode LLM envelope back into a SemanticProposal dict.

    ``value_json`` strings are parsed into ``value``; undecodable strings are
    preserved verbatim so no information is silently dropped.
    """

    if not isinstance(data, Mapping):
        return None
    proposals: list[dict[str, Any]] = []
    for item in data.get("proposals") or []:
        if not isinstance(item, Mapping):
            continue
        proposal = {
            key: item[key]
            for key in ("field", "evidence_refs", "state", "reason")
            if key in item
        }
        raw_value = item.get("value_json")
        if isinstance(raw_value, str):
            try:
                proposal["value"] = json.loads(raw_value)
            except ValueError:
                proposal["value"] = raw_value
        else:
            proposal["value"] = item.get("value")
        proposals.append(proposal)
    return {
        "task": data.get("task"),
        "status": data.get("status"),
        "proposals": proposals,
    }
