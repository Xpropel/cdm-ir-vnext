"""Reader-style cards → the card dicts of ``cards.py`` (shared by every reader-style source).

The reader-style sources (``beams``; ``foundations`` and its families in work package C) build their
dicts straight from the drawing readers: ``plan.kind`` ``centerline`` | ``polygon`` | ``point`` with
a ``status`` and ``reason``, vertical ends with ``symbolic`` strings, relations as dicts carrying the
support kind and handles, and extra keys (``span``, ``section_mm``, ``status`` …). ``convert`` turns
them into type and instance cards that pass ``card_from_dict``:

* ids: ``component_id(family, <reader id>)`` and ``type_id(family, mark, <reader type id>)``; the
  reader ids stay in ``params.reader_id`` / ``params.reader_type_id`` (``reader_ids`` maps them);
* plan: a located ``centerline`` → ``axis`` (width: section ``b``, else the drawn width with
  ``section_missing``), ``polygon`` → ``polygon``, ``point`` → ``point``; a stair ``flight`` → ``axis``
  from its low end to its high end, as wide as its ``across_range_mm`` (the sloped slab: the two end
  levels are the card's bottom and top), a ``landing`` → ``polygon``. A plan that is not located
  is None with a ``plan_<code>`` issue (codes as ``context.Unplaced``) and is not drawn; a view in a
  detached frame (``ctx.detached()``) is located again through ``ctx.locate_ring`` into that frame;
* vertical: ``level:+4.150`` / ``abs:+4.150`` / ``elevation:+4.150`` → ``elevation:4.150``, a name
  → ``level:<name>``, ``top-h`` / ``top-depth`` → ``ref:<self>.top``, ``bottom+h`` / ``bottom+sum(h)``
  → ``ref:<self>.bottom``, ``<reader id>.top`` → ``ref:<component id>.top`` (``external`` maps ids
  of cards made elsewhere), ``offset_mm`` kept; an unresolved end carries no value. A view-title end
  the skeleton cannot solve takes a verified level alias holding at the member
  (``ctx.vertical_for(frame).view_end(..., at_mm=)``); an end defined from the other end of the same
  card is then solved from it; without an alias, an indicative value (``view_indicative``) is
  only drawn: the end stays unresolved with ``bound_m`` (passed on to an end defined from it) and
  ``params.indicative`` carries the label and evidence;
* relations: only component ids (reader ids mapped, others to ``params.reader_relations``); the
  reader's support claims (end, kind, handles, ids) go to ``params.supports`` for the junction rules;
* source: handles flattened, the other reader source keys to ``params.source``; issue strings
  ``code:detail`` → ``{"code", "detail"}``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ..cards import END_RESOLVED, END_UNRESOLVED, FAMILIES, RELATIONS, VERIFICATIONS, component_id, symbol_elevation, symbol_ref, type_id
from ..context import INDICATIVE_BASIS, Unplaced

INDICATIVE_PREFIX = INDICATIVE_BASIS.split(":", 1)[0] + ":"
_CARD_KEYS = {"component_id", "family", "mark", "type_id", "plan", "vertical", "relations", "source", "issues"}
_PLAN_READER_KEYS = ("drawing_units", "length_mm", "ends", "drawn_width_mm", "reason", "along", "ascending", "along_range_mm",
                     "across_range_mm", "outline_basis", "width_status", "side", "run_mm")
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_DEFINED_FROM = {"top": "bottom", "bottom": "top"}


def reader_context(ctx: Any) -> dict[str, Any]:
    """The ctx a reader-style ``read`` takes, from an ``AssemblyContext``."""

    return {"sheet_port": ctx.port, "skeleton": ctx.skeleton, "frame_id": ctx.frame_id}


def is_assembly_context(ctx: Any) -> bool:
    return not isinstance(ctx, Mapping) and hasattr(ctx, "vertical_for") and hasattr(ctx, "locate_ring") and hasattr(ctx, "memo")


def reader_ids(cards: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Reader id → component id over converted instance cards."""

    return {str(card["params"]["reader_id"]): card["component_id"] for card in cards
            if card.get("card") == "instance" and (card.get("params") or {}).get("reader_id")}


