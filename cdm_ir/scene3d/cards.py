"""Component cards (``docs/scene3d-assembly.md`` §3): the dicts sources return and the checked
structures the registry keeps.

A source returns plain dicts. ``{"card": "type", ...}`` is a type card (one per mark and section),
``{"card": "instance", ...}`` an instance card (one per component). :func:`card_from_dict` checks a
dict and turns it into :class:`TypeCard` / :class:`InstanceCard`; a dict that breaks the
conventions raises :class:`CardError` naming the field, and the registry records it as an issue
instead of drawing it.

Plan geometry is in unified frame millimetres (the skeleton's frame, normally ``main``):

- ``point``: ``point_mm`` [x, y] plus ``outline_mm`` (closed ring, the section as drawn);
- ``axis``: ``start_mm`` / ``end_mm`` centre line plus ``width_mm``;
- ``polygon``: ``points_mm`` ring plus optional ``holes_mm`` rings.

``anchor`` is the nearest labelled axis intersection and the offset from it
(``{"grid": "3/C", "offset_mm": [450, -250]}``), written by the context (``AssemblyContext.anchor``).

A vertical end is symbolic first (``level:基础顶面``, ``elevation:-3.100``, ``level:+4.150``,
``ref:<component_id>.top``) with ``offset_mm``; ``value_m`` is the solved elevation of the end
(offset included) and is None unless ``status`` is ``resolved``. An end that cannot be solved is
``unresolved``; ``bound_m`` may then carry the elevation the drawings do state on that side (a
column drawn ``基础顶面至7.750`` certainly reaches down to the lowest floor level ``-0.050``),
which the scene draws to and marks as partial. No value is ever assumed.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

CARD_VERSION = "scene3d-cards/1"

FAMILIES = (
    "column", "wall", "wall_column", "wall_beam", "beam", "slab", "raft", "footing", "sump",
    "foundation_beam", "stair", "post_pour_strip",
)
VERIFICATIONS = ("rule", "model_verified", "model_cross_sheet", "lead")
RELATIONS = ("supported_by", "frames_into", "hosted_by", "part_of")
PLAN_KINDS = ("point", "axis", "polygon")
END_RESOLVED = "resolved"
END_UNRESOLVED = "unresolved"
END_STATUSES = (END_RESOLVED, END_UNRESOLVED)
SYMBOL_PREFIXES = ("level:", "elevation:", "ref:")

_INSTANCE_KEYS = {
    "card", "component_id", "family", "mark", "type_id", "plan", "vertical", "relations", "source",
    "issues", "params",
}
_TYPE_KEYS = {"card", "type_id", "family", "mark", "section", "material", "source"}
_SOURCE_KEYS = {"drawing_ids", "view_keys", "handles", "facts", "tool", "verification", "corroborated_by", "note"}


class CardError(ValueError):
    """A card dict that breaks the conventions; ``field`` names the offending field."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(f"{field_name}: {message}")
        self.field = field_name


def component_id(family: str, source_key: str) -> str:
    """The stable component ID derived from the key of the source fact (or the source's own
    stable identity when the source is not a Ground fact)."""

    if family not in FAMILIES:
        raise CardError("family", f"unknown family {family!r}")
    if not source_key:
        raise CardError("component_id", "empty source key")
    return f"cmp:{family}:{hashlib.sha256(source_key.encode('utf-8')).hexdigest()[:20]}"


def type_id(family: str, mark: str | None, section_key: str) -> str:
    text = f"{family}|{mark or ''}|{section_key}"
    return f"type:{family}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}"


def symbol_level(name: str) -> str:
    return f"level:{name}"


def symbol_elevation(value_m: float) -> str:
    return f"elevation:{value_m:.3f}"


def symbol_ref(component: str, end: str) -> str:
    return f"ref:{component}.{end}"


@dataclass(frozen=True)
class VerticalEnd:
    symbol: str
    status: str
    value_m: float | None = None
    offset_mm: float = 0.0
    basis: str = ""
    level_id: str | None = None
    bound_m: float | None = None
    evidence: tuple[str, ...] = ()

    @property
    def resolved(self) -> bool:
        return self.status == END_RESOLVED and self.value_m is not None

    @property
    def drawable_m(self) -> float | None:
        """The elevation the scene draws this end at: the solved value, else the stated bound."""

        return self.value_m if self.resolved else self.bound_m

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"symbol": self.symbol, "status": self.status, "value_m": self.value_m, "offset_mm": self.offset_mm}
        if self.basis:
            out["basis"] = self.basis
        if self.level_id:
            out["level_id"] = self.level_id
        if self.bound_m is not None:
            out["bound_m"] = self.bound_m
        if self.evidence:
            out["evidence"] = list(self.evidence)
        return out


