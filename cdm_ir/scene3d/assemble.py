"""One assembly run: sources → registry → junction rules → scene objects, plus the payload kept
next to the package (``scene3d_cards.json``) for QA and audit."""

from __future__ import annotations

import importlib
import time
from typing import Any, Callable, Iterable, Sequence

from . import junctions
from .context import DETACHED_NOTE
from .registry import SOURCES, collect
from .scene import assembly_issues, issue_kind, scene_objects

FOUNDATION_TOP_SOURCE = "cdm_ir.scene3d.sources.foundations"


def assemble(
    ctx: Any,
    *,
    project_ref: str,
    sources: Iterable[str] = SOURCES,
    entries: dict[str, Callable[[Any], Sequence[dict[str, Any]]]] | None = None,
    foundation_top: junctions.FoundationTop | None = None,
    junction_version: int = 2,
) -> dict[str, Any]:
    """``foundation_top`` overrides the foundation-top resolver (default: ``foundation_top_hook``)."""

    began = time.monotonic()
    assembly = collect(ctx, sources=sources, entries=entries)
    hook = foundation_top if foundation_top is not None else foundation_top_hook(ctx)
    verticals = getattr(ctx, "vertical_for", None)
    records = junctions.apply(assembly.instances.values(), ctx.vertical, verticals=verticals, foundation_top=hook, version=junction_version)
    formal = {drawing: ctx.formal_number(drawing) for card in assembly.instances.values() for drawing in card.source.drawing_ids}
    detached = ctx.detached() if hasattr(ctx, "detached") else {}
    frames = {frame_id: {"offset_mm": offset, "note": DETACHED_NOTE} for frame_id, offset in detached.items()}
    objects, left_out = scene_objects(assembly, ctx.vertical, project_ref, formal_numbers=formal, frames=frames)
    summary = summarise(assembly, objects, left_out, records)
    payload = {
        **assembly.to_dict(),
        "project_ref": project_ref,
        "frame_id": ctx.frame_id,
        "vertical": ctx.vertical.to_dict(),
        "junctions": records,
        "left_out": left_out,
        "assembly_issues": assembly_issues(assembly, formal, {item.scene_object_id for item in objects}),
        "summary": summary,
        "seconds": round(time.monotonic() - began, 2),
    }
    if frames:
        payload["detached_frames"] = _detached_payload(frames, assembly, objects, formal, ctx)
    return {"assembly": assembly, "objects": objects, "left_out": left_out, "junctions": records, "payload": payload,
            "vertical": ctx.vertical, "project_ref": project_ref, "summary": summary}


def foundation_top_hook(ctx: Any) -> junctions.FoundationTop | None:
    """The foundation top under a main-frame point from the foundation source (work package C:
    ``sources.foundations.foundation_top(ctx) -> (x_mm, y_mm) -> {"status", "value_m",
    "component_id", "basis", "evidence"}``) when that source is present; None otherwise."""

    try:
        module = importlib.import_module(FOUNDATION_TOP_SOURCE)
    except ImportError:
        return None
    builder = getattr(module, "foundation_top", None)
    if builder is None:
        return None
    try:
        return builder(ctx)
    except Exception as exc:  # noqa: BLE001 - a failing optional source leaves the bottoms pending
        if hasattr(ctx, "issue"):
            ctx.issue("foundation_top_failed", f"{type(exc).__name__}: {exc}")
        return None


def _detached_payload(frames: dict[str, Any], assembly: Any, objects: Sequence[Any], formal: dict[str, str], ctx: Any) -> dict[str, Any]:
    out = {}
    for frame_id, info in frames.items():
        cards = [card for card in assembly.instances.values() if card.plan is not None and card.plan.frame_id == frame_id]
        drawn = {item.scene_object_id for item in objects}
        out[frame_id] = {
            "offset_mm": list(info["offset_mm"]), "offset_basis": "display_only", "note": info["note"],
            "cards": len(cards), "objects": sum(1 for card in cards if card.component_id in drawn),
            "formal_numbers": sorted({formal.get(drawing, drawing) for card in cards for drawing in card.source.drawing_ids}),
            "vertical": ctx.vertical_for(frame_id).to_dict() if hasattr(ctx, "vertical_for") else None,
        }
    return out


def summarise(assembly: Any, objects: Sequence[Any], left_out: Sequence[dict[str, Any]], records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    drawn = {item.scene_object_id: item for item in objects}
    families: dict[str, dict[str, int]] = {}
    shown: dict[str, dict[str, int]] = {"member": {}, "drawing": {}, "record": {}}
    for card in assembly.instances.values():
        row = families.setdefault(card.family, {"cards": 0, "placed": 0, "drawn": 0, "fully_resolved": 0, "partial": 0, "with_issues": 0,
                                                 "with_member_issues": 0})
        row["cards"] += 1
        row["placed"] += int(card.plan is not None)
        if card.component_id in drawn:
            row["drawn"] += 1
            row["fully_resolved" if card.fully_resolved else "partial"] += 1
            kinds = [(issue_kind(card, issue), str(issue.get("code"))) for issue in card.issues]
            row["with_member_issues"] += int(any(kind == "member" for kind, _ in kinds))
            for kind, code in kinds:
                shown[kind][code] = shown[kind].get(code, 0) + 1
        row["with_issues"] += int(bool(card.issues))
    rules: dict[str, dict[str, int]] = {}
    for record in records:
        row = rules.setdefault(record["rule"], {"ok": 0, "issue": 0})
        row[record["status"]] = row.get(record["status"], 0) + 1
        if record["rule"] == "slab_edges_on_support":
            row["edges"] = row.get("edges", 0) + int(record.get("edges") or 0)
            row["edges_supported"] = row.get("edges_supported", 0) + int(record.get("supported") or 0)
    reasons: dict[str, int] = {}
    for item in left_out:
        key = f"{item['family']}:{item['reason']}:{item['detail']}"
        reasons[key] = reasons.get(key, 0) + 1
    return {"families": families, "junctions": rules, "left_out": reasons, "issues_by_kind": shown,
            "sources": [run.to_dict() for run in assembly.sources]}
