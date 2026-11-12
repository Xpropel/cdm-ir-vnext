"""One assembly run: sources → registry → junction rules → scene objects, plus the payload kept
next to the package (``scene3d_cards.json``) for QA and audit."""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable, Sequence

from . import junctions
from .registry import SOURCES, collect
from .scene import scene_objects


def assemble(
    ctx: Any,
    *,
    project_ref: str,
    sources: Iterable[str] = SOURCES,
    entries: dict[str, Callable[[Any], Sequence[dict[str, Any]]]] | None = None,
) -> dict[str, Any]:
    began = time.monotonic()
    assembly = collect(ctx, sources=sources, entries=entries)
    records = junctions.apply(assembly.instances.values(), ctx.vertical)
    formal = {drawing: ctx.formal_number(drawing) for card in assembly.instances.values() for drawing in card.source.drawing_ids}
    objects, left_out = scene_objects(assembly, ctx.vertical, project_ref, formal_numbers=formal)
    summary = summarise(assembly, objects, left_out, records)
    payload = {
        **assembly.to_dict(),
        "project_ref": project_ref,
        "frame_id": ctx.frame_id,
        "vertical": ctx.vertical.to_dict(),
        "junctions": records,
        "left_out": left_out,
        "summary": summary,
        "seconds": round(time.monotonic() - began, 2),
    }
    return {"assembly": assembly, "objects": objects, "left_out": left_out, "junctions": records, "payload": payload,
            "vertical": ctx.vertical, "project_ref": project_ref, "summary": summary}


def summarise(assembly: Any, objects: Sequence[Any], left_out: Sequence[dict[str, Any]], records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    drawn = {item.scene_object_id: item for item in objects}
    families: dict[str, dict[str, int]] = {}
    for card in assembly.instances.values():
        row = families.setdefault(card.family, {"cards": 0, "placed": 0, "drawn": 0, "fully_resolved": 0, "partial": 0, "with_issues": 0})
        row["cards"] += 1
        row["placed"] += int(card.plan is not None)
        if card.component_id in drawn:
            row["drawn"] += 1
            row["fully_resolved" if card.fully_resolved else "partial"] += 1
        row["with_issues"] += int(bool(card.issues))
    rules: dict[str, dict[str, int]] = {}
    for record in records:
        row = rules.setdefault(record["rule"], {"ok": 0, "issue": 0})
        row[record["status"]] = row.get(record["status"], 0) + 1
    reasons: dict[str, int] = {}
    for item in left_out:
        key = f"{item['family']}:{item['reason']}:{item['detail']}"
        reasons[key] = reasons.get(key, 0) + 1
    return {"families": families, "junctions": rules, "left_out": reasons, "sources": [run.to_dict() for run in assembly.sources]}
