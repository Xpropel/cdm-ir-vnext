"""The assembly context (``ctx``) every card source receives (``docs/scene3d-assembly.md`` §6).

``AssemblyContext`` gives a source four things and nothing else:

1. runtime drawing data: ``port`` (the compiler's sheet entities, read-only), ``sheet(drawing)``,
   ``sheet_pack(drawing)``, ``formal_number(drawing)``;
2. the skeleton's per-view registration: ``locate`` / ``locate_ring`` map drawing points of one view
   to frame millimetres through that view's patches, ``anchor`` names the nearest labelled axis
   intersection; a view the skeleton did not register raises :class:`Unplaced` (never a guessed
   transform);
3. the vertical system (``vertical``, :class:`VerticalSystem`): the frame's level table and datum,
   view → level ends (only from what the skeleton wrote from titles and notes), exact-name lookups
   and the storeys the scene is cut into;
4. extractor entries: ``columns()`` / ``slabs()`` (the column and slab extractors' builds, memoised
   with the same keys as their tools) and ``member_rows(task_id)`` (stored recognition rows of an
   assist task, never a new model call).

Sources may share derived data through ``shared`` (e.g. the wall reading used by walls and wall
columns) and report context-level problems through ``issue``.

Detached frames (``detached``): a frame of its own (``annex:<drawing>``, unlabelled congruent views)
that no drawing relates to the main frame (``located_in`` None) is assembled as a sub-model in its
own coordinates: its views locate into that frame (``Located.frame_id``), its levels are its own
(``vertical_for``), junctions stay inside it, and the scene shows it beside the main building at
``display_offset`` — a display shift, never a location (design §2).

Verified level aliases (``structure.level_alias`` proposals that passed their code checks) bind a
name without a number to a level inside an axis range; the vertical system uses them only where
they hold (``view_end(..., at_mm=)``, ``by_name(..., at_mm=)``) with basis
``level_alias_verified`` and the proposal and drawing handles as evidence.

Indicative ends (owner decision 2026-11-12, cross-sheet design 10.1 #4; ``view_indicative``): a
view-title name that neither the level table nor a verified alias solves, where the drawing's own
note states an architectural elevation over the member's place and a column plan's title states a
structural level of that same number over that place, is drawn at that number as an indication
only: the end stays ``unresolved``, ``bound_m`` carries the number, ``basis`` is
``INDICATIVE_BASIS`` and the evidence cites both statements.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from .cards import END_RESOLVED, END_UNRESOLVED, VerticalEnd, symbol_elevation, symbol_level

LEVEL_TOL_M = 0.0005
FOUNDATION_ROLE = "foundation"
FLOOR_ROLES = ("floor", "roof")
LEVEL_ALIAS_TASK = "structure.level_alias"
ALIAS_BASIS = "level_alias_verified"
ALIAS_ZONE_TOL_MM = 500.0  # an eccentric member on the range's boundary axis still belongs to it
DETACHED_GAP_MM = 10000.0
DETACHED_NOTE = "未定位：结构图未给出与主楼的相对位置"
INDICATIVE_BASIS = "indicative:architectural_note_vs_column_plan_title"
INDICATIVE_LABEL = "板图写的是建筑找坡标高，按柱图图名示意，待确认"
LANDING_INDICATIVE_BASIS = "indicative:same_section_landing_detail"
INDICATIVE_VIEW_TYPE = "column_plan"


@dataclass(frozen=True)
class AliasBinding:
    """One verified binding of a level name: ``value_m`` (level ``level_id``) holds inside ``box_mm``
    of ``frame_id`` (None: the whole frame). ``unit`` ``title_block`` holds on one view
    (``drawing_id``, ``view_key``); ``schedule_row`` on the name wherever the box holds."""

    unit: str
    name: str
    name_key: str
    value_m: float
    level_id: str | None
    frame_id: str
    box_mm: tuple[float, float, float, float] | None
    scope: str
    drawing_id: str | None
    view_key: str | None
    elevation_kind: str
    assist_ref: str
    evidence: tuple[str, ...]
    mark_key: str | None = None

    def holds_at(self, x_mm: float, y_mm: float) -> bool:
        if self.box_mm is None:
            return True
        x0, y0, x1, y1 = self.box_mm
        tol = ALIAS_ZONE_TOL_MM
        return x0 - tol <= x_mm <= x1 + tol and y0 - tol <= y_mm <= y1 + tol

    def end(self, symbol_name: str) -> VerticalEnd:
        evidence = (f"level_alias:{self.assist_ref}", *self.evidence)
        if self.elevation_kind and self.elevation_kind != "structural":
            evidence += (f"elevation_kind:{self.elevation_kind}",)
        return VerticalEnd(symbol_level(symbol_name), END_RESOLVED, round(self.value_m, 4), basis=ALIAS_BASIS,
                           level_id=self.level_id, evidence=evidence)

    def to_dict(self) -> dict[str, Any]:
        return {"unit": self.unit, "name": self.name, "value_m": self.value_m, "level_id": self.level_id, "frame_id": self.frame_id,
                "scope": self.scope, "box_mm": [side if math.isfinite(side) else None for side in self.box_mm] if self.box_mm else None,
                "drawing_id": self.drawing_id,
                "view_key": self.view_key, "elevation_kind": self.elevation_kind, "assist_ref": self.assist_ref,
                "evidence": list(self.evidence), "mark_key": self.mark_key}


def alias_bindings(rows: Iterable[Mapping[str, Any]], skeleton: Any) -> tuple[AliasBinding, ...]:
    """Verified ``structure.level_alias`` rows (stored proposals, each already through its code
    checks) as bindings; a row without a number, frame or a placeable range is left out."""

    from cdm_ir.disciplines.structure.extractors.readers.levels import level_name_key

    found: dict[tuple[Any, ...], AliasBinding] = {}
    for row in rows:
        value = row.get("value_m")
        frame_id = row.get("frame_id")
        name = str(row.get("name") or "")
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not frame_id or not name:
            continue
        box, scope = _binding_box(row, skeleton, str(frame_id))
        if box is False:
            continue
        evidence = tuple(dict.fromkeys(str(ref) for ref in row.get("evidence_refs") or ()))
        binding = AliasBinding(
            unit=str(row.get("unit") or ""), name=name, name_key=level_name_key(name) or name, value_m=float(value),
            level_id=row.get("level_id"), frame_id=str(frame_id), box_mm=box, scope=scope,
            drawing_id=str(row.get("drawing_id") or "").upper() or None, view_key=row.get("view_key"),
            elevation_kind=str(row.get("elevation_kind") or "structural"), assist_ref=str(row.get("assist_ref") or ""),
            evidence=evidence, mark_key=row.get("mark_key"),
        )
        key = (binding.unit, binding.name_key, binding.value_m, binding.box_mm, binding.drawing_id if binding.unit == "title_block" else None,
               binding.view_key if binding.unit == "title_block" else None)
        if key not in found:
            found[key] = binding
    return tuple(found.values())


def _binding_box(row: Mapping[str, Any], skeleton: Any, frame_id: str) -> tuple[tuple[float, float, float, float] | None, str] | tuple[bool, str]:
    zone_id = row.get("zone_id")
    if zone_id:
        zone = skeleton.zone(zone_id) if hasattr(skeleton, "zone") else None
        if zone is None:
            return False, ""
        return (tuple(zone.bbox_mm) if zone.kind != "frame" and zone.bbox_mm else None), str(row.get("zone") or zone_id)
    low, high = row.get("axis_from"), row.get("axis_to")
    if not low and not high:
        return None, "全部"
    frame = skeleton.frame(frame_id)
    if frame is None or not low or not high:
        return False, ""
    for orientation in ("x", "y"):
        a, b = frame.coord(str(low), orientation), frame.coord(str(high), orientation)
        if a is not None and b is not None:
            lo, hi = min(a, b), max(a, b)
            box = (lo, -math.inf, hi, math.inf) if orientation == "x" else (-math.inf, lo, math.inf, hi)
            return box, f"{low}-{high}"
    return False, ""


class Unplaced(Exception):
    """A drawing point the unified frame cannot take. ``code``: ``view_unknown`` |
    ``view_<status>`` (``view_own_frame``, ``view_unregistered``) | ``view_other_frame`` |
    ``outside_patches`` | ``spans_patches``."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Located:
    frame_id: str
    view_key: str
    patch_index: int
    status: str
    basis: str  # ``view_key`` (the source named the view) | ``view_region`` (found by the point)
    inside_grid: bool


