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
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from .cards import END_RESOLVED, END_UNRESOLVED, VerticalEnd, symbol_elevation, symbol_level

LEVEL_TOL_M = 0.0005
FOUNDATION_ROLE = "foundation"
FLOOR_ROLES = ("floor", "roof")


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
    """Levels and datum of one frame, as the skeleton states them."""

    def __init__(self, skeleton: Any, frame_id: str) -> None:
        self.skeleton = skeleton
        self.frame_id = frame_id
        self.levels = tuple(level for level in skeleton.levels if level.frame_id == frame_id)
        self.datum = skeleton.datum

    # ------------------------------------------------------------ views

    def view_level(self, drawing_id: str, view_key: str) -> Any | None:
        try:
            return self.skeleton.registration(drawing_id, view_key).level
        except KeyError:
            return None

    def view_end(self, drawing_id: str, view_key: str, which: str) -> VerticalEnd | None:
        """The ``at`` / ``lower`` / ``upper`` end of the view's title level as a card end, or None
        when the title states no such end."""

        level = self.view_level(drawing_id, view_key)
        if level is None:
            return None
        for end in level.ends:
            if end.end == which:
                return self.end_of(end, drawing_id)
        return None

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

    def by_name(self, name: str) -> VerticalEnd:
        """``level:<name>`` solved by the frame's level table, exact name only (R3)."""

        found = [level for level in self.skeleton.levels_named(name) if level.frame_id == self.frame_id]
        values = sorted({round(float(level.value_m), 4) for level in found if level.value_m is not None})
        if len(values) == 1:
            level = next(level for level in found if level.value_m is not None)
            return VerticalEnd(symbol_level(name), END_RESOLVED, values[0], basis="level_table_exact_name", level_id=level.level_id)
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
        """Storeys a member spans. A thin member (slab, raft) belongs to the storey whose level
        its top sits on (the slab of level L is the floor of storey L); others to every storey
        their range overlaps by more than a centimetre."""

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
        self.vertical = VerticalSystem(skeleton, self.frame_id)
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
        if registration.frame_id != self.frame_id:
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

    def anchor(self, x_mm: float, y_mm: float) -> dict[str, Any] | None:
        try:
            ref = self.skeleton.grid_ref(self.frame_id, x_mm, y_mm)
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
