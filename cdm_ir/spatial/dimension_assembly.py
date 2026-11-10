"""跨页尺寸链装配：同值链在多页重复出现是强旁证。"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence


def assemble_dimension_chains(observations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    buckets: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for sheet in observations:
        drawing = str(sheet.get("drawing_number") or "")
        seen: set[str] = set()
        for item in sheet.get("dimensions") or []:
            chain_id = str(item.get("chain_id") or "")
            if not chain_id or chain_id in seen:
                continue
            seen.add(chain_id)
            signature = chain_signature(sheet.get("dimensions") or [], chain_id)
            if signature is None:
                continue
            buckets[signature].append(
                {
                    "drawing_number": drawing,
                    "chain_id": chain_id,
                    "chain_status": item.get("chain_status"),
                    "usage": item.get("usage"),
                }
            )
    chains = []
    for signature, members in buckets.items():
        pages = sorted({item["drawing_number"] for item in members})
        chains.append(
            {
                "signature": list(signature),
                "orientation": signature[0],
                "values": list(signature[1:]),
                "page_count": len(pages),
                "pages": pages,
                "members": members,
                "status": "corroborated" if len(pages) >= 2 else "local",
            }
        )
    chains.sort(key=lambda item: (-item["page_count"], item["values"]))
    return {
        "status": "assembled" if chains else "empty",
        "chain_count": len(chains),
        "corroborated_count": sum(1 for item in chains if item["status"] == "corroborated"),
        "chains": chains,
    }


def chain_signature(
    dimensions: Sequence[Mapping[str, Any]],
    chain_id: str,
) -> tuple[Any, ...] | None:
    members = [item for item in dimensions if str(item.get("chain_id") or "") == chain_id]
    if not members:
        return None
    orientation = str(members[0].get("orientation") or "")
    parts = [
        _clean(item.get("value"))
        for item in members
        if item.get("chain_role") in {"part", "single"} or len(members) == 1
    ]
    values = sorted(value for value in parts if value is not None)
    if not values:
        return None
    return (orientation, *values)


def _clean(value: Any) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(round(number))