@dataclass(frozen=True)
class Storey:
    storey_id: str
    label: str
    low_m: float
    high_m: float | None
    level_id: str | None


class VerticalSystem:
    """Levels and datum of one frame, as the skeleton states them, plus the verified level aliases
    of that frame (``aliases``)."""

    def __init__(self, skeleton: Any, frame_id: str, aliases: Iterable[AliasBinding] = ()) -> None:
        self.skeleton = skeleton
        self.frame_id = frame_id
        self.levels = tuple(level for level in skeleton.levels if level.frame_id == frame_id)
        self.datum = skeleton.datum
        self.aliases = tuple(binding for binding in aliases if binding.frame_id == frame_id)

    # ------------------------------------------------------------ views

    def view_level(self, drawing_id: str, view_key: str) -> Any | None:
        try:
            return self.skeleton.registration(drawing_id, view_key).level
        except KeyError:
            return None

    def view_end(self, drawing_id: str, view_key: str, which: str, at_mm: tuple[float, float] | None = None) -> VerticalEnd | None:
        """The ``at`` / ``lower`` / ``upper`` end of the view's title level as a card end, or None
        when the title states no such end. A name the level table cannot solve takes a verified
        alias of this view holding at ``at_mm`` (frame mm of the member)."""

        level = self.view_level(drawing_id, view_key)
        if level is None:
            return None
        for end in level.ends:
            if end.end == which:
                found = self.end_of(end, drawing_id)
                if not found.resolved and at_mm is not None:
                    alias = self.view_alias(drawing_id, view_key, end, at_mm)
                    if alias is not None:
                        return alias
                return found
        return None

    def view_alias(self, drawing_id: str, view_key: str, ref: Any, at_mm: tuple[float, float]) -> VerticalEnd | None:
        from cdm_ir.disciplines.structure.extractors.readers.levels import level_name_key

        key = level_name_key(ref.name or ref.written or "") or (ref.name or ref.written)
        hits = [binding for binding in self.aliases
                if binding.unit == "title_block" and binding.drawing_id == str(drawing_id).upper() and binding.view_key == view_key
                and binding.name_key == key and binding.holds_at(*at_mm)]
        values = {round(binding.value_m, 4) for binding in hits}
        if len(values) != 1:
            return None
        return hits[0].end(ref.name or ref.written)

    def view_indicative(self, drawing_id: str, view_key: str, which: str, at_mm: tuple[float, float] | None) -> VerticalEnd | None:
        """The indicative end of the view's title level at ``at_mm`` (module docstring), or None.

        Needed: the title end names a level without a number; this drawing's own notes state an
        architectural elevation whose zone holds the member; a column plan title of another
        drawing states a structural level of the same number and role whose zone holds it; exactly
        one number satisfies both. The end is never resolved: the scene draws to ``bound_m`` and the
        card says it is an indication waiting for confirmation."""

        level = self.view_level(drawing_id, view_key)
        if level is None or at_mm is None:
            return None
        ref = next((end for end in level.ends if end.end == which), None)
        if ref is None or (ref.value_m is not None and ref.status in ("stated", "borrowed_exact_name")):
            return None
        named = self.level(ref.level_id)
        role = getattr(named, "role", None)
        drawing = str(drawing_id).upper()
        notes: list[tuple[float, Any]] = []
        titles: list[tuple[float, Any]] = []
        for candidate in self.levels:
            if candidate.value_m is None:
                continue
            value = round(float(candidate.value_m), 4)
            for source in getattr(candidate, "sources", ()) or ():
                if source.status != "stated" or not self._zones_hold(source.zone_ids or candidate.zone_ids, at_mm):
                    continue
                if source.nature == "architectural" and str(source.drawing_id).upper() == drawing and source.source_kind != "view_title":
                    notes.append((value, source))
                elif (source.nature == "structural" and candidate.nature == "structural" and source.source_kind == "view_title"
                      and str(source.drawing_id).upper() != drawing and (role is None or candidate.role == role)
                      and self._view_type(source.drawing_id, source.view_key) == INDICATIVE_VIEW_TYPE):
                    titles.append((value, source))
        common = sorted({a for a, _ in notes if any(abs(a - b) <= LEVEL_TOL_M for b, _ in titles)})
        if len(common) != 1:
            return None
        value = common[0]
        cited = [source for found, source in (*notes, *titles) if abs(found - value) <= LEVEL_TOL_M]
        evidence = tuple(dict.fromkeys(f"cad:{source.drawing_id}:{handle}" for source in cited for handle in source.handles))
        return VerticalEnd(symbol_level(ref.name or ref.written), END_UNRESOLVED, None, basis=INDICATIVE_BASIS, level_id=ref.level_id,
                           bound_m=value, evidence=evidence)

    def indicative_note(self, end: VerticalEnd) -> dict[str, Any]:
        """``display.indicative`` of an end ``view_indicative`` gave: the label, the basis and the
        cited drawings with their handles."""

        cited: dict[str, list[str]] = {}
        for ref in end.evidence:
            parts = str(ref).split(":")
            if len(parts) == 3 and parts[0] == "cad":
                cited.setdefault(parts[1], []).append(parts[2])
        return {"label": INDICATIVE_LABEL, "basis": INDICATIVE_BASIS.split(":", 1)[1], "value_m": end.bound_m,
                "evidence": [{"drawing_id": drawing, "handles": list(dict.fromkeys(handles))} for drawing, handles in cited.items()]}

    def _zones_hold(self, zone_ids: Sequence[str], at_mm: tuple[float, float]) -> bool:
        for zone_id in zone_ids or ():
            zone = self.skeleton.zone(zone_id) if hasattr(self.skeleton, "zone") else None
            if zone is None:
                continue
            box = zone.bbox_mm if getattr(zone, "kind", None) != "frame" else None
            if not box:
                return True
            tol = ALIAS_ZONE_TOL_MM
            if box[0] - tol <= at_mm[0] <= box[2] + tol and box[1] - tol <= at_mm[1] <= box[3] + tol:
                return True
        return False

    def _view_type(self, drawing_id: str, view_key: str | None) -> str | None:
        try:
            return self.skeleton.registration(drawing_id, view_key).view_type
        except (KeyError, AttributeError):
            return None

    def name_alias(self, name: str, at_mm: tuple[float, float]) -> VerticalEnd | None:
        from cdm_ir.disciplines.structure.extractors.readers.levels import level_name_key

        key = level_name_key(name) or name
        hits = [binding for binding in self.aliases if binding.name_key == key and binding.holds_at(*at_mm)]
        values = {round(binding.value_m, 4) for binding in hits}
        if len(values) != 1:
            return None
        return hits[0].end(name)

    def end_of(self, ref: Any, drawing_id: str) -> VerticalEnd:
        symbol = symbol_level(ref.name) if ref.name else (
            symbol_elevation(ref.value_m) if ref.value_m is not None else symbol_level(ref.written))
        evidence = (f"view_title:{drawing_id}:{ref.written}",)
        if ref.value_m is not None and ref.status in ("stated", "borrowed_exact_name"):
            basis = "view_title" if ref.status == "stated" else "view_title_borrowed_exact_name"
            return VerticalEnd(symbol, END_RESOLVED, round(float(ref.value_m), 4), basis=basis, level_id=ref.level_id, evidence=evidence)
        return VerticalEnd(symbol, END_UNRESOLVED, None, basis="view_title_unresolved", level_id=ref.level_id, evidence=evidence)

    # ------------------------------------------------------------ levels

    def level(self, level_id: str | None) -> Any | None:
        return None if level_id is None else self.skeleton.level(level_id)

    def by_name(self, name: str, at_mm: tuple[float, float] | None = None) -> VerticalEnd:
        """``level:<name>`` solved by the frame's level table, exact name only (R3), else by a
        verified alias of the name holding at ``at_mm``."""

        found = [level for level in self.skeleton.levels_named(name) if level.frame_id == self.frame_id]
        values = sorted({round(float(level.value_m), 4) for level in found if level.value_m is not None})
        if len(values) == 1:
            level = next(level for level in found if level.value_m is not None)
            return VerticalEnd(symbol_level(name), END_RESOLVED, values[0], basis="level_table_exact_name", level_id=level.level_id)
        if not values and at_mm is not None:
            alias = self.name_alias(name, at_mm)
            if alias is not None:
                return alias
        basis = "level_name_ambiguous" if values else "level_name_unresolved"
        level_id = found[0].level_id if found else None
        return VerticalEnd(symbol_level(name), END_UNRESOLVED, None, basis=basis, level_id=level_id)

    def elevation(self, value_m: float, basis: str, evidence: Sequence[str] = ()) -> VerticalEnd:
        value = round(float(value_m), 4)
        match = next((level for level in self.levels if level.value_m is not None and abs(level.value_m - value) <= LEVEL_TOL_M), None)
        return VerticalEnd(symbol_elevation(value), END_RESOLVED, value, basis=basis,
                           level_id=match.level_id if match is not None else None, evidence=tuple(evidence))

    def is_foundation(self, end: VerticalEnd) -> bool:
        level = self.level(end.level_id)
        return level is not None and level.role == FOUNDATION_ROLE

    def floor_levels(self) -> tuple[float, ...]:
        """Numeric structural floor and roof levels of the frame, ascending."""

        return tuple(sorted({
            round(float(level.value_m), 4) for level in self.levels
            if level.value_m is not None and level.role in FLOOR_ROLES and level.nature == "structural"
        }))

    def lowest_floor_m(self) -> float | None:
        floors = self.floor_levels()
        return floors[0] if floors else None

    def bottom_levels(self) -> tuple[float, ...]:
        return tuple(sorted({
            round(float(level.value_m), 4) for level in self.levels
            if level.value_m is not None and level.role == FOUNDATION_ROLE
        }))

    # ------------------------------------------------------------ storeys

    def storeys(self) -> tuple[Storey, ...]:
        """The frame cut at its structural floor and roof levels; one foundation storey below the
        lowest floor when the table has foundation levels. A storey runs from its level up to the
        next one (the last one is open)."""

        floors = list(self.floor_levels())
        if not floors:
            return ()
        cuts: list[tuple[float, str | None]] = []
        bottoms = self.bottom_levels()
        if bottoms and bottoms[0] < floors[0] - LEVEL_TOL_M:
            cuts.append((bottoms[0], None))
        for value in floors:
            match = next((level.level_id for level in self.levels if level.value_m is not None and abs(level.value_m - value) <= LEVEL_TOL_M and level.role in FLOOR_ROLES), None)
            cuts.append((value, match))
        out = []
        for position, (value, level_id) in enumerate(cuts):
            high = cuts[position + 1][0] if position + 1 < len(cuts) else None
            label = f"{_fmt(value)} ~ {_fmt(high)}" if high is not None else f"{_fmt(value)} 以上"
            out.append(Storey(f"el{value:.3f}", label, value, high, level_id))
        return tuple(out)

    def storeys_of(self, low: float, high: float, *, thin: bool = False) -> tuple[str, ...]:
        """Storeys a member spans. A floor-system member (``thin``: slab, raft, beam) belongs to
        the storey whose level its top sits on (the slab of level L and the beams under it are
        the floor of storey L); others to every storey their range overlaps by more than a
        centimetre."""

        storeys = self.storeys()
        if not storeys:
            return ()
        if thin:
            chosen = storeys[0]
            for storey in storeys:
                if high >= storey.low_m - 0.06:
                    chosen = storey
            return (chosen.storey_id,)
        found = []
        for storey in storeys:
            top = storey.high_m if storey.high_m is not None else float("inf")
            if high > storey.low_m + 0.01 and low < top - 0.01:
                found.append(storey.storey_id)
        if not found:
            found = [min(storeys, key=lambda storey: abs(storey.low_m - low)).storey_id]
        return tuple(found)

    def to_dict(self) -> dict[str, Any]:
        datum = None
        if self.datum is not None:
            datum = {"relative_m": self.datum.relative_m, "absolute_m": self.datum.absolute_m, "system": self.datum.system, "status": self.datum.status}
        return {
            "frame_id": self.frame_id, "datum": datum,
            "levels": [
                {"level_id": level.level_id, "names": list(level.names), "value_m": level.value_m, "nature": level.nature,
                 "role": level.role, "status": level.status}
                for level in self.levels
            ],
            "storeys": [storey.__dict__ for storey in self.storeys()],
            "aliases": [binding.to_dict() for binding in self.aliases],
        }