@dataclass(frozen=True)
class Plan:
    kind: str
    frame_id: str
    point_mm: tuple[float, float] | None = None
    outline_mm: tuple[tuple[float, float], ...] = ()
    start_mm: tuple[float, float] | None = None
    end_mm: tuple[float, float] | None = None
    width_mm: float | None = None
    points_mm: tuple[tuple[float, float], ...] = ()
    holes_mm: tuple[tuple[tuple[float, float], ...], ...] = ()
    anchor: Mapping[str, Any] | None = None

    def footprint(self) -> tuple[tuple[float, float], ...]:
        """The plan outline as one ring in frame mm (an axis widened by its width)."""

        if self.kind == "polygon":
            return self.points_mm
        if self.kind == "point":
            return self.outline_mm
        assert self.start_mm is not None and self.end_mm is not None and self.width_mm is not None
        (x0, y0), (x1, y1) = self.start_mm, self.end_mm
        length = math.hypot(x1 - x0, y1 - y0)
        if length <= 0:
            return ()
        nx, ny = -(y1 - y0) / length * self.width_mm / 2, (x1 - x0) / length * self.width_mm / 2
        return ((x0 + nx, y0 + ny), (x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x0 - nx, y0 - ny))

    def centre(self) -> tuple[float, float]:
        if self.kind == "point" and self.point_mm is not None:
            return self.point_mm
        if self.kind == "axis" and self.start_mm is not None and self.end_mm is not None:
            return ((self.start_mm[0] + self.end_mm[0]) / 2, (self.start_mm[1] + self.end_mm[1]) / 2)
        ring = self.footprint()
        return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "frame_id": self.frame_id}
        if self.kind == "point":
            out["point_mm"] = list(self.point_mm or ())
            out["outline_mm"] = [list(p) for p in self.outline_mm]
        elif self.kind == "axis":
            out["start_mm"] = list(self.start_mm or ())
            out["end_mm"] = list(self.end_mm or ())
            out["width_mm"] = self.width_mm
        else:
            out["points_mm"] = [list(p) for p in self.points_mm]
            if self.holes_mm:
                out["holes_mm"] = [[list(p) for p in ring] for ring in self.holes_mm]
        if self.anchor:
            out["anchor"] = dict(self.anchor)
        return out


@dataclass(frozen=True)
class Source:
    drawing_ids: tuple[str, ...]
    tool: str
    verification: str
    view_keys: tuple[str, ...] = ()
    handles: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    corroborated_by: tuple[Mapping[str, Any], ...] = ()
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "drawing_ids": list(self.drawing_ids), "view_keys": list(self.view_keys), "handles": list(self.handles),
            "facts": list(self.facts), "tool": self.tool, "verification": self.verification,
        }
        if self.corroborated_by:
            out["corroborated_by"] = [dict(item) for item in self.corroborated_by]
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class TypeCard:
    type_id: str
    family: str
    mark: str | None
    section: Mapping[str, Any]
    material: Mapping[str, Any]
    source: Source

    def to_dict(self) -> dict[str, Any]:
        return {
            "card": "type", "type_id": self.type_id, "family": self.family, "mark": self.mark,
            "section": dict(self.section), "material": dict(self.material), "source": self.source.to_dict(),
        }


@dataclass
class InstanceCard:
    """One component. Mutable only for the junction rules, which settle vertical ends, add
    relations and issues (``junctions.apply``); everything else is fixed by the source."""

    component_id: str
    family: str
    mark: str | None
    type_id: str | None
    plan: Plan | None
    bottom: VerticalEnd
    top: VerticalEnd
    source: Source
    relations: dict[str, list[str]] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def placed(self) -> bool:
        return self.plan is not None

    @property
    def z_range(self) -> tuple[float, float] | None:
        """(bottom, top) the scene draws, from solved ends or stated bounds; None if either side
        has neither, or the range is empty."""

        low, high = self.bottom.drawable_m, self.top.drawable_m
        if low is None or high is None or high - low <= 1e-6:
            return None
        return low, high

    @property
    def fully_resolved(self) -> bool:
        return self.bottom.resolved and self.top.resolved

    def relate(self, kind: str, target: str) -> None:
        if kind not in RELATIONS:
            raise CardError("relations", f"unknown relation {kind!r}")
        targets = self.relations.setdefault(kind, [])
        if target not in targets:
            targets.append(target)

    def add_issue(self, code: str, detail: str, **extra: Any) -> None:
        issue = {"code": code, "detail": detail, **extra}
        if issue not in self.issues:
            self.issues.append(issue)

    def to_dict(self) -> dict[str, Any]:
        return {
            "card": "instance", "component_id": self.component_id, "family": self.family, "mark": self.mark,
            "type_id": self.type_id, "plan": self.plan.to_dict() if self.plan is not None else None,
            "vertical": {"bottom": self.bottom.to_dict(), "top": self.top.to_dict()},
            "relations": {kind: list(targets) for kind, targets in self.relations.items() if targets},
            "source": self.source.to_dict(), "issues": [dict(issue) for issue in self.issues],
            "params": dict(self.params),
        }