def convert(
    instances: Iterable[Mapping[str, Any]],
    types: Iterable[Mapping[str, Any]],
    ctx: Any,
    *,
    external: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Type cards then instance cards; see the module docstring."""

    raws = [raw for raw in instances if raw.get("family") in FAMILIES and raw.get("component_id")]
    ids = {str(raw["component_id"]): component_id(str(raw["family"]), str(raw["component_id"])) for raw in raws}
    known = {**dict(external or {}), **ids}
    out: list[dict[str, Any]] = []
    type_ids: dict[str, str] = {}
    families: dict[str, Mapping[str, Any]] = {}
    for raw in types:
        family, reader_type = raw.get("family"), raw.get("type_id")
        if family not in FAMILIES or not reader_type:
            continue
        tid = type_id(str(family), raw.get("mark"), str(reader_type))
        if str(reader_type) in type_ids:
            continue
        type_ids[str(reader_type)] = tid
        families[str(reader_type)] = raw
        out.append(_type_card(raw, tid))
    for raw in raws:
        out.append(_instance_card(raw, known, type_ids, families, ctx))
    return out


# --------------------------------------------------------------------------- type cards


def _type_card(raw: Mapping[str, Any], tid: str) -> dict[str, Any]:
    section = raw.get("section")
    if isinstance(section, Mapping) and section.get("b_mm") and section.get("h_mm"):
        out_section: dict[str, Any] = {"kind": "rect", "b_mm": section["b_mm"], "h_mm": section["h_mm"]}
    elif isinstance(section, Mapping) and section:
        out_section = dict(section)
    else:
        out_section = {"kind": "unknown"}
    material = raw.get("material")
    return {
        "card": "type", "type_id": tid, "family": raw["family"], "mark": _text(raw.get("mark")),
        "section": out_section, "material": dict(material) if isinstance(material, Mapping) else {},
        "source": _source(raw.get("source") or {}, raw),
    }


# --------------------------------------------------------------------------- instance cards


def _instance_card(
    raw: Mapping[str, Any], known: Mapping[str, str], type_ids: Mapping[str, str], types: Mapping[str, Mapping[str, Any]], ctx: Any,
) -> dict[str, Any]:
    reader_id = str(raw["component_id"])
    cid = known[reader_id]
    source = raw.get("source") or {}
    drawing = next(iter(source.get("drawing_ids") or ()), None)
    view_key = source.get("view_key") or next(iter(source.get("view_keys") or ()), None)
    issues = [_issue(item) for item in raw.get("issues") or ()]
    params: dict[str, Any] = {"reader_id": reader_id}
    if raw.get("type_id"):
        params["reader_type_id"] = raw["type_id"]
        family_name = (types.get(str(raw["type_id"])) or {}).get("beam_family")
        if family_name:
            params["beam_family"] = family_name
    for key, value in raw.items():
        if key not in _CARD_KEYS:
            params[key] = value
    plan = _plan(raw, ctx, drawing, view_key, issues, params)
    vertical = _vertical(raw.get("vertical") or {}, cid, known, ctx, plan, drawing, view_key, issues, params)
    relations, supports, others = _relations(raw.get("relations") or {}, known)
    if supports:
        params["supports"] = supports
    if others:
        params["reader_relations"] = others
    extra_source = {key: value for key, value in source.items() if key not in ("drawing_ids", "view_key", "view_keys", "handles", "facts", "tool", "verification")}
    if extra_source:
        params["source"] = extra_source
    if source.get("formal_number"):
        params.setdefault("formal_number", source["formal_number"])
    return {
        "card": "instance", "component_id": cid, "family": raw["family"], "mark": _text(raw.get("mark")),
        "type_id": type_ids.get(str(raw.get("type_id"))) if raw.get("type_id") else None,
        "plan": plan, "vertical": vertical, "relations": relations, "source": _source(source, raw),
        "issues": issues, "params": params,
    }


def _plan(raw: Mapping[str, Any], ctx: Any, drawing: str | None, view_key: str | None, issues: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any] | None:
    block = raw.get("plan") or {}
    params["plan_reader"] = {key: block[key] for key in _PLAN_READER_KEYS if key in block}
    status, reason = block.get("status"), str(block.get("reason") or block.get("status") or "unresolved")
    kind = block.get("kind")
    located: dict[str, Any] | None = None
    if status == "located":
        located = dict(block)
    elif reason.startswith("view_in_frame:") and reason.split(":", 1)[1] in _detached(ctx):
        located = _relocate(block, ctx, drawing, view_key, issues)
        if located is None:
            return None
        issues[:] = [issue for issue in issues if issue["code"] != "view_not_in_unified_frame"]
    if located is None:
        code = _unplaced_code(reason)
        issues.append({"code": f"plan_{code}", "detail": reason})
        return None
    frame = str(located.get("frame_id") or getattr(ctx, "frame_id", None) or "main")
    if kind == "centerline":
        start, end = located.get("start_mm"), located.get("end_mm")
        width = _number(located.get("width_mm")) or _section_b(raw)
        if not width:
            width = _number(located.get("drawn_width_mm"))
            if width:
                issues.append({"code": "section_missing", "detail": f"没有截面尺寸，按图上宽度 {width:g} mm 画"})
        if not start or not end or not width:
            issues.append({"code": "plan_width_missing", "detail": "没有截面宽度，也没有图上宽度"})
            return None
        if math.dist(start, end) < 1.0:
            issues.append({"code": "plan_zero_length", "detail": "跨长为零"})
            return None
        mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        return {"kind": "axis", "frame_id": frame, "start_mm": [float(start[0]), float(start[1])],
                "end_mm": [float(end[0]), float(end[1])], "width_mm": float(width), "anchor": _anchor(ctx, mid, frame)}
    if kind == "polygon":
        ring = located.get("outline_mm") or located.get("points_mm")
        if not ring or len(ring) < 3:
            issues.append({"code": "plan_outline_missing", "detail": "没有平面轮廓"})
            return None
        ring = [[float(x), float(y)] for x, y in ring]
        centre = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
        if located.get("top_outline_mm"):
            params["top_outline_mm"] = located["top_outline_mm"]
        return {"kind": "polygon", "frame_id": frame, "points_mm": ring,
                "holes_mm": [[[float(x), float(y)] for x, y in hole] for hole in located.get("holes_mm") or ()],
                "anchor": _anchor(ctx, centre, frame)}
    if kind == "point":
        point = located.get("point_mm")
        outline = located.get("outline_mm")
        if not point or not outline:
            issues.append({"code": "plan_outline_missing", "detail": "没有平面轮廓"})
            return None
        return {"kind": "point", "frame_id": frame, "point_mm": [float(point[0]), float(point[1])],
                "outline_mm": [[float(x), float(y)] for x, y in outline], "anchor": _anchor(ctx, tuple(point), frame)}
    if kind == "flight":
        start, end, across = located.get("start_mm"), located.get("end_mm"), located.get("across_range_mm")
        width = abs(float(across[1]) - float(across[0])) if across and len(across) == 2 else None
        if not start or not end or not width or math.dist(start, end) < 1.0:
            issues.append({"code": "plan_flight_incomplete", "detail": "梯段缺两端或画宽"})
            return None
        mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        return {"kind": "axis", "frame_id": frame, "start_mm": [float(start[0]), float(start[1])],
                "end_mm": [float(end[0]), float(end[1])], "width_mm": width, "anchor": _anchor(ctx, mid, frame)}
    if kind == "landing":
        ring = located.get("outline_mm")
        if not ring or len(ring) < 3:
            issues.append({"code": "plan_outline_missing", "detail": "没有平面轮廓"})
            return None
        ring = [[float(x), float(y)] for x, y in ring]
        centre = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
        return {"kind": "polygon", "frame_id": frame, "points_mm": ring, "anchor": _anchor(ctx, centre, frame)}
    issues.append({"code": "plan_kind_unknown", "detail": str(kind)})
    return None


def _relocate(block: Mapping[str, Any], ctx: Any, drawing: str | None, view_key: str | None, issues: list[dict[str, Any]]) -> dict[str, Any] | None:
    units = block.get("drawing_units") or {}
    try:
        if block.get("kind") == "centerline":
            (start, end), located = ctx.locate_ring(drawing, view_key, [tuple(units["start"]), tuple(units["end"])])
            return {**block, "status": "located", "frame_id": located.frame_id, "start_mm": [round(start[0], 1), round(start[1], 1)],
                    "end_mm": [round(end[0], 1), round(end[1], 1)]}
        if block.get("kind") == "polygon":
            ring, located = ctx.locate_ring(drawing, view_key, [tuple(p) for p in units["outline"]])
            out = {**block, "status": "located", "frame_id": located.frame_id, "outline_mm": [[round(x, 1), round(y, 1)] for x, y in ring]}
            if units.get("top"):
                top, _ = ctx.locate_ring(drawing, located.view_key, [tuple(p) for p in units["top"]])
                out["top_outline_mm"] = [[round(x, 1), round(y, 1)] for x, y in top]
            return out
    except Unplaced as exc:
        issues.append({"code": f"plan_{exc.code}", "detail": exc.detail})
        return None
    except (KeyError, TypeError, ValueError) as exc:
        issues.append({"code": "plan_drawing_units_missing", "detail": f"{type(exc).__name__}: {exc}"})
        return None
    issues.append({"code": "plan_kind_unknown", "detail": str(block.get("kind"))})
    return None


def _unplaced_code(reason: str) -> str:
    if reason.startswith("view_in_frame:"):
        return "view_other_frame"
    if reason.startswith("view_"):
        return reason.split(":", 1)[0]
    if "outside" in reason:
        return "outside_patches"
    if "break_line" in reason or "crosses" in reason:
        return "spans_patches"
    return "unresolved"


# --------------------------------------------------------------------------- vertical


def _vertical(
    vertical: Mapping[str, Any], cid: str, known: Mapping[str, str], ctx: Any, plan: Mapping[str, Any] | None,
    drawing: str | None, view_key: str | None, issues: list[dict[str, Any]], params: dict[str, Any],
) -> dict[str, Any]:
    params["vertical_reader"] = {key: vertical[key] for key in ("status", "reason") if vertical.get(key)}
    ends = {which: _end(vertical.get(which) or {}, which, cid, known, drawing) for which in ("bottom", "top")}
    for which in ("top", "bottom"):
        end = ends[which]
        raw = vertical.get(which) or {}
        if end["status"] == END_UNRESOLVED and end["symbol"].startswith("level:") and plan is not None and drawing and view_key:
            solved = _view_alias(ctx, plan, drawing, view_key, raw)
            offset = float(end.get("offset_mm") or 0.0)
            if solved is not None:
                end.update({"symbol": solved.symbol, "status": END_RESOLVED, "value_m": round(solved.value_m + offset / 1000.0, 4),
                            "basis": solved.basis, "level_id": solved.level_id,
                            "evidence": list(dict.fromkeys([*solved.evidence, *end.get("evidence", [])]))})
                issues[:] = [issue for issue in issues if not (issue["code"].endswith("_unresolved") and issue["code"].startswith(("beam_top", "level")))]
                continue
            shown = _view_indicative(ctx, plan, drawing, view_key, raw)
            if shown is not None and "bound_m" not in end:
                end.update({"bound_m": round(shown.bound_m + offset / 1000.0, 4), "basis": shown.basis, "level_id": shown.level_id,
                            "evidence": list(dict.fromkeys([*shown.evidence, *end.get("evidence", [])]))})
                params["indicative"] = ctx.vertical_for(plan["frame_id"]).indicative_note(shown)
                issues.append({"code": "level_indicative", "end": which,
                               "detail": f"{end['symbol']} 标高表解不出；按柱图图名示意 {shown.bound_m:.3f}，待确认"})
    for which, other in _DEFINED_FROM.items():
        end, base = ends[which], ends[other]
        if (end["status"] == END_UNRESOLVED and end["symbol"] == symbol_ref(cid, other) and base["status"] == END_RESOLVED
                and end.get("offset_known")):
            end.update({"status": END_RESOLVED, "value_m": round(base["value_m"] + float(end["offset_mm"]) / 1000.0, 4)})
        elif (end["status"] == END_UNRESOLVED and end["symbol"] == symbol_ref(cid, other) and "bound_m" not in end
              and str(base.get("basis") or "").startswith(INDICATIVE_PREFIX) and "bound_m" in base and end.get("offset_known")):
            end.update({"bound_m": round(base["bound_m"] + float(end["offset_mm"]) / 1000.0, 4), "basis": f"{base['basis']}+{end['basis']}".rstrip("+"),
                        "evidence": list(dict.fromkeys([*base.get("evidence", []), *end.get("evidence", [])]))})
    for end in ends.values():
        end.pop("offset_known", None)
        if end["status"] != END_RESOLVED:
            end["value_m"] = None
    return ends


def _view_alias(ctx: Any, plan: Mapping[str, Any], drawing: str, view_key: str, raw: Mapping[str, Any]) -> Any | None:
    found = _title_end(ctx, plan, drawing, view_key, raw, "view_end")
    return found if found is not None and found.resolved else None


def _view_indicative(ctx: Any, plan: Mapping[str, Any], drawing: str, view_key: str, raw: Mapping[str, Any]) -> Any | None:
    return _title_end(ctx, plan, drawing, view_key, raw, "view_indicative")


def _title_end(ctx: Any, plan: Mapping[str, Any], drawing: str, view_key: str, raw: Mapping[str, Any], method: str) -> Any | None:
    if not hasattr(ctx, "vertical_for"):
        return None
    if plan["kind"] == "axis":
        at = ((plan["start_mm"][0] + plan["end_mm"][0]) / 2.0, (plan["start_mm"][1] + plan["end_mm"][1]) / 2.0)
    elif plan["kind"] == "point":
        at = tuple(plan["point_mm"])
    else:
        ring = plan["points_mm"]
        at = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    vertical = ctx.vertical_for(plan["frame_id"])
    title = vertical.view_level(drawing, view_key)
    ends = [end for end in (title.ends if title is not None else ()) if end.end == "at"]
    if not ends or (raw.get("level_id") and ends[0].level_id and raw["level_id"] != ends[0].level_id):
        return None
    lookup = getattr(vertical, method, None)
    return lookup(drawing, view_key, "at", at) if lookup is not None else None


def _end(raw: Mapping[str, Any], which: str, cid: str, known: Mapping[str, str], drawing: str | None) -> dict[str, Any]:
    symbolic = str(raw.get("symbolic") or "").strip()
    offset = raw.get("offset_mm")
    offset_known = isinstance(offset, (int, float)) and not isinstance(offset, bool)
    symbol, offset_mm = _symbol(symbolic, which, cid, known, float(offset) if offset_known else 0.0)
    value = raw.get("value_m")
    resolved = raw.get("status") == "resolved" and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    basis = str(raw.get("basis") or raw.get("level_basis") or "")
    if raw.get("offset_basis"):
        basis = f"{basis}+{raw['offset_basis']}" if basis else str(raw["offset_basis"])
    if not basis and not resolved:
        basis = str(raw.get("reason") or "unresolved")
    handles = [*_list(raw.get("handles")), *_list(raw.get("offset_handles")), *_list(raw.get("title_handles"))]
    evidence = [f"cad:{drawing}:{handle}" for handle in dict.fromkeys(handles)] if drawing else []
    end: dict[str, Any] = {
        "symbol": symbol, "status": END_RESOLVED if resolved else END_UNRESOLVED,
        "value_m": round(float(value), 4) if resolved else None, "offset_mm": offset_mm, "basis": basis,
        "level_id": raw.get("level_id") or None, "evidence": evidence, "offset_known": offset_known,
    }
    bound = raw.get("bound_m")
    if not resolved and isinstance(bound, (int, float)) and not isinstance(bound, bool):
        end["bound_m"] = float(bound)
    return end


def _symbol(symbolic: str, which: str, cid: str, known: Mapping[str, str], offset: float) -> tuple[str, float]:
    if not symbolic:
        return "level:未注明", offset
    head, _, rest = symbolic.partition(":")
    if head == "abs" and _NUMBER_RE.match(rest):
        return symbol_elevation(float(rest)), 0.0
    if head in ("level", "elevation") and _NUMBER_RE.match(rest):
        return symbol_elevation(float(rest)), offset
    if head == "ref" and rest:
        return symbolic, offset
    if head == "level" and rest:
        return symbolic, offset
    if symbolic.startswith("top"):
        return symbol_ref(cid, "top"), offset
    if symbolic.startswith("bottom"):
        return symbol_ref(cid, "bottom"), offset
    target, dot, face = symbolic.rpartition(".")
    if dot and target in known and face in ("top", "bottom"):
        return symbol_ref(known[target], face), offset
    return f"level:{symbolic}", offset


# --------------------------------------------------------------------------- relations, source, issues


def _relations(raw: Mapping[str, Any], known: Mapping[str, str]) -> tuple[dict[str, list[str]], list[dict[str, Any]], dict[str, list[str]]]:
    relations: dict[str, list[str]] = {kind: [] for kind in RELATIONS}
    supports: list[dict[str, Any]] = []
    others: dict[str, list[str]] = {}
    for kind, entries in raw.items():
        for entry in entries or ():
            if isinstance(entry, Mapping):
                reader = [str(item) for item in entry.get("component_ids") or ()]
                supports.append({"relation": kind, "end": entry.get("end"), "kind": entry.get("kind"),
                                 "handles": _list(entry.get("handles")), "reader_ids": reader,
                                 "component_ids": [known[item] for item in reader if item in known]})
                continue
            target = str(entry)
            if kind in relations and target.startswith("cmp:"):
                relations[kind].append(target)
            elif kind in relations and target in known:
                relations[kind].append(known[target])
            else:
                others.setdefault(str(kind), []).append(target)
    return {kind: list(dict.fromkeys(ids)) for kind, ids in relations.items() if ids}, supports, others


def _source(source: Mapping[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    drawings = [str(item) for item in source.get("drawing_ids") or ()]
    view_key = source.get("view_key")
    views = [str(view_key)] if view_key else [str(item) for item in source.get("view_keys") or ()]
    verification = source.get("verification") if source.get("verification") in VERIFICATIONS else "rule"
    note = source.get("annotation_text") or source.get("note") or ""
    formal = source.get("formal_number")
    return {
        "drawing_ids": drawings, "view_keys": views, "handles": _flat(source.get("handles")),
        "facts": [str(item) for item in source.get("facts") or ()],
        "tool": str(source.get("tool") or source.get("card_version") or "reader"), "verification": verification,
        "note": f"{formal} {note}".strip() if formal else str(note),
    }


def _issue(item: Any) -> dict[str, Any]:
    if isinstance(item, Mapping) and isinstance(item.get("code"), str):
        return dict(item)
    text = str(item)
    code, _, detail = text.partition(":")
    return {"code": code or "reader_issue", "detail": detail or text}


def _flat(value: Any) -> list[str]:
    out: list[str] = []

    def walk(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, Mapping):
            for inner in item.values():
                walk(inner)
        elif isinstance(item, (list, tuple, set)):
            for inner in item:
                walk(inner)
        elif str(item):
            out.append(str(item))

    walk(value)
    return list(dict.fromkeys(out))


def _list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item is not None]
    return [str(value)]


def _section_b(raw: Mapping[str, Any]) -> float | None:
    section = raw.get("section_mm")
    if isinstance(section, Sequence) and not isinstance(section, str) and section:
        return _number(section[0])
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        return float(value)
    return None


def _text(value: Any) -> str | None:
    return str(value) if value else None


def _anchor(ctx: Any, point: Sequence[float], frame: str) -> dict[str, Any] | None:
    anchor = getattr(ctx, "anchor", None)
    if anchor is None:
        return None
    try:
        return anchor(float(point[0]), float(point[1]), frame)
    except TypeError:
        return anchor(float(point[0]), float(point[1]))


def _detached(ctx: Any) -> Mapping[str, Any]:
    detached = getattr(ctx, "detached", None)
    return detached() if callable(detached) else {}


__all__ = ["convert", "is_assembly_context", "reader_context", "reader_ids"]