def _fmt(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:+.3f}".replace("+0.000", "±0.000")


class AssemblyContext:
    """See the module docstring. ``columns_entry`` / ``slabs_entry`` / ``rows_entry`` replace the
    extractor entries (tests feed synthetic builds through them)."""

    def __init__(
        self,
        *,
        project_ref: str,
        port: Any,
        skeleton: Any,
        frame_id: str | None = None,
        overlay: Any = None,
        columns_entry: Callable[[], Any] | None = None,
        slabs_entry: Callable[[], Any] | None = None,
        rows_entry: Callable[[str], list[dict[str, Any]]] | None = None,
        pack_entry: Callable[[str], Any] | None = None,
        sheet_entry: Callable[[str], Any] | None = None,
    ) -> None:
        self.project_ref = project_ref
        self.port = port
        self.skeleton = skeleton
        self.frame_id = frame_id or main_frame(skeleton)
        self.overlay = overlay
        self.shared: dict[str, Any] = {}
        self.issues: list[dict[str, Any]] = []
        self._columns_entry = columns_entry
        self._slabs_entry = slabs_entry
        self._rows_entry = rows_entry
        self._pack_entry = pack_entry
        self._sheet_entry = sheet_entry
        self._lock = threading.Lock()
        self._memo: dict[Any, Any] = {}
        self._views: dict[str, list[Any]] = {}
        for registration in skeleton.registrations:
            self._views.setdefault(registration.drawing_id.upper(), []).append(registration)

    # ------------------------------------------------------------ drawing data

    @property
    def sheet_port(self) -> Any:
        """``port`` under the name the reader-style sources (beams, foundations) look up."""
        return self.port

    def formal_number(self, drawing_id: str) -> str:
        views = self._views.get(str(drawing_id).upper()) or ()
        return views[0].formal_number if views else str(drawing_id)

    def sheet(self, drawing_id: str) -> Any:
        if self._sheet_entry is not None:
            return self._memoised(("sheet", drawing_id), lambda: self._sheet_entry(drawing_id))
        from cdm_ir.disciplines.structure.extractors.readers.entities import load_sheet

        return load_sheet(self.port, drawing_id)

    def sheet_pack(self, drawing_id: str) -> Any:
        def build() -> Any:
            if self._pack_entry is not None:
                return self._pack_entry(drawing_id)
            from cdm_ir.disciplines.structure.extractors.readers.sheet_pack import build_sheet_pack

            return build_sheet_pack(self.port, drawing_id)

        return self._memoised(("pack", drawing_id), build)

    def columns(self) -> Any:
        """The column extractor's build (``column_slab_tools._ColumnBuild``)."""

        def build() -> Any:
            if self._columns_entry is not None:
                return self._columns_entry()
            from cdm_ir.capabilities import column_slab_tools as tools

            return tools._built(tools._COLUMN_MEMO, tools._build_columns, self.port, self.project_ref)

        return self._memoised("columns", build)

    def slabs(self) -> Any:
        """The slab extractor's build (``column_slab_tools._SlabBuild``)."""

        def build() -> Any:
            if self._slabs_entry is not None:
                return self._slabs_entry()
            from cdm_ir.capabilities import column_slab_tools as tools

            return tools._built(tools._SLAB_MEMO, tools._build_slabs, self.port, self.project_ref)

        return self._memoised("slabs", build)

    def member_rows(self, task_id: str) -> list[dict[str, Any]]:
        """Stored rows of every drawing of an assist recognition task (no model call)."""

        def read() -> list[dict[str, Any]]:
            if self._rows_entry is not None:
                return [dict(row) for row in self._rows_entry(task_id)]
            from cdm_ir.capabilities.member_recognition import task_rows

            return task_rows(self.overlay, task_id, self.project_ref)

        return self._memoised(("rows", task_id), read)

    # ------------------------------------------------------------ vertical systems and frames

    @property
    def vertical(self) -> VerticalSystem:
        return self.vertical_for(self.frame_id)

    def vertical_for(self, frame_id: str | None) -> VerticalSystem:
        """The vertical system of a frame (the main one or a detached sub-model's)."""

        frame = frame_id or self.frame_id
        return self._memoised(("vertical", frame), lambda: VerticalSystem(self.skeleton, frame, self.aliases()))

    def aliases(self) -> tuple[AliasBinding, ...]:
        """Verified level-alias bindings (stored proposals; no model call)."""

        def build() -> tuple[AliasBinding, ...]:
            if self._rows_entry is None and self.overlay is None:
                return ()
            try:
                rows = self.member_rows(LEVEL_ALIAS_TASK)
            except Exception as exc:  # noqa: BLE001 - the aliases are optional evidence
                self.issue("level_alias_rows_failed", f"{type(exc).__name__}: {exc}")
                return ()
            return alias_bindings(rows, self.skeleton)

        return self._memoised("aliases", build)

    def detached(self) -> dict[str, tuple[float, float]]:
        """Detached frames → display offset (mm) beside the main frame."""

        return self._memoised("detached", lambda: detached_frames(self.skeleton, self.frame_id))

    def display_offset(self, frame_id: str | None) -> tuple[float, float]:
        return self.detached().get(frame_id or self.frame_id, (0.0, 0.0))

    def memo(self, key: Any, build: Callable[[], Any]) -> Any:
        """A value shared by the sources of one assembly run, built once."""

        return self._memoised(("source", key), build)

    def _memoised(self, key: Any, build: Callable[[], Any]) -> Any:
        with self._lock:
            if key in self._memo:
                return self._memo[key]
        value = build()
        with self._lock:
            return self._memo.setdefault(key, value)

    # ------------------------------------------------------------ plan coordinates

    def registration(self, drawing_id: str, view_key: str) -> Any | None:
        try:
            return self.skeleton.registration(drawing_id, view_key)
        except KeyError:
            return None

    def _view_for(self, drawing_id: str, view_key: str | None, points: Sequence[tuple[float, float]]) -> tuple[Any, str]:
        registration = self.registration(drawing_id, view_key) if view_key else None
        if registration is not None:
            return registration, "view_key"
        for candidate in self._views.get(str(drawing_id).upper()) or ():
            if not candidate.is_plan or not candidate.patches:
                continue
            if all(any(patch.contains(x, y, 2.0) for patch in candidate.patches) for x, y in points):
                return candidate, "view_region"
        raise Unplaced("view_unknown", f"{drawing_id}/{view_key or '?'}: the skeleton has no plan view drawing these points")

    def locate_ring(
        self, drawing_id: str, view_key: str | None, points: Sequence[tuple[float, float]]
    ) -> tuple[list[tuple[float, float]], Located]:
        """Drawing points of one view → frame mm, all through one patch of the view's registration."""

        if not points:
            raise Unplaced("outside_patches", "no points")
        registration, basis = self._view_for(drawing_id, view_key, points)
        if not registration.registered or registration.frame_id is None:
            raise Unplaced(f"view_{registration.status}", f"{registration.formal_number} {registration.view_key}: {registration.reason or registration.status}")
        if registration.frame_id != self.frame_id and registration.frame_id not in self.detached():
            raise Unplaced("view_other_frame", f"{registration.formal_number} {registration.view_key} sits in frame {registration.frame_id}")
        chosen = None
        for position, patch in enumerate(registration.patches):
            if all(patch.contains(x, y, 2.0) for x, y in points):
                chosen = (position, patch)
                break
        if chosen is None:
            inside = [any(patch.contains(x, y, 2.0) for patch in registration.patches) for x, y in points]
            code = "spans_patches" if all(inside) else "outside_patches"
            raise Unplaced(code, f"{registration.formal_number} {registration.view_key}: points not inside one patch")
        position, patch = chosen
        out = [patch.to_frame(x, y) for x, y in points]
        cx = sum(p[0] for p in points) / len(points)
        cy = sum(p[1] for p in points) / len(points)
        return out, Located(registration.frame_id, registration.view_key, position, registration.status, basis, patch.inside_grid(cx, cy))

    def locate(self, drawing_id: str, view_key: str | None, x: float, y: float) -> tuple[tuple[float, float], Located]:
        points, located = self.locate_ring(drawing_id, view_key, [(x, y)])
        return points[0], located

    def anchor(self, x_mm: float, y_mm: float, frame_id: str | None = None) -> dict[str, Any] | None:
        try:
            ref = self.skeleton.grid_ref(frame_id or self.frame_id, x_mm, y_mm)
        except KeyError:
            return None
        if ref.x_label is None or ref.y_label is None:
            return None
        return {"grid": f"{ref.x_label}/{ref.y_label}", "offset_mm": [round(ref.x_offset_mm or 0.0), round(ref.y_offset_mm or 0.0)], "text": ref.text}

    def axis_mm(self, label: str, orientation: str) -> float | None:
        frame = self.skeleton.frame(self.frame_id)
        return None if frame is None else frame.coord(label, orientation)

    # ------------------------------------------------------------ issues

    def issue(self, code: str, detail: str, **extra: Any) -> None:
        entry = {"code": code, "detail": detail, **extra}
        with self._lock:
            if entry not in self.issues:
                self.issues.append(entry)