# ---------------------------------------------------------------------------- dict → card


def card_from_dict(raw: Mapping[str, Any]) -> TypeCard | InstanceCard:
    if not isinstance(raw, Mapping):
        raise CardError("card", "a card is a dict")
    kind = raw.get("card")
    if kind == "type":
        return _type_card(raw)
    if kind == "instance":
        return _instance_card(raw)
    raise CardError("card", f"expected 'type' or 'instance', got {kind!r}")


def _type_card(raw: Mapping[str, Any]) -> TypeCard:
    unknown = set(raw) - _TYPE_KEYS
    if unknown:
        raise CardError(sorted(unknown)[0], "unknown type card field")
    family = _family(raw.get("family"))
    tid = raw.get("type_id")
    if not isinstance(tid, str) or not tid:
        raise CardError("type_id", "required")
    section = raw.get("section") or {}
    material = raw.get("material") or {}
    if not isinstance(section, Mapping) or not isinstance(material, Mapping):
        raise CardError("section", "section and material are dicts")
    return TypeCard(tid, family, _mark(raw.get("mark")), _plain(section), _plain(material), _source(raw.get("source")))


def _instance_card(raw: Mapping[str, Any]) -> InstanceCard:
    unknown = set(raw) - _INSTANCE_KEYS
    if unknown:
        raise CardError(sorted(unknown)[0], "unknown instance card field")
    family = _family(raw.get("family"))
    cid = raw.get("component_id")
    if not isinstance(cid, str) or not cid.startswith(f"cmp:{family}:"):
        raise CardError("component_id", f"must be derived with component_id({family!r}, source key)")
    plan = _plan(raw.get("plan"), family)
    vertical = raw.get("vertical")
    if not isinstance(vertical, Mapping):
        raise CardError("vertical", "bottom and top are required")
    bottom = _end(vertical.get("bottom"), "vertical.bottom")
    top = _end(vertical.get("top"), "vertical.top")
    relations: dict[str, list[str]] = {}
    for kind, targets in (raw.get("relations") or {}).items():
        if kind not in RELATIONS:
            raise CardError("relations", f"unknown relation {kind!r}")
        if not isinstance(targets, (list, tuple)) or not all(isinstance(t, str) and t.startswith("cmp:") for t in targets):
            raise CardError(f"relations.{kind}", "a list of component ids")
        relations[kind] = list(dict.fromkeys(targets))
    issues = []
    for issue in raw.get("issues") or ():
        if not isinstance(issue, Mapping) or not isinstance(issue.get("code"), str):
            raise CardError("issues", "each issue is a dict with a code")
        issues.append(_plain(issue))
    params = raw.get("params") or {}
    if not isinstance(params, Mapping):
        raise CardError("params", "a dict")
    type_ref = raw.get("type_id")
    if type_ref is not None and not isinstance(type_ref, str):
        raise CardError("type_id", "a string or None")
    return InstanceCard(
        component_id=cid, family=family, mark=_mark(raw.get("mark")), type_id=type_ref, plan=plan,
        bottom=bottom, top=top, source=_source(raw.get("source")), relations=relations, issues=issues,
        params=_plain(params),
    )


def _family(value: Any) -> str:
    if value not in FAMILIES:
        raise CardError("family", f"unknown family {value!r}")
    return str(value)


def _mark(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CardError("mark", "a string or None")
    return value.strip() or None


def _xy(value: Any, name: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise CardError(name, "an [x, y] pair in mm")
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, ValueError) as exc:
        raise CardError(name, "numbers") from exc
    if not (math.isfinite(x) and math.isfinite(y)):
        raise CardError(name, "finite numbers")
    return x, y


def _ring(value: Any, name: str, minimum: int = 3) -> tuple[tuple[float, float], ...]:
    if not isinstance(value, (list, tuple)) or len(value) < minimum:
        raise CardError(name, f"a ring of at least {minimum} points")
    ring = tuple(_xy(point, name) for point in value)
    if abs(_area(ring)) < 1.0:
        raise CardError(name, "ring with no area")
    return ring


def _area(ring: Sequence[tuple[float, float]]) -> float:
    return sum(ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1] for i in range(len(ring))) / 2