def detached_frames(skeleton: Any, main_id: str) -> dict[str, tuple[float, float]]:
    """Frames with registered plan views that no drawing places in ``main_id`` → display offset (mm):
    to the right of the main frame's last axis with ``DETACHED_GAP_MM`` clear, stacked upward."""

    main = skeleton.frame(main_id)
    if main is None:
        return {}
    right = max((axis.coord_mm for axis in main.axes_x), default=0.0)
    cursor = min((axis.coord_mm for axis in main.axes_y), default=0.0)
    used = {registration.frame_id for registration in skeleton.registrations
            if registration.registered and registration.frame_id and registration.is_plan}
    out: dict[str, tuple[float, float]] = {}
    for frame in sorted(skeleton.frames, key=lambda item: item.frame_id):
        if frame.frame_id == main_id or frame.located_in is not None or frame.frame_id not in used:
            continue
        xs = [axis.coord_mm for axis in frame.axes_x] or [0.0]
        ys = [axis.coord_mm for axis in frame.axes_y] or [0.0]
        out[frame.frame_id] = (round(right + DETACHED_GAP_MM - min(xs), 1), round(cursor - min(ys), 1))
        cursor += max(ys) - min(ys) + DETACHED_GAP_MM
    return out


def main_frame(skeleton: Any) -> str:
    """The frame most registered plan views sit in (``main`` on a normal project)."""

    counts: dict[str, int] = {}
    for registration in skeleton.registrations:
        if registration.registered and registration.frame_id and registration.is_plan:
            counts[registration.frame_id] = counts.get(registration.frame_id, 0) + 1
    if not counts:
        return "main"
    return max(sorted(counts), key=lambda frame: counts[frame])


def digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rows_digest(rows: Iterable[Mapping[str, Any]]) -> str:
    return digest(sorted((json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) for row in rows)))