def _plan(value: Any, family: str) -> Plan | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise CardError("plan", "a dict or None")
    kind = value.get("kind")
    if kind not in PLAN_KINDS:
        raise CardError("plan.kind", f"one of {PLAN_KINDS}")
    frame = value.get("frame_id")
    if not isinstance(frame, str) or not frame:
        raise CardError("plan.frame_id", "required")
    anchor = value.get("anchor")
    if anchor is not None and not isinstance(anchor, Mapping):
        raise CardError("plan.anchor", "a dict")
    anchor = _plain(anchor) if anchor else None
    if kind == "point":
        return Plan(kind, frame, point_mm=_xy(value.get("point_mm"), "plan.point_mm"),
                    outline_mm=_ring(value.get("outline_mm"), "plan.outline_mm"), anchor=anchor)
    if kind == "axis":
        start, end = _xy(value.get("start_mm"), "plan.start_mm"), _xy(value.get("end_mm"), "plan.end_mm")
        if math.hypot(end[0] - start[0], end[1] - start[1]) < 1.0:
            raise CardError("plan.end_mm", "zero-length axis")
        width = value.get("width_mm")
        if not isinstance(width, (int, float)) or isinstance(width, bool) or width <= 0:
            raise CardError("plan.width_mm", "a positive number")
        return Plan(kind, frame, start_mm=start, end_mm=end, width_mm=float(width), anchor=anchor)
    holes = tuple(_ring(ring, "plan.holes_mm") for ring in value.get("holes_mm") or ())
    return Plan(kind, frame, points_mm=_ring(value.get("points_mm"), "plan.points_mm"), holes_mm=holes, anchor=anchor)


def _end(value: Any, name: str) -> VerticalEnd:
    if not isinstance(value, Mapping):
        raise CardError(name, "a dict")
    symbol = value.get("symbol")
    if not isinstance(symbol, str) or not symbol.startswith(SYMBOL_PREFIXES) or len(symbol.split(":", 1)[1]) == 0:
        raise CardError(f"{name}.symbol", f"starts with one of {SYMBOL_PREFIXES}")
    status = value.get("status")
    if status not in END_STATUSES:
        raise CardError(f"{name}.status", f"one of {END_STATUSES}")
    number = value.get("value_m")
    if status == END_RESOLVED:
        if not isinstance(number, (int, float)) or isinstance(number, bool) or not math.isfinite(number):
            raise CardError(f"{name}.value_m", "a resolved end has a number")
    elif number is not None:
        raise CardError(f"{name}.value_m", "an unresolved end has no value (no assumed elevations)")
    bound = value.get("bound_m")
    if bound is not None and (status == END_RESOLVED or not isinstance(bound, (int, float)) or isinstance(bound, bool)):
        raise CardError(f"{name}.bound_m", "only an unresolved end carries a stated bound")
    offset = value.get("offset_mm", 0.0)
    if not isinstance(offset, (int, float)) or isinstance(offset, bool):
        raise CardError(f"{name}.offset_mm", "a number")
    evidence = value.get("evidence") or ()
    return VerticalEnd(
        symbol=symbol, status=status, value_m=None if number is None else round(float(number), 4),
        offset_mm=float(offset), basis=str(value.get("basis") or ""), level_id=value.get("level_id") or None,
        bound_m=None if bound is None else round(float(bound), 4), evidence=tuple(str(item) for item in evidence),
    )


def _source(value: Any) -> Source:
    if not isinstance(value, Mapping):
        raise CardError("source", "a dict")
    unknown = set(value) - _SOURCE_KEYS
    if unknown:
        raise CardError(f"source.{sorted(unknown)[0]}", "unknown source field")
    drawings = tuple(str(item) for item in value.get("drawing_ids") or ())
    if not drawings:
        raise CardError("source.drawing_ids", "at least one drawing")
    tool = value.get("tool")
    if not isinstance(tool, str) or not tool:
        raise CardError("source.tool", "required")
    verification = value.get("verification")
    if verification not in VERIFICATIONS:
        raise CardError("source.verification", f"one of {VERIFICATIONS}")
    if verification == "lead":
        raise CardError("source.verification", "a lead (unverified clue) does not enter the 3D entities")
    corroborated = tuple(_plain(item) for item in value.get("corroborated_by") or () if isinstance(item, Mapping))
    return Source(
        drawing_ids=drawings, tool=tool, verification=str(verification),
        view_keys=tuple(str(item) for item in value.get("view_keys") or ()),
        handles=tuple(str(item) for item in value.get("handles") or ()),
        facts=tuple(str(item) for item in value.get("facts") or ()),
        corroborated_by=corroborated, note=str(value.get("note") or ""),
    )


def _plain(value: Any) -> Any:
    """A JSON-plain copy (tuples become lists), so cards hash and compare by content."""

    return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def card_digest(card: TypeCard | InstanceCard) -> str:
    text = json.dumps(card.to_dict(), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
